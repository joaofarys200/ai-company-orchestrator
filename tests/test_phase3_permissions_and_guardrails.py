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


# --------------------------------------------------------------------------
# 5. Authoritative Rust PermissionGateway Delegation (Zero Dual-Path Fallback)
# --------------------------------------------------------------------------


def test_ws_handler_delegates_strictly_to_rust_without_local_python_fallback(tmp_path):
    async def _run():
        # Seed isolated local Python gateway with an existing pending request.
        local_gw = PermissionGatewayService(storage_dir=str(tmp_path / "local_ws_perms"))
        local_req = local_gw.create_request(
            tool_name="ffmpeg",
            requested_operation="extract audio",
            reason="local-only stale request",
            risk_level="LOW_RISK_MUTATION",
            required_privileges="Userland",
            affected_resources=["local.mp4"],
        )
        local_id = local_req.request_id

        sent: list[dict] = []

        async def _send(_ws, msg):
            sent.append(msg)

        mock_conn = SimpleNamespace(send=_send, broadcast=AsyncMock())
        ws_handler = PermissionGatewayWebSocketHandler(gateway=local_gw, connections=mock_conn)  # type: ignore[arg-type]
        session = WebSocketSessionState()

        fake_rpc = _MockRpcServer("mission")

        def _rust_handler(method: str, params: dict):
            if method == "permission.get_pending":
                return {"requests": [{"request_id": "perm-rust-only", "status": "WAITING_FOR_USER"}]}
            if method == "permission.approve":
                if params["request_id"] == local_id:
                    raise ReverseRpcPermissionError("PERMISSION_NOT_FOUND_IN_RUST", code=-32003)
                assert params.get("via_ui_gateway") is True
                return {"request_id": params["request_id"], "status": "APPROVED"}
            if method == "permission.deny":
                if params["request_id"] == local_id:
                    raise ReverseRpcPermissionError("PERMISSION_DENY_REJECTED", code=-32003)
                return {"request_id": params["request_id"], "status": "DENIED"}
            if method == "permission.get_status":
                if params["request_id"] == "perm-rust-nmap":
                    return {
                        "request_id": "perm-rust-nmap",
                        "tool_name": "nmap",
                        "risk_level": "HIGH_RISK_MUTATION",
                        "project_id": "proj-1",
                        "mission_id": "m-1",
                        "status": "WAITING_FOR_USER",
                    }
                raise ReverseRpcPermissionError("PERMISSION_NOT_FOUND", code=-32003)
            if method == "permission.create_request":
                return {"request_id": "perm-rust-install-1", "status": "WAITING_FOR_USER"}
            if method == "permission.evaluate":
                return {
                    "tool_name": params.get("tool_name"),
                    "is_blocked_by_policy": True,
                    "reason": "Blocked authoritatively by Rust",
                    "authoritative_owner": "rust_permission_gateway",
                }
            raise ReverseRpcError(f"Unexpected method {method}", code=-32601)

        fake_rpc.handler = _rust_handler

        with patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc):
            # 1. permission_get_pending returns ONLY Rust pending (never merges local Python gateway!)
            await ws_handler.handle_get_pending(None, {}, session)
            assert sent[-1]["type"] == "permission_pending_list"
            ids = [item["request_id"] for item in sent[-1]["data"]]
            assert ids == ["perm-rust-only"]
            assert local_id not in ids

            # 2. permission_approve for an ID present in local_gw MUST hit Rust and fail closed (never approve locally!)
            await ws_handler.handle_approve(None, {"request_id": local_id}, session)
            assert sent[-1]["type"] == "permission_request_approved"
            assert sent[-1]["success"] is False
            assert "PERMISSION_NOT_FOUND_IN_RUST" in sent[-1]["error"]
            assert local_gw.get_request(local_id).status == "WAITING_FOR_USER"

            # 3. permission_deny for an ID present in local_gw MUST hit Rust and fail closed (never deny locally!)
            await ws_handler.handle_deny(None, {"request_id": local_id}, session)
            assert sent[-1]["type"] == "permission_request_denied"
            assert sent[-1]["success"] is False
            assert local_gw.get_request(local_id).status == "WAITING_FOR_USER"

            # 4. action_confirm_response routes through Rust approve / deny
            await ws_handler.handle_action_confirm_response(
                None, {"request_id": "perm-rust-only", "decision": "APPROVE"}, session
            )
            assert sent[-1]["type"] == "permission_request_approved"
            assert sent[-1]["success"] is True

            await ws_handler.handle_action_confirm_response(
                None, {"request_id": "perm-rust-only", "decision": "DENY"}, session
            )
            assert sent[-1]["type"] == "permission_request_denied"
            assert sent[-1]["success"] is True

            # 5. permission_resolve_choice delegates strictly to Rust (never mutates local Python governor!)
            with patch("shutil.which", return_value=None):
                await ws_handler.handle_resolve_choice(
                    None, {"request_id": "perm-rust-nmap", "action": "AUTHORIZE_USE"}, session
                )
            assert sent[-1]["type"] == "permission_capability_result"
            assert sent[-1]["status"] == "INSTALLATION_REQUIRED"
            assert sent[-1]["installation_request_id"] == "perm-rust-install-1"

            await ws_handler.handle_resolve_choice(
                None, {"request_id": local_id, "action": "AUTHORIZE_USE"}, session
            )
            assert sent[-1]["type"] == "permission_capability_result"
            assert sent[-1]["status"] == "ERROR"
            assert local_gw.get_request(local_id).status == "WAITING_FOR_USER"

            # 6. permission_rollback fails closed without mutating local Python gateway
            await ws_handler.handle_rollback(None, {"request_id": local_id}, session)
            assert sent[-1]["type"] == "permission_execution_result"
            assert sent[-1]["status"] == "FAILED"

            # 7. Policy query delegates authoritatively to Rust
            pol = await ws_handler.evaluate_policy(tool_name="nmap", risk_level="HIGH_RISK_MUTATION")
            assert pol["is_blocked_by_policy"] is True
            assert pol["authoritative_owner"] == "rust_permission_gateway"

        # 8. On Rust gateway outage, handler fails closed and NEVER leaks local Python pending requests
        broken_rpc = _MockRpcServer("mission")  # raises ConnectionError on every RPC
        with patch("workers.common.action_bus._resolve_rpc_server", return_value=broken_rpc):
            await ws_handler.handle_get_pending(None, {}, session)
            assert sent[-1]["type"] == "permission_pending_list"
            assert sent[-1]["data"] == []
            assert sent[-1]["success"] is False

            with pytest.raises(PermissionBridgeUnavailableError):
                await ws_handler.evaluate_policy(tool_name="nmap", risk_level="HIGH_RISK_MUTATION")

    asyncio.run(_run())


def test_mission_orchestrator_delegates_permissions_to_rust_and_fails_closed(tmp_path, monkeypatch):
    from agents.mission_orchestrator import (
        MissionLifecycleOrchestrator,
        MissionLifecycleStatus,
        TaskExecutionResult,
    )
    from agents.task_graph import FailureCategory, TaskGraph, TaskNode, TaskStatus
    from security.permission_gateway.gateway import (
        get_permission_gateway_service,
        reset_permission_gateway_service,
    )

    monkeypatch.setenv("JARVIS_PERMISSIONS_DIR", str(tmp_path / "orch_perms"))
    reset_permission_gateway_service()

    async def _run():
        # Seed local Python gateway with an APPROVED request and a PENDING request for this mission.
        local_gw = get_permission_gateway_service()
        local_approved = local_gw.create_request(
            tool_name="mission.execute",
            requested_operation="run task",
            reason="local-only approved",
            risk_level="LOW_RISK_MUTATION",
            required_privileges="Userland",
            affected_resources=["proj_rust"],
            project_id="proj_rust",
            mission_id="m_rust_01",
        )
        local_gw.approve_request(
            local_approved.request_id,
            user="local_bypass",
            project_id="proj_rust",
            mission_id="m_rust_01",
            mock_installed_tools={"mission.execute": "ok"},
        )
        local_pending = local_gw.create_request(
            tool_name="ffmpeg",
            requested_operation="local-only pending",
            reason="stale",
            risk_level="LOW_RISK_MUTATION",
            required_privileges="Userland",
            affected_resources=["proj_rust"],
            project_id="proj_rust",
            mission_id="m_rust_01",
        )

        store = MissionStateStore(str(tmp_path / "projects"))
        os.makedirs(os.path.join(store.projects_root, "proj_rust"), exist_ok=True)
        store.create_mission("proj_rust", "Rust Perm Mission", "Verify Rust authority", mission_id="m_rust_01")

        executed_tasks: list[str] = []

        async def _executor(_proj_id: str, node: TaskNode, _ctx: dict) -> TaskExecutionResult:
            executed_tasks.append(node.task_id)
            return TaskExecutionResult(success=True, task_id=node.task_id, summary="ran")

        fake_rpc = _MockRpcServer("mission")

        def _rust_handler(method: str, params: dict):
            if method == "permission.get_pending":
                return {
                    "requests": [
                        {"request_id": "perm-rust-m1", "mission_id": "m_rust_01", "status": "WAITING_FOR_USER"},
                        {"request_id": "perm-rust-other", "mission_id": "m_other", "status": "WAITING_FOR_USER"},
                    ]
                }
            if method == "permission.create_request":
                return {
                    "request_id": "perm-rust-created-1",
                    "status": "WAITING_FOR_USER",
                    "mission_id": params.get("mission_id"),
                    "project_id": params.get("project_id"),
                }
            if method == "permission.get_status":
                rid = params["request_id"]
                if rid == local_approved.request_id:
                    raise ReverseRpcPermissionError("PERMISSION_NOT_FOUND_IN_RUST", code=-32003)
                if rid == "perm-rust-denied":
                    return {
                        "request_id": rid,
                        "status": "DENIED",
                        "project_id": "proj_rust",
                        "mission_id": "m_rust_01",
                        "bound_action": "mission.execute",
                    }
                if rid == "perm-rust-approved":
                    return {
                        "request_id": rid,
                        "status": "APPROVED",
                        "project_id": "proj_rust",
                        "mission_id": "m_rust_01",
                        "bound_action": "mission.execute",
                        "consumed": False,
                    }
            raise ReverseRpcError(f"Unexpected method {method}", code=-32601)

        fake_rpc.handler = _rust_handler

        # 1. Checkpoint snapshot reads authoritative Rust pending list (never local Python _requests!)
        orch = MissionLifecycleOrchestrator(
            project_id="proj_rust",
            mission_id="m_rust_01",
            mission_state=store,
            task_graph=TaskGraph([TaskNode(task_id="t1", title="Simple")]),
            executor_fn=_executor,
            use_swarm=False,
        )
        with patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc):
            cp = await orch.save_checkpoint_async("Rust snapshot check")
            cp_ids = [r["request_id"] for r in cp.approval_requests]
            assert cp_ids == ["perm-rust-m1"]
            assert local_pending.request_id not in cp_ids
            assert local_approved.request_id not in cp_ids

            # 2. Request creation delegates strictly to Rust PermissionGateway
            created = await orch.request_permission_authorization(
                action="mission.execute",
                resource="proj_rust",
                reason="Execute protected mission step",
            )
            assert created["request_id"] == "perm-rust-created-1"

            # 3. Local-only approved ID is REJECTED when Rust does not approve it (no local fallback!)
            ok_local, reason_local, _ = await orch.verify_permission_authorization(
                local_approved.request_id, expected_action="mission.execute"
            )
            assert ok_local is False
            assert "PERMISSION_DENIED" in reason_local

            # 4. Protected TaskNode carrying local-only approved ID fails closed without executing executor_fn!
            blocked_node = TaskNode(
                task_id="t_blocked",
                title="Protected step",
                metadata={
                    "requires_permission": True,
                    "permission_request_id": local_approved.request_id,
                    "permission_action": "mission.execute",
                },
            )
            orch_blocked = MissionLifecycleOrchestrator(
                project_id="proj_rust",
                mission_id="m_rust_01",
                mission_state=store,
                task_graph=TaskGraph([blocked_node]),
                executor_fn=_executor,
                use_swarm=False,
            )
            status_blocked = await orch_blocked.run()
            assert status_blocked == MissionLifecycleStatus.FAILED
            assert blocked_node.status == TaskStatus.FAILED
            assert blocked_node.failure_info is not None
            assert blocked_node.failure_info.category == FailureCategory.POLICY_BLOCK
            assert "t_blocked" not in executed_tasks

            # 5. Protected TaskNode carrying Rust-approved ID executes cleanly
            ok_node = TaskNode(
                task_id="t_allowed",
                title="Authorized step",
                metadata={
                    "requires_permission": True,
                    "permission_request_id": "perm-rust-approved",
                    "permission_action": "mission.execute",
                },
            )
            orch_ok = MissionLifecycleOrchestrator(
                project_id="proj_rust",
                mission_id="m_rust_01",
                mission_state=store,
                task_graph=TaskGraph([ok_node]),
                executor_fn=_executor,
                use_swarm=False,
            )
            status_ok = await orch_ok.run()
            assert status_ok == MissionLifecycleStatus.COMPLETED
            assert "t_allowed" in executed_tasks

        # 6. On Rust outage: checkpoint snapshot fails closed to [] (no local leak),
        #    verify fails closed, and request_permission_authorization raises UnavailableError!
        broken_rpc = _MockRpcServer("mission")
        with patch("workers.common.action_bus._resolve_rpc_server", return_value=broken_rpc):
            cp_outage = await orch.save_checkpoint_async("Outage snapshot")
            assert cp_outage.approval_requests == []

            ok_outage, reason_outage, _ = await orch.verify_permission_authorization(
                local_approved.request_id
            )
            assert ok_outage is False
            assert "PERMISSION_GATEWAY_UNAVAILABLE" in reason_outage

            with pytest.raises(PermissionBridgeUnavailableError):
                await orch.request_permission_authorization(action="mission.execute", resource="proj_rust")

    try:
        asyncio.run(_run())
    finally:
        reset_permission_gateway_service()


def test_project_builder_delegates_dependency_authorization_to_rust_and_fails_closed(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from agents.orchestrator.project_builder import build_project
    from security.permission_gateway.dependency_governance import reset_dependency_governor
    from security.permission_gateway.gateway import (
        get_permission_gateway_service,
        reset_permission_gateway_service,
    )

    monkeypatch.setenv("JARVIS_PERMISSIONS_DIR", str(tmp_path / "pb_perms"))
    reset_permission_gateway_service()
    reset_dependency_governor()

    def _make_mock_plan():
        mock_plan = MagicMock()
        mock_plan.project_name = "network_monitor_rust"
        mock_plan.files = []
        mock_plan.components = []
        mock_plan.entrypoints = []
        mock_plan.dependencies = ["nmap"]
        return mock_plan

    async def _run():
        # 1. With Rust RPC available: creates request in Rust (ZERO local Python gateway mutations)
        fake_rpc = _MockRpcServer("ai")

        def _allow_hitl_rpc(method: str, params: dict):
            if method == "permission.evaluate":
                return {
                    "tool_name": params.get("tool_name"),
                    "effective_risk": "HIGH_RISK_MUTATION",
                    "is_blocked_by_policy": False,
                    "is_eligible_for_human_approval": True,
                    "is_auto_permitted": False,
                    "initial_status": "WAITING_FOR_USER",
                }
            if method == "permission.create_request":
                assert params.get("tool_name", "").lower() == "nmap"
                return {
                    "request_id": "perm-rust-nmap-42",
                    "status": "WAITING_FOR_USER",
                }
            raise ReverseRpcError(f"Unexpected method {method}", code=-32601)

        fake_rpc.handler = _allow_hitl_rpc
        with (
            patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc),
            patch("agents.orchestrator.project_builder.get_valid_project_plan", return_value=_make_mock_plan()),
            patch("shutil.which", return_value=None),
        ):
            res_wait = await build_project(
                "Cria um app com scanner nmap para a rede",
                plan_requester=MagicMock(),
                project_id="proj_net_rust",
                mission_id="m_net_rust",
            )
            assert res_wait.status == "AWAITING_HUMAN_APPROVAL"
            assert res_wait.permission_request_id == "perm-rust-nmap-42"
            assert res_wait.technical_success is False
            assert res_wait.files_created == []
            assert get_permission_gateway_service().get_pending_requests() == []

        # 2. On Rust policy denial: fails closed BLOCKED_BY_POLICY without local fallback
        deny_rpc = _MockRpcServer("ai")

        def _deny_rpc(method: str, _params: dict):
            if method == "permission.evaluate":
                return {
                    "is_blocked_by_policy": True,
                    "initial_status": "BLOCKED_BY_POLICY",
                    "reason": "Ferramenta bloqueada pela política Rust.",
                }
            raise AssertionError(f"Should not call {method} after policy block")

        deny_rpc.handler = _deny_rpc
        with (
            patch("workers.common.action_bus._resolve_rpc_server", return_value=deny_rpc),
            patch("agents.orchestrator.project_builder.get_valid_project_plan", return_value=_make_mock_plan()),
            patch("shutil.which", return_value=None),
        ):
            res_blk = await build_project(
                "Cria um app com scanner nmap para a rede",
                plan_requester=MagicMock(),
                project_id="proj_net_rust",
                mission_id="m_net_rust",
            )
            assert res_blk.status == "BLOCKED_BY_POLICY"
            assert res_blk.error_category == "PERMISSION_BLOCKED_BY_POLICY"
            assert res_blk.technical_success is False
            assert res_blk.files_created == []

        # 3. On Rust gateway unavailability: fails closed PERMISSION_GATEWAY_UNAVAILABLE
        broken_rpc = _MockRpcServer("ai")
        with (
            patch("workers.common.action_bus._resolve_rpc_server", return_value=broken_rpc),
            patch("agents.orchestrator.project_builder.get_valid_project_plan", return_value=_make_mock_plan()),
            patch("shutil.which", return_value=None),
        ):
            res_unavail = await build_project(
                "Cria um app com scanner nmap para a rede",
                plan_requester=MagicMock(),
                project_id="proj_net_rust",
                mission_id="m_net_rust",
            )
            assert res_unavail.status == "PERMISSION_GATEWAY_UNAVAILABLE"
            assert res_unavail.error_category == "PERMISSION_GATEWAY_UNAVAILABLE"
            assert res_unavail.technical_success is False
            assert res_unavail.files_created == []

        # 4. Local-only approved request ID CANNOT bypass Rust verification!
        local_gw = get_permission_gateway_service()
        local_req = local_gw.create_request(
            tool_name="Nmap",
            requested_operation="scan",
            reason="local-only approval",
            risk_level="HIGH_RISK_MUTATION",
            required_privileges="Administrator",
            affected_resources=["proj_net_rust"],
            project_id="proj_net_rust",
            mission_id="m_net_rust",
        )
        local_gw.approve_request(
            local_req.request_id,
            user="local_user",
            project_id="proj_net_rust",
            mission_id="m_net_rust",
            mock_installed_tools={"nmap": "nmap.exe"},
            mock_is_admin=True,
        )

        verify_deny_rpc = _MockRpcServer("ai")

        def _verify_deny(method: str, params: dict):
            if method == "permission.evaluate":
                return {
                    "is_blocked_by_policy": False,
                    "is_eligible_for_human_approval": True,
                    "is_auto_permitted": False,
                }
            if method == "permission.get_status":
                raise ReverseRpcPermissionError("PERMISSION_NOT_FOUND", code=-32003)
            raise AssertionError(f"Unexpected {method}")

        verify_deny_rpc.handler = _verify_deny
        with (
            patch("workers.common.action_bus._resolve_rpc_server", return_value=verify_deny_rpc),
            patch("agents.orchestrator.project_builder.get_valid_project_plan", return_value=_make_mock_plan()),
            patch("shutil.which", return_value=None),
        ):
            res_denied = await build_project(
                "Cria um app com scanner nmap para a rede",
                plan_requester=MagicMock(),
                project_id="proj_net_rust",
                mission_id="m_net_rust",
                permission_request_id=local_req.request_id,
            )
            assert res_denied.status == "PERMISSION_DENIED"
            assert res_denied.technical_success is False
            assert res_denied.files_created == []

    try:
        asyncio.run(_run())
    finally:
        reset_permission_gateway_service()
        reset_dependency_governor()


def test_voice_runtime_fails_closed_when_rust_rejects_or_lacks_bound_request_id():
    async def _run():
        svc, open_mock, orch_mock = _build_voice_service()

        fake_rpc = _MockRpcServer("voice")

        def _voice_strict_rpc(method: str, params: dict):
            if method == "permission.evaluate":
                return {"is_blocked_by_policy": False, "effective_risk": "LOW_RISK_MUTATION"}
            if method == "permission.create_request":
                # Rust disagrees with read-only claim and returns WAITING_FOR_USER
                return {"request_id": "perm-rust-ro-upgraded", "status": "WAITING_FOR_USER"}
            raise AssertionError(f"Should not dispatch unapproved call: {method}")

        fake_rpc.handler = _voice_strict_rpc

        with patch("workers.common.action_bus._resolve_rpc_server", return_value=fake_rpc):
            # 1. Pending directive without permission_request_id MUST fail closed when Rust bridge is active
            svc.state.pending_directive = {
                "prompt": "abre o Excel",
                "source": "voice",
                "created_at": time.time(),
                "expires_at": time.time() + 300.0,
                "operation_id": "pending-missing-perm",
                "confirmation_id": "conf-missing-perm",
                "permission_request_id": None,
                "action": "app.open_local",
                "resource": "excel",
                "consumed": False,
            }
            res_missing = await svc.confirm_result("confirma", source="voice")
            assert res_missing.state == ActionState.REJECTED
            assert res_missing.error["code"] == "PERMISSION_REQUIRED"
            open_mock.assert_not_awaited()

            # 2. Read-only claim upgraded by Rust to WAITING_FOR_USER MUST NOT auto-dispatch via ActionBus
            res_ro_upgraded = await svc.start_orchestration_result(
                "pesquisa vagas de emprego",
                read_only_verified=True,
            )
            assert res_ro_upgraded.state == ActionState.REJECTED
            assert res_ro_upgraded.error["code"] == "PERMISSION_REQUIRED"
            orch_mock.assert_not_awaited()

    asyncio.run(_run())
