from __future__ import annotations

import asyncio
import json
import logging
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.services.voice_runtime import (
    ConnectionManager,
    VoiceDirectiveService,
    VoiceRuntimeCallbacks,
)
from gemini_live import GeminiLiveService
from security.permission_gateway.models import PermissionRiskLevel
from security.permission_gateway.policy_engine import PermissionPolicyEngine
from services.gemini_tool_hub import (
    CANONICAL_HUB_STATUSES,
    GeminiToolHub,
    ToolSpec,
    build_conversational_workflow_steps_from_prompt,
)
from workers.common.action_bus import ActionResult, ActionState


class _MockRpcServer:
    def __init__(self, worker_type: str = "voice") -> None:
        self.worker_type = worker_type
        self.calls: list[tuple[str, dict]] = []
        self.handler = None

    async def send_reverse_request(self, method: str, params: dict, timeout_ms: int = 30_000):
        self.calls.append((method, params))
        if self.handler is not None:
            return self.handler(method, params)
        raise RuntimeError("No handler bound")


# ── 1. GeminiToolHub Registration, Schema & Security Tests ───────────────────


def test_tool_hub_catalog_contains_only_real_domains_and_valid_schemas():
    hub = GeminiToolHub()
    tools = hub.list_tools()
    assert len(tools) >= 15
    names = {t.name for t in tools}

    # Real domain coverage
    assert "system_open_local_app" in names
    assert "ai_orchestrate_task" in names
    assert "missions_list" in names
    assert "study_list_documents" in names
    assert "workflow_create" in names
    assert "workflow_execute" in names
    assert "workflow_run_status" in names
    assert "workflow_cancel" in names

    # Forbidden unimplemented placeholders must NEVER appear
    for forbidden in ("computer_agent", "browser_click", "browser_navigate", "mouse_move", "keystroke"):
        assert forbidden not in names

    decls = hub.get_gemini_function_declarations()
    assert len(decls) == len(tools)
    for d in decls:
        assert "name" in d and "parameters" in d
        assert d["parameters"]["type"] == "OBJECT"


def test_tool_hub_rejects_unknown_tool_invalid_args_and_privilege_escalation():
    async def _run():
        hub = GeminiToolHub()

        unknown = await hub.execute_tool("nonexistent_magic_tool", {})
        assert unknown.status == "ERROR"
        assert unknown.error_code == "UNKNOWN_TOOL"

        bad_type = await hub.execute_tool("study_generate_flashcards", {"document_id": "doc1", "card_count": "many"})
        assert bad_type.status == "ERROR"
        assert bad_type.error_code == "INVALID_ARGUMENTS"

        missing_req = await hub.execute_tool("missions_get", {})
        assert missing_req.status == "ERROR"
        assert missing_req.error_code == "INVALID_ARGUMENTS"

        # Privilege / identity tampering in model arguments must be explicitly DENIED
        for evil_args in (
            {"prompt": "listar", "caller_role": "ai"},
            {"prompt": "listar", "risk_level": "READ_ONLY"},
            {"prompt": "listar", "approved": True},
            {"prompt": "listar", "_action_bus": {"hop_count": 0}},
        ):
            res = await hub.execute_tool("missions_create_execute", evil_args)
            assert res.status == "DENIED"
            assert res.error_code == "FORBIDDEN_PRIVILEGE_FIELD"

    asyncio.run(_run())


def test_tool_hub_permission_enforcement_states_and_fail_closed_gateway():
    async def _run():
        dispatched: list[tuple[str, dict]] = []

        class _FakeBus:
            @staticmethod
            async def dispatch_action(action, params, **kwargs):
                dispatched.append((action, params))
                if kwargs.get("async_mode"):
                    return ActionResult(
                        request_id="req-async-1",
                        action=action,
                        state=ActionState.ACCEPTED,
                        operation_id="op-async-1",
                        result={"workflow_id": params.get("workflow_id"), "run_id": "wfr_real_123", "status": "running"},
                    )
                if params.get("mode") == "wait_test":
                    return ActionResult(
                        request_id="req-wait-1",
                        action=action,
                        state=ActionState.WAITING_APPROVAL,
                        operation_id="op-wait-1",
                        result={
                            "workflow_id": params.get("workflow_id"),
                            "run_id": "wfr_wait_1",
                            "permission_request_id": "perm-step-1",
                            "status": "waiting_approval",
                        },
                    )
                return ActionResult(
                    request_id="req-ok-1",
                    action=action,
                    state=ActionState.SUCCEEDED,
                    operation_id="op-ok-1",
                    result={"workflow_id": "wf_1", "version_id": "wfv_1"},
                )

            @staticmethod
            async def cancel_action(op_id, reason="user_cancelled", **_kwargs):
                return ActionResult(
                    request_id="req-c-1",
                    action="workflow.execute",
                    state=ActionState.CANCELLED,
                    operation_id=op_id,
                    error={"code": "CANCELLED", "message": f"Cancelado: {reason}"},
                )

        # Case A: PermissionGateway unavailable -> protected tool MUST fail closed without dispatching ActionBus!
        class _BrokenPermissions:
            @staticmethod
            async def create_request(**_kwargs):
                raise RuntimeError("Gateway offline")

        hub_broken = GeminiToolHub(action_bus_client=_FakeBus, permission_client=_BrokenPermissions)
        res_fail_closed = await hub_broken.execute_tool("workflow_execute", {"workflow_id": "wf_1"})
        assert res_fail_closed.status == "ERROR"
        assert res_fail_closed.error_code == "PERMISSION_GATEWAY_UNAVAILABLE"
        assert dispatched == []

        # Case B: Policy blocked -> DENIED without dispatching ActionBus
        class _BlockedPermissions:
            @staticmethod
            async def create_request(**_kwargs):
                return {
                    "request_id": "perm-blk-1",
                    "status": "BLOCKED_BY_POLICY",
                    "policy_reason": "Bloqueado por Sentinel.",
                }

        hub_blocked = GeminiToolHub(action_bus_client=_FakeBus, permission_client=_BlockedPermissions)
        res_denied = await hub_blocked.execute_tool("system_open_local_app", {"target": "powershell"})
        assert res_denied.status == "DENIED"
        assert res_denied.error_code == "PERMISSION_BLOCKED_BY_POLICY"
        assert dispatched == []

        # Case C: Waiting for user approval -> WAITING_APPROVAL with real request_id, zero execution yet
        class _WaitingPermissions:
            @staticmethod
            async def create_request(**_kwargs):
                return {
                    "request_id": "perm-wait-99",
                    "status": "WAITING_FOR_USER",
                    "policy_reason": "Aprovação necessária.",
                }

        hub_wait = GeminiToolHub(action_bus_client=_FakeBus, permission_client=_WaitingPermissions)
        res_wait = await hub_wait.execute_tool("workflow_execute", {"workflow_id": "wf_1"})
        assert res_wait.status == "WAITING_APPROVAL"
        assert res_wait.permission_request_id == "perm-wait-99"
        assert dispatched == []

        # Case D: Approved permission_request_id + async RUNNING never lies as OK
        res_async = await hub_wait.execute_tool(
            "workflow_execute",
            {"workflow_id": "wf_1", "async_mode": True},
            permission_request_id="perm-approved-1",
        )
        assert res_async.status == "RUNNING"
        assert res_async.operation_id == "op-async-1"
        assert res_async.run_id == "wfr_real_123"
        assert len(dispatched) == 1

        # Case E: Read-only tool succeeds directly via ActionBus without needing pre-approval prompt
        res_ro = await hub_wait.execute_tool("workflows_list", {})
        assert res_ro.status == "OK"
        assert res_ro.action == "workflow.query"

    asyncio.run(_run())


def test_tool_hub_maps_rejected_reused_expired_denied_and_errors_accurately():
    async def _run():
        class _OutcomeBus:
            next_result: ActionResult

            @classmethod
            async def dispatch_action(cls, _action, _params, **_kwargs):
                return cls.next_result

        hub = GeminiToolHub(action_bus_client=_OutcomeBus)
        spec = hub.get_tool("workflow_execute")
        assert spec is not None

        for err_code, expected_status in (
            ("PERMISSION_REUSED", "DENIED"),
            ("PERMISSION_EXPIRED", "DENIED"),
            ("PERMISSION_DENIED", "DENIED"),
            ("PERMISSION_BLOCKED_BY_POLICY", "DENIED"),
            ("PERMISSION_NOT_APPROVED", "WAITING_APPROVAL"),
            ("DUPLICATE_WORKFLOW_RUN", "ERROR"),
            ("WORKFLOW_EXECUTION_FAILED", "ERROR"),
        ):
            _OutcomeBus.next_result = ActionResult(
                request_id="r-test",
                action="workflow.execute",
                state=ActionState.REJECTED,
                error={"code": err_code, "message": "Msg"},
            )
            translated = hub.translate_action_result(spec, _OutcomeBus.next_result)
            assert translated.status in CANONICAL_HUB_STATUSES
            assert translated.status == expected_status

    asyncio.run(_run())


# ── 2. Policy Parity & Conversational Step Translation ───────────────────────


def test_python_permission_policy_parity_for_phase4_workflows():
    assert PermissionPolicyEngine.authoritative_floor_risk("workflow.query") == PermissionRiskLevel.READ_ONLY.value
    assert PermissionPolicyEngine.authoritative_floor_risk("workflow.create") == PermissionRiskLevel.LOW_RISK_MUTATION.value
    assert PermissionPolicyEngine.authoritative_floor_risk("workflow.execute") == PermissionRiskLevel.HIGH_RISK_MUTATION.value

    dec_ro = PermissionPolicyEngine.evaluate_action("workflow.query", {"operation": "list"})
    assert dec_ro.is_auto_permitted is True
    assert dec_ro.effective_risk == PermissionRiskLevel.READ_ONLY.value

    dec_exec = PermissionPolicyEngine.evaluate_action(
        "workflow.execute",
        {"workflow_id": "wf-1"},
        claimed_risk="READ_ONLY",
    )
    assert dec_exec.is_auto_permitted is False
    assert dec_exec.effective_risk == PermissionRiskLevel.HIGH_RISK_MUTATION.value
    assert dec_exec.requires_human_approval is True

    dec_destructive = PermissionPolicyEngine.evaluate_action(
        "workflow.create",
        {"name": "bad", "steps": [{"action": "mission.execute", "params": {"prompt": "rm -rf /"}}]},
    )
    assert dec_destructive.is_blocked_by_policy is True


def test_workflow_create_normalizes_hub_step_tools_and_keeps_unknown_tools_fail_closed():
    hub = GeminiToolHub()
    spec = hub.get_tool("workflow_create")
    assert spec is not None and spec.build_action_params is not None

    params = spec.build_action_params(
        {
            "name": "Consulta Estudo + Missões",
            "steps": [
                {"key": "s1", "tool": "study_list_documents", "params": {}},
                {"key": "s2", "tool": "missions_list", "params": {"project_id": "p1"}},
                {"key": "s3", "tool": "fake_unregistered_tool", "params": {}},
            ],
        }
    )
    assert params["steps"][0]["action"] == "study.execute"
    assert params["steps"][0]["params"]["tool_name"] == "study_list_documents"
    assert params["steps"][1]["action"] == "mission.query"
    assert params["steps"][1]["params"]["operation"] == "list"
    # Unrecognized tools are NOT silently rewritten into valid actions
    assert params["steps"][2]["tool"] == "fake_unregistered_tool"


# ── 3. GeminiLiveService & VoiceDirectiveService End-to-End Integration ──────


def test_gemini_live_service_wires_gemini_tool_hub_without_bypassing_readonly_safety():
    async def _run():
        captured = []

        class _FakeBus:
            @staticmethod
            async def dispatch_action(action, params, **_kwargs):
                captured.append((action, params))
                return ActionResult(
                    request_id="req-live-1",
                    action=action,
                    state=ActionState.SUCCEEDED,
                    operation_id="op-live-1",
                    result={"workflows": [{"id": "wf-demo", "name": "Demo"}], "count": 1},
                )

        hub = GeminiToolHub(action_bus_client=_FakeBus)
        with patch.dict(
            os.environ,
            {"VOICE_ALLOW_TOOLS": "false", "VOICE_ALLOW_READONLY_TOOLS": "true"},
            clear=False,
        ):
            svc = GeminiLiveService("dummy-key", tool_hub=hub)
            # Safe Phase 1 read-only observation stays intact; un-gated raw writes stay disabled
            assert svc.is_tool_allowed("list_active_windows") is True
            assert svc.is_tool_allowed("write_file") is False
            assert svc.is_tool_allowed("execute_command") is False
            # GeminiToolHub tools are declared & allowed via permission-gated Hub
            assert svc.is_tool_allowed("workflows_list") is True
            assert svc.is_tool_allowed("workflow_create") is True
            assert svc.is_tool_allowed("workflow_execute") is True

            decls = svc.get_gemini_tools()[0]["functionDeclarations"]
            names = {d["name"] for d in decls}
            assert "workflows_list" in names
            assert "workflow_create" in names
            assert "write_file" not in names

            # Executing Hub read-only tool routes exclusively via GeminiToolHub -> ActionBusClient
            with patch.object(svc, "send_ws", new=AsyncMock()) as mock_ws:
                await svc.execute_tool("workflows_list", {}, "call-wf-list")

            mock_ws.assert_awaited_once()
            sent = json.loads(mock_ws.call_args[0][0])
            out = json.loads(sent["toolResponse"]["functionResponses"][0]["response"]["output"])
            assert out["status"] == "OK"
            assert out["data"]["count"] == 1
            assert captured == [("workflow.query", {"operation": "list"})]

    asyncio.run(_run())


def test_voice_directive_concrete_workflow_request_plans_steps_without_auto_executing():
    async def _run():
        connections = ConnectionManager()
        mock_orch = AsyncMock()
        callbacks = VoiceRuntimeCallbacks(
            run_in_main_loop=lambda c: asyncio.create_task(c),
            broadcast_state=AsyncMock(),
            run_orchestration_task=mock_orch,
            open_local_application=AsyncMock(return_value=(True, "")),
        )
        svc = VoiceDirectiveService(
            services=SimpleNamespace(database=SimpleNamespace(create_session=lambda _p: SimpleNamespace(id=1))),
            connections=connections,
            callbacks=callbacks,
            conversation_history=[],
            logger=logging.getLogger("test.phase4.voice.workflow"),
        )
        fake_rpc = _MockRpcServer("voice")

        def _handler(method: str, params: dict):
            if method == "permission.create_request":
                return {
                    "request_id": "perm-voice-wf-1",
                    "status": "WAITING_FOR_USER",
                    "policy_reason": "Aprovação necessária.",
                }
            raise AssertionError(f"Unexpected RPC {method} {params}")

        fake_rpc.handler = _handler
        steps = build_conversational_workflow_steps_from_prompt(
            "Cria um workflow para listar documentos de estudo"
        )
        assert steps is not None and steps[0]["action"] == "study.execute"

        with patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc):
            res = await svc.handle_candidate_result(
                "Cria um workflow para listar documentos de estudo",
                source="gemini_live",
            )

        assert res.state == ActionState.REJECTED
        assert res.error and res.error["code"] == "PERMISSION_REQUIRED"
        assert res.result["permission_request_id"] == "perm-voice-wf-1"
        assert fake_rpc.calls[0][0] == "permission.create_request"
        mock_orch.assert_not_awaited()

    asyncio.run(_run())


def test_computer_run_task_tool_hub_catalog_budget_and_voice_dispatch():
    from services.gemini_tool_hub import LOCAL_DOMAIN_TOOL_BUDGETS

    hub = GeminiToolHub()
    spec = hub.get_tool("computer_run_task")
    assert spec is not None
    assert spec.domain == "computer"
    assert spec.action == "computer.run_task"
    assert spec.risk_level == "READ_ONLY"
    assert spec.requires_human_approval is False
    assert spec.async_capable is True

    # Included in focused local screen tool budget (total 5 tools, strictly within 4..6)
    screen_budget = LOCAL_DOMAIN_TOOL_BUDGETS["screen"]
    assert "computer_run_task" in screen_budget
    assert len(screen_budget) == 5

    async def _run():
        captured: list[tuple[str, dict, dict]] = []

        class _FakeBus:
            @staticmethod
            async def dispatch_action(action, params, **kwargs):
                captured.append((action, params, kwargs))
                return ActionResult(
                    request_id="req-comp-task-1",
                    action=action,
                    state=ActionState.SUCCEEDED,
                    operation_id="op-comp-task-1",
                    result={
                        "status": "COMPLETED",
                        "goal": params["goal"],
                        "steps_executed": [
                            {"operation": "click", "target": "Mutar", "status": "SUCCEEDED", "summary": "ok"}
                        ],
                    },
                )

        # Even if PermissionGateway pre-gate fails, READ_ONLY dispatch goes straight to ActionBus
        # (because Rust ActionBus enforces destructive policy & AIWorker gates every step via HITL).
        class _UnusedPreGate:
            @staticmethod
            async def create_request(**_kwargs):
                raise AssertionError("computer_run_task must not trigger redundant pre-gate popup")

        hub_local = GeminiToolHub(action_bus_client=_FakeBus, permission_client=_UnusedPreGate)

        # Schema & privilege validation
        missing_goal = await hub_local.execute_tool("computer_run_task", {})
        assert missing_goal.status == "ERROR"
        assert missing_goal.error_code == "INVALID_ARGUMENTS"

        bad_steps = await hub_local.execute_tool("computer_run_task", {"goal": "muta o X", "max_steps": 9})
        assert bad_steps.status == "ERROR"
        assert bad_steps.error_code == "INVALID_ARGUMENTS"

        evil_priv = await hub_local.execute_tool(
            "computer_run_task", {"goal": "muta o X", "auto_approve": True}
        )
        assert evil_priv.status == "DENIED"
        assert evil_priv.error_code == "FORBIDDEN_PRIVILEGE_FIELD"

        # Valid dispatch routes via ActionBus with 120_000ms default timeout
        ok_res = await hub_local.execute_tool(
            "computer_run_task", {"goal": "  muta o X no Discord  ", "max_steps": 4}
        )
        assert ok_res.status == "OK"
        assert ok_res.action == "computer.run_task"
        assert captured[0][0] == "computer.run_task"
        assert captured[0][1] == {"goal": "muta o X no Discord", "max_steps": 4}
        assert captured[0][2]["timeout_ms"] == 120_000

        # GeminiLiveService declares & permits computer_run_task in safe voice mode
        with patch.dict(
            os.environ,
            {"VOICE_ALLOW_TOOLS": "false", "VOICE_ALLOW_READONLY_TOOLS": "true"},
            clear=False,
        ):
            svc = GeminiLiveService("dummy-key", tool_hub=hub_local)
            assert svc.is_tool_allowed("computer_run_task") is True
            decls = svc.get_gemini_tools()[0]["functionDeclarations"]
            assert any(d["name"] == "computer_run_task" for d in decls)

    asyncio.run(_run())


def test_ai_worker_computer_run_task_dispatch_honest_states():
    from backend.services.chat_mission_bridge import ChatMissionBridge
    from workers.common.domain_bridge import DomainWorkerRuntime
    from workers.common.stdio_rpc import ProtocolFrameWriter, WorkerContext

    class _DummyStream:
        def write(self, _data: str) -> None:
            return None

        def flush(self) -> None:
            return None

    def _make_ctx(req_id: str) -> WorkerContext:
        writer = ProtocolFrameWriter(_DummyStream())  # type: ignore[arg-type]
        srv = SimpleNamespace(writer=writer)
        task = SimpleNamespace(
            request_id=req_id,
            cancel_event=asyncio.Event(),
            cancel_reason=None,
            partial_parts=[],
        )
        return WorkerContext(request_id=req_id, server=srv, active_task=task)  # type: ignore[arg-type]

    async def _run():
        runtime = DomainWorkerRuntime("ai")
        runtime._services = SimpleNamespace(
            project_root=runtime.project_root,
            model_harness=object(),
            project_context=None,
            mission_planner=None,
        )

        # 1. SUCCEEDED delegation with steps_executed
        with patch.object(
            ChatMissionBridge,
            "_handle_computer_action",
            new=AsyncMock(
                return_value={
                    "status": "COMPLETED",
                    "intent": "COMPUTER_ACTION",
                    "steps_executed": [
                        {"operation": "focus_window", "target": "Discord", "status": "SUCCEEDED", "summary": "focado"},
                        {"operation": "click", "target": "Mutar", "status": "SUCCEEDED", "summary": "mutado"},
                    ],
                    "result": "Tarefa concluída com sucesso.",
                    "correlation_id": "op-1",
                }
            ),
        ) as mock_handle:
            res_ok = await runtime.rpc_execute_action(
                _make_ctx("req-comp-ok"),
                {
                    "action": "computer.run_task",
                    "params": {"goal": "muta o X no Discord", "max_steps": 4},
                    "_action_bus": {
                        "request_id": "req-comp-ok",
                        "operation_id": "op-1",
                        "caller_role": "voice",
                        "hop_count": 1,
                        "visited_roles": ["voice", "ai"],
                    },
                },
            )
            mock_handle.assert_awaited_once()
            assert mock_handle.await_args.kwargs["max_steps"] == 4
            assert mock_handle.await_args.kwargs["prompt"] == "muta o X no Discord"

        assert res_ok["state"] == "SUCCEEDED"
        assert res_ok["action"] == "computer.run_task"
        assert len(res_ok["result"]["steps_executed"]) == 2
        assert res_ok["result"]["steps_count"] == 2

        # 2. REJECTED when operator denies HITL or policy blocks
        with patch.object(
            ChatMissionBridge,
            "_handle_computer_action",
            new=AsyncMock(
                return_value={
                    "status": "REFUSED",
                    "intent": "COMPUTER_ACTION",
                    "reason": "Ação recusada pelo operador no PermissionGateway.",
                    "steps_executed": [],
                    "correlation_id": "op-2",
                }
            ),
        ):
            res_rej = await runtime.rpc_execute_action(
                _make_ctx("req-comp-rej"),
                {
                    "action": "computer.run_task",
                    "params": {"goal": "muta o X no Discord"},
                    "_action_bus": {
                        "request_id": "req-comp-rej",
                        "operation_id": "op-2",
                        "caller_role": "voice",
                        "hop_count": 1,
                        "visited_roles": ["voice", "ai"],
                    },
                },
            )
        assert res_rej["state"] == "REJECTED"
        assert res_rej["error"]["code"] == "PERMISSION_DENIED"
        assert res_rej["result"]["steps_executed"] == []

        # 3. FAILED when visual planner/capture fails
        with patch.object(
            ChatMissionBridge,
            "_handle_computer_action",
            new=AsyncMock(
                return_value={
                    "status": "FAILED",
                    "intent": "COMPUTER_ACTION",
                    "error": "Captura de ecrã indisponível.",
                    "steps_executed": [],
                    "correlation_id": "op-3",
                }
            ),
        ):
            res_fail = await runtime.rpc_execute_action(
                _make_ctx("req-comp-fail"),
                {
                    "action": "computer.run_task",
                    "params": {"goal": "muta o X no Discord"},
                    "_action_bus": {
                        "request_id": "req-comp-fail",
                        "operation_id": "op-3",
                        "caller_role": "voice",
                        "hop_count": 1,
                        "visited_roles": ["voice", "ai"],
                    },
                },
            )
        assert res_fail["state"] == "FAILED"
        assert res_fail["error"]["code"] == "COMPUTER_TASK_FAILED"
        assert "Captura" in res_fail["error"]["message"]

    asyncio.run(_run())
