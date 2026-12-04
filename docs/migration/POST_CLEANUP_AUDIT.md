# AUDITORIA PÓS-COMMIT & PRÉ-PR — CONSOLIDAÇÃO TAURI 2 E ENDURECIMENTO FINAL

- **Última Auditoria (UTC):** `2026-12-04` *(histórico inicial de `2026-11-16` / `fix/eliminate-cmd-windows` preservado nas secções 1–8)*
- **Branch Canónica:** `main` (após integração consolidada de `fix/workflow-interview-engine` sobre `869070b`)
- **Baseline `main` Anterior:** `3ec75390e0d439c3b3548b438527394d3b9b6019` (`3ec7539`; baseline histórica inicial `7dcd5ff`)
- **Cadeia Histórica Inicial (`fix/eliminate-cmd-windows`):**
  1. `ad2c8bfb6fe71228481d08bf2becde34aa3f27a9` (`ad2c8bf`) — Eliminação de consolas CMD, correção do runtime autónomo e limpeza de legado Electron/WS/arquivos obsoletos.
  2. `799f94d` — Restauro de `scripts/run_real_browser_qa.cjs` + fallback Playwright Edge em `RealBrowserQAValidator`, remoção de 4 ficheiros órfãos partidos (`agents/streaming_transport.py`, `scripts/model_harness_stateful_provider_diagnostic.py`, `workspace/infra_monitor/{server,anomaly_detector}.py`), limpeza de `agents.mission_recovery` e alinhamento de testes/docs.
  3. `20f72a2` — Proteção `CREATE_NO_WINDOW` e `SW_HIDE` para `multiprocessing.popen_spawn_win32` e `ProcessPoolExecutor` (`SwarmFederation`).
  4. Commit final de documentação/licenciamento/artefactos — `THIRD_PARTY_LICENSES.md` (raiz + empacotado em `src-tauri/py-runtime/`), `scripts/prepare_python_runtime.py`, `src-tauri/py-runtime/manifest.json` e relatório inicial.
- **Classificação Atual:** **`CONSOLIDATED INTO MAIN`** (todos os trilhos integrados e validados em `main`; branches obsoletos arquivados/removidos)

---

## 1. Resolução Integral dos Bloqueadores de `ad2c8bf`

Todos os problemas concretos levantados na auditoria inicial a `ad2c8bf` foram corrigidos de forma cirúrgica e validados:

| Ponto Identificado em `ad2c8bf` | Correção Aplicada | Estado Atual |
| :--- | :--- | :--- |
| **`scripts/run_real_browser_qa.cjs` ausente / `RealBrowserQAValidator` quebrado** | Restaurado [scripts/run_real_browser_qa.cjs](file:///c:/Users/joaor/Desktop/JarvisOS/scripts/run_real_browser_qa.cjs) integralmente a partir de `7dcd5ff`; atualizado [real_browser_qa.py](file:///c:/Users/joaor/Desktop/JarvisOS/security/delivery_governance/real_browser_qa.py) para ler `stdout`/`stderr`, usar diretório temporário quando `evidence_dir` é omitido e recorrer a `playwright.sync_api` (`channel="msedge"`) em dev/testes quando `playwright` npm não existe (sem adicionar dependências ao `frontend/package.json` nem ao `runtime-bundle.zip`). | **RESOLVIDO** (`test_e2e_isolated_fixture_gate.py` passou em Edge real). |
| **Módulo órfão partido `agents/streaming_transport.py`** | Confirmados `0` chamadores em todo o repositório; eliminado em `799f94d` em vez de restaurar `io_dispatch`/`distributed_transport`. | **RESOLVIDO** (`0` imports quebrados). |
| **Referências quebradas em arranque/scripts/infra** | Eliminados `scripts/model_harness_stateful_provider_diagnostic.py` e `workspace/infra_monitor/{server,anomaly_detector}.py` (sem chamadores); removido bloco morto `agents.mission_recovery` em [application_lifecycle.py](file:///c:/Users/joaor/Desktop/JarvisOS/backend/application_lifecycle.py); atualizado comentário ADR em [mission_dispatch.rs](file:///c:/Users/joaor/Desktop/JarvisOS/src-tauri/src/commands/mission_dispatch.rs#L3). | **RESOLVIDO** (`test_application_lifecycle.py` e scan AST `0` erros). |
| **Gap de consola CMD em `ProcessPoolExecutor` (`agents/swarm_federation.py`)** | Implementado `_NoWindowMpWinApiProxy` em [process_utils.py](file:///c:/Users/joaor/Desktop/JarvisOS/backend/process_utils.py) para envolver `multiprocessing.popen_spawn_win32._winapi.CreateProcess` com `CREATE_NO_WINDOW` (`0x08000000`), `SW_HIDE` e logging `mp_process_start`; consolidado `_create_spawn_process_pool` + `_swarm_worker_bootstrap` em [swarm_federation.py](file:///c:/Users/joaor/Desktop/JarvisOS/agents/swarm_federation.py); fixado também `hidden_startupinfo` quando caller passa `startupinfo` customizado em `_guarded_popen_init`. | **RESOLVIDO** (verificado com espião `_winapi`, evento `mp_process_start` e prova viva com `0` janelas CMD). |
| **Testes & Docs desatualizados pelas remoções** | Atualizado [test_architecture_preservation.py](file:///c:/Users/joaor/Desktop/JarvisOS/tests/test_architecture_preservation.py) para validar docs/ADRs canónicos e `manifest.json`; corrigida criação temporária de `src/` em [test_project_builder_working_directory.py](file:///c:/Users/joaor/Desktop/JarvisOS/tests/test_project_builder_working_directory.py#L54-L74); apontado [test_mission_model_harness_e2e.py](file:///c:/Users/joaor/Desktop/JarvisOS/tests/test_mission_model_harness_e2e.py#L34-L39) para `tests/fixtures/task-app`; corrigido comando pytest em [README.md](file:///c:/Users/joaor/Desktop/JarvisOS/README.md#L378). | **RESOLVIDO** (`4/4` testes corrigidos passam). |

---

## 2. Sumário do Diff, Ficheiros Removidos & Lockfiles

- **Base `ad2c8bf` (`3305` ficheiros alterados face a `7dcd5ff`)** combinada com os incrementos `799f94d` e `20f72a2`:
  - **Electron & Arquitetura Híbrida**: removidos `scripts/inspect_electron.py`, transportes nativos RIO/QUIC/distribuído obsoletos, código `electron-ipc`, fallback `tauri-hybrid` em `frontend/src/transport/*` e proxy `:8000` em `frontend/vite.config.ts`.
  - **Runtime Discovery**: removidos 6 submódulos mortos + captura obsoleta; preservado apenas `RuntimeDiscoverySecurity`.
  - **Documentação, Diagnósticos, Evidence, Workspace & Painéis Mortos Frontend**: removidos 41 ficheiros não montados/legados no frontend (mantendo todas as vistas core) e relatórios históricos obsoletos; 5 PNGs do README preservados em `docs/assets/`.
  - **Análise AST pós-correções**: `0` imports internos quebrados em qualquer pacote de produção (`backend`, `workers`, `services`, `intelligence`, `agents`, `security`, `persistence`, `schemas`, `config`, `scripts`). *(Os 166 padrões `backend.agents.*` em `tests/` usam o alias suportado em `tests/` e executam normalmente).*
- **Lockfiles e Dependências**:
  - `src-tauri/Cargo.lock`, `frontend/package-lock.json`, `package-lock.json` da raiz e `requirements.txt` estão **todos presentes, versionados e ativos** na CI (`cargo check/test --locked`, `npm ci`, `npm --prefix frontend ci`).

---

## 3. Avaliação Técnica de PDF (PyMuPDF vs `pypdfium2`) e FFmpeg (LGPL vs GPLv3)

Documentação formal publicada em [THIRD_PARTY_LICENSES.md](file:///c:/Users/joaor/Desktop/JarvisOS/THIRD_PARTY_LICENSES.md) (e empacotada dentro dos instaladores em `py-runtime/THIRD_PARTY_LICENSES.md` e `app/THIRD_PARTY_LICENSES.md`):

1. **PyMuPDF (`pymupdf==1.28.2` — Mantido por preservação funcional)**:
   - O exame de todos os módulos consumidores (`services/study_document_generation/layout_composer.py` [91 linhas], `orchestrator.py`, `qa_engine.py`, `services/document_intelligence.py`, `backend/document_engine/render_engine.py`, `visual_inspector.py`, `services/study_service.py`) demonstrou que o JARVIS OS utiliza extensivamente a API de **composição/autoria programática de PDF** (`pymupdf.Font`, `Shape.draw_line`, `Shape.draw_rect`, `insert_textbox`, `insert_link`, extração de figuras por `xref` com `Pixmap(pdf, xref)`).
   - `pypdfium2==5.13.0` (`Apache-2.0 / BSD-3-Clause`, também incluído no bundle) não possui equivalente drop-in para composição tipográfica/gráfica nem extração por `xref`, pelo que substituí-lo comprometeria funcionalidades ativas de geração e análise de documentos de estudo.
   - **Licenciamento**: mantido `pymupdf==1.28.2` com aviso explícito das obrigações **AGPL-3.0 / Licença Comercial Artifex** em `THIRD_PARTY_LICENSES.md`.

2. **FFmpeg (`ffmpeg-win-x86_64-v7.1.exe` via `imageio-ffmpeg==0.6.0` — GPLv3 documentado)**:
   - [services/video_intelligence_service.py](file:///c:/Users/joaor/Desktop/JarvisOS/services/video_intelligence_service.py#L147) utiliza explicitamente `-c:v libx264` em `ensure_playable_mp4()` para converter `.wmv`/`.mkv`/`.avi` em MP4 compatível com WebView2. Compilações exclusivamente LGPL não incluem `libx264`.
   - O binário é invocado estritamente out-of-process como subprocesso CLI com `CREATE_NO_WINDOW`.
   - **Licenciamento**: documentadas integralmente em `THIRD_PARTY_LICENSES.md` as obrigações da Secção 6 da **GPLv3** (aviso GPLv3 e acesso/referência ao código-fonte correspondente da build `7.1-essentials_build-www.gyan.dev`).

---

## 4. Runtime Autónomo, Eliminação de Janelas CMD e Estado dos Workers

- **Bundle Atualizado ([manifest.json](file:///c:/Users/joaor/Desktop/JarvisOS/src-tauri/py-runtime/manifest.json))**:
  - **Arquivo**: `src-tauri/py-runtime/runtime-bundle.zip` (`110 142 147` bytes | SHA-256: `2476e3bb978c48da7cd6b3a60d75183341602a250ea602353dbbf7c1c9735a93`).
  - **Composição**: Python `3.14.7`, `app_files_count: 800`, `python_files_count: 2751`, `site_packages_count: 94`.
  - **Arquitetura PE & DLLs**: 100% dos binários de execução (`python.exe`, `pythonw.exe`, `numpy 2.5.2`, `OpenBLAS`, `pymupdf`, `pypdfium2`, `libportaudio64bit.dll`, `ffmpeg-win-x86_64-v7.1.exe`, `vcruntime140*.dll`, `msvcp140*.dll`) são `x86_64` AMD64 (`0x8664`, PE32+ `0x20b`). Zero dependências faltantes; `PYTHONNOUSERSITE=1` comprovado em isolamento.
- **Estado dos 4 Workers (`ai`, `study`, `mission`, `voice`)**:
  - Todos arrancam em ambiente Windows limpo (`PATH=C:\Windows\System32;C:\Windows`, sem Python/Node/`ffmpeg`), comunicam via Tauri stdio JSON-RPC, capturam `stdout`/`stderr` para logs rotativos em `%LOCALAPPDATA%\JarvisOS\logs\` com redação de segredos, operam sob `JobObject` (`KILL_ON_JOB_CLOSE`, limite 4 GiB, `BREAKAWAY_OK` para CUDA/Ollama sem `DETACHED_PROCESS`), e encerram com **0 janelas CMD** e **0 processos órfãos**.

---

## 5. Resultados Finais de Validação e Instaladores (Pós-Última Edição)

### Builds, Suites de Testes e Coleta
| Verificação | Resultado Observado | Detalhes / Notas |
| :--- | :--- | :--- |
| **Frontend Tests (`npm --prefix frontend test`)** | **18 passed, 0 failed** (5 suites, 396.5 ms) | Transporte Tauri IPC, origem virtual, iframe sandbox, `CodeEditor`, `StudyVideoReaderView`. |
| **Frontend Prod Build (`npm --prefix frontend run build`)** | **Exit 0** (`3518` módulos, 4.73s) | `tsc -b && vite build` sem erros. |
| **Rust Check & Tests (`cargo --locked`)** | **59 passed, 0 failed, 0 ignored** (3.37s) | `cargo check --locked --all-targets` (`exit 0`) + `cargo test --locked`. |
| **Python CI Pass 1 (11 suítes Windows CI)** | **54 passed, 1 skipped, 17 subtests** (27.23s) | Skipped: `test_rho_migration_sandbox.py` (`WinError 1314` symlink sem privilégio Windows). |
| **Python CI Pass 2 (9 suítes Windows CI)** | **99 passed, 321 subtests, 2 warnings** (13.01s) | Warnings de `AnyThreadEventLoopPolicy` em Python 3.14. |
| **Python Domínio, Crash Recovery, PDF & Browser QA (25 suítes)** | **291 passed, 2 skipped, 0 failed** (150.28s) | Inclui `crash_recovery_loop`, `coding_session`, `project_context`, `study_*`, `video_intelligence`, `word_document_engine`, `document_generation_phase5`, `document_intelligence_phase2`, `editorial_intelligence_phase4`, `phase5_corrective_audit`, `obsidian_graph_engine`, `mission_*`, `sentinel_lifecycle`, `voice_*`, `process_utils_no_window`, `model_harness_*`, `e2e_isolated_fixture_gate` (Edge real OK), `architecture_preservation`. |
| **Python SwarmFederation (`phase17..phase18_3`, processo próprio)** | **57 passed, 0 failed** (12.95s) | Nota: num lote único combinado de 30 suítes (`p3`), `test_memory_budget_at_scale_512` registou RSS acumulado de `235.88 MB` (`Parent: 178.38 MB` herdado das suítes anteriores); no seu processo dedicado passa `57/57`. |
| **`test_project_builder_working_directory.py`** | **7 passed, 1 deselected** | A falha corrigida por nós (`test_node_src_test_uses_project_file_not_jarvis_root`) agora passa; o único caso restante (`test_timeout_is_reported_without_losing_working_directory`) já falhava na `main` (`7dcd5ff`) por cold-start PowerShell > 50 ms. |
| **Coleta Global (`pytest --collect-only -q`)** | **2410 tests collected** (4.98s, `exit 0`) | Zero erros de coleta/sintaxe/importação em todo o repositório. |
| **Janela Zero-CMD Viva (`ProcessPoolExecutor`)** | **Passed** (`NEW_CONSOLE_WINDOWS: set()`) | Processo pai sem consola a executar `_create_spawn_process_pool(2)` no Windows sem qualquer janela visível. |

### Instaladores, Runtime Multimédia/PDF e Preservação de Dados
- **MSI (`JARVIS OS_0.1.0_x64_en-US.msi`, `119 721 984` bytes / `114.18 MiB`)**: extração limpa via `msiexec /a`, arranque com `PATH` mínimo (`C:\Windows\System32;C:\Windows`), boot completo dos 4 workers (`ai`, `study`, `mission`, `voice`), **0 janelas CMD**, **0 órfãos**, e preservação confirmada de sessão SQLite + documento de estudo após upgrade simulado.
- **NSIS (`JARVIS OS_0.1.0_x64-setup.exe`, `117 660 067` bytes / `112.21 MiB`)**: instalação silenciosa `/S`, SHA-256 do bundle idêntico ao manifest (`2476e3bb...`), arranque dos 4 workers (`PHASE_A_EXIT=0`, `CONSOLE_WINDOWS=0`), arranque normal da GUI (`MAIN_HWNDS=1`, `CONSOLE_WINDOWS=0`), encerramento via `WM_CLOSE` com **0 processos órfãos**, `THIRD_PARTY_LICENSES.md` presente em `%LOCALAPPDATA%\JARVIS OS\py-runtime\` e `app/`, e warmup Ollama `qwen3.5:9b` carregado 100% em VRAM GPU (`size_vram == size == 5 502 937 332` bytes).
- **Pipeline Funcional Multimédia & PDF (`PYTHONNOUSERSITE=1`, `PATH` limpo)**: geração MP4 H.264/AAC (`10 101` B), extração WAV + keyframe PNG via `ffmpeg`, análise FFT `440.4 Hz` & cosine similarity `0.9965` via `numpy 2.5.2`, `PIL` `640x360`, geração/leitura PDF via `pymupdf 1.28.2`, captura de stderr em erro, redação de segredos e rotação de logs.
- **Dados Locais & Pessoais**: [database.db](file:///c:/Users/joaor/Desktop/JarvisOS/database.db) (`1 060 864` bytes, `PRAGMA integrity_check = ('ok',)`, `PRAGMA foreign_key_check = []`, `wal`), `workspace/projects/dina` (`792` ficheiros), `data/study`, `obsidian_vault`, `docs/transcriptions`, `docs/portfolio_readmes`, `ideias_projeto_CG.md`, `plano_rendimento.md`, 22 scripts em `scripts/` e ficheiros locais não commitados permaneceram integralmente preservados.

### Vistas Core & Comparação Funcional/Visual
- Todas as vistas (`HologramCore`, `ChatPanel`, `WorkspaceViewer`, `SentinelDashboard`, `CodeEditor`, `StudyContainer`, `ObsidianVaultView`, `MissionControlCenter`, `Voice`, preview iframe com sandbox, Dev Tools) permanecem intactas e ligadas em [App.tsx](file:///c:/Users/joaor/Desktop/JarvisOS/frontend/src/App.tsx) e [WorkspaceViewer.tsx](file:///c:/Users/joaor/Desktop/JarvisOS/frontend/src/features/workspace/WorkspaceViewer.tsx), compilando sem erros (`3518` módulos) e com arranque real da janela WebView2 verificado.

---

## 6. Conclusão e Compatibilidade Git/CI

- Todos os critérios de conclusão foram cumpridos: nenhum problema introduzido por `ad2c8bf` permanece aberto, a criação de processos multi-processo no Windows respeita `CREATE_NO_WINDOW`, `RealBrowserQAValidator` e `scripts/run_real_browser_qa.cjs` funcionam integralmente sem inchar o runtime instalado, as obrigações GPLv3 (FFmpeg) e AGPL-3.0 (PyMuPDF) estão formalmente justificadas e empacotadas, `main` não foi alterada e não foi aberto PR nem feito merge.
- O workflow [.github/workflows/tauri-windows-validation.yml](file:///c:/Users/joaor/Desktop/JarvisOS/.github/workflows/tauri-windows-validation.yml) executará automaticamente assim que for aberto um Pull Request de `fix/eliminate-cmd-windows` para `main`.

**Classificação Final:** **`READY FOR PR`**

---

## 7. Auditoria Pós-Migração, Correção IPC P0 e Limpeza Técnica Controlada (Branch `feat/workflow-studio-engine`)

### 7.1 Nota Sobre Documentação Histórica de Migração
- `docs/migration/AUTONOMOUS_MIGRATION_STATE.md` e `docs/migration/POST_MERGE_VALIDATION.md` tinham sido removidos originalmente no commit `ad2c8bf` (integrado em `origin/main` via PR #6 `3ec7539`). Nesta branch (`fix/workflow-interview-engine`), [AUTONOMOUS_MIGRATION_STATE.md](./AUTONOMOUS_MIGRATION_STATE.md) foi restaurado e atualizado como registo consolidado das Fases 1–6 do roadmap Gemini Live e trilhos paralelos, em conjunto com [GEMINI_LIVE_PHASE3_MIGRATION_STATE.md](./GEMINI_LIVE_PHASE3_MIGRATION_STATE.md) e [GEMINI_LIVE_PHASE4_MIGRATION_STATE.md](./GEMINI_LIVE_PHASE4_MIGRATION_STATE.md) e com este documento (`POST_CLEANUP_AUDIT.md`).
- O conjunto de documentação do repositório foi sincronizado com a realidade pós-Tauri 2 + Rust (`README.md`, `ARCHITECTURE.md`, `docs/PROJECT_MAP.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `schemas/README.md`, **12** Draft-07 JSON Schemas em `schemas/`, Python `3.14.7`, e **`300` / `352`** tipos de mensagens sincronizados em `websocket_schema.py`, `backend/websocket/contracts.py` e `frontend/src/protocol/websocket.ts`).

### 7.2 Diagnóstico e Correção P0 (`Falha IPC Tauri ao enviar workflow_ai_interview_start.`)
1. **Causa-raiz dupla confirmada por logs vivos (`%LOCALAPPDATA%\JarvisOS\logs\`) e inspeção estática**:
   - **Erro subjacente no bundle instalado desatualizado**: o instalador anterior (`runtime-bundle.zip` SHA-256 `17a8c51d...`) ainda empacotava a versão antiga de `workflow_ai_service.py` que acedia a `res.parsed_json` (`AttributeError`) após resposta HTTP 200 OK do Ollama (`qwen3.5:9b`), fazendo o RPC `workflow.ai_interview` devolver `AppError { code: "WORKFLOW_AI_INTERVIEW_FAILED", message: ... }`.
   - **Mascaramento IPC no Frontend ([TauriTransportAdapter.ts](file:///c:/Users/joaor/Desktop/JarvisOS/frontend/src/transport/TauriTransportAdapter.ts))**: o Tauri 2 rejeita promessas `invoke()` com objetos `{ code, message }` (não `instanceof Error`), e `invoke`/`openStream`/`send` descartavam `err.code` e `err.message`, substituindo-os por `Falha IPC Tauri ao enviar workflow_ai_interview_start.` ou `"[object Object]"`.
   - **Alinhamento de timeouts**: `src-tauri/src/workflows/dispatch.rs` e `frontend/src/features/workflows/useWorkflowStudio.ts` tinham timeouts inferiores ao pior caso de 2 tentativas do `WorkflowAiService` (ex.: `60s` em Rust vs `45s × 2 = 90s` em Python para entrevista IA).
2. **Correções aplicadas**:
   - Extraídos `extractTauriErrorDetail`, `formatTauriErrorMessage` e `normalizeIpcInvokeError` em `TauriTransportAdapter.ts` (`REMOTE_ERROR` / `TIMEOUT` com preservação integral de `[CODE] message`, `details.backendCode`, `cause` e `console.error` estruturado).
   - Alinhados os timeouts IPC/RPC: entrevista `105s` Rust / `120s` frontend; geração e modificação IA `160s` Rust / `180s` frontend; proposta de nó `120s` Rust / `135s` frontend.
   - Regenerado `src-tauri/py-runtime/runtime-bundle.zip` já contendo as correções de `ModelResponse` (`structured_output`, `model`, `provider`) em `workflow_ai_service.py`, `model_service.py` e `domain_bridge.py`.
   - Cobertura de regressão adicionada em [workflowStudio.test.ts](file:///c:/Users/joaor/Desktop/JarvisOS/frontend/src/transport/__tests__/workflowStudio.test.ts) e [src-tauri/src/workflows/dispatch.rs](file:///c:/Users/joaor/Desktop/JarvisOS/src-tauri/src/workflows/dispatch.rs) (incluindo round-trip stdio JSON-RPC real com sucesso e erro).

### 7.3 Integridade Criptográfica e Zip-Slip do Bundle Python
- **Pinning em compile-time ([src-tauri/build.rs](file:///c:/Users/joaor/Desktop/JarvisOS/src-tauri/build.rs))**: quando `py-runtime/manifest.json` e `py-runtime/runtime-bundle.zip` estão presentes no build, `build.rs` recalcula o SHA-256 do ZIP, valida correspondência exata com `manifest.json:bundle_sha256` (falhando a compilação em caso de divergência) e embute `JARVIS_BUNDLED_PY_RUNTIME_SHA256` dentro de `jarvis-os.exe`.
- **Verificação fail-closed em runtime ([src-tauri/src/workers/supervisor.rs](file:///c:/Users/joaor/Desktop/JarvisOS/src-tauri/src/workers/supervisor.rs))**:
  - `ensure_bundled_python_runtime_with_expected_sha` calcula o SHA-256 real de `runtime-bundle.zip` **antes** da extração e antes de confiar em `.extracted_sha256`, rejeita discrepâncias contra o hash confiável de compilação e/ou `manifest.json` (sem fallback fraco `size:{len}`), rejeita atalhos pré-extraídos quando existe bundle/hash, valida todas as entradas do Central Directory ZIP contra traversal (`..`, caminhos absolutos, drives/streams, bytes nulos) e symlinks/reparse points (`validate_zip_archive_paths`), extrai para diretoria temporária `python-bundle.staging` com swap atómico e grava `.extracted_sha256` apenas após validação final.
  - Provado via testes unitários Rust (`bundled_runtime_rejects_tampered_zip_manifest_and_zip_slip_and_extracts_verified_bundle`) e adulteração real do `runtime-bundle.zip` contra `jarvis-os.exe` release (`TAMPER_EXIT=2`, `STAMP_EXISTS=False`, `bundle_integrity_rejected`).

### 7.4 Forense de Checkpoints, WebSockets Legados, Python `3.14` & Limpeza Controlada
- **Checkpoints (`agents/autonomous_loop/.checkpoints/`)**: Confirmado via histórico Git que os `193` ficheiros removidos em `ad2c8bf` eram artefactos sintéticos de testes/benchmark (`m_ctrl_01..03` e `m_p40_*`, gerados sem `checkpoint_dir`), com **zero** impacto nas missões reais (`database.db` e `workspace/.jarvis/projects/*/missions/*/checkpoints/`) e zero falhas em `restore_latest_checkpoint()` (`test_crash_recovery_loop.py` e `test_autonomous_loop_controller.py` passam integralmente). Adicionado `agents/autonomous_loop/.checkpoints/` ao `.gitignore` sem apagar os 4 `.json` locais existentes.
- **WebSockets / `server.py`**: Confirmado que o executável empacotado Tauri usa exclusivamente `TauriTransportAdapter` + IPC nativo + pipes stdio NDJSON (sem servidor WS `:8001` nem HTTP `:8000`; `websockets` em runtime serve apenas o cliente de saída `gemini_live.py` quando `VOICE_MODE=gemini_live`). `WebSocketTransportAdapter.ts` e `server.py` foram preservados como `LEGADO AINDA NECESSÁRIO` para os harnesses de testes Python/Playwright existentes.
- **Uniformização Python `3.14`**: Validado que todas as `27` dependências fixadas em [requirements.txt](file:///c:/Users/joaor/Desktop/JarvisOS/requirements.txt) importam nativamente em Python `3.14.7`. Atualizado [.github/workflows/tauri-windows-validation.yml](file:///c:/Users/joaor/Desktop/JarvisOS/.github/workflows/tauri-windows-validation.yml) para `python-version: "3.14"` e `pip install -r requirements.txt` (+ `tests/test_workflow_ai_service.py` na CI).
- **Limpeza controlada (`16` ficheiros `OBSOLETO CONFIRMADO` removidos com 0 referências ativas)**:
  - Frontend morto em `dist/`: `frontend/public/direct_pdf_test.js`, `frontend/public/direct_pdf_test.css`, `frontend/README.md`.
  - Submódulos mortos: `agents/orchestrator/{context,dispatcher,execution,loop,planner,state,providers}.py`.
  - Baseline/testes/scripts obsoletos `:8001`: `workspace/sentinel/baselines/BASELINE-1787529482-4fa7.json`, `workspace/sentinel/reports/BASELINE-1787529482-4fa7_REPORT.md`, `tests/test_full_system_e2e.py`, `tests/test_live_agent.py`, `tests/run_lecture_tests.py`, `scripts/isolated_mission_worker.py`.
  - Limpezas pontuais de configuração: `<title>JARVIS OS</title>` em `frontend/index.html`, remoção de variáveis mortas Electron/WS em `.env.example`, regra `# Node` e `.checkpoints/` em `.gitignore`.

### 7.5 Bundle & Validação Atualizados (`2026-11-18`)
- **Bundle Autónomo (`manifest.json`)**: `runtime-bundle.zip` (`110 151 211` bytes | SHA-256: `ba1a0d5aec9c397879b4bbd54eeb6defbc688e5d7ab304fc737952705e476d42` | Python `3.14.7` | `app_files_count: 794` | `python_files_count: 2751` | `site_packages_count: 94`).
- **Instaladores Gerados (`npm run tauri:build -- --bundles msi,nsis`)**:
  - `src-tauri/target/release/jarvis-os.exe`: `26 146 304` bytes
  - `JARVIS OS_0.1.0_x64_en-US.msi`: `120 668 160` bytes (`115.08 MiB`)
  - `JARVIS OS_0.1.0_x64-setup.exe`: `118 323 703` bytes (`112.84 MiB`)
- **Smoke Test `MSI` em `PATH` limpo (`PATH=C:\Windows\System32;C:\Windows`)**: extração verificada (`EXTRACTED_STAMP == ba1a0d5a...`), arranque completo dos 4 workers (`ai`, `study`, `mission`, `voice`), **0 órfãos** (`post_shutdown_live_pids: []`), teste isolado (`python.exe -I`) de `WorkflowAiService.ai_interview` dentro do bundle extraído (`needs_info q1`), e arranque GUI isolado em `%LOCALAPPDATA%` temporário com **0 janelas CMD** (`CONSOLE_WINDOWS=0`) e **0 processos filhos órfãos**.

---

## 8. Consolidação Workflow Studio, Features Core & Fases 1–6 Gemini Live (`2026-11-30`, Branch `fix/workflow-interview-engine`)

- **Base `main` preservada intacta:** `3ec75390e0d439c3b3548b438527394d3b9b6019` (`origin/main`).
- **Bundle Python Atualizado ([`manifest.json`](../../src-tauri/py-runtime/manifest.json))**:
  - `runtime-bundle.zip`: **`190 771 323`** bytes | SHA-256: **`bacbdd2284ea285634beedbf9074f4d1260100238d4dbeeeb03a33ea799c2c19`** | Python `3.14.7`
  - Composição: `app_files_count: 809`, `python_files_count: 3896`, `site_packages_count: 127`
  - Inclui as dependências de Voz STT/VAD (`faster-whisper==1.2.1`, `ctranslate2==4.9.0`, `onnxruntime==1.32.0`, `av==16.1.0`, `webrtcvad-wheels==2.0.14.post1`, `huggingface-hub==1.33.0`, `tokenizers==0.23.2`) documentadas em [`THIRD_PARTY_LICENSES.md`](../../THIRD_PARTY_LICENSES.md) e [`src-tauri/py-runtime/THIRD_PARTY_LICENSES.md`](../../src-tauri/py-runtime/THIRD_PARTY_LICENSES.md), mais `GeminiToolHub` (`services/gemini_tool_hub.py`), `ComputerAgent` (`services/computer_agent/`) e `MultiModuleOrchestrator` (`services/multi_module_orchestrator/`).
- **Higiene, Contrato de Protocolo & Deduplicação**:
  - Dados runtime locais e artefactos temporários limpos (`data/` e `docs/phase39_prediction_outcomes.json` restaurados à baseline; `data/obsidian/proposals/`, notas temporárias locais em `obsidian_vault/` e `tasks/` removidos).
  - Suítes duplicadas da Fase 6 consolidadas em [`tests/test_phase6_orchestration_and_computer_agent.py`](../../tests/test_phase6_orchestration_and_computer_agent.py) e [`frontend/src/transport/__tests__/phase6OrchestrationSync.test.ts`](../../frontend/src/transport/__tests__/phase6OrchestrationSync.test.ts); rascunho órfão `services/computer_agent/models.py` removido.
  - Contrato de mensagens sincronizado para **`300` tipos de cliente / `352` tipos de servidor** (`websocket_schema.py`, `backend/websocket/contracts.py`, handlers Python `knowledge`/`permissions`/`system` e `frontend/src/protocol/websocket.ts`).
  - Workflow CI [`.github/workflows/tauri-windows-validation.yml`](../../.github/workflows/tauri-windows-validation.yml) atualizado com triggers para `fix/**` e `feat/**`, instalação de Chromium (`playwright install chromium`) e Pass 3 cobrindo Obsidian RAG, Web Intelligence, Local Voice Phase 4A, Study staged import, Vault read-only policy e Gemini Live Fases 1–6.
  - Concluída a remoção e consolidação da Fase 7 (ver Secção 9 abaixo).

---

## 9. Auditoria End-to-End Pós-Fase 7 — Limpeza Final & Validação Tauri 2

Com a autorização e conclusão da **Fase 7 — Local Voice, Limpeza Final e Auditoria End-to-End** na branch `fix/workflow-interview-engine` (mantendo `main` em `3ec75390e0d439c3b3548b438527394d3b9b6019` intocada), foi efetuada auditoria por AST/referências em todo o código de produção, workers, Rust core, UI React, empacotamento e suítes de testes:

### 9.1 Inventário Removido vs. Consolidado vs. Preservado

| Categoria | Ficheiros / Dependências | Estado | Fundamento Técnico / Contrato Verificado |
|---|---|---|---|
| **Removido (Local Voice legado)** | `voice_service.py`, `services/voice_tts.py`, `backend/services/voice_service.py` | Removidos | Zero chamadores de produção; `domain_bridge.py` e `voice_runtime.py` usam exclusivamente `gemini_live.GeminiLiveService` (`tts_available=False`, `tts_backend="gemini_live_native"`). |
| **Removido (Entrypoint WS / Workers mortos)** | `server.py`, `backend/websocket/registry.py`, `workers/knowledge_worker.py` | Removidos | Sem bootstrap em produção (`WorkerPoolRole::production_roles()` = `Ai`, `Study`, `Mission`, `Voice`; rotas `knowledge/*` em `src-tauri/src/knowledge/dispatch.rs` e `obsidian_rag_*` no worker `ai`). |
| **Consolidado** | `backend/services/voice_runtime.py`, `backend/websocket/handlers/{chat,voice}.py`, `workers/voice_worker.py`, `workers/worker_boot.py`, `workers/common/domain_bridge.py`, `backend/websocket/gateway.py`, `backend/runtime_bridge.py`, `frontend/src/features/{workspace/voiceUi.ts,workspace/HologramCore.tsx,dashboard/UnifiedDashboardView.tsx}`, `src-tauri/src/{workers/supervisor.rs,workers/action_bus.rs,commands/dispatch.rs,permissions/path_jail.rs}` | Consolidados | `normalize_voice_prompt` movido para `voice_runtime.py`; removida rota duplicada `lecture` do worker `voice` (exclusiva do worker `study`); removidos `WebSocketGateway` / auth WS `:8001` mantendo `ConnectionManager`, `serialize_server_message` e `resolve_under_base` em `gateway.py`; `WorkerPoolRole::Knowledge` removido no Rust; strings UI atualizadas para Gemini Live. |
| **Preservado (Transporte browser/E2E)** | `frontend/src/transport/WebSocketTransportAdapter.ts`, `createDefaultTransport.ts` | Preservado com âmbito explícito | Nunca instanciado no runtime desktop Tauri WebView2 (`isTauriRuntime()` seleciona `TauriTransportAdapter`); preservado apenas para dev browser não-Tauri e testes Playwright/Vitest. |
| **Preservado (Áudio, Study, Lectures, Vídeo, RAG, Gemini Live)** | `sounddevice`, `webrtcvad`, `websockets`, `numpy`, `imageio-ffmpeg`, `faster-whisper`, `ctranslate2`, `onnxruntime`, `av`, `huggingface-hub`, `hf_xet`, `tokenizers`, `gemini_live.py`, `services/lecture_*.py`, `services/study_*.py`, `services/video_intelligence_service.py`, `services/obsidian_rag_service.py` | Preservados | Dependências ativas obrigatórias: `gemini_live.py` e `lecture_recorder.py` dependem de `sounddevice`/`numpy`; transcrição offline de aulas e vídeos em `lecture_synthesizer.py`, `study_ai_engine.py`, `video_intelligence_service.py` e `study_service.py` depende de `faster-whisper` + `imageio-ffmpeg`; embeddings de Obsidian RAG usam `numpy`. |

### 9.2 Invariantes de Segurança, Persistência e Runtime Empacotado

- **Fronteiras de segurança preservadas:** `ActionBus` Rust + Reverse-RPC tipado, `PermissionGateway` fail-closed, `path_jail` (raiz ancorada em `workers/worker_boot.py`), `command_guard`, `VAULT_READ_ONLY` e exclusividade single-writer SQLite em Rust (`Supervisor` + testes com `WorkerPoolRole::Ai`).
- **Otimização de runtime Python embarcado ([`prepare_python_runtime.py`](../../scripts/prepare_python_runtime.py)):**
  - Removido `voice_service.py` de `APP_ROOT_MODULES` (passou a `["THIRD_PARTY_LICENSES.md", "database.py", "gemini_live.py", "sandbox.py", "websocket_schema.py", "workspace_policy.py"]`) e podados `doc/`, `.pyc`, `.pyo`, `.pdb`, `.pyi`, `.pxi`, `.pyx` e `.lib` dentro de `site-packages/`.
  - `manifest.json` (`schema_version: 1`): `bundle_size_bytes` passou de `190 771 323` para **`189 447 880` bytes** (**`-1 323 443` bytes**), `app_files_count: 804`, `python_files_count: 3529`, `site_packages_count: 127`, `bundle_sha256: d42eda2b0edca690cf226d4d217a166a51ba3865263f92eac223a8abd5210ba5`.
- **Cobertura End-to-End adicionada:** [`tests/test_phase7_local_voice_cleanup_e2e.py`](../../tests/test_phase7_local_voice_cleanup_e2e.py) (remoção de símbolos/ficheiros legados, integridade AST de 0 imports partidos em todo o repositório, preservação de módulos Study/Lectures/Video/Obsidian/Gemini Live, boot subprocess live dos 4 workers + rejeição CLI do role `knowledge`, e validação UI WebView2/Chromium sobre `frontend/dist` com `TauriTransportAdapter`).
- **Classificação Fase 7 (`a1580f9` / `869070b`):** Validações CI Run #44 (`46514931072`) e Run #45 ([`46537414294`](https://github.com/joaofarys200/ai-company-orchestrator/actions/runs/46537414294)) concluídas com `success` em `fix/workflow-interview-engine` (publicação `ci-logs/**` e instaladores `.msi` / `*-setup.exe`).

---

## 10. Resolução dos Bloqueadores Pré-Integração (`2026-12-03` / `2026-12-04`)

Para concluir a consolidação final para `main`, foram aplicadas e verificadas as seguintes correções antes da unificação de branches:

1. **Remoção do Falso Sucesso na Fase 6 (`workers/common/domain_bridge.py`, `services/multi_module_orchestrator/orchestrator.py`):**
   - Removido o fallback silencioso `degraded_local_fallback` / `ok: True` em `_specialist_runner` (passa também `OrchestrationRunStore(project_root=self.project_root)` para isolamento em testes e runtime) e em `_run_specialist_fallback` quando não há executor real ou ocorre exceção no modelo.
   - `_execute_single_step` falha explicitamente (`step_rec.status = "FAILED"`, `run.status = "FAILED"`) sempre que o resultado indicar `ok: False`, erro ou ausência de executor/serviço.
2. **Eliminação de UI Simulada e Ligação a Telemetria IPC Real (`ProductionOperationsPanel.tsx`, `MissionDiagnosticsView.tsx`, `ReliabilityIntelligencePanel.tsx`, `runtimeDiagnosticsHelper.ts`, `TauriTransportAdapter.ts`, `WebSocketContext.tsx`):**
   - Removidas métricas/checks sintéticos (`PID: 14820`, `118.4 ms`, `0.12%`, `127.0.0.1:8000`, `port 5173`, `INC-HTTP-5XX-01`, `HYPO-8421`, `Saudável (Healthy)`, `99.9%`, `Há 2s`, `setTimeout` a promover para `RECOVERED` / `APPROVED`).
   - Ligados ao Core Rust via `get_worker_health` (`WorkerStatusSnapshot` dos 4 roles `ai`, `study`, `mission`, `voice`), `system_ping` e `OperationSyncStore` / `PermissionStore`; módulos estatísticos/SRE sem motor backend exibem `UNAVAILABLE` / `NOT_IMPLEMENTED`.
   - Limpo o comentário obsoleto de `Electron IPC` em `frontend/src/context/WebSocketContext.tsx`.
3. **Correções Reais em `services/computer_agent/` & Fecho de Lacunas de Testes:**
   - Corrigido `_enum_visible_windows()` em `backends.py` para invocar `agents.tools.get_window_titles_observation()` sem argumento posicional inválido, ler `window_titles` e aplicar `[:30]`.
   - Aplicado `hidden_subprocess_kwargs()` (`CREATE_NO_WINDOW` + `SW_HIDE`) em `WindowsUiaBackend._run_ps_uia`.
   - Estendida a guarda fail-closed `input_available` em `ComputerAgent.interact` (`agent.py`) para `chosen_method == "windows_uia"`.
   - Documentada e testada em isolamento de bundle (`PlaywrightDomBackend` + `ALLOWED_SITE_PACKAGE_PREFIXES` em `prepare_python_runtime.py` e `THIRD_PARTY_LICENSES.md`) a falha determinística `BROWSER_BACKEND_UNAVAILABLE` com fallback explícito `["windows_uia", "desktop_win32"]` quando `playwright` está ausente do bundle.
   - Adicionado em `src-tauri/src/workers/action_bus.rs` o teste round-trip real com subprocessos Python (`phase6_action_bus_real_worker_roundtrip_computer_and_orchestration`), cobertura Win32/UIA + bundle isolado em `tests/test_phase6_orchestration_and_computer_agent.py` e guarda anti-simulação em `frontend/src/transport/__tests__/diagnosticsHonesty.test.ts`.
4. **Workflow Studio AI Modify (Topologia DAG) & Preflight `VAULT_READ_ONLY`:**
   - Precisão de ciclos em [`src-tauri/src/workflows/validator.rs`](../../src-tauri/src/workflows/validator.rs): `find_cycle_member_nodes` via SCC iterativo de Tarjan para excluir nós apenas a jusante do ciclo, e `validate_definition_with_project` / `compute_workflow_diff_with_project` a emitir aviso `OBSIDIAN_VAULT_READ_ONLY` quando existe escrita Obsidian associada a Vault externo só de leitura.
   - Reparação estrutural automática + regras explícitas de grafo acíclico/Trigger em [`backend/services/workflow_ai_service.py`](../../backend/services/workflow_ai_service.py) (`_detect_structural_dag_errors`, `_run_dag_structured_with_repair`) e [`src-tauri/src/workflows/dispatch.rs`](../../src-tauri/src/workflows/dispatch.rs) (`workflow_ai_modify_preview` + `gather_safe_repo_context` expondo `obsidian_vault_read_only` e `obsidian_allowed_operations`).
   - Orientação visual sem enfraquecer bloqueios fail-closed em [`NlModifyModal.tsx`](../../frontend/src/features/workflows/NlModifyModal.tsx), [`WorkflowStudioView.tsx`](../../frontend/src/features/workflows/WorkflowStudioView.tsx) e [`phase5Guards.ts`](../../frontend/src/features/sync/phase5Guards.ts).
5. **Bundle Python Embarcado Regenerado ([`manifest.json`](../../src-tauri/py-runtime/manifest.json)):**
   - `bundle_size_bytes`: **`189 452 442` bytes** | `bundle_sha256`: `1f27f9fdf19c4e3c7dcff40ca28eef5976ca03ef9e508f770296be5a1a04584d` | `app_files_count: 804` | `python_files_count: 3529` | `site_packages_count: 127`.


