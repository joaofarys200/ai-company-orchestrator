"""
JARVIS OS — Permission Gateway WebSocket Handler
Handles real-time Just-in-Time permission requests, user decisions,
and capability verification events over WebSocket / IPC.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from backend.websocket.context import WebSocketSessionState
from backend.websocket.contracts import MessageHandler
from backend.websocket.gateway import ConnectionManager
from backend.websocket.handlers import bind_handler_methods
from security.permission_gateway.capability_checker import CapabilityChecker
from security.permission_gateway.models import CapabilityStatus
from workers.common.permission_client import PermissionBridgeClient

if TYPE_CHECKING:
    from security.permission_gateway.gateway import PermissionGatewayService

logger = logging.getLogger("permissions.websocket")

PERMISSION_HANDLERS = {
    "action_confirm_response": "handle_action_confirm_response",
    "action_get_operations": "handle_action_get_operations",
    "action_cancel": "handle_action_cancel",
    "permission_get_pending": "handle_get_pending",
    "permission_approve": "handle_approve",
    "permission_deny": "handle_deny",
    "permission_rollback": "handle_rollback",
    "permission_resolve_choice": "handle_resolve_choice",
}


class PermissionGatewayWebSocketHandler:
    """Handler de WebSocket e IPC para o Human-in-the-Loop Permission Gateway.

    Quando `PermissionBridgeClient.is_available()` é True (runtime Tauri/Rust),
    TODAS as leituras, aprovações, recusas, escolhas e consultas de política
    delegam exclusivamente no `PermissionGateway` autoritativo em Rust
    (fail-closed), sem ler nem mutar o gateway Python local.
    O gateway Python local existe apenas como fallback estritamente guardado
    para testes unitários standalone quando Reverse-RPC não está ativa.
    """

    def __init__(
        self,
        gateway: PermissionGatewayService | None = None,
        connections: ConnectionManager | None = None,
    ) -> None:
        self._local_gateway: PermissionGatewayService | None = gateway
        self.connections = connections
        self._broadcast_registered = False

        if not PermissionBridgeClient.is_available():
            local_gw = self._get_local_gateway()
            if self.connections and local_gw is not None and hasattr(local_gw, "register_broadcast_callback"):
                local_gw.register_broadcast_callback(self._on_gateway_event)
                self._broadcast_registered = True

    @property
    def gateway(self) -> PermissionGatewayService | None:
        """Retorna o gateway Python local apenas em modo standalone (ou se injetado)."""
        if self._local_gateway is not None:
            return self._local_gateway
        if PermissionBridgeClient.is_available():
            return None
        return self._get_local_gateway()

    def _get_local_gateway(self) -> PermissionGatewayService:
        """Fallback local estritamente restrito a testes standalone sem Reverse-RPC."""
        if self._local_gateway is None:
            from security.permission_gateway.gateway import get_permission_gateway_service

            self._local_gateway = get_permission_gateway_service()
            if (
                self.connections
                and not self._broadcast_registered
                and hasattr(self._local_gateway, "register_broadcast_callback")
            ):
                self._local_gateway.register_broadcast_callback(self._on_gateway_event)
                self._broadcast_registered = True
        return self._local_gateway

    def _on_gateway_event(self, event_type: str, payload: dict[str, Any]) -> None:
        # Nunca emitir eventos do gateway Python local enquanto o PermissionGateway Rust estiver ativo.
        if not self.connections or PermissionBridgeClient.is_available():
            return
        msg = {"type": event_type, **payload}
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(self.connections.broadcast(msg))
        except Exception as e:
            logger.debug(f"Não foi possível agendar broadcast de {event_type}: {e}")

    def routes(self) -> dict[str, MessageHandler]:
        return bind_handler_methods(self, PERMISSION_HANDLERS)

    async def evaluate_policy(
        self,
        *,
        tool_name: str,
        requested_operation: str = "",
        risk_level: str = "LOW_RISK_MUTATION",
        action: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Consulta política de permissões: autoritativa via Rust quando disponível; fallback local apenas em standalone."""
        if PermissionBridgeClient.is_available():
            return await PermissionBridgeClient.evaluate_policy(
                tool_name=tool_name,
                requested_operation=requested_operation,
                risk_level=risk_level,
                action=action,
                params=params,
            )

        from security.permission_gateway.policy_engine import PermissionPolicyEngine

        decision = PermissionPolicyEngine.evaluate_action(
            action or tool_name,
            params,
            claimed_risk=risk_level,
        )
        return {
            **decision.to_dict(),
            "tool_name": tool_name,
            "action": action or tool_name,
            "requires_human_approval": decision.requires_human_approval,
            "authoritative_owner": "python_standalone_fallback",
        }

    async def handle_get_pending(
        self,
        websocket: Any,
        _message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        if PermissionBridgeClient.is_available():
            try:
                rust_pending = await PermissionBridgeClient.get_pending()
                if self.connections:
                    await self.connections.send(
                        websocket,
                        {
                            "type": "permission_pending_list",
                            "data": list(rust_pending),
                            "authoritative_owner": "rust_permission_gateway",
                        },
                    )
            except Exception as err:
                logger.warning(f"Falha ao consultar pendentes no PermissionGateway Rust (fail-closed): {err}")
                if self.connections:
                    await self.connections.send(
                        websocket,
                        {
                            "type": "permission_pending_list",
                            "data": [],
                            "success": False,
                            "error": str(err),
                            "authoritative_owner": "rust_permission_gateway",
                        },
                    )
            return

        pending = [r.to_dict() for r in self._get_local_gateway().get_pending_requests()]
        if self.connections:
            await self.connections.send(
                websocket,
                {
                    "type": "permission_pending_list",
                    "data": pending,
                },
            )

    async def handle_approve(
        self,
        websocket: Any,
        message: dict,
        session: WebSocketSessionState,
    ) -> None:
        request_id = str(message.get("request_id", "")).strip()
        user = str(message.get("user") or getattr(session, "user_id", None) or "human_operator").strip()
        session_id = str(message.get("session_id") or getattr(session, "session_id", None) or "web_session").strip()
        project_id = message.get("project_id") or getattr(session, "selected_project_id", None)
        mission_id = message.get("mission_id")
        raw_decision = str(message.get("decision") or "allow_once").strip().lower()
        decision = "allow_always" if raw_decision in {"allow_always", "always"} else "allow_once"
        expected_action = str(message.get("expected_action") or "").strip() or None
        expected_operation_id = str(message.get("expected_operation_id") or "").strip() or None
        user_confirmation = (
            str(message.get("user_confirmation"))
            if message.get("user_confirmation") is not None
            else None
        )

        if not request_id:
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_request_approved",
                        "request_id": "",
                        "success": False,
                        "error": "request_id em falta para aprovação.",
                    },
                )
            return

        if PermissionBridgeClient.is_available():
            try:
                rec_dict = await PermissionBridgeClient.approve_request(
                    request_id,
                    user=user,
                    decision=decision,
                    project_id=project_id,
                    mission_id=mission_id,
                    expected_action=expected_action,
                    expected_operation_id=expected_operation_id,
                    user_confirmation=user_confirmation,
                    via_ui_gateway=True,
                )
                if self.connections:
                    await self.connections.send(
                        websocket,
                        {
                            "type": "permission_request_approved",
                            "request": rec_dict,
                            "request_id": request_id,
                            "success": True,
                            "authoritative_owner": "rust_permission_gateway",
                        },
                    )
            except Exception as err:
                logger.warning(f"Rejeição Rust ao aprovar '{request_id}' (fail-closed): {err}")
                if self.connections:
                    await self.connections.send(
                        websocket,
                        {
                            "type": "permission_request_approved",
                            "request_id": request_id,
                            "success": False,
                            "error": str(err),
                            "authoritative_owner": "rust_permission_gateway",
                        },
                    )
            return

        from security.permission_gateway.gateway import (
            CrossProjectApprovalError,
            InvalidApprovalStateError,
            PermissionBlockedByPolicyError,
            PermissionExpiredError,
            PermissionNotFoundError,
        )

        try:
            req = self._get_local_gateway().approve_request(
                request_id=request_id,
                user=user,
                session_id=session_id,
                project_id=project_id,
                mission_id=mission_id,
            )
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_request_approved",
                        "request": req.to_dict(),
                        "success": True,
                    },
                )
        except (
            PermissionNotFoundError,
            PermissionExpiredError,
            PermissionBlockedByPolicyError,
            CrossProjectApprovalError,
            InvalidApprovalStateError,
        ) as err:
            logger.warning(f"Rejeição ao aprovar pedido '{request_id}': {err}")
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_request_approved",
                        "request_id": request_id,
                        "success": False,
                        "error": str(err),
                    },
                )

    async def handle_deny(
        self,
        websocket: Any,
        message: dict,
        session: WebSocketSessionState,
    ) -> None:
        request_id = str(message.get("request_id", "")).strip()
        reason = str(message.get("reason", "Recusado pelo utilizador")).strip()
        user = str(message.get("user") or getattr(session, "user_id", None) or "human_operator").strip()
        session_id = str(message.get("session_id") or getattr(session, "session_id", None) or "web_session").strip()
        project_id = message.get("project_id") or getattr(session, "selected_project_id", None)
        mission_id = message.get("mission_id")

        if not request_id:
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_request_denied",
                        "request_id": "",
                        "success": False,
                        "error": "request_id em falta para recusa.",
                    },
                )
            return

        if PermissionBridgeClient.is_available():
            try:
                rec_dict = await PermissionBridgeClient.deny_request(
                    request_id,
                    user=user,
                    reason=reason,
                    project_id=project_id,
                    mission_id=mission_id,
                )
                if self.connections:
                    await self.connections.send(
                        websocket,
                        {
                            "type": "permission_request_denied",
                            "request": rec_dict,
                            "request_id": request_id,
                            "success": True,
                            "authoritative_owner": "rust_permission_gateway",
                        },
                    )
            except Exception as err:
                logger.warning(f"Erro Rust ao rejeitar '{request_id}' (fail-closed): {err}")
                if self.connections:
                    await self.connections.send(
                        websocket,
                        {
                            "type": "permission_request_denied",
                            "request_id": request_id,
                            "success": False,
                            "error": str(err),
                            "authoritative_owner": "rust_permission_gateway",
                        },
                    )
            return

        try:
            req = self._get_local_gateway().deny_request(
                request_id=request_id,
                user=user,
                session_id=session_id,
                reason=reason,
                project_id=project_id,
                mission_id=mission_id,
            )
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_request_denied",
                        "request": req.to_dict(),
                        "success": True,
                    },
                )
        except Exception as err:
            logger.warning(f"Erro ao rejeitar pedido '{request_id}': {err}")
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_request_denied",
                        "request_id": request_id,
                        "success": False,
                        "error": str(err),
                    },
                )

    async def handle_action_confirm_response(
        self,
        websocket: Any,
        message: dict,
        session: WebSocketSessionState,
    ) -> None:
        decision = str(message.get("decision", "")).strip().upper()
        if decision in {
            "APPROVE",
            "APPROVED",
            "USER_APPROVED",
            "CONFIRM",
            "AUTHORIZED",
            "ALLOW_ONCE",
            "ALLOW_ALWAYS",
        }:
            forwarded = dict(message)
            forwarded["decision"] = "allow_always" if decision == "ALLOW_ALWAYS" else "allow_once"
            await self.handle_approve(websocket, forwarded, session)
        else:
            await self.handle_deny(websocket, message, session)

    async def handle_rollback(
        self,
        websocket: Any,
        message: dict,
        session: WebSocketSessionState,
    ) -> None:
        request_id = str(message.get("request_id", "")).strip()
        user = str(message.get("user") or getattr(session, "user_id", None) or "human_operator").strip()

        if PermissionBridgeClient.is_available():
            logger.warning(
                f"Rollback de permissão '{request_id}' recusado em modo Rust (sem mutação local isolada)."
            )
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_execution_result",
                        "request_id": request_id,
                        "status": "FAILED",
                        "error": (
                            "Rollback direto de permissões requer suporte nativo no PermissionGateway Rust "
                            "(fail-closed sem fallback local Python)."
                        ),
                        "authoritative_owner": "rust_permission_gateway",
                    },
                )
            return

        try:
            rec = self._get_local_gateway().rollback_request(request_id=request_id, user=user)
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_execution_result",
                        "request_id": request_id,
                        "rollback": rec.to_dict(),
                        "status": "ROLLED_BACK",
                    },
                )
        except Exception as err:
            logger.warning(f"Erro ao reverter '{request_id}': {err}")
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_execution_result",
                        "request_id": request_id,
                        "status": "FAILED",
                        "error": str(err),
                    },
                )

    async def handle_action_get_operations(
        self,
        websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        if not self.connections:
            return
        payload: dict[str, Any] = {
            "type": "action_operations_list",
            "operations": [],
        }
        if isinstance(message.get("request_id"), str):
            payload["request_id"] = message["request_id"]
        await self.connections.send(websocket, payload)

    async def handle_action_cancel(
        self,
        websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        if not self.connections:
            return
        op_id = str(message.get("operation_id") or "").strip()
        payload: dict[str, Any] = {
            "type": "action_cancel_result",
            "success": False,
            "operation_id": op_id or None,
            "error": "Cancelamento direto de operações do ActionBus requer o runtime nativo Rust.",
        }
        if isinstance(message.get("request_id"), str):
            payload["request_id"] = message["request_id"]
        await self.connections.send(websocket, payload)

    async def handle_resolve_choice(
        self,
        websocket: Any,
        message: dict,
        session: WebSocketSessionState,
    ) -> None:
        request_id = str(message.get("request_id", "")).strip()
        action = str(message.get("action", "")).strip()
        user = str(message.get("user") or getattr(session, "user_id", None) or "human_operator").strip()
        project_id = message.get("project_id") or getattr(session, "selected_project_id", None)
        mission_id = message.get("mission_id")

        if PermissionBridgeClient.is_available():
            try:
                result = await self._resolve_choice_via_rust(
                    request_id=request_id,
                    action=action,
                    user=user,
                    project_id=project_id,
                    mission_id=mission_id,
                )
                if self.connections:
                    await self.connections.send(
                        websocket,
                        {
                            "type": "permission_capability_result",
                            "request_id": request_id,
                            "authoritative_owner": "rust_permission_gateway",
                            **result,
                        },
                    )
            except Exception as err:
                logger.warning(
                    f"Erro Rust ao resolver decisão '{action}' para pedido '{request_id}' (fail-closed): {err}"
                )
                if self.connections:
                    await self.connections.send(
                        websocket,
                        {
                            "type": "permission_capability_result",
                            "request_id": request_id,
                            "status": "ERROR",
                            "error": str(err),
                            "authoritative_owner": "rust_permission_gateway",
                        },
                    )
            return

        from security.permission_gateway.dependency_governance import get_dependency_governor

        governor = get_dependency_governor()
        try:
            result = governor.resolve_user_decision(request_id, action, user_id=user)
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_capability_result",
                        "request_id": request_id,
                        **result,
                    },
                )
        except Exception as err:
            logger.warning(f"Erro ao resolver decisão '{action}' para pedido '{request_id}': {err}")
            if self.connections:
                await self.connections.send(
                    websocket,
                    {
                        "type": "permission_capability_result",
                        "request_id": request_id,
                        "status": "ERROR",
                        "error": str(err),
                    },
                )

    async def _resolve_choice_via_rust(
        self,
        *,
        request_id: str,
        action: str,
        user: str,
        project_id: str | None,
        mission_id: str | None,
    ) -> dict[str, Any]:
        """Resolve decisões de dependência exclusivamente via PermissionGateway Rust (sem estado local)."""
        if not request_id:
            raise ValueError("request_id em falta para resolução de escolha.")
        action_norm = action.upper().strip()
        if not action_norm:
            raise ValueError("action em falta para resolução de escolha.")

        req_rec = await PermissionBridgeClient.get_status(request_id)
        tool_name = str(req_rec.get("tool_name") or "").strip()
        risk_level = str(req_rec.get("risk_level") or "HIGH_RISK_MUTATION").strip()
        eff_project_id = project_id or req_rec.get("project_id")
        eff_mission_id = mission_id or req_rec.get("mission_id")
        required_privs = "Administrador" if tool_name.lower() == "nmap" else "Userland"

        if action_norm in {"CANCEL", "CANCELAR", "DENY", "RECUSAR"}:
            await PermissionBridgeClient.deny_request(
                request_id,
                user=user,
                reason="Operação cancelada pelo utilizador.",
                project_id=eff_project_id,
                mission_id=eff_mission_id,
            )
            return {
                "request_id": request_id,
                "status": "DENIED",
                "message": "Operação cancelada pelo utilizador.",
            }

        if action_norm in {"USE_LIMITED_FALLBACK", "USAR_ALTERNATIVA_LIMITADA"}:
            # Fail-closed: nunca aprovar nem fazer downgrade silencioso de capacidade obrigatória.
            return {
                "request_id": request_id,
                "status": "BLOCKED_REQUIRED_CAPABILITY",
                "allowed": False,
                "warning": "A alternativa não cumpre todos os requisitos.",
                "message": (
                    "Alternativa limitada recusada em modo fail-closed porque não satisfaz "
                    "a totalidade dos critérios de aceitação."
                ),
            }

        if action_norm in {"AUTHORIZE_USE", "APPROVE", "AUTORIZAR"}:
            approved_rec = await PermissionBridgeClient.approve_request(
                request_id,
                user=user,
                project_id=eff_project_id,
                mission_id=eff_mission_id,
                via_ui_gateway=True,
            )
            if not tool_name:
                return {
                    "request_id": request_id,
                    "status": str(approved_rec.get("status") or "APPROVED"),
                    "message": "Pedido aprovado pelo PermissionGateway Rust.",
                }
            cap_status, cap_details = CapabilityChecker.check_capability(
                tool_name,
                required_privileges=required_privs,
            )
            if cap_status == CapabilityStatus.AVAILABLE:
                return {
                    "request_id": request_id,
                    "status": "EXECUTION_READY",
                    "capability": "AVAILABLE",
                    "message": f"Ferramenta {tool_name} aprovada e disponível para execução.",
                }
            if cap_status == CapabilityStatus.INSTALLATION_REQUIRED:
                inst_rec = await PermissionBridgeClient.create_request(
                    action=tool_name,
                    tool_name=tool_name,
                    resource=f"install:{tool_name}",
                    reason=f"Binário {tool_name} ausente no sistema anfitrião. Instalação necessária (parent={request_id}).",
                    risk_level=risk_level,
                    affected_resources=["system:binaries", str(eff_project_id or "system")],
                    project_id=eff_project_id,
                    mission_id=eff_mission_id,
                    params=None,
                )
                return {
                    "request_id": request_id,
                    "installation_request_id": str(inst_rec.get("request_id") or ""),
                    "status": "INSTALLATION_REQUIRED",
                    "capability": "INSTALLATION_REQUIRED",
                    "message": f"Ferramenta {tool_name} aprovada, mas não instalada. Requer autorização de instalação.",
                }
            if cap_status == CapabilityStatus.ADMIN_PRIVILEGE_REQUIRED:
                return {
                    "request_id": request_id,
                    "status": "ADMIN_PRIVILEGE_REQUIRED",
                    "capability": "ADMIN_PRIVILEGE_REQUIRED",
                    "message": "É necessária autorização administrativa do Windows para esta capacidade.",
                }
            return {
                "request_id": request_id,
                "status": str(approved_rec.get("status") or "APPROVED"),
                "capability": cap_status.value,
                "message": str(cap_details.get("message") or ""),
            }

        if action_norm in {"AUTHORIZE_INSTALLATION", "AUTORIZAR_INSTALACAO"}:
            await PermissionBridgeClient.approve_request(
                request_id,
                user=user,
                project_id=eff_project_id,
                mission_id=eff_mission_id,
                via_ui_gateway=True,
            )
            if tool_name:
                cap_status, _ = CapabilityChecker.check_capability(
                    tool_name,
                    required_privileges=required_privs,
                )
                if cap_status == CapabilityStatus.ADMIN_PRIVILEGE_REQUIRED:
                    return {
                        "request_id": request_id,
                        "status": "ADMIN_PRIVILEGE_REQUIRED",
                        "message": (
                            "É necessária autorização administrativa do Windows. "
                            "Não é possível elevar privilégios automaticamente."
                        ),
                    }
            return {
                "request_id": request_id,
                "status": "INSTALLATION_AUTHORIZED",
                "message": f"Instalação de {tool_name or request_id} autorizada pelo utilizador.",
            }

        raise ValueError(f"Ação desconhecida: {action}")
