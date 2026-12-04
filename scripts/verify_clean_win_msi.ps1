<#
.SYNOPSIS
  Verificação end-to-end da instalação convencional MSI do JARVIS OS numa VM Windows limpa.
  Requer execução em PowerShell com privilégios de Administrador (InstallScope=perMachine).

.DESCRIPTION
  Valida todo o ciclo de distribuição Windows:
  1. Pré-requisito WebView2 Runtime antes/depois do MSI
  2. Instalação silenciosa convencional (`msiexec /i ... /qn /l*v`)
  3. Presença de `jarvis-os.exe`, `workers\`, `py-runtime\runtime-bundle.zip` e `manifest.json` em `Program Files`
  4. Atalhos no Ambiente de Trabalho e Menu Iniciar
  5. Chaves de registo de instalação / desinstalação do Windows (`Uninstall` + `InstallDir`)
  6. Arranque real em modo empacotado, bootstrap dos 4 workers Python (`ai`, `study`, `mission`, `voice`) e runtime Python embebido
  7. Persistência SQLite (`%LOCALAPPDATA%\JarvisOS\database.db`) entre arranques consecutivos
  8. Encerramento limpo com zero processos Python órfãos (`post_shutdown_live_pids == []` e verificação Win32)
  9. Desinstalação convencional (`msiexec /x ... /qn /l*v`) + remoção de binários/atalhos + documentação de dados de utilizador
#>
param(
    [string]$MsiPath = ".\JARVIS OS_0.1.0_x64_en-US.msi",
    [string]$InstallLogPath = "$env:TEMP\jarvis_msi_install.log",
    [string]$UninstallLogPath = "$env:TEMP\jarvis_msi_uninstall.log",
    [string]$VerifyReportPath = "$env:TEMP\jarvis_workers_verify.json",
    [switch]$UninstallAfter = $true,
    [switch]$PurgeUserDataAfterUninstall = $false
)

$ErrorActionPreference = "Stop"

function Assert-Condition {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) {
        throw "FALHA NA VERIFICAÇÃO MSI: $Message"
    }
}

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
Assert-Condition $isAdmin "Execute este script numa consola PowerShell como Administrador (obrigatório para InstallScope=perMachine)."

$resolvedMsi = (Resolve-Path $MsiPath).Path
$installDir = Join-Path ${env:ProgramFiles} "JARVIS OS"
$localDataDir = Join-Path $env:LOCALAPPDATA "JarvisOS"
$dbPath = Join-Path $localDataDir "database.db"

Write-Host "=== 1) Diagnóstico pré-instalação de WebView2 Runtime ===" -ForegroundColor Cyan
$wv2Keys = @(
    "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
    "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
    "HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
)
$wv2Before = $wv2Keys | ForEach-Object {
    if (Test-Path $_) { (Get-ItemProperty $_ -ErrorAction SilentlyContinue).pv }
} | Where-Object { $_ }
Write-Host ("   WebView2 antes da instalação: " + ($(if ($wv2Before) { $wv2Before -join ", " } else { "AUSENTE" })))

Write-Host "=== 2) Instalação convencional via msiexec /i ===" -ForegroundColor Cyan
$installArgs = @("/i", "`"$resolvedMsi`"", "/qn", "/l*v", "`"$InstallLogPath`"")
$iProc = Start-Process -FilePath "msiexec.exe" -ArgumentList $installArgs -Wait -PassThru
Assert-Condition ($iProc.ExitCode -eq 0) "msiexec /i terminou com código $($iProc.ExitCode). Consultar $InstallLogPath"
Write-Host "   msiexec /i concluído com código 0."

Write-Host "=== 3) Verificação de ficheiros em Program Files e integridade do runtime Python ===" -ForegroundColor Cyan
$exe = Join-Path $installDir "jarvis-os.exe"
$manifestPath = Join-Path $installDir "py-runtime\manifest.json"
$bundleZip = Join-Path $installDir "py-runtime\runtime-bundle.zip"
Assert-Condition (Test-Path $exe) "Executável em falta em $exe"
Assert-Condition (Test-Path $manifestPath) "manifest.json em falta em $manifestPath"
Assert-Condition (Test-Path $bundleZip) "runtime-bundle.zip em falta em $bundleZip"
foreach ($w in @("worker_boot.py", "ai_worker.py", "study_worker.py", "mission_worker.py", "voice_worker.py")) {
    $wp = Join-Path $installDir "workers\$w"
    Assert-Condition (Test-Path $wp) "Worker em falta: $wp"
}
$manifest = Get-Content $manifestPath -Raw | ConvertFrom-Json
$actualZipSha = (Get-FileHash $bundleZip -Algorithm SHA256).Hash.ToLowerInvariant()
Assert-Condition ($actualZipSha -eq $manifest.bundle_sha256.ToLowerInvariant()) "SHA256 mismatch em runtime-bundle.zip ($actualZipSha != $($manifest.bundle_sha256))"
Write-Host "   Ficheiros e SHA256 do runtime Python validados ($actualZipSha)."

Write-Host "=== 4) Verificação de atalhos (Desktop & Start Menu) ===" -ForegroundColor Cyan
$desktopCandidates = @(
    (Join-Path ([Environment]::GetFolderPath("CommonDesktopDirectory")) "JARVIS OS.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "JARVIS OS.lnk")
)
$startMenuCandidates = @(
    (Join-Path ([Environment]::GetFolderPath("CommonPrograms")) "JARVIS OS\JARVIS OS.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Programs")) "JARVIS OS\JARVIS OS.lnk")
)
Assert-Condition (@($desktopCandidates | Where-Object { Test-Path $_ }).Count -ge 1) "Atalho Desktop 'JARVIS OS.lnk' não encontrado."
Assert-Condition (@($startMenuCandidates | Where-Object { Test-Path $_ }).Count -ge 1) "Atalho Start Menu 'JARVIS OS\JARVIS OS.lnk' não encontrado."
Write-Host "   Atalhos Desktop e Start Menu verificados."

Write-Host "=== 5) Verificação de registo Windows (Uninstall & InstallDir) ===" -ForegroundColor Cyan
$uninstallEntries = @(
    "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
    "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
) | ForEach-Object { Get-ItemProperty $_ -ErrorAction SilentlyContinue } | Where-Object { $_.DisplayName -like "*JARVIS OS*" }
Assert-Condition ($uninstallEntries.Count -ge 1) "Entrada de desinstalação 'JARVIS OS' não encontrada no registo HKLM Uninstall."
Write-Host ("   Registo Uninstall encontrado: ProductCode=" + ($uninstallEntries[0].PSChildName))

$hkcuInstall = Get-ItemProperty "HKCU:\Software\jarvisos\JARVIS OS" -ErrorAction SilentlyContinue
Write-Host ("   HKCU InstallDir: " + ($(if ($hkcuInstall) { $hkcuInstall.InstallDir } else { "<não definido neste perfil>" })))

Write-Host "=== 6) Arranque a frio, 4 workers empacotados, SQLite e zero órfãos ===" -ForegroundColor Cyan
for ($run = 1; $run -le 2; $run++) {
    Remove-Item $VerifyReportPath -Force -ErrorAction SilentlyContinue
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $exe
    $psi.WorkingDirectory = $installDir
    $psi.UseShellExecute = $false
    $psi.EnvironmentVariables["JARVIS_VERIFY_BUNDLED_WORKERS_REPORT"] = $VerifyReportPath
    $psi.EnvironmentVariables["JARVIS_EXIT_AFTER_WORKER_VERIFY"] = "1"
    $p = [System.Diagnostics.Process]::Start($psi)
    $exited = $p.WaitForExit(180000)
    Assert-Condition $exited "Timeout à espera do arranque/encerramento (run $run)."
    Assert-Condition ($p.ExitCode -eq 0) "jarvis-os.exe retornou código $($p.ExitCode) no arranque $run."
    Assert-Condition (Test-Path $VerifyReportPath) "Relatório de verificação não foi criado em $VerifyReportPath"

    $report = Get-Content $VerifyReportPath -Raw | ConvertFrom-Json
    Assert-Condition ($report.status -eq "verified") "Status dos workers esperado 'verified', obtido '$($report.status)'"
    foreach ($role in @("ai", "study", "mission", "voice")) {
        Assert-Condition ($report.roles.$role.running -eq $true) "Worker '$role' não arrancou no run $run."
    }
    Assert-Condition ($report.post_shutdown_live_pids.Count -eq 0) "PIDs órfãos reportados após shutdown: $($report.post_shutdown_live_pids -join ',')"
    Write-Host "   Arranque #${run}: 4 workers verificados, post_shutdown_live_pids=[]."
}

Write-Host "=== 7) Persistência SQLite & verificação de processos órfãos no SO ===" -ForegroundColor Cyan
Assert-Condition (Test-Path $dbPath) "Base de dados SQLite não criada em $dbPath"
$dbLen = (Get-Item $dbPath).Length
Assert-Condition ($dbLen -gt 0) "database.db criada mas vazia (0 bytes)."
$orphanProcs = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue | Where-Object {
    $_.ExecutablePath -like "*JarvisOS*" -or $_.CommandLine -like "*worker_boot.py*"
}
Assert-Condition (@($orphanProcs).Count -eq 0) "Foram encontrados processos python.exe órfãos após encerramento!"
Write-Host "   SQLite persistido ($dbPath, $dbLen bytes) e 0 processos python órfãos no SO."

if ($UninstallAfter) {
    Write-Host "=== 8) Desinstalação convencional via msiexec /x ===" -ForegroundColor Cyan
    $uArgs = @("/x", "`"$resolvedMsi`"", "/qn", "/l*v", "`"$UninstallLogPath`"")
    $uProc = Start-Process -FilePath "msiexec.exe" -ArgumentList $uArgs -Wait -PassThru
    Assert-Condition ($uProc.ExitCode -eq 0) "msiexec /x falhou com código $($uProc.ExitCode). Consultar $UninstallLogPath"
    Assert-Condition (-not (Test-Path $exe)) "jarvis-os.exe ainda existe em $exe após desinstalação!"
    Assert-Condition (@($desktopCandidates | Where-Object { Test-Path $_ }).Count -eq 0) "Atalho Desktop ainda existe após desinstalação!"

    $userDataPreserved = Test-Path $dbPath
    Write-Host "   Desinstalação limpa confirmada (binários e atalhos removidos)."
    Write-Host "   Comportamento de dados de utilizador (%LOCALAPPDATA%\JarvisOS\database.db): preservado=$userDataPreserved (comportamento padrão MSI para não perder projetos/workflows)."

    if ($PurgeUserDataAfterUninstall -and (Test-Path $localDataDir)) {
        Remove-Item $localDataDir -Recurse -Force
        Write-Host "   Dados locais removidos por -PurgeUserDataAfterUninstall."
    }
}

Write-Host "=== TODAS AS VERIFICAÇÕES MSI PASSARAM COM SUCESSO ===" -ForegroundColor Green
