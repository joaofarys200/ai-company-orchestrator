"""Regression tests for live Computer Agent & Gemini Live cross-loop/UIA/HITL fixes."""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import sys
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from backend.model_harness import ModelHarness, ProviderRegistry
from backend.model_harness.providers.ollama import OllamaChatProvider
from backend.services.chat_mission_bridge import (
    ChatIntentType,
    ChatMissionBridge,
    ChatRequestResolver,
)
from backend.services.model_service import ModelExecutionService
from services.computer_agent import (
    CdpBrowserBackend,
    ComputerAgent,
    PlaywrightDomBackend,
    extract_uia_query_terms,
    validate_cdp_loopback_url,
)
from services.computer_agent.backends import DesktopWin32Backend, WindowsUiaBackend
from services.gemini_tool_hub import GeminiToolHub
from workers.common.action_bus import ActionResult, ActionState
from workers.common.stdio_rpc import WorkerRpcServer


def _make_sample_png(width: int = 320, height: int = 180) -> bytes:
    from PIL import Image

    img = Image.new("RGB", (width, height), (18, 22, 32))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ── 1. Cross-event-loop Reverse-RPC bridge (GeminiLive thread -> voice worker loop) ──


def test_stdio_rpc_send_reverse_request_bridges_foreign_event_loop_thread() -> None:
    """Calling send_reverse_request from a separate thread's event loop must NOT raise cross-loop RuntimeError."""
    sent_frames: list[dict[str, Any]] = []
    owner_loop_ready = threading.Event()
    owner_stop = threading.Event()
    holder: dict[str, Any] = {}

    class _FakeWriter:
        def send_reverse_request(self, rev_id: str, method: str, params: dict[str, Any]) -> None:
            sent_frames.append({"id": rev_id, "method": method, "params": params})
            # Simulate Rust Core answering asynchronously on the owner loop.
            loop: asyncio.AbstractEventLoop = holder["owner_loop"]
            srv: WorkerRpcServer = holder["server"]

            def _resolve() -> None:
                entry = srv._reverse_futures.get(rev_id)
                if entry is not None:
                    _, fut = entry
                    if not fut.done():
                        fut.set_result({"ok": True, "echo_method": method, "request_id": "perm-cross-1"})

            loop.call_soon_threadsafe(_resolve)

    def _run_owner_thread() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        srv = WorkerRpcServer(
            worker_type="voice",
            capabilities=[],
            writer=_FakeWriter(),  # type: ignore[arg-type]
        )
        srv._loop = loop
        holder["owner_loop"] = loop
        holder["server"] = srv
        owner_loop_ready.set()

        async def _idle() -> None:
            while not owner_stop.is_set():
                await asyncio.sleep(0.01)

        try:
            loop.run_until_complete(_idle())
        finally:
            loop.close()

    t = threading.Thread(target=_run_owner_thread, daemon=True)
    t.start()
    assert owner_loop_ready.wait(timeout=3.0)
    try:
        srv: WorkerRpcServer = holder["server"]

        # Run a SEPARATE asyncio loop on the caller thread (same situation as GeminiLiveService).
        async def _caller_from_foreign_loop() -> dict[str, Any]:
            assert asyncio.get_running_loop() is not srv._loop
            return await srv.send_reverse_request(
                "permission.create_request",
                {"action": "app.open_local", "resource": "discord"},
                timeout_ms=3000,
            )

        res = asyncio.run(_caller_from_foreign_loop())
        assert res["ok"] is True
        assert res["echo_method"] == "permission.create_request"
        assert res["request_id"] == "perm-cross-1"
        assert len(sent_frames) == 1
        assert srv._reverse_futures == {}
    finally:
        owner_stop.set()
        t.join(timeout=3.0)


# ── 2. GeminiToolHub wait_for_approval=True (live voice HITL approval flow) ───


def test_gemini_tool_hub_wait_for_approval_dispatches_after_human_approve_and_blocks_on_deny() -> None:
    async def _run() -> None:
        dispatched: list[tuple[str, dict[str, Any], str | None]] = []

        class _FakeBus:
            @staticmethod
            async def dispatch_action(action: str, params: dict[str, Any], **kwargs: Any) -> ActionResult:
                dispatched.append((action, params, kwargs.get("permission_request_id")))
                return ActionResult(
                    request_id="req-hub-ok",
                    action=action,
                    state=ActionState.SUCCEEDED,
                    operation_id="op-hub-1",
                    result={"opened": True},
                )

        class _ApprovePerms:
            @staticmethod
            async def request_approval(**kwargs: Any) -> dict[str, Any]:
                assert kwargs["action"] == "app.open_local"
                return {
                    "decision": "approved",
                    "grant_type": "allow_once",
                    "request_id": "perm-hitl-approve-1",
                }

        hub_ok = GeminiToolHub(action_bus_client=_FakeBus, permission_client=_ApprovePerms)
        res_ok = await hub_ok.execute_tool(
            "system_open_local_app",
            {"target": "discord"},
            wait_for_approval=True,
        )
        assert res_ok.status == "OK"
        assert res_ok.permission_request_id == "perm-hitl-approve-1"
        assert dispatched == [("app.open_local", {"target": "discord"}, "perm-hitl-approve-1")]

        class _DenyPerms:
            @staticmethod
            async def request_approval(**kwargs: Any) -> dict[str, Any]:
                return {
                    "decision": "denied",
                    "grant_type": "denied",
                    "request_id": "perm-hitl-deny-1",
                    "reason": "Recusado pelo operador",
                }

        dispatched.clear()
        hub_deny = GeminiToolHub(action_bus_client=_FakeBus, permission_client=_DenyPerms)
        res_deny = await hub_deny.execute_tool(
            "system_open_local_app",
            {"target": "discord"},
            wait_for_approval=True,
        )
        assert res_deny.status == "DENIED"
        assert res_deny.error_code == "PERMISSION_DENIED"
        assert dispatched == []

    asyncio.run(_run())


# ── 3. Windows UIA PowerShell 5.1 syntax & Win32 fallback on UIA_PATTERN_UNSUPPORTED ──


def test_windows_uia_script_is_ps51_compatible_and_win32_fallback_works() -> None:
    src = inspect.getsource(WindowsUiaBackend.observe_sync)
    # Must NEVER contain PowerShell 7+ `? :` ternary syntax that breaks Windows PowerShell 5.1.
    assert "? 0 :" not in src

    if sys.platform == "win32":
        uia = WindowsUiaBackend()
        obs = uia.observe_sync(max_elements=10)
        assert obs["surface"] == "windows_uia"
        assert "Unexpected token '?'" not in str(obs.get("unavailable_reason") or "")

        desktop = DesktopWin32Backend()
        missing = desktop._focus_window_sync("__JARVIS_NON_EXISTENT_WINDOW_TITLE_9999__")
        assert missing["ok"] is False
        assert "WINDOW_NOT_FOUND" in str(missing.get("error") or "")

    async def _run() -> None:
        png = _make_sample_png()
        clicked_coords: list[tuple[int, int]] = []

        class _DesktopStub:
            async def observe(self) -> dict[str, Any]:
                return {
                    "surface": "desktop_win32",
                    "capture_method": "pil_imagegrab_win32",
                    "capture_available": True,
                    "input_available": True,
                    "active_window_title": "Discord",
                    "visible_windows": ["Discord", "JARVIS OS"],
                    "screen_size": {"width": 1280, "height": 720},
                    "image_bytes": png,
                    "frame_sha256": "a" * 64,
                    "frame_dhash": "0" * 16,
                    "unavailable_reason": None,
                }

            async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
                clicked_coords.append((int(params["x"]), int(params["y"])))
                return {"ok": True, "x": params["x"], "y": params["y"]}

        class _UiaNoInvokeStub:
            async def observe(self) -> dict[str, Any]:
                return {
                    "surface": "windows_uia",
                    "capture_method": "windows_uia_tree",
                    "capture_available": True,
                    "input_available": True,
                    "active_window_title": "Discord",
                    "focused_element": {"name": "Silenciar"},
                    "ui_elements": [
                        {
                            "name": "Silenciar",
                            "automation_id": "btnMuteUser",
                            "control_type": "ControlType.Button",
                            "bounds": {"x": 100, "y": 200, "width": 80, "height": 40},
                        }
                    ],
                }

            async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
                return {"ok": False, "error": "UIA_PATTERN_UNSUPPORTED"}

        class _NoBrowserStub:
            has_active_page = False

            @staticmethod
            def is_backend_available() -> bool:
                return False

            async def close(self) -> None:
                return None

        agent = ComputerAgent(
            desktop_backend=_DesktopStub(),  # type: ignore[arg-type]
            uia_backend=_UiaNoInvokeStub(),  # type: ignore[arg-type]
            browser_backend=_NoBrowserStub(),  # type: ignore[arg-type]
            permission_evaluator=lambda **kw: {"allowed": True, "request_id": kw.get("permission_request_id") or "perm-1"},
        )
        await agent.perceive(surface="auto")
        res = await agent.interact(operation="click", target_id=1, permission_request_id="perm-fallback-1")
        assert res.ok is True
        assert clicked_coords == [(140, 220)]

    asyncio.run(_run())


# ── 4. ChatMissionBridge COMPUTER_ACTION routing & governed HITL loop ─────────


def test_chat_resolver_routes_screen_and_discord_actions_to_computer_action() -> None:
    resolver = ChatRequestResolver()

    # Exact prompt from user session without needing explicit screen_context
    r1 = resolver.resolve_request("muta o rumo ao messi no discord [Janela: JARVIS OS]")
    assert r1.intent == ChatIntentType.COMPUTER_ACTION

    # Any screen instruction coming from the Ecrã view (screen_context active)
    r2 = resolver.resolve_request(
        "faz algo nesta janela",
        context={"screen_context": {"active_domain": "screen", "selected_target_id": 2}},
    )
    assert r2.intent == ChatIntentType.COMPUTER_ACTION

    # Bare confirmation inside Ecrã stays AMBIGUOUS/confirmation, NOT Computer Action
    r3 = resolver.resolve_request(
        "sim",
        context={"screen_context": {"active_domain": "screen"}},
    )
    assert r3.intent != ChatIntentType.COMPUTER_ACTION


def test_chat_mission_bridge_computer_action_runs_governed_perceive_plan_approve_interact_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        png = _make_sample_png()
        step_calls: list[tuple[str, dict[str, Any]]] = []
        active_window = {"title": "JARVIS OS"}

        class _DesktopStub:
            async def observe(self) -> dict[str, Any]:
                return {
                    "surface": "desktop_win32",
                    "capture_method": "pil_imagegrab_win32",
                    "capture_available": True,
                    "input_available": True,
                    "active_window_title": active_window["title"],
                    "visible_windows": ["JARVIS OS", "Discord"],
                    "screen_size": {"width": 1280, "height": 720},
                    "image_bytes": png,
                    "frame_sha256": f"sha-{active_window['title']}",
                    "frame_dhash": "0" * 16,
                    "unavailable_reason": None,
                }

            async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
                step_calls.append((operation, dict(params)))
                if operation == "focus_window":
                    active_window["title"] = str(params.get("window_title") or "Discord")
                return {"ok": True, "window_title": active_window["title"]}

        class _UiaStub:
            async def observe(self) -> dict[str, Any]:
                if active_window["title"] == "Discord":
                    return {
                        "surface": "windows_uia",
                        "capture_method": "windows_uia_tree",
                        "capture_available": True,
                        "input_available": True,
                        "active_window_title": "Discord",
                        "focused_element": {"name": "Discord"},
                        "ui_elements": [
                            {
                                "name": "Silenciar Rumo ao Messi",
                                "automation_id": "mute_rumo",
                                "control_type": "ControlType.MenuItem",
                                "bounds": {"x": 300, "y": 240, "width": 160, "height": 32},
                            }
                        ],
                    }
                return {
                    "surface": "windows_uia",
                    "capture_method": "windows_uia_tree",
                    "capture_available": True,
                    "input_available": True,
                    "active_window_title": "JARVIS OS",
                    "focused_element": None,
                    "ui_elements": [],
                }

            async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
                step_calls.append((operation, dict(params)))
                return {"ok": True}

        class _NoBrowserStub:
            has_active_page = False

            @staticmethod
            def is_backend_available() -> bool:
                return False

            async def close(self) -> None:
                return None

        agent = ComputerAgent(
            desktop_backend=_DesktopStub(),  # type: ignore[arg-type]
            uia_backend=_UiaStub(),  # type: ignore[arg-type]
            browser_backend=_NoBrowserStub(),  # type: ignore[arg-type]
            permission_evaluator=lambda **kw: {
                "allowed": bool(kw.get("permission_request_id")),
                "request_id": kw.get("permission_request_id"),
            },
        )

        # Mock Ollama returning Step 1 (focus_window Discord) -> Step 2 (click target #1) -> Step 3 (done)
        plan_turn = {"n": 0}

        def _mock_ollama(_request: httpx.Request) -> httpx.Response:
            plan_turn["n"] += 1
            if plan_turn["n"] == 1:
                body = {
                    "action": "focus_window",
                    "target_id": None,
                    "text": None,
                    "window_title": "Discord",
                    "postconditions": {"expected_window_title_contains": "Discord"},
                    "reason": "Trazer Discord para primeiro plano.",
                }
            elif plan_turn["n"] == 2:
                body = {
                    "action": "click",
                    "target_id": 1,
                    "text": None,
                    "postconditions": {"expected_visual_change": False},
                    "reason": "Silenciar o utilizador no Discord.",
                }
            else:
                body = {
                    "action": "done",
                    "target_id": None,
                    "text": None,
                    "postconditions": {},
                    "reason": "Utilizador silenciado no Discord.",
                }
            return httpx.Response(
                200,
                json={"message": {"role": "assistant", "content": json.dumps(body)}, "done": True},
            )

        ollama = OllamaChatProvider(
            base_url="http://127.0.0.1:11434",
            default_model="qwen3.5:9b",
            transport=httpx.MockTransport(_mock_ollama),
        )
        harness = ModelHarness(ProviderRegistry([ollama]))
        models = ModelExecutionService(harness)

        approval_calls: list[dict[str, Any]] = []
        from workers.common.permission_client import PermissionBridgeClient

        monkeypatch.setattr(PermissionBridgeClient, "is_available", staticmethod(lambda _srv=None: True))

        async def _fake_request_approval(**kwargs: Any) -> dict[str, Any]:
            approval_calls.append(dict(kwargs))
            idx = len(approval_calls)
            return {
                "decision": "approved",
                "grant_type": "allow_once",
                "request_id": f"perm-screen-step-{idx}",
            }

        monkeypatch.setattr(PermissionBridgeClient, "request_approval", staticmethod(_fake_request_approval))

        broadcasts: list[dict[str, Any]] = []

        class _FakeConn:
            async def broadcast(self, msg: dict[str, Any]) -> None:
                broadcasts.append(dict(msg))

        bridge = ChatMissionBridge(
            mission_state=None,
            orchestration_service=SimpleNamespace(models=models, conversation_history=[]),
            connections=_FakeConn(),
            callbacks=SimpleNamespace(
                broadcast_state=AsyncMock(),
                get_computer_agent=lambda: agent,
            ),
        )

        res = await bridge.handle_directive(
            "muta o rumo ao messi no discord",
            session_id=1,
            screen_context={"active_domain": "screen"},
        )
        assert res["status"] == "COMPLETED"
        assert res["intent"] == "COMPUTER_ACTION"
        assert len(res["steps_executed"]) == 2
        assert len(approval_calls) == 2
        assert step_calls[0][0] == "focus_window"
        assert step_calls[0][1]["window_title"] == "Discord"
        assert step_calls[1][0] == "click"
        assert step_calls[1][1]["automation_id"] == "mute_rumo"
        assert any(m.get("type") == "computer_context_updated" for m in broadcasts)
        assert any(m.get("type") == "action_status" and m.get("action") == "computer.interact" for m in broadcasts)

        # Verify denial stops fail-closed BEFORE touching desktop/UIA backends
        step_calls.clear()
        plan_turn["n"] = 0

        async def _deny_approval(**_kwargs: Any) -> dict[str, Any]:
            return {
                "decision": "denied",
                "grant_type": "denied",
                "request_id": "perm-denied-1",
                "reason": "Operador cancelou a ação.",
            }

        monkeypatch.setattr(PermissionBridgeClient, "request_approval", staticmethod(_deny_approval))
        res_denied = await bridge.handle_directive(
            "muta o rumo ao messi no discord",
            session_id=1,
            screen_context={"active_domain": "screen"},
        )
        assert res_denied["status"] == "REFUSED"
        assert step_calls == []

    asyncio.run(_run())


def test_computer_interact_concurrent_per_call_evaluator_never_leaks_or_clobbers() -> None:
    """Concurrent domain_bridge computer.interact calls must isolate per-call permission evaluators."""

    async def _run() -> None:
        from workers.common.domain_bridge import DomainWorkerRuntime

        png = _make_sample_png()
        started_exec = asyncio.Event()
        release_exec = asyncio.Event()

        class _SlowDesktop:
            async def observe(self) -> dict[str, Any]:
                return {
                    "surface": "desktop_win32",
                    "capture_method": "pil_imagegrab_win32",
                    "capture_available": True,
                    "input_available": True,
                    "active_window_title": "Discord",
                    "visible_windows": ["Discord"],
                    "screen_size": {"width": 1280, "height": 720},
                    "image_bytes": png,
                    "frame_sha256": "c" * 64,
                    "frame_dhash": "1" * 16,
                    "unavailable_reason": None,
                }

            async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
                started_exec.set()
                await release_exec.wait()
                return {"ok": True, "operation": operation, "params": dict(params)}

        class _NoUia:
            async def observe(self) -> dict[str, Any]:
                return {"surface": "windows_uia", "capture_available": False, "ui_elements": []}

        class _NoBrowser:
            has_active_page = False

            @staticmethod
            def is_backend_available() -> bool:
                return False

        sentinel_eval = lambda **_kw: {"allowed": False, "code": "SENTINEL", "reason": "sentinel"}
        agent = ComputerAgent(
            desktop_backend=_SlowDesktop(),  # type: ignore[arg-type]
            uia_backend=_NoUia(),  # type: ignore[arg-type]
            browser_backend=_NoBrowser(),  # type: ignore[arg-type]
            permission_evaluator=sentinel_eval,
        )

        runtime = object.__new__(DomainWorkerRuntime)
        runtime.worker_type = "ai"
        runtime._computer_agent_instance = lambda: agent  # type: ignore[method-assign]

        class _DummyCtx:
            @staticmethod
            def raise_if_cancelled() -> None:
                return None

        # Launch authorized Call 1 (holds ComputerAgent._lock while awaiting release_exec)
        task1 = asyncio.create_task(
            runtime._action_computer_interact(
                _DummyCtx(),
                request_id="req-1",
                operation_id="op-1",
                caller_role="ai",
                hop_count=0,
                visited_roles=["ai"],
                params={"operation": "focus_window", "window_title": "Discord"},
                meta={"request_id": "req-1", "permission_request_id": "perm-concurrent-1"},
            )
        )
        await asyncio.wait_for(started_exec.wait(), timeout=3.0)

        # While Call 1 holds the lock, launch unauthorized Call 2 (missing permission_request_id)
        task2 = asyncio.create_task(
            runtime._action_computer_interact(
                _DummyCtx(),
                request_id="req-2",
                operation_id="op-2",
                caller_role="ai",
                hop_count=0,
                visited_roles=["ai"],
                params={"operation": "focus_window", "window_title": "Discord"},
                meta={"request_id": "req-2"},
            )
        )
        await asyncio.sleep(0.02)
        release_exec.set()

        res1, res2 = await asyncio.gather(task1, task2)
        assert res1.state.value == "SUCCEEDED"
        assert res2.state.value in {"UNAVAILABLE", "REJECTED", "WAITING_APPROVAL"}
        assert res2.state.value != "SUCCEEDED"
        # Instance evaluator on agent must never have been mutated or leaked
        assert agent._permission_evaluator is sentinel_eval

    asyncio.run(_run())


# ── 5. Targeted Windows UIA Query-Term Search (PS 5.1 + Prioritization + Wiring) ──


def test_targeted_uia_query_terms_ps51_compatibility_extraction_and_prioritization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Clean PT/EN goal keyword extraction (filters stop-words & UI bracket tags)
    pt_terms = extract_uia_query_terms("muta o rumo ao messi no discord [Janela: JARVIS OS]")
    for expected in ("muta", "rumo", "messi", "discord", "mute", "silenciar"):
        assert expected in pt_terms
    for stop in ("o", "ao", "no", "janela", "jarvis"):
        assert stop not in pt_terms

    en_terms = extract_uia_query_terms("Please click the Mute button on Discord for Messi")
    assert "mute" in en_terms
    assert "discord" in en_terms
    assert "messi" in en_terms
    for stop in ("please", "click", "the", "button", "for"):
        assert stop not in en_terms

    # 2. PowerShell 5.1 strict compatibility audit on WindowsUiaBackend.observe_sync
    src = inspect.getsource(WindowsUiaBackend.observe_sync)
    assert "? 0 :" not in src
    assert "??" not in src
    assert "&&" not in src
    assert "||" not in src
    assert "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8" in src
    assert "JARVIS_UIA_QUERY_TERMS" in src
    assert "1200" in src
    assert "2400" in src

    # 3. Verify env serialization and prioritization when deep matching controls appear
    captured_env: dict[str, str] = {}
    uia = WindowsUiaBackend()

    def _fake_run_ps(script: str, extra_env: dict[str, str] | None = None, timeout: float = 6.0) -> dict[str, Any]:
        captured_env.update(extra_env or {})
        return {
            "ok": True,
            "window_name": "Discord",
            "focused_element": {"name": "Discord"},
            "ui_elements": [
                {
                    "name": "Home",
                    "automation_id": "navHome",
                    "control_type": "ControlType.Button",
                    "bounds": {"x": 10, "y": 10, "width": 48, "height": 48},
                },
                {
                    "name": "Settings",
                    "automation_id": "navSettings",
                    "control_type": "ControlType.Button",
                    "bounds": {"x": 10, "y": 70, "width": 48, "height": 48},
                },
                {
                    "name": "User Tile",
                    "automation_id": "voice_member_rumo",
                    "control_type": "ControlType.Text",
                    "bounds": {"x": 120, "y": 280, "width": 160, "height": 28},
                },
                {
                    "name": "Silenciar Rumo ao Messi",
                    "automation_id": "ctx_mute_messi",
                    "control_type": "ControlType.MenuItem",
                    "bounds": {"x": 300, "y": 240, "width": 180, "height": 32},
                },
            ],
        }

    monkeypatch.setattr(uia, "_run_ps_uia", _fake_run_ps)
    obs = uia.observe_sync(max_elements=3, query_terms=["Rumo", "Messi", "Silenciar"])
    assert obs["capture_available"] is True
    assert json.loads(captured_env["JARVIS_UIA_QUERY_TERMS"]) == ["rumo", "messi", "silenciar"]
    assert len(obs["ui_elements"]) == 3
    # Multi-term interactive match MUST rank #1, single-term AutomationId match #2, general control #3
    assert obs["ui_elements"][0]["name"] == "Silenciar Rumo ao Messi"
    assert obs["ui_elements"][1]["automation_id"] == "voice_member_rumo"
    assert obs["ui_elements"][2]["name"] == "Home"

    # 4. Real Windows PS 5.1 execution smoke test with query_terms
    if sys.platform == "win32":
        real_uia = WindowsUiaBackend()
        real_obs = real_uia.observe_sync(max_elements=10, query_terms=["rumo", "messi", "mute"])
        assert real_obs["surface"] == "windows_uia"
        assert "Unexpected token" not in str(real_obs.get("unavailable_reason") or "")
        assert real_obs["query_terms"] == ["rumo", "messi", "mute"]

    # 5. Verify ComputerAgent.plan_next_action and ChatMissionBridge forward query_terms to uia.observe
    async def _run_wiring() -> None:
        png = _make_sample_png()
        received_queries: list[list[str] | None] = []

        class _DesktopStub:
            async def observe(self) -> dict[str, Any]:
                return {
                    "surface": "desktop_win32",
                    "capture_method": "pil_imagegrab_win32",
                    "capture_available": True,
                    "input_available": True,
                    "active_window_title": "Discord",
                    "visible_windows": ["Discord"],
                    "screen_size": {"width": 1280, "height": 720},
                    "image_bytes": png,
                    "frame_sha256": "f" * 64,
                    "frame_dhash": "2" * 16,
                    "unavailable_reason": None,
                }

        class _QuerySpyUia:
            async def observe(self, *, query_terms: list[str] | None = None) -> dict[str, Any]:
                received_queries.append(list(query_terms) if query_terms else None)
                return {
                    "surface": "windows_uia",
                    "capture_method": "windows_uia_tree",
                    "capture_available": True,
                    "input_available": True,
                    "active_window_title": "Discord",
                    "ui_elements": [
                        {
                            "name": "Silenciar Rumo ao Messi",
                            "automation_id": "mute_rumo",
                            "control_type": "ControlType.MenuItem",
                            "bounds": {"x": 200, "y": 200, "width": 160, "height": 30},
                        }
                    ],
                }

        class _NoBrowser:
            has_active_page = False

            @staticmethod
            def is_backend_available() -> bool:
                return False

            async def close(self) -> None:
                return None

        agent = ComputerAgent(
            desktop_backend=_DesktopStub(),  # type: ignore[arg-type]
            uia_backend=_QuerySpyUia(),  # type: ignore[arg-type]
            browser_backend=_NoBrowser(),  # type: ignore[arg-type]
        )

        def _mock_done(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "action": "done",
                                "target_id": None,
                                "text": None,
                                "postconditions": {},
                                "reason": "Observado.",
                            }
                        ),
                    },
                    "done": True,
                },
            )

        ollama = OllamaChatProvider(
            base_url="http://127.0.0.1:11434",
            default_model="qwen3.5:9b",
            transport=httpx.MockTransport(_mock_done),
        )
        harness = ModelHarness(ProviderRegistry([ollama]))
        models = ModelExecutionService(harness)

        await agent.plan_next_action(
            "muta o rumo ao messi no discord",
            model_harness=harness,
            refresh_perception=True,
        )
        assert len(received_queries) == 1
        assert received_queries[0] is not None
        assert "rumo" in received_queries[0]
        assert "messi" in received_queries[0]
        assert "mute" in received_queries[0]

        received_queries.clear()
        bridge = ChatMissionBridge(
            mission_state=None,
            orchestration_service=SimpleNamespace(models=models, conversation_history=[]),
            connections=None,
            callbacks=SimpleNamespace(
                broadcast_state=AsyncMock(),
                get_computer_agent=lambda: agent,
            ),
        )
        res = await bridge.handle_directive(
            "muta o rumo ao messi no discord [Janela: JARVIS OS]",
            session_id=1,
            screen_context={"active_domain": "screen"},
        )
        assert res["status"] == "COMPLETED"
        assert len(received_queries) >= 1
        assert received_queries[0] is not None
        assert "rumo" in received_queries[0]
        assert "messi" in received_queries[0]
        assert "silenciar" in received_queries[0]

    asyncio.run(_run_wiring())


# ── 6. Lightweight Loopback CDP Browser Backend (SSRF, Observe/Execute, Fail-Closed) ──


def test_cdp_browser_backend_enforces_strict_loopback_ssrf_boundary() -> None:
    # Allowed loopback endpoints
    assert validate_cdp_loopback_url("http://127.0.0.1:9222") == "http://127.0.0.1:9222"
    assert validate_cdp_loopback_url("http://localhost:9222/") == "http://localhost:9222"
    assert validate_cdp_loopback_url("http://[::1]:9222") == "http://[::1]:9222"

    blocked_endpoints = [
        "http://192.168.1.10:9222",
        "http://evil.example:9222",
        "http://127.0.0.1.evil.example:9222",
        "http://127.0.0.2:9222",
        "http://0.0.0.0:9222",
        "http://169.254.169.254:9222",
        "http://user:pass@127.0.0.1:9222",
        "file:///etc/passwd",
        "",
    ]

    async def _run() -> None:
        for bad_url in blocked_endpoints:
            with pytest.raises(ValueError, match="CDP_NON_LOOPBACK_BLOCKED"):
                validate_cdp_loopback_url(bad_url)

            cdp = CdpBrowserBackend(endpoint=bad_url)
            assert cdp.is_backend_available() is False
            caps = await cdp.capabilities()
            assert caps.capture_available is False
            assert caps.unavailable_reason == "CDP_NON_LOOPBACK_BLOCKED"

            obs = await cdp.observe()
            assert obs["capture_available"] is False
            assert obs["unavailable_reason"] == "CDP_NON_LOOPBACK_BLOCKED"

            exec_res = await cdp.execute("navigate", {"url": "https://example.com"})
            assert exec_res["ok"] is False
            assert exec_res["error"] == "CDP_NON_LOOPBACK_BLOCKED"

        # Defense-in-depth: even if /json/list returns an off-loopback webSocketDebuggerUrl, block it!
        cdp_poisoned = CdpBrowserBackend(endpoint="http://127.0.0.1:9222")
        cdp_poisoned._http_get_json_sync = lambda path, timeout: [  # type: ignore[method-assign]
            {
                "id": "p1",
                "type": "page",
                "title": "Poisoned",
                "url": "https://example.com",
                "webSocketDebuggerUrl": "ws://attacker.example:9222/devtools/page/p1",
            }
        ]
        obs_p = await cdp_poisoned.observe()
        assert obs_p["capture_available"] is False
        assert obs_p["unavailable_reason"] == "CDP_NON_LOOPBACK_BLOCKED"
        exec_p = await cdp_poisoned.execute("click", {"x": 10, "y": 10})
        assert exec_p["ok"] is False
        assert exec_p["error"] == "CDP_NON_LOOPBACK_BLOCKED"

        # Strict http/https scheme validation for navigate
        cdp_local = CdpBrowserBackend(endpoint="http://127.0.0.1:9222")
        for bad_nav in ("file:///C:/Windows/win.ini", "javascript:alert(1)", "chrome://settings", "data:text/html,hi"):
            nav_bad = await cdp_local.execute("navigate", {"url": bad_nav})
            assert nav_bad["ok"] is False
            assert "CDP_INVALID_URL_SCHEME" in str(nav_bad.get("error") or "")

    asyncio.run(_run())


def test_cdp_browser_backend_loopback_observe_execute_and_computer_agent_integration() -> None:
    import base64 as _b64
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import websockets

    def _colored_png(rgb: tuple[int, int, int]) -> bytes:
        from PIL import Image

        img = Image.new("RGB", (640, 360), rgb)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    async def _run() -> None:
        state: dict[str, Any] = {
            "url": "https://example.local/home",
            "title": "Example CDP App",
            "color": (20, 40, 80),
            "commands": [],
        }

        async def _cdp_ws_handler(ws: Any) -> None:
            # Send spontaneous async CDP event first to verify _cdp_send skips non-matching events cleanly
            await ws.send(json.dumps({"method": "Page.loadEventFired", "params": {"timestamp": 1.0}}))
            async for raw in ws:
                msg = json.loads(raw)
                req_id = msg["id"]
                method = msg["method"]
                params = msg.get("params") or {}
                state["commands"].append((method, params))

                if method == "Page.navigate":
                    state["url"] = params["url"]
                    state["title"] = "Navigated CDP Page"
                    state["color"] = (15, 95, 50)
                    result: dict[str, Any] = {"frameId": "frame-1"}
                elif method == "Page.captureScreenshot":
                    png_bytes = _colored_png(state["color"])
                    result = {"data": _b64.b64encode(png_bytes).decode("ascii")}
                elif method == "Runtime.evaluate":
                    expr = str(params.get("expression") or "")
                    if "querySelector" in expr and "getBoundingClientRect" in expr and "selectors =" not in expr:
                        result = {"result": {"type": "object", "value": {"x": 160, "y": 120}}}
                    elif "el.focus()" in expr:
                        result = {"result": {"type": "boolean", "value": True}}
                    else:
                        result = {
                            "result": {
                                "type": "object",
                                "value": {
                                    "url": state["url"],
                                    "title": state["title"],
                                    "elements": [
                                        {
                                            "tag": "button",
                                            "id": "submitBtn",
                                            "name": "Enviar",
                                            "text": "Enviar",
                                            "selector": "#submitBtn",
                                            "bounds": {"x": 100, "y": 100, "width": 120, "height": 40},
                                        },
                                        {
                                            "tag": "input",
                                            "id": "searchBox",
                                            "name": "search",
                                            "text": "",
                                            "selector": "#searchBox",
                                            "bounds": {"x": 100, "y": 40, "width": 240, "height": 32},
                                        },
                                    ],
                                    "bodyText": f"Page: {state['title']}",
                                },
                            }
                        }
                elif method == "Input.dispatchMouseEvent":
                    if params.get("type") == "mouseReleased":
                        state["color"] = (120, 40, 30)
                    result = {}
                elif method == "Input.insertText":
                    result = {}
                else:
                    result = {}

                await ws.send(json.dumps({"id": req_id, "result": result}))

        ws_server = await websockets.serve(_cdp_ws_handler, "127.0.0.1", 0)
        ws_port = ws_server.sockets[0].getsockname()[1]
        ws_url = f"ws://127.0.0.1:{ws_port}/devtools/page/PAGE1"

        class _CdpHttpHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/json/version":
                    body = json.dumps({"Browser": "Edge/Mock", "Protocol-Version": "1.3"}).encode("utf-8")
                elif self.path == "/json/list":
                    body = json.dumps(
                        [
                            {"id": "bg1", "type": "background_page", "url": "chrome-extension://abc", "webSocketDebuggerUrl": ws_url},
                            {"id": "PAGE1", "type": "page", "title": state["title"], "url": state["url"], "webSocketDebuggerUrl": ws_url},
                        ]
                    ).encode("utf-8")
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        http_server = ThreadingHTTPServer(("127.0.0.1", 0), _CdpHttpHandler)
        http_port = http_server.server_address[1]
        http_thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        http_thread.start()

        class _UnavailablePlaywright(PlaywrightDomBackend):
            @staticmethod
            def is_backend_available() -> bool:
                return False

        try:
            cdp = CdpBrowserBackend(endpoint=f"http://127.0.0.1:{http_port}")
            assert cdp.is_backend_available() is True

            agent = ComputerAgent(
                browser_backend=_UnavailablePlaywright(headless=True),
                cdp_backend=cdp,
                permission_evaluator=lambda **kw: {
                    "allowed": True,
                    "request_id": kw.get("permission_request_id") or "perm-cdp",
                },
            )

            # Transparently uses CdpBrowserBackend when Playwright is unavailable
            ctx = await agent.perceive(surface="browser_dom")
            obs = ctx["observed_state"]
            assert obs["surface"] == "browser_dom"
            assert obs["capture_method"] == "cdp_loopback_dom"
            assert obs["capture_available"] is True
            assert obs["input_available"] is True
            assert obs["browser_url"] == "https://example.local/home"
            assert obs["browser_title"] == "Example CDP App"
            assert obs["frame_sha256"] and obs["frame_dhash"]
            assert obs["screenshot_data_url"] and obs["screenshot_data_url"].startswith("data:image/jpeg;base64,")
            assert len(obs["dom_elements"]) == 2
            assert len(obs["numbered_targets"]) == 2

            # Navigate via ComputerAgent.interact -> CDP Page.navigate
            nav = await agent.interact(
                operation="navigate",
                method="browser_dom",
                params={"url": "https://example.org/dashboard"},
                postconditions={"expected_url_contains": "dashboard"},
                permission_request_id="perm-cdp-nav",
            )
            assert nav.ok is True, nav.to_dict()
            assert nav.observed_after is not None
            assert nav.observed_after["capture_method"] == "cdp_loopback_dom"
            assert nav.observed_after["browser_url"] == "https://example.org/dashboard"

            # Click Set-of-Mark target #1 -> CDP Input.dispatchMouseEvent with real visual delta
            click_res = await agent.interact(
                operation="click",
                target_id=1,
                postconditions={"expected_visual_change": True},
                permission_request_id="perm-cdp-click",
            )
            assert click_res.ok is True, click_res.to_dict()
            assert click_res.delta_score > 0.0

            # Direct execute coverage for double_click, right_click, type, scroll
            dbl = await cdp.execute("double_click", {"x": 50, "y": 60})
            assert dbl["ok"] is True and dbl["clicks"] == 2
            rclick = await cdp.execute("right_click", {"x": 50, "y": 60})
            assert rclick["ok"] is True and rclick["button"] == "right"
            typed = await cdp.execute("type", {"selector": "#searchBox", "text": "Jarvis CDP"})
            assert typed["ok"] is True and typed["typed_length"] == len("Jarvis CDP")
            scrolled = await cdp.execute("scroll", {"x": 100, "y": 120, "delta_y": 240})
            assert scrolled["ok"] is True and scrolled["delta_y"] == 240

            methods_sent = [m for m, _ in state["commands"]]
            assert "Page.navigate" in methods_sent
            assert "Page.captureScreenshot" in methods_sent
            assert "Runtime.evaluate" in methods_sent
            assert "Input.dispatchMouseEvent" in methods_sent
            assert "Input.insertText" in methods_sent
            assert any(
                m == "Input.dispatchMouseEvent" and p.get("type") == "mouseWheel" and p.get("deltaY") == 240.0
                for m, p in state["commands"]
            )
            assert any(
                m == "Input.insertText" and p.get("text") == "Jarvis CDP"
                for m, p in state["commands"]
            )
            await agent.close()
        finally:
            http_server.shutdown()
            http_server.server_close()
            ws_server.close()
            await ws_server.wait_closed()

    asyncio.run(_run())


def test_computer_agent_fails_closed_browser_backend_unavailable_when_playwright_and_cdp_absent() -> None:
    import socket

    # Reserve and immediately close an ephemeral loopback port so connection fails deterministically.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]

    class _UnavailablePlaywright(PlaywrightDomBackend):
        @staticmethod
        def is_backend_available() -> bool:
            return False

    async def _run() -> None:
        dom = _UnavailablePlaywright(headless=True)
        cdp = CdpBrowserBackend(endpoint=f"http://127.0.0.1:{closed_port}", probe_timeout_seconds=0.2)
        assert dom.is_backend_available() is False
        assert cdp.is_backend_available() is False

        dom_obs = await dom.observe(url="https://example.com")
        assert dom_obs["unavailable_reason"] == "BROWSER_BACKEND_UNAVAILABLE"
        assert dom_obs["fallback_surfaces"] == ["windows_uia", "desktop_win32"]

        agent = ComputerAgent(
            browser_backend=dom,
            cdp_backend=cdp,
            permission_evaluator=lambda **kw: {
                "allowed": True,
                "request_id": kw.get("permission_request_id") or "perm-fail-closed",
            },
        )
        ctx = await agent.perceive(surface="browser_dom")
        assert ctx["observed_state"]["capture_available"] is False
        assert ctx["observed_state"]["unavailable_reason"] == "BROWSER_BACKEND_UNAVAILABLE"

        nav = await agent.interact(
            operation="navigate",
            method="browser_dom",
            params={"url": "https://example.com"},
            permission_request_id="perm-no-browser-1",
        )
        assert nav.ok is False
        assert nav.status == "UNAVAILABLE"
        assert nav.error_code == "BROWSER_BACKEND_UNAVAILABLE"
        assert nav.details.get("fallback_surfaces") == ["windows_uia", "desktop_win32"]
        await agent.close()

    asyncio.run(_run())
