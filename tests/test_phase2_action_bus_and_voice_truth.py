"""Phase 2 Verification Suite: Action Bus contracts, Reverse-RPC truth, and screen separation."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

_ENV_BEFORE_IMPORT = dict(os.environ)

from agents.study_tools import execute_study_tool
from agents import tools as ag_tools
from backend.services.chat_mission_bridge import ChatMissionBridge
from backend.services.local_app_service import (
    normalize_local_app_request,
    open_local_application,
    resolve_and_open_local_application,
)
from backend.services.orchestration_runtime import (
    OrchestrationCallbacks,
    OrchestrationService,
)
from backend.services.voice_runtime import VoiceDirectiveService, VoiceRuntimeCallbacks
from backend.websocket.gateway import ConnectionManager
from gemini_live import GeminiLiveService
from workers.common.action_bus import ActionBusClient, ActionResult, ActionState
from workers.common.domain_bridge import DomainWorkerRuntime
from workers.common.stdio_rpc import ProtocolFrameWriter, WorkerContext

for _leaked_key in (set(os.environ.keys()) - set(_ENV_BEFORE_IMPORT.keys())):
    if _leaked_key.startswith(("VOICE_", "GEMINI_", "OBSIDIAN_", "ORCHESTRATOR_")):
        os.environ.pop(_leaked_key, None)


@pytest.fixture(autouse=True)
def _isolate_voice_env(monkeypatch):
    # Prevent host .env values and runtime_bridge global hooks from leaking into other test modules.
    import backend.runtime_bridge as rb

    prev_hooks = (
        rb._broadcast_fn,
        rb._broadcast_state_fn,
        rb._on_file_update_fn,
        rb._get_services_fn,
    )
    monkeypatch.delenv("VOICE_DEVICE_INDEX", raising=False)
    monkeypatch.setenv("VOICE_CONFIRMATION_MODE", "true")
    monkeypatch.setenv("VOICE_AUTO_EXECUTE_LOCAL_APPS", "false")
    yield
    (
        rb._broadcast_fn,
        rb._broadcast_state_fn,
        rb._on_file_update_fn,
        rb._get_services_fn,
    ) = prev_hooks
    for key in list(os.environ.keys()):
        if key.startswith(("VOICE_", "GEMINI_", "OBSIDIAN_", "ORCHESTRATOR_")) and key not in _ENV_BEFORE_IMPORT:
            os.environ.pop(key, None)


class _RecordingStream:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, data: str) -> None:
        for line in data.splitlines():
            if line.strip():
                self.lines.append(line)

    def flush(self) -> None:
        return None


def _fake_ctx(request_id: str = "req-phase2-1") -> WorkerContext:
    stream = _RecordingStream()
    writer = ProtocolFrameWriter(stream)  # type: ignore[arg-type]

    class _FakeServer:
        def __init__(self, w: ProtocolFrameWriter) -> None:
            self.writer = w

    active_task = SimpleNamespace(
        request_id=request_id,
        cancel_event=asyncio.Event(),
        cancel_reason=None,
        partial_parts=[],
    )
    return WorkerContext(
        request_id=request_id,
        server=_FakeServer(writer),  # type: ignore[arg-type]
        active_task=active_task,
    )


class _MockReverseRpcServer:
    """In-memory mock mimicking Rust ActionBus responses over Reverse-RPC."""

    def __init__(self, worker_type: str = "voice") -> None:
        self.worker_type = worker_type
        self.calls: list[tuple[str, dict]] = []
        self.handler = None

    async def send_reverse_request(self, method: str, params: dict, *, timeout_ms: int = 30_000):
        self.calls.append((method, params))
        if self.handler is not None:
            res = self.handler(method, params)
            if asyncio.iscoroutine(res):
                return await res
            return res
        raise ConnectionError("No mock handler configured")


def test_gemini_live_voice_control_tools_never_fake_success_without_executor():
    svc = GeminiLiveService("dummy-key")
    assert svc.on_voice_directive is None
    assert svc.on_voice_confirm is None
    assert svc.on_voice_cancel is None

    async def _run():
        prep = json.loads(
            await svc.execute_voice_control_tool(
                "voice_prepare_directive", {"prompt": "Cria-me um workflow, se faz favor."}
            )
        )
        assert prep["state"] == ActionState.UNAVAILABLE.value
        assert prep["error"]["code"] == "VOICE_EXECUTOR_UNAVAILABLE"
        assert "em processamento" not in json.dumps(prep).lower()

        conf = json.loads(
            await svc.execute_voice_control_tool(
                "voice_confirm_directive", {"confirmation": "sim"}
            )
        )
        assert conf["state"] == ActionState.UNAVAILABLE.value
        assert conf["error"]["code"] == "VOICE_EXECUTOR_UNAVAILABLE"

        canc = json.loads(
            await svc.execute_voice_control_tool(
                "voice_cancel_directive", {"cancel_phrase": "cancela"}
            )
        )
        assert canc["state"] == ActionState.UNAVAILABLE.value

    asyncio.run(_run())


def test_gemini_live_rejects_callback_that_returns_none_without_confirmation():
    svc = GeminiLiveService(
        "dummy-key",
        on_voice_confirm=lambda _txt: None,
    )

    async def _run():
        res = json.loads(
            await svc.execute_voice_control_tool(
                "voice_confirm_directive", {"confirmation": "sim"}
            )
        )
        assert res["state"] == ActionState.UNAVAILABLE.value
        assert res["error"]["code"] == "NO_EXECUTION_CONFIRMATION"

    asyncio.run(_run())


def test_voice_directive_workflow_request_validates_and_never_fakes_processing():
    async def _run():
        connections = ConnectionManager()
        mock_open = AsyncMock(return_value=(True, ""))
        mock_orch = AsyncMock()
        callbacks = VoiceRuntimeCallbacks(
            run_in_main_loop=lambda c: asyncio.create_task(c),
            broadcast_state=AsyncMock(),
            run_orchestration_task=mock_orch,
            open_local_application=mock_open,
        )
        svc = VoiceDirectiveService(
            services=SimpleNamespace(database=SimpleNamespace(create_session=lambda p: SimpleNamespace(id=1))),
            connections=connections,
            callbacks=callbacks,
            conversation_history=[],
            logger=logging.getLogger("test.voice.workflow"),
        )
        fake_rpc = _MockReverseRpcServer("voice")

        def _rust_handler(method: str, params: dict):
            assert method == "action.dispatch"
            assert params["action"] == "workflow.create"
            return ActionResult.rejected(
                "workflow.create",
                "workflow.create exige 'definition' estruturada ou lista não vazia 'steps'",
                code="INVALID_ACTION_PARAMS",
                request_id=params["request_id"],
                caller_role="voice",
                target_role="workflow",
            ).to_dict()

        fake_rpc.handler = _rust_handler
        with patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc):
            res = await svc.handle_candidate_result(
                "Cria-me um workflow, se faz favor.", source="gemini_live"
            )

        assert res.state == ActionState.REJECTED
        assert res.error and res.error["code"] == "INVALID_ACTION_PARAMS"
        assert svc.pending_directive is None
        mock_orch.assert_not_awaited()
        assert fake_rpc.calls and fake_rpc.calls[0][1]["action"] == "workflow.create"

    asyncio.run(_run())


def test_voice_worker_runtime_wires_gemini_live_callbacks_to_action_bus():
    async def _run():
        runtime = DomainWorkerRuntime("voice")
        voice_svc = runtime._ensure_initialized  # verify runtime constructs callbacks cleanly
        assert callable(voice_svc)
        get_voice = runtime._build_callbacks().get_voice_service
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False):
            gemini = get_voice()

        assert gemini is not None
        assert gemini.on_voice_directive is not None
        assert gemini.on_voice_confirm is not None
        assert gemini.on_voice_cancel is not None

        fake_rpc = _MockReverseRpcServer("voice")

        def _bus(method: str, params: dict):
            if method == "permission.evaluate":
                return {"is_blocked_by_policy": False, "effective_risk": "LOW_RISK_MUTATION"}
            if method == "permission.create_request":
                return {
                    "request_id": "perm-voice-mock-1",
                    "status": "WAITING_FOR_USER",
                    "operation_id": params.get("operation_id"),
                    "confirmation_id": params.get("confirmation_id"),
                }
            if method == "permission.approve":
                assert params["request_id"] == "perm-voice-mock-1"
                return {"request_id": "perm-voice-mock-1", "status": "APPROVED"}
            assert method == "action.dispatch"
            if params["action"] == "app.open_local":
                assert params.get("permission_request_id") == "perm-voice-mock-1"
                return ActionResult(
                    request_id=params["request_id"],
                    action="app.open_local",
                    state=ActionState.SUCCEEDED,
                    target_role="ai",
                    caller_role="voice",
                    operation_id="op-voice-app-1",
                    result={"ok": True, "app_id": "excel", "label": "Excel", "details": ""},
                ).to_dict()
            raise AssertionError(f"Unexpected action: {params}")

        fake_rpc.handler = _bus
        with patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc):
            prep = json.loads(
                await gemini.execute_voice_control_tool(
                    "voice_prepare_directive", {"prompt": "abre o Excel"}
                )
            )
            assert prep["state"] == ActionState.ACCEPTED.value
            assert prep["operation_id"].startswith("pending-")

            # Natural "sim" from Gemini confirmation call should confirm & dispatch to AI worker!
            conf = json.loads(
                await gemini.execute_voice_control_tool(
                    "voice_confirm_directive", {"confirmation": "sim"}
                )
            )
            assert conf["state"] == ActionState.SUCCEEDED.value
            assert conf["target_role"] == "ai"
            assert conf["result"]["app_id"] == "excel"

            # Re-confirming when nothing is pending must REJECT cleanly
            empty_conf = json.loads(
                await gemini.execute_voice_control_tool(
                    "voice_confirm_directive", {"confirmation": "sim"}
                )
            )
            assert empty_conf["state"] == ActionState.REJECTED.value
            assert empty_conf["error"]["code"] == "NO_PENDING_DIRECTIVE"

    asyncio.run(_run())


def test_local_app_string_and_dict_contract_unification_and_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    norm_str = normalize_local_app_request("excel")
    assert norm_str is not None and norm_str["id"] == "excel"

    project_dir = tmp_path / "workspace" / "projects" / "dina"
    project_dir.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)

    norm_folder = normalize_local_app_request("pasta dina")
    assert norm_folder is not None and norm_folder["source"] == "folder"

    # Arbitrary PowerShell smuggling inside dict command MUST be rejected
    smuggled = normalize_local_app_request(
        {"id": "evil", "label": "Evil", "command": "Invoke-Expression 'whoami'"}
    )
    assert smuggled is None

    async def _run():
        ok, details = await open_local_application(
            {"id": "evil", "command": "Remove-Item -Force foo"},
            working_directory=".",
        )
        assert ok is False
        assert "seguranca" in details.lower() or "nao reconhecida" in details.lower()

        res_dict = await resolve_and_open_local_application("aplicacao_inexistente_xyz_123", working_directory=".")
        assert res_dict["ok"] is False

        # OrchestrationService._open_local_app handles bare strings like "excel" cleanly without TypeError
        open_mock = AsyncMock(return_value=(True, ""))
        orch = OrchestrationService(
            services=SimpleNamespace(
                mission_planner=None,
                mission_executor=None,
                mission_autonomy=None,
                project_context=None,
                study_service=None,
                agents=SimpleNamespace(active_template_name="builder_swarm"),
                database=SimpleNamespace(create_session=lambda p: SimpleNamespace(id=1)),
            ),
            models=SimpleNamespace(harness=None),
            connections=ConnectionManager(),
            callbacks=OrchestrationCallbacks(
                broadcast_state=AsyncMock(),
                open_local_application=open_mock,
                run_in_main_loop=lambda c: c,
                on_agent_message=lambda *a: None,
                on_file_update=lambda *a: None,
                on_kanban_update=lambda *a: None,
                build_template_payload=lambda n: {},
            ),
            conversation_history=[],
            logger=logging.getLogger("test.orch.local_app"),
        )
        ok2, _details2 = await orch._open_local_app("excel")
        assert ok2 is True
        assert open_mock.await_count == 1
        assert open_mock.await_args.args[0]["id"] == "excel"

    asyncio.run(_run())


def test_cross_worker_study_and_mission_route_through_action_bus_without_duplication(tmp_path):
    async def _run():
        study_rt = DomainWorkerRuntime("study", project_root=tmp_path)
        mission_rt = DomainWorkerRuntime("mission", project_root=tmp_path)
        fake_rpc = _MockReverseRpcServer("ai")

        async def _bridge_dispatch(method: str, params: dict):
            if method == "permission.evaluate":
                return {"is_blocked_by_policy": False, "effective_risk": "LOW_RISK_MUTATION"}
            if method == "permission.create_request":
                return {"request_id": "perm-ai-mock-1", "status": "WAITING_FOR_USER"}
            if method == "permission.approve":
                return {"request_id": params.get("request_id"), "status": "APPROVED"}
            assert method == "action.dispatch"
            action = params["action"]
            envelope = {
                "action": action,
                "params": params["params"],
                "_action_bus": {
                    "request_id": params["request_id"],
                    "operation_id": f"op-{params['request_id']}",
                    "caller_role": "ai",
                    "hop_count": 1,
                    "visited_roles": ["ai"],
                },
            }
            if action == "study.execute":
                return await study_rt.rpc_execute_action(_fake_ctx(), envelope)
            if action in {"mission.query", "mission.execute"}:
                return await mission_rt.rpc_execute_action(_fake_ctx(), envelope)
            raise AssertionError(f"Unexpected action: {action}")

        fake_rpc.handler = _bridge_dispatch

        with (
            patch("backend.runtime_bridge.get_application_services", return_value=SimpleNamespace(study_service=None)),
            patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc),
        ):
            # 1. agents.study_tools routes to StudyWorker's single StudyService instance via Action Bus!
            raw = await execute_study_tool("study_list_documents", {}, study_service=None)
            parsed = json.loads(raw)
            assert parsed["status"] == "COMPLETED"
            assert fake_rpc.calls[-1][1]["action"] == "study.execute"

            # 2. ChatMissionBridge without local mission_state routes to MissionWorker via Action Bus (no AttributeError!)
            bridge = ChatMissionBridge(
                mission_state=None,
                mission_planner=None,
                connections=ConnectionManager(),
                logger=logging.getLogger("test.bridge.bus"),
            )
            exec_res = await bridge.handle_directive(
                prompt="Cria um script simples em Python para calcular médias no projeto demo",
                session_id=1,
                project_id="demo-proj",
                correlation_id="corr_bus_1",
            )
            assert exec_res["status"] in {"READY", "BLOCKED", "NEED_INFO"} or "mission_id" in exec_res

            # 3. Direct MissionWorker mission.query succeeds against real persisted MissionStateStore
            q_res = await mission_rt.rpc_execute_action(
                _fake_ctx(),
                {
                    "action": "mission.query",
                    "params": {"operation": "list", "project_id": "ALL"},
                    "_action_bus": {"request_id": "q-1", "caller_role": "voice", "hop_count": 1, "visited_roles": ["voice"]},
                },
            )
            assert q_res["state"] == ActionState.SUCCEEDED.value
            assert isinstance(q_res["result"]["missions"], list)

    asyncio.run(_run())


def test_list_directory_uses_path_arg_and_screen_tools_separate_visual_limits(tmp_path):
    (tmp_path / "demo_sub").mkdir()
    (tmp_path / "demo_sub" / "file.txt").write_text("hello", encoding="utf-8")

    sent_frames: list[dict] = []

    class _FakeWs:
        async def send(self, payload: str) -> None:
            sent_frames.append(json.loads(payload))

    svc = GeminiLiveService("dummy-key")
    svc.is_running = True
    svc.ws = _FakeWs()

    async def _run():
        import agents

        with (
            patch.object(svc, "is_tool_allowed", return_value=True),
            patch.object(agents, "run_list_directory", new=AsyncMock(return_value="[FILE] file.txt")) as mock_list,
            patch.object(agents, "run_capture_screen", new=AsyncMock(return_value=(str(tmp_path / "shot.png"), "b64data"))),
        ):
            await svc.execute_tool("list_directory", {"path": "demo_sub"}, "call-dir-1")
            mock_list.assert_awaited_once_with("demo_sub")

            await svc.execute_tool("list_active_windows", {}, "call-win-1")
            win_out = json.loads(sent_frames[-1]["toolResponse"]["functionResponses"][0]["response"]["output"])
            assert win_out["observation_type"] == "os_window_titles_only"
            assert win_out["visual_screen_content_available"] is False
            assert win_out["jarvis_ui_context_included"] is False

            await svc.execute_tool("capture_screen", {}, "call-scr-1")
            scr_out = json.loads(sent_frames[-1]["toolResponse"]["functionResponses"][0]["response"]["output"])
            assert scr_out["observation_type"] == "screen_capture_file_only"
            assert scr_out["visual_interpretation_available"] is False
            assert scr_out["saved"] is True

    asyncio.run(_run())


def test_action_bus_client_maps_errors_status_cancel_settings_and_ui_events():
    from workers.common.stdio_rpc import ReverseRpcError, ReverseRpcPermissionError

    async def _run():
        # 1. Missing RPC server -> UNAVAILABLE cleanly (no crash, no fake success)
        with patch("workers.common.action_bus._resolve_rpc_server", return_value=None):
            res_unavail = await ActionBusClient.dispatch_action("app.open_local", {"target": "excel"})
            assert res_unavail.state == ActionState.UNAVAILABLE
            assert res_unavail.error["code"] == "ACTION_BUS_UNAVAILABLE"

        fake_rpc = _MockReverseRpcServer("voice")

        def _err_handler(method: str, params: dict):
            if method == "action.dispatch" and params["action"] == "bad.action":
                raise ReverseRpcError("Ação não permitida", code=-32602)
            if method == "action.dispatch" and params["action"] == "workflow.create":
                raise ReverseRpcError("Not implemented", code=-32601)
            if method == "action.status":
                return ActionResult(
                    request_id="req-async-1",
                    action="ai.orchestrate",
                    state=ActionState.RUNNING,
                    target_role="ai",
                    caller_role="voice",
                    operation_id=params["operation_id"],
                ).to_dict()
            if method == "action.cancel":
                return ActionResult(
                    request_id="req-async-1",
                    action="ai.orchestrate",
                    state=ActionState.CANCELLED,
                    target_role="ai",
                    caller_role="voice",
                    operation_id=params["operation_id"],
                ).to_dict()
            if method == "settings.get":
                return {"key": params["key"], "found": True, "value": "pt"}
            if method == "settings.set":
                raise ReverseRpcPermissionError("Escrita bloqueada", code=-32003)
            if method == "ui.emit_event":
                return {"emitted": True, "event_type": params["event_type"], "source_role": "voice"}
            raise AssertionError(f"Unexpected call {method}")

        fake_rpc.handler = _err_handler
        with patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc):
            rej = await ActionBusClient.dispatch_action("bad.action", {})
            assert rej.state == ActionState.REJECTED

            ni = await ActionBusClient.dispatch_action("workflow.create", {})
            assert ni.state == ActionState.NOT_IMPLEMENTED

            st = await ActionBusClient.get_action_status("op-123")
            assert st.state == ActionState.RUNNING
            assert st.is_async_in_progress is True

            ca = await ActionBusClient.cancel_action("op-123")
            assert ca.state == ActionState.CANCELLED

            sget = await ActionBusClient.get_setting("voice_language")
            assert sget["value"] == "pt"

            with pytest.raises(PermissionError):
                await ActionBusClient.set_setting("obsidian_vault_path", "C:\\evil")

            ev = await ActionBusClient.emit_ui_event("voice_status", {"status": "listening"})
            assert ev["emitted"] is True

    asyncio.run(_run())


def test_real_worker_subprocess_executes_domain_action_and_rejects_unowned(tmp_path):
    import subprocess
    import sys

    proc = subprocess.Popen(
        [sys.executable, "-m", "workers.worker_boot", "--worker", "mission"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=os.getcwd(),
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        ready = json.loads(proc.stdout.readline())
        assert ready["method"] == "worker.ready"
        assert ready["params"]["worker_type"] == "mission"

        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": "init-m", "method": "worker.init", "params": {"workspace_root": str(tmp_path)}}) + "\n"
        )
        proc.stdin.flush()
        init_res = json.loads(proc.stdout.readline())
        assert init_res["id"] == "init-m"

        # 1. Valid mission.query owned by mission worker
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": "act-q1",
                    "method": "domain.execute_action",
                    "params": {
                        "action": "mission.query",
                        "params": {"operation": "list", "project_id": "ALL"},
                        "_action_bus": {"request_id": "rq-1", "caller_role": "voice", "hop_count": 1, "visited_roles": ["voice", "mission"]},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        q1_res = json.loads(proc.stdout.readline())
        assert q1_res["id"] == "act-q1"
        assert q1_res["result"]["state"] == "SUCCEEDED"
        assert isinstance(q1_res["result"]["result"]["missions"], list)

        # 2. Unowned action rejected fail-closed by mission worker
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": "act-bad",
                    "method": "domain.execute_action",
                    "params": {
                        "action": "study.execute",
                        "params": {"tool_name": "study_list_documents"},
                        "_action_bus": {"request_id": "rq-2", "caller_role": "ai", "hop_count": 1, "visited_roles": ["ai", "mission"]},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        bad_res = json.loads(proc.stdout.readline())
        assert bad_res["id"] == "act-bad"
        assert bad_res["result"]["state"] == "REJECTED"
        assert bad_res["result"]["error"]["code"] == "ACTION_NOT_OWNED_BY_WORKER"

        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": "shut-m", "method": "worker.shutdown", "params": {}}) + "\n")
        proc.stdin.flush()
        proc.wait(timeout=5.0)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)
