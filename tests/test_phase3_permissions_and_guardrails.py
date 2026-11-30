"""Phase 3 Comprehensive Test Suite: Unified PermissionGateway & Conversational Guardrails."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agents.mission_state import MissionStateStore
from backend.services.chat_mission_bridge import (
    ChatIntentType,
    ChatMissionBridge,
    ChatRequestResolver,
)
from backend.services.voice_runtime import VoiceDirectiveService, VoiceRuntimeCallbacks
from backend.websocket.context import WebSocketSessionState
from backend.websocket.gateway import ConnectionManager
from backend.websocket.handlers.permissions import PermissionGatewayWebSocketHandler
from gemini_live import GeminiLiveService
from security.delivery_governance.decision_model import DecisionEngine, PolicyStatus
from security.permission_gateway.gateway import (
    InvalidApprovalStateError,
    PermissionExpiredError,
    PermissionGatewayService,
)
from security.permission_gateway.models import PermissionRequest, PermissionRiskLevel
from security.permission_gateway.policy_engine import PermissionPolicyEngine
from workers.common.action_bus import ActionBusClient, ActionResult, ActionState
from workers.common.permission_client import (
    PermissionBridgeClient,
    PermissionBridgeDeniedError,
    PermissionBridgeUnavailableError,
)
from workers.common.stdio_rpc import ReverseRpcError, ReverseRpcPermissionError


class _MockRpcServer:
    def __init__(self, worker_type: str = "voice") -> None:
        self.worker_type = worker_type
        self.calls: list[tuple[str, dict]] = []
        self.handler = None

    async def send_reverse_request(self, method: str, params: dict, *, timeout_ms: int = 30_000):
        self.calls.append((method, params))
        if self.handler is None:
            raise ConnectionError("Gateway RPC disconnected")
        res = self.handler(method, params)
        if asyncio.iscoroutine(res):
            return await res
        return res


def _build_voice_service():
    connections = ConnectionManager()
    open_mock = AsyncMock(return_value=(True, ""))
    orch_mock = AsyncMock()
    callbacks = VoiceRuntimeCallbacks(
        run_in_main_loop=lambda c: asyncio.create_task(c) if asyncio.iscoroutine(c) else None,
        broadcast_state=AsyncMock(),
        run_orchestration_task=orch_mock,
        open_local_application=open_mock,
    )
    svc = VoiceDirectiveService(
        services=SimpleNamespace(database=SimpleNamespace(create_session=lambda _p: SimpleNamespace(id=1))),
        connections=connections,
        callbacks=callbacks,
        conversation_history=[],
        logger=logging.getLogger("test.phase3.voice"),
    )
    return svc, open_mock, orch_mock


# --------------------------------------------------------------------------
# 1. Unified Policy Engine Parity, Non-Downgrade, and Single-Use Replay Block
# --------------------------------------------------------------------------


def test_policy_engine_blocks_downgrade_destructive_payloads_and_shell_apps():
    # Cannot downgrade protected action `app.open_local` or `fs.delete` to READ_ONLY.
    eval_app = PermissionPolicyEngine.evaluate_action(
        "app.open_local", {"target": "excel"}, claimed_risk="READ_ONLY"
    )
    assert eval_app.is_auto_permitted is False
    assert eval_app.effective_risk == PermissionRiskLevel.LOW_RISK_MUTATION.value
    assert eval_app.requires_explicit_grant is True

    req_fs = PermissionRequest.create(
        tool_name="fs.delete",
        requested_operation="delete config.json",
        reason="cleanup",
        risk_level=PermissionRiskLevel.READ_ONLY.value,
        required_privileges="Userland",
        affected_resources=["config.json"],
    )
    dec_fs = PermissionPolicyEngine.evaluate(req_fs)
    assert dec_fs.effective_risk == PermissionRiskLevel.HIGH_RISK_MUTATION.value
    assert dec_fs.is_auto_permitted is False
    assert dec_fs.requires_human_approval is True

    # Destructive smuggling inside read-only-looking query is blocked fail-closed.
    smuggled = PermissionPolicyEngine.evaluate_action(
        "study.execute",
        {"tool_name": "study_list_documents", "arguments": {"q": "pesquisa e rm -rf /"}},
        claimed_risk="READ_ONLY",
    )
    assert smuggled.is_blocked_by_policy is True

    # Shell / admin targets in `app.open_local` blocked.
    for shell_target in ("powershell", "cmd.exe", "terminal"):
        blk = PermissionPolicyEngine.evaluate_action("app.open_local", {"target": shell_target})
        assert blk.is_blocked_by_policy is True

    # Unallowlisted smuggled app_request rejected.
    bad_app = PermissionPolicyEngine.evaluate_action(
        "app.open_local",
        {"app_request": {"id": "evil", "command": "Invoke-Expression 'whoami'"}},
    )
    assert bad_app.is_blocked_by_policy is True

    # Read-only study tool auto-permits; mutating study tool requires explicit grant.
    ro_study = PermissionPolicyEngine.evaluate_action(
        "study.execute", {"tool_name": "study_list_documents"}
    )
    assert ro_study.is_auto_permitted is True
    mut_study = PermissionPolicyEngine.evaluate_action(
        "study.execute", {"tool_name": "study_handle_directive"}
    )
    assert mut_study.is_auto_permitted is False
    assert mut_study.requires_explicit_grant is True


def test_python_gateway_single_use_and_expiry_isolation(tmp_path):
    gw = PermissionGatewayService(storage_dir=str(tmp_path / "perms"))
    req = gw.create_request(
        tool_name="ffmpeg",
        requested_operation="extract",
        reason="single-use test",
        risk_level="LOW_RISK_MUTATION",
        required_privileges="Userland",
        affected_resources=["video.mp4"],
    )
    gw.approve_request(req.request_id, mock_installed_tools={"ffmpeg": "ffmpeg.exe"})
    executed = gw.execute_approved_request(req.request_id, executor_func=lambda: {"ok": True})
    assert executed.status == "EXECUTED"

    # Cannot re-approve or re-execute already consumed EXECUTED request!
    with pytest.raises(InvalidApprovalStateError):
        gw.approve_request(req.request_id)
    with pytest.raises(InvalidApprovalStateError):
        gw.execute_approved_request(req.request_id)

    # Expired request approved late fails closed even before execution.
    exp_req = gw.create_request(
        tool_name="ffmpeg",
        requested_operation="extract short ttl",
        reason="ttl",
        risk_level="LOW_RISK_MUTATION",
        required_privileges="Userland",
        affected_resources=["short.mp4"],
        ttl_seconds=0.01,
    )
    time.sleep(0.05)
    with pytest.raises(PermissionExpiredError):
        gw.approve_request(exp_req.request_id)


# --------------------------------------------------------------------------
# 2. Reverse-RPC PermissionBridgeClient & WebSocket Handler Fail-Closed Tests
# --------------------------------------------------------------------------


def test_permission_bridge_and_ws_handler_fail_closed(tmp_path):
    async def _run():
        # Unavailable RPC server fails closed cleanly
        with patch("workers.common.action_bus._resolve_rpc_server", return_value=None):
            with pytest.raises(PermissionBridgeUnavailableError):
                await PermissionBridgeClient.evaluate_policy(tool_name="app.open_local")

        fake_rpc = _MockRpcServer("mission")

        def _rpc_err(method: str, params: dict):
            if method == "permission.get_pending":
                return {"requests": [{"request_id": "perm-rust-1", "status": "WAITING_FOR_USER"}]}
            if method == "permission.approve":
                if params["request_id"] == "perm-denied":
                    raise ReverseRpcPermissionError("PERMISSION_DENIED", code=-32003)
                assert params.get("via_ui_gateway") is True
                return {"request_id": params["request_id"], "status": "APPROVED"}
            if method == "permission.deny":
                return {"request_id": params["request_id"], "status": "DENIED"}
            raise ReverseRpcError("Unknown method", code=-32601)

        fake_rpc.handler = _rpc_err
        gw = PermissionGatewayService(storage_dir=str(tmp_path / "ws_perms"))
        sent: list[dict] = []

        async def _send(_ws, msg):
            sent.append(msg)

        mock_conn = SimpleNamespace(send=_send, broadcast=AsyncMock())
        ws_handler = PermissionGatewayWebSocketHandler(gateway=gw, connections=mock_conn)  # type: ignore[arg-type]
        session = WebSocketSessionState()

        with patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc):
            await ws_handler.handle_get_pending(None, {}, session)
            assert sent[-1]["type"] == "permission_pending_list"
            assert any(r["request_id"] == "perm-rust-1" for r in sent[-1]["data"])

            await ws_handler.handle_approve(None, {"request_id": "perm-rust-1"}, session)
            assert sent[-1]["type"] == "permission_request_approved"
            assert sent[-1]["success"] is True

            await ws_handler.handle_approve(None, {"request_id": "perm-denied"}, session)
            assert sent[-1]["type"] == "permission_request_approved"
            assert sent[-1]["success"] is False
            assert "PERMISSION_DENIED" in sent[-1]["error"]

            await ws_handler.handle_deny(None, {"request_id": "perm-rust-1"}, session)
            assert sent[-1]["type"] == "permission_request_denied"
            assert sent[-1]["success"] is True

    asyncio.run(_run())


# --------------------------------------------------------------------------
# 3. Voice Conversational Guardrails & Binding Invariants
# --------------------------------------------------------------------------


def test_voice_guardrails_block_bypasses_replay_expiry_mismatch_and_gateway_outage():
    async def _run():
        svc, open_mock, orch_mock = _build_voice_service()
        with patch.dict(
            os.environ,
            {
                "VOICE_CONFIRMATION_MODE": "true",
                "VOICE_AUTO_READONLY": "true",
                "VOICE_AUTO_EXECUTE_LOCAL_APPS": "false",
            },
            clear=False,
        ):
            # A. Bare "sim" with NO pending directive MUST reject (no empty execution).
            bare_sim = await svc.confirm_result("sim", source="gemini_live")
            assert bare_sim.state == ActionState.REJECTED
            assert bare_sim.error["code"] == "NO_PENDING_DIRECTIVE"

            bare_cand = await svc.handle_candidate_result("sim", source="gemini_live")
            assert bare_cand.state == ActionState.REJECTED
            assert bare_cand.error["code"] == "NO_PENDING_DIRECTIVE"

            # B. Compound read-only smuggling MUST NOT bypass confirmation or execute.
            assert svc.is_read_only_request("pesquisa vagas de emprego") is True
            assert svc.is_read_only_request("pesquisa e apaga tudo") is False
            assert svc.is_read_only_request("procura vagas e abre o terminal") is False
            assert svc.is_read_only_request("vagas de emprego e rm -rf /") is False

            smuggled_res = await svc.handle_candidate_result(
                "pesquisa vagas e apaga tudo", source="voice"
            )
            assert smuggled_res.state == ActionState.REJECTED
            assert smuggled_res.error["code"] == "PERMISSION_BLOCKED_BY_POLICY"
            assert svc.pending_directive is None
            orch_mock.assert_not_awaited()

            # C. Unbound direct orchestration via Action Bus fails when PermissionGateway fails.
            broken_rpc = _MockRpcServer("voice")  # raises ConnectionError on any call
            with patch("workers.common.action_bus._resolve_rpc_server", return_value=broken_rpc):
                outage = await svc.handle_candidate_result("abre o Excel", source="voice")
                assert outage.state == ActionState.UNAVAILABLE
                assert outage.error["code"] == "PERMISSION_GATEWAY_UNAVAILABLE"

            # D. Bound pending directive -> mismatch rejected -> valid confirm single-use -> replay rejected.
            fake_rpc = _MockRpcServer("voice")
            dispatched: list[tuple[str, dict]] = []

            def _voice_rpc(method: str, params: dict):
                if method == "permission.evaluate":
                    return {"is_blocked_by_policy": False, "effective_risk": "LOW_RISK_MUTATION"}
                if method == "permission.create_request":
                    return {
                        "request_id": "perm-v-100",
                        "status": "WAITING_FOR_USER",
                        "operation_id": params.get("operation_id"),
                    }
                if method == "permission.approve":
                    return {"request_id": params["request_id"], "status": "APPROVED"}
                if method == "permission.deny":
                    return {"request_id": params["request_id"], "status": "DENIED"}
                if method == "action.dispatch":
                    dispatched.append((method, params))
                    return ActionResult(
                        request_id=params["request_id"],
                        action=params["action"],
                        state=ActionState.SUCCEEDED,
                        target_role="ai",
                        caller_role="voice",
                        result={"ok": True, "app_id": "excel", "label": "Excel", "details": ""},
                    ).to_dict()
                raise AssertionError(f"Unexpected method {method}")

            fake_rpc.handler = _voice_rpc
            with patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc):
                prep = await svc.handle_candidate_result("abre o Excel", source="voice")
                assert prep.state == ActionState.ACCEPTED
                op_id = prep.operation_id
                assert svc.pending_directive is not None

                # Wrong operation_id rejected without consuming pending!
                mismatch = await svc.confirm_result(
                    "confirma", source="voice", operation_id="pending-WRONG"
                )
                assert mismatch.state == ActionState.REJECTED
                assert mismatch.error["code"] == "OPERATION_MISMATCH"
                assert svc.pending_directive is not None

                # Tampered pending directive prompt rejected!
                svc.state.pending_directive["prompt"] = "abre o powershell"
                tampered = await svc.confirm_result("confirma", source="voice")
                assert tampered.state == ActionState.REJECTED
                assert tampered.error["code"] == "DIRECTIVE_MODIFIED"
                assert svc.pending_directive is None

                # Prepare fresh, confirm once, verify permission_request_id forwarded, replay rejected!
                prep2 = await svc.handle_candidate_result("abre o Excel", source="voice")
                op_id2 = prep2.operation_id
                conf_ok = await svc.confirm_result("confirma", source="voice", operation_id=op_id2)
                assert conf_ok.state == ActionState.SUCCEEDED
                assert dispatched[-1][1].get("permission_request_id") == "perm-v-100"

                replay = await svc.confirm_result("confirma", source="voice", operation_id=op_id2)
                assert replay.state == ActionState.REJECTED
                assert replay.error["code"] == "CONFIRMATION_ALREADY_USED"

                # E. Expired directive cannot be confirmed!
                prep_exp = await svc.handle_candidate_result("abre o Word", source="voice")
                assert svc.state.pending_directive is not None
                svc.state.pending_directive["expires_at"] = time.time() - 5.0
                exp_conf = await svc.confirm_result("confirma", source="voice")
                assert exp_conf.state == ActionState.REJECTED
                assert exp_conf.error["code"] == "DIRECTIVE_EXPIRED"

                # F. Cancelled directive cannot be confirmed afterwards!
                prep_can = await svc.handle_candidate_result("abre o Notepad", source="voice")
                op_can = prep_can.operation_id
                canc = await svc.cancel_result("cancela", source="voice")
                assert canc.state == ActionState.SUCCEEDED
                after_can = await svc.confirm_result("confirma", source="voice", operation_id=op_can)
                assert after_can.state == ActionState.REJECTED
                assert after_can.error["code"] == "DIRECTIVE_CANCELLED"

            open_mock.assert_not_awaited()

    asyncio.run(_run())


def test_gemini_live_protected_tools_require_gateway_grant():
    async def _run():
        sent_frames: list[dict] = []

        class _FakeWs:
            async def send(self, payload: str) -> None:
                sent_frames.append(json.loads(payload))

        svc = GeminiLiveService("dummy-key")
        svc.is_running = True
        svc.ws = _FakeWs()

        # Without RPC server, destructive command still blocked locally!
        with patch("gemini_live.GeminiLiveService.is_tool_allowed", return_value=True):
            await svc.execute_tool("execute_command", {"command": "rm -rf /"}, "call-cmd-1")
            out = sent_frames[-1]["toolResponse"]["functionResponses"][0]["response"]["output"]
            assert "bloquead" in out.lower() or "erro" in out.lower()

        # With active Reverse-RPC, write_file without approved permission_request_id blocks fail-closed!
        fake_rpc = _MockRpcServer("voice")

        def _rpc(method: str, params: dict):
            if method == "permission.evaluate":
                return {"is_blocked_by_policy": False}
            if method == "permission.create_request":
                return {"request_id": "perm-tool-wait-1", "status": "WAITING_FOR_USER"}
            raise AssertionError(f"Unexpected {method}")

        fake_rpc.handler = _rpc
        with (
            patch("gemini_live.GeminiLiveService.is_tool_allowed", return_value=True),
            patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc),
        ):
            await svc.execute_tool(
                "write_file", {"filename": "test.txt", "content": "hi"}, "call-write-1"
            )
            out2 = sent_frames[-1]["toolResponse"]["functionResponses"][0]["response"]["output"]
            assert "perm-tool-wait-1" in out2 or "aprovação" in out2.lower()

    asyncio.run(_run())


# --------------------------------------------------------------------------
# 4. Chat Conversational Guardrails & DecisionEngine Unification
# --------------------------------------------------------------------------


def test_chat_guardrails_reject_bare_sim_ambiguous_multi_pending_replay_and_shell(tmp_path):
    async def _run():
        store = MissionStateStore(str(tmp_path / "projects"))
        gw = PermissionGatewayService(storage_dir=str(tmp_path / "chat_perms"))

        # Resolver never promotes bare "sim" / "confirmo" even with rich project history.
        resolver = ChatRequestResolver()
        history = [
            {"role": "user", "content": "no projeto dina como adiciono logs?"},
            {"role": "assistant", "content": "Sugiro adicionar logging estruturado em app.js."},
        ]
        for bare in ("sim", "ok", "yes", "confirmo", "aprovo"):
            r = resolver.resolve_request(bare, history=history)
            assert r.intent == ChatIntentType.AMBIGUOUS, f"Failed for {bare}"
            assert r.requires_mission is False

        bridge = ChatMissionBridge(mission_state=store, connections=ConnectionManager())
        bridge.dependency_manager._gateway = gw

        # 1. Bare "sim" with no pending gate rejects without creating mission
        res_bare = await bridge.handle_directive("sim", session_id=1, correlation_id="c-bare")
        assert res_bare["status"] == "REJECTED"
        assert res_bare["code"] == "NO_PENDING_OPERATION"

        # 2. LOCAL_ACTION for dangerous shell refused; allowlisted Excel waits for confirmation
        res_shell = await bridge.handle_directive("abre o terminal", session_id=1, correlation_id="c-shell")
        assert res_shell["status"] == "REFUSED"

        open_mock = AsyncMock(return_value=(True, ""))
        bridge.orchestration_service = SimpleNamespace(_open_local_app=open_mock)
        wait_excel = await bridge.handle_directive("abre o Excel", session_id=1, correlation_id="c-excel")
        assert wait_excel["status"] == "WAITING_FOR_APPROVAL"
        req_excel_id = wait_excel["request_id"]
        open_mock.assert_not_awaited()

        # Mismatched ID rejected cleanly
        bad_id = await bridge.handle_directive(
            "aprovo perm-WRONG-ID", session_id=1, correlation_id="c-badid"
        )
        assert bad_id["status"] == "REJECTED"
        assert bad_id["code"] == "OPERATION_MISMATCH"
        open_mock.assert_not_awaited()

        # Multiple pending -> ambiguous bare "aprovo" blocked instead of picking [-1]
        wait_word = await bridge.handle_directive("abre o Word", session_id=1, correlation_id="c-word")
        assert wait_word["status"] == "WAITING_FOR_APPROVAL"
        req_word_id = wait_word["request_id"]

        amb = await bridge.handle_directive("aprovo", session_id=1, correlation_id="c-amb")
        assert amb["status"] == "WAITING_FOR_APPROVAL"
        assert amb["code"] == "AMBIGUOUS_CONFIRMATION"
        open_mock.assert_not_awaited()

        # Specific approval executes once; replay fails!
        ok_excel = await bridge.handle_directive(
            f"aprovo {req_excel_id}", session_id=1, correlation_id="c-ok1"
        )
        assert ok_excel["status"] == "COMPLETED"
        open_mock.assert_awaited_once()

        replay_excel = await bridge.handle_directive(
            f"aprovo {req_excel_id}", session_id=1, correlation_id="c-replay"
        )
        assert replay_excel["status"] == "REJECTED"
        assert replay_excel["code"] == "CONFIRMATION_CONSUMED"
        open_mock.assert_awaited_once()

        # Expired pending action confirmation cannot be approved
        bridge._pending_action_confirmations[req_word_id]["expires_at"] = time.time() - 5.0
        exp_word = await bridge.handle_directive("aprovo", session_id=1, correlation_id="c-exp")
        assert exp_word["status"] == "REJECTED"
        assert exp_word["code"] == "PERMISSION_EXPIRED"

        # 3. DecisionEngine enforces unified policy blocklist
        dec = DecisionEngine.evaluate("Invoke-Expression 'rm -rf /'")
        assert dec.policy == PolicyStatus.BLOCKED_POLICY
        assert dec.requires_human_approval is False

    asyncio.run(_run())
