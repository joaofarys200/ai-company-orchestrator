from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import agents.obsidian_tools as obs_tools
import services.obsidian_rag_service as rag_mod
from backend.services.chat_mission_bridge import ChatIntentType, ChatRequestResolver
from backend.services.orchestration_runtime import OrchestrationService
from backend.websocket.handlers.knowledge import KnowledgeWebSocketHandler
from services.obsidian_rag_service import (
    ObsidianRagService,
    request_cancel_vault_indexing,
    resolve_active_vault_state,
    safe_resolve_vault_note_path,
)
from websocket_schema import chat_message, normalize_ws_message


def _create_canonical_db(db_path: Path, vault_path: str | None = None) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        if vault_path is not None:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                ("obsidian.vault_path", vault_path),
            )
        conn.commit()
    finally:
        conn.close()


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int]]:
    snap: dict[str, tuple[str, int]] = {}
    for cur, _dirs, files in os.walk(root, followlinks=False):
        for fname in sorted(files):
            fp = Path(cur) / fname
            rel = fp.relative_to(root).as_posix()
            st = fp.stat()
            digest = hashlib.sha256(fp.read_bytes()).hexdigest()
            snap[rel] = (digest, int(st.st_mtime_ns))
    return snap


def _build_rich_vault(vault_dir: Path) -> None:
    (vault_dir / "Arquitetura").mkdir(parents=True, exist_ok=True)
    (vault_dir / "Projetos").mkdir(parents=True, exist_ok=True)
    (vault_dir / "Estudo").mkdir(parents=True, exist_ok=True)
    (vault_dir / ".obsidian").mkdir(parents=True, exist_ok=True)
    (vault_dir / ".obsidian" / "workspace.json").write_text('{"secret_internal": true}', encoding="utf-8")

    (vault_dir / "Arquitetura" / "Decisoes_Arquitetura.md").write_text(
        """---
title: Decisões Técnicas de Arquitetura
tags: [arquitetura, microkernel, sqlite]
---
# Decisões Técnicas de Arquitetura

Decidimos adotar uma arquitetura híbrida Tauri + Rust + Workers Python isolados.
Para persistência principal usamos SQLite em modo WAL sem dependências externas pesadas.

## Motivações do Microkernel
O router central em Rust encaminha mensagens JSON-RPC para workers especializados.
Ver também [[Sistema de Eventos]].
""",
        encoding="utf-8",
    )

    (vault_dir / "Arquitetura" / "Sistema de Eventos.md").write_text(
        """---
title: Sistema de Eventos Desacoplado
tags:
  - eventos
  - websocket
---
# Sistema de Eventos

O barramento usa correlação por `request_id` e backpressure controlado entre workers e frontend React.
""",
        encoding="utf-8",
    )

    (vault_dir / "Projetos" / "Projeto_Aurora.md").write_text(
        """---
title: Projeto Aurora - Planeamento
tags: [aurora, roadmap]
---
# Projeto Aurora

Objetivo do Projeto Aurora: construir telemetria offline com latência inferior a 50ms.
Registo atual: Fase 1 concluída (ingestão), Fase 2 em progresso (painel de métricas e alertas).
""",
        encoding="utf-8",
    )

    (vault_dir / "Estudo" / "Transformers_vs_RNN.md").write_text(
        """---
title: Comparação Transformers vs Redes Recorrentes
tags: [ia, estudo, deep-learning]
---
# Transformers vs Redes Recorrentes

## Atenção Paralela
Transformers processam tokens em paralelo usando auto-atenção escalar, reduzindo gargalos sequenciais das RNNs.

## Custo Computacional
Redes recorrentes têm estado oculto linear no comprimento da sequência, enquanto Transformers têm atenção quadrática.
""",
        encoding="utf-8",
    )

    (vault_dir / "Estudo" / "Vazio.md").write_text("   \n\n  ", encoding="utf-8")
    # Invalid binary disguised as Markdown + broken YAML note
    (vault_dir / "Estudo" / "Corrompida.md").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00IHDRbinary")
    (vault_dir / "Estudo" / "YamlQuebrado.md").write_text(
        "---\ntitle: [unclosed\n---\n# Nota Resiliente\nConteúdo útil após frontmatter inválido.\n",
        encoding="utf-8",
    )


@pytest.fixture
def isolated_vault_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    vault_dir = tmp_path / "MeuVaultExterno"
    vault_dir.mkdir(parents=True)
    _build_rich_vault(vault_dir)

    canonical_db = tmp_path / "canonical" / "database.db"
    _create_canonical_db(canonical_db, str(vault_dir))
    rag_db = tmp_path / "data" / "obsidian" / "vault_rag.db"

    monkeypatch.setenv("JARVIS_CANONICAL_DB_PATH", str(canonical_db))
    monkeypatch.setenv("JARVIS_OBSIDIAN_RAG_DB_PATH", str(rag_db))
    monkeypatch.setenv("JARVIS_EXTERNAL_VAULT_READ_ONLY", "1")
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    monkeypatch.delenv("JARVIS_OLLAMA_EMBED_MODEL", raising=False)
    monkeypatch.delenv("JARVIS_ALLOW_CLOUD_VAULT_RAG", raising=False)
    rag_mod._OLLAMA_MODEL_CACHE.update({"ts": 0.0, "model": None})
    rag_mod._DEFAULT_SERVICE = None

    return {
        "vault": vault_dir,
        "canonical_db": canonical_db,
        "rag_db": rag_db,
        "tmp": tmp_path,
    }


def test_initial_incremental_modify_delete_and_vault_immutability(
    isolated_vault_env: dict[str, Path],
) -> None:
    vault_dir = isolated_vault_env["vault"]
    rag_db = isolated_vault_env["rag_db"]
    before_snap = _snapshot_tree(vault_dir)

    svc = ObsidianRagService(db_path=rag_db, use_ollama_embed=False)
    # Must store RAG database outside the associated Vault
    assert os.path.commonpath([str(vault_dir.resolve()), str(svc.db_path)]) != str(vault_dir.resolve())

    # 1. Initial sync
    sync1 = svc.sync_vault(force=False)
    assert sync1["ok"] is True
    assert sync1["added"] == 6  # Decisoes, Sistema de Eventos, Aurora, Transformers, Vazio, YamlQuebrado
    assert sync1["skipped_invalid"] == 1  # Corrompida.md binary
    assert sync1["status"]["index_status"] == "indexed"
    assert sync1["status"]["indexed_chunks"] >= 5
    assert ".obsidian/workspace.json" not in {
        h.rel_path for h in svc.search("secret_internal", auto_sync=False)["hits"]
    }

    # 2. Second incremental sync skips all unchanged notes
    sync2 = svc.sync_vault(force=False)
    assert sync2["added"] == 0
    assert sync2["updated"] == 0
    assert sync2["deleted"] == 0
    assert sync2["unchanged"] == 6

    # Check Vault remained strictly untouched after read-only indexing & search
    assert _snapshot_tree(vault_dir) == before_snap

    # 3. Modify one note externally & re-sync
    target_note = vault_dir / "Projetos" / "Projeto_Aurora.md"
    time.sleep(0.02)
    target_note.write_text(
        target_note.read_text(encoding="utf-8") + "\n\nNova funcionalidade: suporte nativo a QUIC.\n",
        encoding="utf-8",
    )
    sync3 = svc.sync_vault(force=False)
    assert sync3["updated"] == 1
    assert sync3["unchanged"] == 5
    quic_hits = svc.search("telemetria QUIC Projeto Aurora", auto_sync=False)["hits"]
    assert quic_hits and any(h.rel_path == "Projetos/Projeto_Aurora.md" for h in quic_hits)

    # 4. Empty an existing note -> removes old chunks cleanly
    target_note.write_text("", encoding="utf-8")
    sync_empty = svc.sync_vault(force=False)
    assert sync_empty["updated"] == 1
    assert not any(h.rel_path == "Projetos/Projeto_Aurora.md" for h in svc.search("telemetria QUIC", auto_sync=False)["hits"])

    # 5. Delete note -> removes note & FTS rows cleanly
    target_note.unlink()
    sync4 = svc.sync_vault(force=False)
    assert sync4["deleted"] == 1
    aurora_hits = svc.search("Projeto Aurora roadmap", auto_sync=False)["hits"]
    assert not any("Projeto_Aurora" in h.rel_path for h in aurora_hits)


def test_hybrid_search_wikilink_expansion_and_citations(
    isolated_vault_env: dict[str, Path],
) -> None:
    svc = ObsidianRagService(db_path=isolated_vault_env["rag_db"], use_ollama_embed=False)
    svc.sync_vault(force=True)

    # Diacritic-insensitive PT query + 1-hop [[Sistema de Eventos]] expansion
    res = svc.search("decisoes microkernel SQLite WAL", limit=5, auto_sync=False)
    hits = res["hits"]
    assert len(hits) >= 1
    assert hits[0].rel_path == "Arquitetura/Decisoes_Arquitetura.md"
    assert hits[0].source_origin == "vault_associado"
    assert "Decisões Técnicas de Arquitetura" in hits[0].note_title
    assert hits[0].line_start >= 1

    # Query hitting linked note through [[Sistema de Eventos]] graph boost or semantic FTS
    linked_res = svc.search("microkernel eventos websocket backpressure", limit=5, auto_sync=False)
    rel_paths = {h.rel_path for h in linked_res["hits"]}
    assert "Arquitetura/Decisoes_Arquitetura.md" in rel_paths
    assert "Arquitetura/Sistema de Eventos.md" in rel_paths


def test_ollama_optional_embed_and_graceful_fallback(
    isolated_vault_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = ObsidianRagService(db_path=isolated_vault_env["rag_db"], use_ollama_embed=True)
    rag_mod._OLLAMA_MODEL_CACHE.update({"ts": 0.0, "model": None})

    class FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    def fake_get(url: str, timeout: float = 0.5) -> FakeResp:
        return FakeResp(200, {"models": [{"name": "nomic-embed-text:latest"}]})

    def fake_post(url: str, json: dict[str, Any], timeout: float = 5.0) -> FakeResp:
        inputs = json.get("input") or []
        vecs = []
        for idx, txt in enumerate(inputs):
            base = [0.0] * 8
            low = str(txt).lower()
            base[0] = 1.0 if "aurora" in low or "telemetria" in low else 0.1
            base[1] = 1.0 if "microkernel" in low or "sqlite" in low else 0.1
            base[(idx + 2) % 8] += 0.2
            vecs.append(base)
        return FakeResp(200, {"embeddings": vecs})

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)

    sync_res = svc.sync_vault(force=True)
    assert sync_res["ok"] is True
    assert sync_res["status"]["embedding_mode"] == "ollama:nomic-embed-text:latest"
    assert sync_res["status"]["embedding_model"] == "nomic-embed-text:latest"

    # Search works using Ollama vector path
    s_res = svc.search("telemetria offline Aurora", auto_sync=False)
    assert s_res["hits"] and any(h.rel_path == "Projetos/Projeto_Aurora.md" for h in s_res["hits"])

    # Simulate Ollama suddenly going offline -> gracefully falls back to local vectors without crashing
    def offline_post(*_a: Any, **_kw: Any) -> FakeResp:
        raise httpx.ConnectError("offline")

    def offline_get(*_a: Any, **_kw: Any) -> FakeResp:
        raise httpx.ConnectError("offline")

    rag_mod._OLLAMA_MODEL_CACHE.update({"ts": 0.0, "model": None})
    monkeypatch.setattr(httpx, "get", offline_get)
    monkeypatch.setattr(httpx, "post", offline_post)
    s_fallback = svc.search("telemetria offline Aurora", auto_sync=False)
    assert s_fallback["hits"] and any(h.rel_path == "Projetos/Projeto_Aurora.md" for h in s_fallback["hits"])


def test_vault_switching_isolation_error_and_unconfigured_states(
    isolated_vault_env: dict[str, Path],
) -> None:
    svc = ObsidianRagService(db_path=isolated_vault_env["rag_db"], use_ollama_embed=False)
    svc.sync_vault(force=True)

    # Switch canonical DB to second independent Vault B
    vault_b = isolated_vault_env["tmp"] / "SegundoVault"
    vault_b.mkdir(parents=True)
    (vault_b / "Culinaria.md").write_text(
        "# Receita de Bacalhau\nBacalhau à Brás com batata palha e salsa.\n",
        encoding="utf-8",
    )
    _create_canonical_db(isolated_vault_env["canonical_db"], str(vault_b))

    status_b = svc.get_status()
    assert status_b.vault_state == "connected"
    assert status_b.vault_name == "SegundoVault"
    assert status_b.needs_reindex is True

    svc.sync_vault(force=False)
    # Vault B NEVER sees Vault A notes
    assert svc.search("microkernel SQLite WAL", auto_sync=False)["hits"] == []
    assert svc.search("Bacalhau salsa", auto_sync=False)["hits"][0].rel_path == "Culinaria.md"

    # Point DB to nonexistent folder -> explicit error state, NEVER silent fallback to repo obsidian_vault
    missing_dir = isolated_vault_env["tmp"] / "PastaEliminada"
    _create_canonical_db(isolated_vault_env["canonical_db"], str(missing_dir))
    err_state = resolve_active_vault_state()
    assert err_state.state == "error"
    assert err_state.error_code == "VAULT_NOT_FOUND"
    with pytest.raises(FileNotFoundError):
        obs_tools.get_obsidian_vault_path()

    # Remove setting -> cleanly unconfigured
    conn = sqlite3.connect(str(isolated_vault_env["canonical_db"]))
    try:
        conn.execute("DELETE FROM app_settings WHERE key = 'obsidian.vault_path'")
        conn.commit()
    finally:
        conn.close()
    unconf = resolve_active_vault_state()
    assert unconf.state == "unconfigured"
    assert svc.retrieve_for_chat("Que decisões tomei sobre arquitetura?").relevant is False


def test_security_traversal_and_junction_protection(
    isolated_vault_env: dict[str, Path],
) -> None:
    vault_dir = isolated_vault_env["vault"]
    outside_dir = isolated_vault_env["tmp"] / "SegredoExterno"
    outside_dir.mkdir(parents=True)
    (outside_dir / "segredo_top_secret.md").write_text(
        "# Segredo Externo\nPassword ultrassecreta XYZ999 fora do cofre.\n",
        encoding="utf-8",
    )

    with pytest.raises(PermissionError):
        safe_resolve_vault_note_path(vault_dir, "../SegredoExterno/segredo_top_secret.md")
    with pytest.raises(PermissionError):
        safe_resolve_vault_note_path(vault_dir, r"..\..\Windows\win.ini")

    # Create real Windows NTFS junction inside Vault pointing to outside secret folder
    junction_path = vault_dir / "JunctionExterna"
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction_path), str(outside_dir)],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"mklink /J failed: {proc.stderr}"
    else:  # pragma: no cover
        os.symlink(str(outside_dir), str(junction_path))

    try:
        with pytest.raises(PermissionError):
            safe_resolve_vault_note_path(vault_dir, "JunctionExterna/segredo_top_secret.md")

        svc = ObsidianRagService(db_path=isolated_vault_env["rag_db"], use_ollama_embed=False)
        svc.sync_vault(force=True)
        # Must NOT index or leak content reachable through junction/symlink
        leaked = svc.search("ultrassecreta XYZ999", auto_sync=False)["hits"]
        assert leaked == []
    finally:
        if junction_path.exists() or os.path.islink(junction_path):
            if os.name == "nt":
                os.rmdir(junction_path)
            else:  # pragma: no cover
                junction_path.unlink()


def test_cooperative_cancellation_leaves_valid_index(
    isolated_vault_env: dict[str, Path],
) -> None:
    svc = ObsidianRagService(db_path=isolated_vault_env["rag_db"], use_ollama_embed=False)
    ev = threading.Event()
    ev.set()
    state = resolve_active_vault_state()
    assert state.vault_key is not None
    res = svc.sync_vault(force=True, cancel_event=ev)
    assert res["cancelled"] is True
    assert res["status"]["index_status"] == "cancelled"
    # Next normal sync recovers cleanly without DB corruption
    res2 = svc.sync_vault(force=False)
    assert res2["ok"] is True
    assert res2["status"]["index_status"] == "indexed"


class _FakeModelResponse:
    def __init__(self, raw_text: str) -> None:
        self.raw_text = raw_text


class _CapturingModelHarness:
    def __init__(self) -> None:
        self.local_calls: list[dict[str, Any]] = []
        self.cloud_calls: list[dict[str, Any]] = []

    async def execute_local(self, **kwargs: Any) -> _FakeModelResponse:
        self.local_calls.append(kwargs)
        return _FakeModelResponse(
            "Com base na nota [Nota: Decisões Técnicas de Arquitetura], a escolha foi Tauri + Rust + Workers Python com SQLite WAL."
        )

    async def execute(self, **kwargs: Any) -> _FakeModelResponse:
        self.cloud_calls.append(kwargs)
        return _FakeModelResponse("Resposta cloud sem acesso privado às notas.")


class _FakeServicesContainer:
    mission_planner = None
    mission_executor = None
    mission_autonomy = None
    project_context = None
    study_service = None


class _FakeCallbacks:
    async def on_state(self, _state: str) -> None:
        return None


class _RecordingConnections:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def broadcast(self, message: dict[str, Any]) -> None:
        self.messages.append(message)

    async def send(self, _websocket: Any, message: dict[str, Any]) -> None:
        self.messages.append(message)


def test_chat_intent_routing_and_normal_chat_end_to_end_with_rag(
    isolated_vault_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault_dir = isolated_vault_env["vault"]
    before_snap = _snapshot_tree(vault_dir)

    resolver = ChatRequestResolver()
    natural_prompts = [
        "O que tenho estudado sobre Transformers?",
        "Que decisões tomei anteriormente sobre arquitetura?",
        "Resume o que tenho registado sobre este projeto.",
        "Segundo o que escrevi antes, o que faz sentido fazer agora?",
        "Compara as minhas notas sobre Transformers vs Redes Recorrentes.",
    ]
    for p in natural_prompts:
        resolved = resolver.resolve_request(p)
        assert resolved.intent == ChatIntentType.CHAT, f"Prompt '{p}' routed to {resolved.intent}"
        assert resolved.planned_action == "casual_chat"

    monkeypatch.setenv("ORCHESTRATOR_MODE", "local")
    harness = _CapturingModelHarness()
    connections = _RecordingConnections()
    import logging
    orch = OrchestrationService(
        services=_FakeServicesContainer(),
        models=harness,
        connections=connections,
        callbacks=_FakeCallbacks(),
        conversation_history=[],
        logger=logging.getLogger("test.obsidian_rag"),
    )

    # 1. Relevant query automatically retrieves Obsidian notes and emits citations
    asyncio.run(
        orch.run_casual_chat("Que decisões tomei anteriormente sobre microkernel e SQLite?")
    )
    assert len(harness.local_calls) == 1
    sys_prompt = harness.local_calls[0]["system_prompt"]
    assert "CONTEXTO RECUPERADO DO VAULT OBSIDIAN" in sys_prompt
    assert "Decisoes_Arquitetura.md" in sys_prompt
    assert "Distingue sempre explicitamente" in sys_prompt

    assert len(connections.messages) == 1
    chat_ev = normalize_ws_message(connections.messages[0])
    assert chat_ev["type"] == "chat"
    assert chat_ev.get("rag_sources")
    first_src = chat_ev["rag_sources"][0]
    assert first_src["rel_path"] == "Arquitetura/Decisoes_Arquitetura.md"
    assert first_src["source_origin"] == "vault_associado"
    assert first_src["excerpt"]

    # 2. Greeting skips unnecessary search cleanly
    asyncio.run(orch.run_casual_chat("Olá, bom dia!"))
    assert len(harness.local_calls) == 2
    assert "CONTEXTO RECUPERADO DO VAULT OBSIDIAN" not in harness.local_calls[1]["system_prompt"]
    assert "rag_sources" not in connections.messages[1]

    # 3. Irrelevant factual question does NOT attach spurious citations
    asyncio.run(orch.run_casual_chat("Qual é a capital de França na Europa?"))
    assert len(harness.local_calls) == 3
    assert "CONTEXTO RECUPERADO DO VAULT OBSIDIAN" not in harness.local_calls[2]["system_prompt"]
    assert "rag_sources" not in connections.messages[2]

    # 4. External cloud provider NEVER receives Vault excerpts when cloud RAG is disabled (default)
    monkeypatch.setenv("ORCHESTRATOR_MODE", "claude")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-dummy")
    asyncio.run(
        orch.run_casual_chat("Que decisões tomei anteriormente sobre microkernel e SQLite?")
    )
    assert len(harness.cloud_calls) == 1
    assert "CONTEXTO RECUPERADO DO VAULT OBSIDIAN" not in harness.cloud_calls[0]["system_prompt"]
    assert "rag_sources" not in connections.messages[3]

    # Vault files remain 100% unaltered end-to-end
    assert _snapshot_tree(vault_dir) == before_snap


def test_knowledge_ws_rag_handlers_roundtrip(
    isolated_vault_env: dict[str, Path],
) -> None:
    sent: list[dict[str, Any]] = []

    class FakeConnMgr:
        async def send(self, _ws: Any, msg: dict[str, Any]) -> None:
            sent.append(msg)

        async def broadcast(self, msg: dict[str, Any]) -> None:
            sent.append(msg)

    handler = KnowledgeWebSocketHandler(agents=None, database=None, connections=FakeConnMgr())
    assert set(handler.rag_routes().keys()) == {
        "obsidian_rag_status",
        "obsidian_rag_reindex",
        "obsidian_rag_cancel",
        "obsidian_rag_search",
    }

    asyncio.run(handler.obsidian_rag_reindex(None, {"force": True, "request_id": "req-1"}, None))
    assert sent[-1]["type"] == "obsidian_rag_status_result"
    assert sent[-1]["request_id"] == "req-1"
    assert sent[-1]["status"]["index_status"] == "indexed"
    assert sent[-1]["sync_summary"]["added"] == 6

    asyncio.run(handler.obsidian_rag_search(None, {"query": "Transformers atencao paralela", "request_id": "req-2"}, None))
    assert sent[-1]["type"] == "obsidian_rag_search_result"
    assert sent[-1]["request_id"] == "req-2"
    assert sent[-1]["hits"]
    assert sent[-1]["hits"][0]["rel_path"] == "Estudo/Transformers_vs_RNN.md"

    request_cancel_vault_indexing(sent[-1]["status"]["vault_key"])
    asyncio.run(handler.obsidian_rag_cancel(None, {"request_id": "req-3"}, None))
    assert sent[-1]["type"] == "obsidian_rag_status_result"
    assert sent[-1]["cancel_requested"] is True
    assert obs_tools.buscar_contexto_obsidian("microkernel SQLite")


def test_rag_indexing_and_search_latency_benchmark(
    isolated_vault_env: dict[str, Path],
) -> None:
    vault_dir = isolated_vault_env["vault"] / "Bench"
    vault_dir.mkdir(parents=True, exist_ok=True)
    for i in range(60):
        (vault_dir / f"Nota_Bench_{i:02d}.md").write_text(
            f"# Nota Técnica {i}\n\nSecção sobre paralelismo vetorial FTS5 índice {i} e telemetria.\n",
            encoding="utf-8",
        )

    svc = ObsidianRagService(db_path=isolated_vault_env["rag_db"], use_ollama_embed=False)
    t0 = time.perf_counter()
    sync_out = svc.sync_vault(force=True)
    index_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    search_out = svc.search("paralelismo vetorial FTS5 telemetria", limit=5, auto_sync=False)
    query_ms = (time.perf_counter() - t1) * 1000.0

    assert sync_out["status"]["indexed_notes"] >= 65
    assert len(search_out["hits"]) == 5
    # Verify fast offline throughput (generous ceiling for CI stability)
    assert index_ms < 8000.0
    assert query_ms < 500.0
