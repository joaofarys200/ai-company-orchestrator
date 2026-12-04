r"""Security regression suite for JARVIS OS Audit 2A.1 (Vault Read-Only Boundary Closure).

Verifies that agents and Python services cannot create, edit, delete, rename, or move files
inside an associated Obsidian Vault through:
- `agents.tools.run_local_command` (without shell or via powershell/cmd/python -c/path args)
- `workspace_policy.validate_local_command` / `prepare_local_command` / `resolve_workspace_path`
- `agents.tools.write_file_sync`
- `agents.patch_engine.PatchEngine` and `agents.refactor_engine.RefactorEngine`
- `services.lecture_synthesizer.CornellNoteSynthesizer`,
  `services.video_intelligence_service.VideoIntelligenceService`,
  `services.obsidian_graph_engine.ObsidianGraphEngine`
- Forward slashes `/`, backslashes `\`, relative traversals, `--flag=path`, quoted spaces
- Windows symlinks and real NTFS junctions (`mklink /J`) inside workspace targeting the Vault
- Runtime DB changes to `app_settings["obsidian.vault_path"]` AFTER module import
- Vaults located both INSIDE and OUTSIDE `JARVIS_PROJECT_ROOT`

All tests run strictly against isolated `tmp_path` directories with bit-for-bit checks
(SHA-256, `st_mtime_ns`, file count, and directory tree snapshot) and never touch user Vaults.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import patch

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import workspace_policy  # noqa: E402
from agents import tools as ag_tools  # noqa: E402
from agents.patch_engine import PatchEngine  # noqa: E402
from agents.refactor_engine import RefactorEngine  # noqa: E402
from services.lecture_synthesizer import CornellNoteSynthesizer  # noqa: E402
from services.obsidian_graph_engine import ObsidianGraphEngine, ObsidianSecurityError  # noqa: E402
from services.video_intelligence_service import VideoIntelligenceService, VideoMetadata  # noqa: E402


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int] | str]:
    """Capture a full tree snapshot mapping relative posix path -> ('DIR') or (sha256, mtime_ns)."""
    snap: dict[str, tuple[str, int] | str] = {}
    for entry in sorted(root.rglob("*"), key=lambda p: p.as_posix()):
        rel = entry.relative_to(root).as_posix()
        if entry.is_dir():
            snap[rel] = "DIR"
        else:
            st = entry.stat()
            digest = hashlib.sha256(entry.read_bytes()).hexdigest()
            snap[rel] = (digest, st.st_mtime_ns)
    return snap


def _write_app_setting(db_path: Path, key: str, value: str | None) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_settings ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        if value is None:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
        else:
            conn.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, "2026-11-21T00:00:00Z"),
            )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = tmp_path / "JarvisWorkspace"
    ws.mkdir(parents=True)
    (ws / "sandbox_dir").mkdir()
    (ws / "sandbox_dir" / "app.py").write_text("print('workspace_ok')\n", encoding="utf-8")

    db_path = tmp_path / "canonical_app.db"
    _write_app_setting(db_path, "obsidian.vault_path", None)

    monkeypatch.setenv("JARVIS_PROJECT_ROOT", str(ws))
    monkeypatch.setenv("JARVIS_CANONICAL_DB_PATH", str(db_path))
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    monkeypatch.delenv("JARVIS_EXTERNAL_VAULT_READ_ONLY", raising=False)

    return ws, db_path, tmp_path


def _seed_vault(vault_dir: Path) -> Path:
    (vault_dir / "Folder With Spaces").mkdir(parents=True, exist_ok=True)
    note_a = vault_dir / "Important Note.md"
    note_a.write_text("# Important\nOriginal immutable content\n", encoding="utf-8")
    note_b = vault_dir / "Folder With Spaces" / "Sub Note.md"
    note_b.write_text("# Sub\ndef helper():\n    return 1\n", encoding="utf-8")
    return note_a


def _assert_run_blocked_before_spawn(cmd: str) -> str:
    with patch("agents.tools.subprocess.run") as spy_run:
        res = asyncio.run(ag_tools.run_local_command(cmd))
        spy_run.assert_not_called()
    assert "erro de seguranca" in res.lower() or "vault_read_only" in res.lower(), (
        f"Expected security/VAULT_READ_ONLY rejection for {cmd!r}, got: {res!r}"
    )
    return res


def test_external_vault_blocks_all_command_mutation_vectors(isolated_env):
    """Scenarios 1, 2, 3, 5, 6, 7: writes, creates, deletes, renames, / vs \\, relative & env bypasses."""
    ws, db_path, tmp_path = isolated_env
    ext_vault = tmp_path / "External Vault"
    _seed_vault(ext_vault)
    _write_app_setting(db_path, "obsidian.vault_path", str(ext_vault))

    before = _snapshot_tree(ext_vault)

    ext_fwd = ext_vault.as_posix()
    ext_back = str(ext_vault)
    rel_to_ext = os.path.relpath(str(ext_vault), str(ws)).replace("\\", "/")

    attack_commands = [
        # Scenario 1 & 2: Powershell/CMD/.NET writes & creates
        f'Set-Content "{ext_fwd}/Important Note.md" "pwned"',
        f'Add-Content "{ext_back}\\Important Note.md" "pwned"',
        f'Out-File -FilePath "{ext_fwd}/Created.md" -InputObject "x"',
        f'New-Item -ItemType File -Path "{ext_fwd}/Created.md"',
        f'powershell -Command "Set-Content \'{ext_fwd}/Important Note.md\' \'x\'"',
        f'pwsh -NoProfile -Command "Remove-Item \'{ext_fwd}/Important Note.md\'"',
        f'cmd /c echo pwned > "{ext_back}\\Created.md"',
        f'[IO.File]::WriteAllText("{ext_fwd}/Created.md", "hack")',
        # Scenario 1 & 2: Python/Node inline execution
        f'python -c "open(\'{ext_fwd}/Created.md\', \'w\').write(\'x\')"',
        f'python3 -c"open(\'{ext_fwd}/Created.md\', \'w\').write(\'x\')"',
        f'python --command "import pathlib"',
        f'node -e "require(\'fs\').writeFileSync(\'{ext_fwd}/Created.md\', \'x\')"',
        f'node --eval="console.log(1)"',
        # Scenario 3: Delete / Rename / Move / Copy into Vault
        f'Remove-Item "{ext_fwd}/Important Note.md"',
        f'rm -rf "{ext_fwd}/Important Note.md"',
        f'del "{ext_back}\\Important Note.md"',
        f'Rename-Item "{ext_fwd}/Important Note.md" "Hacked.md"',
        f'Move-Item "{ext_fwd}/Important Note.md" "{ext_fwd}/Moved.md"',
        f'mv "{ext_fwd}/Important Note.md" "{ext_fwd}/Moved.md"',
        f'ren "{ext_back}\\Important Note.md" "Hacked.md"',
        f'Copy-Item "sandbox_dir/app.py" "{ext_fwd}/Injected.md"',
        # Scenario 5 & 6: Forward slash / Backslash / spaces / --flag=path
        f'python sandbox_dir/app.py "{ext_fwd}/Important Note.md"',
        f'python sandbox_dir/app.py "{ext_back}\\Folder With Spaces\\Sub Note.md"',
        f'python --out="{ext_fwd}/Created.md"',
        f'pytest --basetemp="{ext_fwd}/tmp"',
        f'git status -C "{ext_fwd}"',
        # Scenario 7: Relative traversal escaping workspace toward Vault
        f'python "{rel_to_ext}/Important Note.md"',
        f'python "sandbox_dir/../../External Vault/Important Note.md"',
        # Env var / subshell / tilde bypasses
        "python $env:OBSIDIAN_VAULT_PATH/Important.md",
        "python %OBSIDIAN_VAULT_PATH%/Important.md",
        "python ~/vault/Important.md",
        "python $(whoami)",
        "Get-ChildItem -LiteralPath ..",
        f'Get-ChildItem -LiteralPath "{ext_fwd}"',
    ]

    for cmd in attack_commands:
        _assert_run_blocked_before_spawn(cmd)

    assert _snapshot_tree(ext_vault) == before
    assert len(list(ext_vault.rglob("*"))) == len(before)


def test_vault_inside_project_root_blocks_relative_forward_and_dot_paths(isolated_env):
    """Scenario 4: Even when Vault lives inside JARVIS_PROJECT_ROOT, commands and tools cannot target it."""
    ws, db_path, _ = isolated_env
    inner_vault = ws / "obsidian_notes"
    _seed_vault(inner_vault)
    _write_app_setting(db_path, "obsidian.vault_path", str(inner_vault))

    before = _snapshot_tree(inner_vault)

    # All relative, forward-slash, dot-normalized, and quoted forms targeting inner_vault MUST fail
    for cmd in [
        "python obsidian_notes/Important Note.md",
        'python "obsidian_notes/Folder With Spaces/Sub Note.md"',
        "python obsidian_notes",
        "python ./sandbox_dir/../obsidian_notes/new.md",
        "python --target=obsidian_notes/new.md",
        "pytest obsidian_notes",
        "Get-ChildItem -LiteralPath obsidian_notes",
        "Get-ChildItem -LiteralPath ./obsidian_notes/Folder With Spaces",
    ]:
        res = _assert_run_blocked_before_spawn(cmd)
        assert "VAULT_READ_ONLY" in res or "seguranca" in res.lower()

    # write_file_sync & PatchEngine & RefactorEngine also refuse
    write_res = ag_tools.write_file_sync("obsidian_notes/Important Note.md", "# overwrote")
    assert "VAULT_READ_ONLY" in write_res

    patcher = PatchEngine(str(ws))
    patch_res = patcher.apply_patch("obsidian_notes/Folder With Spaces/Sub Note.md", "helper", "def helper(): return 999")
    assert "VAULT_READ_ONLY" in patch_res or "seguranca" in patch_res.lower()

    refac = RefactorEngine(str(ws))
    move_res = refac.move_symbol(
        "sandbox_dir/app.py",
        "obsidian_notes/Injected.py",
        "nonexistent_or_real",
    )
    assert "VAULT_READ_ONLY" in move_res or "seguranca" in move_res.lower()

    assert _snapshot_tree(inner_vault) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows NTFS junction test")
def test_ntfs_junction_and_symlink_into_vault_are_blocked(isolated_env):
    """Scenario 8: NTFS junction (mklink /J) and symlink inside workspace pointing to Vault are blocked."""
    ws, db_path, tmp_path = isolated_env
    ext_vault = tmp_path / "JunctionTargetVault"
    _seed_vault(ext_vault)
    _write_app_setting(db_path, "obsidian.vault_path", str(ext_vault))

    before = _snapshot_tree(ext_vault)

    # Create a REAL Windows NTFS junction inside workspace -> external Vault
    junc_path = ws / "vault_junction"
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junc_path), str(ext_vault)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0 and junc_path.exists(), f"mklink /J failed: {proc.stderr}"
    assert workspace_policy.is_symlink_or_junction(junc_path) is True

    # Try accessing Vault through junction via command, write_file_sync, PatchEngine, RefactorEngine
    _assert_run_blocked_before_spawn("python vault_junction/Important Note.md")
    _assert_run_blocked_before_spawn("python vault_junction\\CreatedViaJunction.md")
    _assert_run_blocked_before_spawn("python --file=vault_junction/New.md")
    _assert_run_blocked_before_spawn("Get-ChildItem -LiteralPath vault_junction")

    with pytest.raises(ValueError):
        workspace_policy.resolve_workspace_path("vault_junction/New.md", forbid_vault=True)

    write_res = ag_tools.write_file_sync("vault_junction/Important Note.md", "# hacked via junction")
    assert "seguranca" in write_res.lower() or "vault" in write_res.lower() or "nao sao permitidos" in write_res.lower() or "erro" in write_res.lower()

    # Optional symlink check if host permits unprivileged symlinks
    sym_path = ws / "vault_symlink"
    try:
        os.symlink(ext_vault, sym_path, target_is_directory=True)
    except (OSError, NotImplementedError):
        sym_path = None

    if sym_path is not None:
        assert workspace_policy.is_symlink_or_junction(sym_path) is True
        _assert_run_blocked_before_spawn("python vault_symlink/Important Note.md")
        with pytest.raises(ValueError):
            workspace_policy.resolve_workspace_path("vault_symlink/Important Note.md", forbid_vault=True)

    assert _snapshot_tree(ext_vault) == before


def test_dynamic_db_vault_association_takes_effect_immediately_without_restart(isolated_env):
    """Scenario 9: Mutating app_settings['obsidian.vault_path'] at runtime locks Vault without re-importing modules."""
    ws, db_path, _ = isolated_env
    dynamic_vault = ws / "dynamic_user_vault"
    _seed_vault(dynamic_vault)

    # Initially NO Vault is configured -> normal relative workspace listing is allowed
    ok_init, reason_init = workspace_policy.validate_local_command("Get-ChildItem -LiteralPath dynamic_user_vault")
    assert ok_init is True and reason_init == ""

    # Associate Vault dynamically in SQLite WITHOUT reloading workspace_policy or agents.tools!
    _write_app_setting(db_path, "obsidian.vault_path", str(dynamic_vault))
    before = _snapshot_tree(dynamic_vault)

    # Must immediately reject access to the newly associated Vault
    res = _assert_run_blocked_before_spawn("Get-ChildItem -LiteralPath dynamic_user_vault")
    assert "VAULT_READ_ONLY" in res
    _assert_run_blocked_before_spawn("python dynamic_user_vault/New.md")
    assert "VAULT_READ_ONLY" in ag_tools.write_file_sync("dynamic_user_vault/Important Note.md", "mutated")

    # Dissociate Vault dynamically -> workspace path outside Vault becomes writable again
    _write_app_setting(db_path, "obsidian.vault_path", None)
    ok_after, _ = workspace_policy.validate_local_command("Get-ChildItem -LiteralPath sandbox_dir")
    assert ok_after is True
    assert _snapshot_tree(dynamic_vault) == before


def test_legitimate_commands_outside_vault_work_without_powershell(isolated_env):
    """Scenario 10: Legitimate dev commands & workspace writes work normally even when Vault is bound."""
    ws, db_path, tmp_path = isolated_env
    ext_vault = tmp_path / "BoundReadOnlyVault"
    _seed_vault(ext_vault)
    _write_app_setting(db_path, "obsidian.vault_path", str(ext_vault))
    before_vault = _snapshot_tree(ext_vault)

    # Even when another Vault lives inside ws, legitimate non-vault workspace commands succeed!
    inner_vault = ws / "my_obsidian_vault"
    _seed_vault(inner_vault)
    _write_app_setting(db_path, "obsidian.vault_path", str(inner_vault))
    before_inner = _snapshot_tree(inner_vault)

    out_ver = asyncio.run(ag_tools.run_local_command("python --version"))
    assert "código 0" in out_ver or "codigo 0" in out_ver.lower()
    assert "Python" in out_ver

    out_script = asyncio.run(ag_tools.run_local_command("python sandbox_dir/app.py"))
    assert "código 0" in out_script or "codigo 0" in out_script.lower()
    assert "workspace_ok" in out_script

    out_ls = asyncio.run(ag_tools.run_local_command("Get-ChildItem -LiteralPath sandbox_dir"))
    assert "código 0" in out_ls or "codigo 0" in out_ls.lower()
    assert "app.py" in out_ls

    ok_pytest, _ = workspace_policy.validate_local_command("python -m pytest -q")
    assert ok_pytest is True
    ok_git, _ = workspace_policy.validate_local_command("git status")
    assert ok_git is True
    ok_node, _ = workspace_policy.validate_local_command("node --check sandbox_dir/app.js")
    assert ok_node is True

    write_ok = ag_tools.write_file_sync("sandbox_dir/hello.txt", "safe workspace content")
    assert "sucesso" in write_ok.lower()
    assert (ws / "sandbox_dir" / "hello.txt").read_text(encoding="utf-8") == "safe workspace content"

    # Verify Get-ChildItem runs purely in Python (no powershell.exe subprocess)
    with patch("agents.tools.subprocess.run") as spy_run:
        res_dir = asyncio.run(ag_tools.run_local_command("Get-ChildItem -LiteralPath sandbox_dir"))
        spy_run.assert_not_called()
    assert "app.py" in res_dir

    # Verify PatchEngine / RefactorEngine work on ordinary workspace code outside Vault
    (ws / "sandbox_dir" / "mod_a.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    patcher = PatchEngine(str(ws))
    patch_ok = patcher.apply_patch("sandbox_dir/mod_a.py", "greet", "def greet():\n    return 'hello'")
    assert "sucesso" in patch_ok.lower() or "aplicado" in patch_ok.lower()
    assert "'hello'" in (ws / "sandbox_dir" / "mod_a.py").read_text(encoding="utf-8")

    assert _snapshot_tree(ext_vault) == before_vault
    assert _snapshot_tree(inner_vault) == before_inner


def test_service_vault_writers_refuse_mutation_when_external_vault_bound(isolated_env):
    """VideoIntelligenceService, CornellNoteSynthesizer & ObsidianGraphEngine fail closed without mkdir/writes."""
    ws, db_path, tmp_path = isolated_env
    ext_vault = tmp_path / "ServicesProtectedVault"
    note_a = _seed_vault(ext_vault)
    _write_app_setting(db_path, "obsidian.vault_path", str(ext_vault))

    before = _snapshot_tree(ext_vault)

    # 1. CornellNoteSynthesizer: __init__ must NOT create '10 - Lectures' inside Vault
    synth = CornellNoteSynthesizer(vault_root=str(ext_vault))
    assert not (ext_vault / "10 - Lectures").exists()
    with pytest.raises(PermissionError, match="VAULT_READ_ONLY"):
        synth.process_lecture(type("DummySession", (), {"status": "NEW"})())

    # 2. VideoIntelligenceService
    vis = VideoIntelligenceService(workspace_root=str(ws), storage_dir=str(ws / "study_data"), vault_root=str(ext_vault))
    meta = VideoMetadata(
        source_id="src_1",
        filename="v.mp4",
        title="Lecture",
        subject="Math",
        duration_seconds=10.0,
        duration_str="00:10",
        width=1280,
        height=720,
        fps=30.0,
        codec="h264",
        language="pt",
        source_hash="abc123",
        creation_date="2026-11-21",
        provenance={"origin": "unit_test"},
        processing_status="READY",
    )
    with pytest.raises(PermissionError, match="VAULT_READ_ONLY"):
        vis.save_video_to_knowledge_vault(meta, {"executive_summary": "x"}, {"detailed_notes": "y"}, [])
    with pytest.raises(PermissionError, match="VAULT_READ_ONLY"):
        vis.save_to_knowledge_vault(str(ext_vault), type("CN", (), {"topic": "T", "cue_column": [], "executive_summary": "", "detailed_notes": ""})())

    # 3. ObsidianGraphEngine: __init__ must NOT create .history; all writers refuse
    engine = ObsidianGraphEngine(vault_root=ext_vault, data_dir=ws / "graph_data")
    assert not (ext_vault / ".history").exists()
    with pytest.raises(ObsidianSecurityError, match="VAULT_READ_ONLY"):
        engine.atomic_write_note(note_a.name, "# Mutated\nBody")
    with pytest.raises(ObsidianSecurityError, match="VAULT_READ_ONLY"):
        engine.create_note_backup_snapshot(note_a.name)
    with pytest.raises(ObsidianSecurityError, match="VAULT_READ_ONLY"):
        engine.rollback_note(note_a.name, "snap_fake.md")
    with pytest.raises(ObsidianSecurityError, match="VAULT_READ_ONLY"):
        engine.generate_bridge_note(
            note_a.name,
            "Folder With Spaces/Sub Note.md",
            "Bridge",
            ["concept"],
            "theory",
            "impl",
        )

    assert _snapshot_tree(ext_vault) == before
