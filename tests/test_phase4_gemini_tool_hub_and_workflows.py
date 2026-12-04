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
