"""Phase 7 End-to-End Verification Suite: Legacy Local Voice / WS / Dead Worker Cleanup & UI Sync."""

from __future__ import annotations

import ast
import functools
import http.server
import importlib
import json
import os
import queue
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = REPO_ROOT / "frontend" / "dist"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _start_dist_server() -> tuple[socketserver.TCPServer, str]:
    handler = functools.partial(_QuietHandler, directory=str(DIST_DIR))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{port}/index.html"


# ── 1. Removed Legacy Inventory & Consolidated Gateway ──────────────────────────


def test_phase7_removed_legacy_files_and_modules() -> None:
    removed_files = (
        REPO_ROOT / "voice_service.py",
        REPO_ROOT / "services" / "voice_tts.py",
        REPO_ROOT / "backend" / "services" / "voice_service.py",
        REPO_ROOT / "server.py",
        REPO_ROOT / "backend" / "websocket" / "registry.py",
        REPO_ROOT / "workers" / "knowledge_worker.py",
    )
    for path in removed_files:
        assert not path.exists(), f"Legacy file should have been removed in Phase 7: {path}"

    for mod_name in (
        "voice_service",
        "services.voice_tts",
        "backend.services.voice_service",
        "server",
        "backend.websocket.registry",
        "workers.knowledge_worker",
    ):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(mod_name)

    import backend.websocket.gateway as gw_mod

    assert hasattr(gw_mod, "ConnectionManager")
    assert hasattr(gw_mod, "serialize_server_message")
    assert hasattr(gw_mod, "resolve_under_base")
    for dead_symbol in (
        "WebSocketGateway",
        "is_ws_authorized",
        "extract_ws_token",
        "get_ws_request_path",
        "reject_unauthorized_ws",
    ):
        assert not hasattr(gw_mod, dead_symbol), f"Dead WS gateway symbol lingered: {dead_symbol}"

    manifest = json.loads((REPO_ROOT / "src-tauri" / "py-runtime" / "manifest.json").read_text(encoding="utf-8"))
    assert "voice_service.py" not in manifest.get("app_root_modules", [])
    assert "server.py" not in manifest.get("app_root_modules", [])
    assert "gemini_live.py" in manifest.get("app_root_modules", [])


# ── 2. Whole-Repo Production AST Integrity (Zero Broken Legacy Imports) ───────


def test_phase7_zero_broken_production_imports() -> None:
    prod_dirs = (
        "workers",
        "backend",
        "agents",
        "intelligence",
        "persistence",
        "security",
        "services",
        "schemas",
        "config",
    )
    prod_roots = (
        "database.py",
        "gemini_live.py",
        "sandbox.py",
        "websocket_schema.py",
        "workspace_policy.py",
    )
    forbidden_targets = {
        "voice_service",
        "services.voice_tts",
        "backend.services.voice_service",
        "server",
        "backend.websocket.registry",
        "workers.knowledge_worker",
    }

    py_files: list[Path] = []
    for d in prod_dirs:
        base = REPO_ROOT / d
        if base.is_dir():
            py_files.extend(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)
    for root_file in prod_roots:
        p = REPO_ROOT / root_file
        assert p.is_file(), f"Required production root file missing: {p}"
        py_files.append(p)

    offenders: list[str] = []
    for path in py_files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        src = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.name
                    if name in forbidden_targets or name.split(".")[0] in {"voice_service", "server"}:
                        offenders.append(f"{rel}:{node.lineno}: import {name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod = node.module
                if mod in forbidden_targets or mod.split(".")[0] in {"voice_service", "server"}:
                    offenders.append(f"{rel}:{node.lineno}: from {mod} import ...")
                elif (mod == "services" and any(a.name == "voice_tts" for a in node.names)) or (
                    mod == "backend.services" and any(a.name == "voice_service" for a in node.names)
                ) or (
                    mod == "backend.websocket" and any(a.name == "registry" for a in node.names)
                ) or (
                    mod == "workers" and any(a.name == "knowledge_worker" for a in node.names)
                ):
                    offenders.append(f"{rel}:{node.lineno}: from {mod} import {[a.name for a in node.names]}")

    assert offenders == [], f"Found production imports referencing removed Phase 7 modules: {offenders}"


# ── 3. Preserved Active Capabilities (Gemini Live, Study, Lectures, Video, RAG) ─


def test_phase7_preserved_gemini_live_study_lectures_video_obsidian() -> None:
    import sounddevice  # noqa: F401
    import webrtcvad  # noqa: F401
    import faster_whisper  # noqa: F401
    import av  # noqa: F401
    import imageio_ffmpeg  # noqa: F401
    import numpy  # noqa: F401
    import websockets  # noqa: F401

    from gemini_live import GeminiLiveService
    from backend.services.voice_runtime import VoiceDirectiveService, normalize_voice_prompt
    from services.lecture_recorder import LectureRecorderService
    from services.lecture_synthesizer import LocalTranscriber
    from services.obsidian_rag_service import ObsidianRagService
    from services.study_ai_engine import transcribe_audio_real
    from services.study_service import StudyService
    from services.video_intelligence_service import VideoIntelligenceService

    assert normalize_voice_prompt("ok, abro o Excel") == "Abre o Excel"
    assert callable(transcribe_audio_real)
    assert callable(getattr(LectureRecorderService, "start_recording", None))
    assert callable(getattr(LocalTranscriber, "transcribe", None))
    assert callable(getattr(StudyService, "ingest_document", None))
    assert callable(getattr(VideoIntelligenceService, "transcribe_audio_stream", None))
    assert ObsidianRagService is not None

    # Even if VOICE_MODE=local is set in host env, Gemini Live stays active cleanly
    orig_mode = os.environ.get("VOICE_MODE")
    try:
        os.environ["VOICE_MODE"] = "local"
        from backend.websocket.gateway import ConnectionManager
        from types import SimpleNamespace
        import logging

        vds = VoiceDirectiveService(
            services=SimpleNamespace(),
            connections=ConnectionManager(),
            callbacks=SimpleNamespace(
                run_in_main_loop=lambda c: None,
                broadcast_state=lambda _v: None,
                run_orchestration_task=lambda *_a: None,
                open_local_application=lambda *_a: None,
            ),
            conversation_history=[],
            logger=logging.getLogger("test.phase7.vds"),
        )
        rt = vds.initialize()
        assert isinstance(rt, GeminiLiveService)
        rt.close()
    finally:
        if orig_mode is None:
            os.environ.pop("VOICE_MODE", None)
        else:
            os.environ["VOICE_MODE"] = orig_mode


# ── 4. Live 4-Worker Subprocess E2E & Knowledge Rejection ────────────────────


def test_phase7_four_production_workers_subprocess_e2e(tmp_path: Path) -> None:
    # Retired `knowledge` worker MUST reject CLI launch immediately
    bad_proc = subprocess.run(
        [sys.executable, "-u", "-m", "workers.worker_boot", "--worker", "knowledge"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert bad_proc.returncode != 0
    assert "invalid choice" in (bad_proc.stderr + bad_proc.stdout).lower()

    def _run_rpc_sequence(role: str, requests: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "workers.worker_boot", "--worker", role],
            cwd=str(REPO_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        assert proc.stdin is not None and proc.stdout is not None
        out_q: queue.Queue[str | None] = queue.Queue()

        def _pump() -> None:
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    out_q.put(line)
            finally:
                out_q.put(None)

        threading.Thread(target=_pump, daemon=True).start()
        frames: list[dict[str, Any]] = []
        try:
            ready = json.loads(out_q.get(timeout=20) or "{}")
            assert ready["method"] == "worker.ready"
            assert ready["params"]["worker_type"] == role
            if role == "voice":
                caps = ready["params"]["capabilities"]
                assert "gemini_live" in caps
                assert "whisper" not in caps and "sentinel" not in caps

            def call(req_id: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
                assert proc.stdin is not None
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n")
                proc.stdin.flush()
                while True:
                    raw = out_q.get(timeout=20)
                    assert raw is not None
                    msg = json.loads(raw)
                    frames.append(msg)
                    if msg.get("id") == req_id:
                        return msg

            init_r = call("init-1", "worker.init", {"workspace_root": str(tmp_path)})
            assert init_r["result"]["status"] == "initialized"
            for idx, (m, p) in enumerate(requests):
                call(f"req-{idx}", m, p)
            shut = call("shut-1", "worker.shutdown", {})
            assert shut["result"]["status"] == "shutting_down"
            if proc.stdin:
                proc.stdin.close()
            assert proc.wait(timeout=10) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        return frames

    # Voice owns voice_get_status (Gemini Live native audio) and does NOT own get_lecture_status
    voice_frames = _run_rpc_sequence(
        "voice",
        [
            ("domain.dispatch", {"message": {"type": "voice_get_status", "request_id": "v-stat"}}),
            ("domain.dispatch", {"message": {"type": "voice_speak", "text": "Teste", "request_id": "v-spk"}}),
            ("domain.dispatch", {"message": {"type": "get_lecture_status", "request_id": "v-lec-bad"}}),
        ],
    )
    v_resp_stat = next(f for f in voice_frames if f.get("id") == "req-0")
    assert v_resp_stat["result"]["events"][0]["type"] == "voice_status"
    assert v_resp_stat["result"]["events"][0]["engine"] == "gemini_live"
    assert v_resp_stat["result"]["events"][0]["tts_backend"] == "gemini_live_native"
    assert v_resp_stat["result"]["events"][0]["tts_available"] is False

    v_resp_lec = next(f for f in voice_frames if f.get("id") == "req-2")
    assert "error" in v_resp_lec  # rejected cleanly; Study owns lecture domain

    # Study owns both Study Engine and Lecture domain
    study_frames = _run_rpc_sequence(
        "study",
        [
            ("domain.dispatch", {"message": {"type": "study_list_documents", "request_id": "s-docs"}}),
            ("domain.dispatch", {"message": {"type": "get_lecture_status", "request_id": "s-lec"}}),
        ],
    )
    assert next(f for f in study_frames if f.get("id") == "req-0")["result"]["events"][0]["type"] == "study_documents_list"
    assert next(f for f in study_frames if f.get("id") == "req-1")["result"]["events"][0]["type"] == "lecture_status_response"

    # AI owns Obsidian RAG routes + planner/system state
    ai_frames = _run_rpc_sequence(
        "ai",
        [
            ("domain.dispatch", {"message": {"type": "obsidian_rag_status", "request_id": "ai-rag"}}),
            ("domain.dispatch", {"message": {"type": "get_planner_state", "request_id": "ai-plan"}}),
        ],
    )
    assert next(f for f in ai_frames if f.get("id") == "req-0")["result"]["events"][0]["type"] == "obsidian_rag_status_result"
    assert next(f for f in ai_frames if f.get("id") == "req-1")["result"]["events"][0]["type"] == "planner_state"


# ── 5. Built WebView2 / Tauri IPC Frontend UI Verification ────────────────────


def test_phase7_webview2_tauri_ipc_ui_and_voice_sync_e2e() -> None:
    if not (DIST_DIR / "index.html").is_file():
        pytest.skip("frontend/dist not built; run npm --prefix frontend run build")

    httpd, url = _start_dist_server()
    try:
        with sync_playwright() as p:
            browser = None
            # Prefer real WebView2 Chromium engine (msedge) on local Windows desktop;
            # use Playwright's pinned Chromium in headless CI (installed explicitly via playwright install chromium).
            if sys.platform == "win32" and not os.environ.get("CI") and not os.environ.get("GITHUB_ACTIONS"):
                try:
                    browser = p.chromium.launch(channel="msedge", headless=True)
                except Exception:
                    browser = None
            if browser is None:
                browser = p.chromium.launch(headless=True)

            context = browser.new_context(viewport={"width": 1440, "height": 900})
            context.add_init_script(
                """
                (() => {
                  let cbSeq = 1;
                  const callbacks = new Map();
                  const listenersByEvent = new Map();
                  window.__TAURI_DISPATCHES__ = [];
                  window.__WS_ATTEMPTS__ = [];

                  const NativeWs = window.WebSocket;
                  window.WebSocket = function(u, ...rest) {
                    window.__WS_ATTEMPTS__.push(String(u));
                    return new NativeWs(u, ...rest);
                  };

                  window.__TAURI_EVENT_PLUGIN_INTERNALS__ = {
                    unregisterListener(eventName, eventId) {
                      const m = listenersByEvent.get(eventName);
                      if (m) m.delete(eventId);
                    }
                  };

                  window.__emitTauriEvent = (eventName, payload) => {
                    const m = listenersByEvent.get(eventName);
                    if (!m) return;
                    for (const [eid, handlerId] of m.entries()) {
                      const fn = callbacks.get(handlerId);
                      if (fn) fn({ event: eventName, id: eid, payload });
                    }
                  };

                  window.__TAURI_INTERNALS__ = {
                    metadata: {
                      currentWindow: { label: 'main' },
                      currentWebview: { windowLabel: 'main', label: 'main' }
                    },
                    convertFileSrc(path) { return path; },
                    transformCallback(cb, once) {
                      const id = cbSeq++;
                      callbacks.set(id, (...args) => {
                        if (once) callbacks.delete(id);
                        return cb(...args);
                      });
                      return id;
                    },
                    unregisterCallback(id) {
                      callbacks.delete(id);
                    },
                    async invoke(cmd, args = {}) {
                      if (cmd === 'system_ping') {
                        return { ok: true, runtime: 'tauri-rust', timestamp_ms: Date.now() };
                      }
                      if (cmd === 'get_loopback_config') {
                        return { base_url: 'http://127.0.0.1:55123', token: 'e2e-loop-tok', preview_base_url: 'http://127.0.0.1:55124' };
                      }
                      if (cmd === 'plugin:event|listen') {
                        const eid = Math.floor(Math.random() * 1e6) + cbSeq++;
                        if (!listenersByEvent.has(args.event)) {
                          listenersByEvent.set(args.event, new Map());
                        }
                        listenersByEvent.get(args.event).set(eid, args.handler);
                        return eid;
                      }
                      if (cmd === 'plugin:event|unlisten') {
                        const m = listenersByEvent.get(args.event);
                        if (m) m.delete(args.eventId);
                        return null;
                      }
                      if (cmd === 'dispatch_client_message') {
                        const msg = args.message || {};
                        window.__TAURI_DISPATCHES__.push(msg);
                        const reqId = msg.request_id;
                        if (msg.type === 'study_list_documents') {
                          setTimeout(() => window.__emitTauriEvent('jarvis:event', { type: 'study_documents_list', documents: [], collections: [], request_id: reqId }), 10);
                        } else if (msg.type === 'study_list_collections') {
                          setTimeout(() => window.__emitTauriEvent('jarvis:event', { type: 'study_collections_list', collections: [], request_id: reqId }), 10);
                        } else if (msg.type === 'get_notes') {
                          setTimeout(() => window.__emitTauriEvent('jarvis:event', { type: 'notes_list', notes: ['Architecture.md'] }), 10);
                        } else if (msg.type === 'get_rules') {
                          setTimeout(() => window.__emitTauriEvent('jarvis:event', { type: 'rules_list', rules: [] }), 10);
                        }
                        return null;
                      }
                      return null;
                    }
                  };
                })();
                """
            )
            page = context.new_page()
            page_errors: list[str] = []
            console_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(400)

            # 1. Native Tauri IPC mode is selected with ZERO WebSocket connections
            assert page.evaluate("window.__WS_ATTEMPTS__") == []
            ambient_bar = page.locator('[data-testid="orb-ambient-bar"]')
            ambient_bar.wait_for(state="visible", timeout=5000)
            ambient_bar.locator("text=Tauri IPC ativo").wait_for(state="visible", timeout=5000)

            # 2. Gemini Live states update cleanly without Whisper/local TTS orb copy
            page.evaluate(
                "window.__emitTauriEvent('jarvis:event', { type: 'voice_status', status: 'transcribing', engine: 'gemini_live', tts_available: false, tts_backend: 'gemini_live_native' })"
            )
            page.locator("text=GEMINI LIVE A PROCESSAR...").wait_for(state="visible", timeout=5000)
            assert page.locator("text=WHISPER A TRANSCREVER...").count() == 0

            page.evaluate(
                "window.__emitTauriEvent('jarvis:event', { type: 'voice_status', status: 'speaking', engine: 'gemini_live', speaking: true, tts_available: false, tts_backend: 'gemini_live_native' })"
            )
            page.locator("text=GEMINI LIVE A FALAR...").wait_for(state="visible", timeout=5000)
            assert page.locator("text=JARVIS A FALAR (TTS)...").count() == 0

            # Stop speaking triggers voice_stop_speaking over Tauri IPC without privileged overrides
            page.locator('button[title="Interromper resposta falada (Gemini Live)"]').click()
            page.evaluate(
                "window.__emitTauriEvent('jarvis:event', { type: 'voice_status', status: 'offline', engine: 'gemini_live', speaking: false })"
            )

            # 3. Unified Shell navigation works seamlessly under TauriTransportAdapter
            page.locator('[data-testid="dock-domain-study"]').click()
            page.locator('[data-testid="unified-workspace-shell"]').wait_for(state="visible", timeout=5000)
            page.locator('[data-testid="rail-domain-obsidian"]').click()
            page.locator('[data-testid="obsidian-vault-view"]').wait_for(state="visible", timeout=5000)
            page.locator('[data-testid="rail-return-orb"]').click()
            page.locator('[data-testid="unified-workspace-shell"]').wait_for(state="detached", timeout=5000)

            dispatched = page.evaluate("window.__TAURI_DISPATCHES__")
            assert any(m.get("type") == "voice_stop_speaking" for m in dispatched)
            assert all("caller_role" not in m and "risk_level" not in m for m in dispatched)
            assert page.evaluate("window.__WS_ATTEMPTS__") == []
            assert page_errors == []
            assert console_errors == []

            browser.close()
    finally:
        httpd.shutdown()
