"""Phase 3 Unified Reverse-RPC Permission Bridge Client.

Bridges supervised Python workers (`voice`, `ai`, `study`, `mission`, `knowledge`)
to the authoritative Rust `PermissionGateway` over existing stdio Reverse-RPC (`permission.*`).
Fails closed whenever the gateway is unavailable, unreachable, or returns invalid data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from workers.common import action_bus as _action_bus


class PermissionBridgeUnavailableError(RuntimeError):
    """Raised when the authoritative Rust PermissionGateway is unavailable."""


class PermissionBridgeDeniedError(PermissionError):
    """Raised when the authoritative Rust PermissionGateway denies or blocks an operation."""

    def __init__(self, message: str, *, code: str = "PERMISSION_DENIED", data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


@dataclass(slots=True)
class UnifiedAuthorizationDecision:
    """Canonical authorization decision returned by Rust/Python unified gateway."""

    allowed: bool
    status: str
    risk_level: str
    reason: str
    requires_human_approval: bool = False
    is_blocked_by_policy: bool = False
    request_id: str | None = None
    operation_id: str | None = None
    bound_action: str | None = None
    caller_role: str | None = None
    code: str = "OK"
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "status": self.status,
            "risk_level": self.risk_level,
            "reason": self.reason,
            "requires_human_approval": self.requires_human_approval,
            "is_blocked_by_policy": self.is_blocked_by_policy,
            "request_id": self.request_id,
            "operation_id": self.operation_id,
            "bound_action": self.bound_action,
            "caller_role": self.caller_role,
            "code": self.code,
            "details": dict(self.details),
        }


def _map_rpc_error(exc: BaseException, fallback_code: str = "PERMISSION_GATEWAY_ERROR") -> BaseException:
    code = getattr(exc, "code", None)
    msg = str(exc) or exc.__class__.__name__
    if isinstance(exc, (ConnectionError, BrokenPipeError, TimeoutError)):
        return PermissionBridgeUnavailableError(msg)
    if code in (-32003, -32602) or isinstance(exc, PermissionError):
        return PermissionBridgeDeniedError(
            msg,
            code=f"RPC_{code}" if code is not None else fallback_code,
            data=getattr(exc, "data", None),
        )
    if code == -32601:
        return PermissionBridgeUnavailableError(msg)
    return PermissionBridgeDeniedError(
        msg,
        code=f"RPC_{code}" if code is not None else fallback_code,
        data=getattr(exc, "data", None),
    )


class PermissionBridgeClient:
    """Strict fail-closed client to Rust `PermissionGateway` via worker stdio Reverse-RPC."""

    @staticmethod
    def is_available(rpc_server: Any | None = None) -> bool:
        return _action_bus._resolve_rpc_server(rpc_server) is not None

    @staticmethod
    async def evaluate_policy(
        *,
        tool_name: str,
        requested_operation: str = "",
        risk_level: str = "LOW_RISK_MUTATION",
        action: str | None = None,
        params: dict[str, Any] | None = None,
        timeout_ms: int = 10_000,
        rpc_server: Any | None = None,
    ) -> dict[str, Any]:
        server = _action_bus._resolve_rpc_server(rpc_server)
        if server is None:
            raise PermissionBridgeUnavailableError(
                "PermissionGateway Rust indisponível neste processo (sem Reverse-RPC ativa)."
            )
        payload: dict[str, Any] = {
            "tool_name": tool_name,
            "requested_operation": requested_operation,
            "risk_level": risk_level,
        }
        if action:
            payload["action"] = action
        if params is not None:
            payload["params"] = dict(params)
        try:
            raw = await server.send_reverse_request(
                "permission.evaluate",
                payload,
                timeout_ms=timeout_ms,
            )
        except BaseException as exc:
            raise _map_rpc_error(exc) from exc
        if not isinstance(raw, dict):
            raise PermissionBridgeUnavailableError(
                "Resposta inválida de permission.evaluate (objeto JSON esperado)."
            )
        return raw

    @staticmethod
    async def create_request(
        *,
        action: str,
        resource: str = "",
        reason: str = "",
        risk_level: str = "LOW_RISK_MUTATION",
        tool_name: str | None = None,
        affected_resources: list[str] | None = None,
        project_id: str | None = None,
        mission_id: str | None = None,
        operation_id: str | None = None,
        confirmation_id: str | None = None,
        params: dict[str, Any] | None = None,
        ttl_seconds: float | None = None,
        timeout_ms: int = 10_000,
        rpc_server: Any | None = None,
    ) -> dict[str, Any]:
        server = _action_bus._resolve_rpc_server(rpc_server)
        if server is None:
            raise PermissionBridgeUnavailableError(
                "PermissionGateway Rust indisponível para criar pedido de autorização."
            )
        payload: dict[str, Any] = {
            "action": action,
            "tool_name": tool_name or action,
            "resource": resource,
            "reason": reason,
            "risk_level": risk_level,
            "affected_resources": list(affected_resources or ([resource] if resource else [])),
        }
        if project_id:
            payload["project_id"] = project_id
        if mission_id:
            payload["mission_id"] = mission_id
        if operation_id:
            payload["operation_id"] = operation_id
        if confirmation_id:
            payload["confirmation_id"] = confirmation_id
        if params is not None:
            payload["params"] = dict(params)
        if ttl_seconds is not None:
            payload["ttl_seconds"] = float(ttl_seconds)

        try:
            raw = await server.send_reverse_request(
                "permission.create_request",
                payload,
                timeout_ms=timeout_ms,
            )
        except BaseException as exc:
            raise _map_rpc_error(exc) from exc
        if not isinstance(raw, dict) or not raw.get("request_id"):
            raise PermissionBridgeUnavailableError(
                "Resposta inválida de permission.create_request (request_id em falta)."
            )
        return raw

    @staticmethod
    async def request_approval(
        *,
        action: str,
        resource: str = "",
        reason: str = "",
        risk_level: str = "LOW_RISK_MUTATION",
        tool_name: str | None = None,
        affected_resources: list[str] | None = None,
        project_id: str | None = None,
        mission_id: str | None = None,
        operation_id: str | None = None,
        confirmation_id: str | None = None,
        params: dict[str, Any] | None = None,
        timeout_ms: int = 120_000,
        rpc_server: Any | None = None,
    ) -> dict[str, Any]:
        """Create a HITL request in Rust PermissionGateway and await the human decision."""
        server = _action_bus._resolve_rpc_server(rpc_server)
        if server is None:
            raise PermissionBridgeUnavailableError(
                "PermissionGateway Rust indisponível para aguardar aprovação humana."
            )
        clamped_ms = max(1_000, min(int(timeout_ms), 300_000))
        payload: dict[str, Any] = {
            "action": action,
            "tool_name": tool_name or action,
            "resource": resource,
            "reason": reason,
            "risk_level": risk_level,
            "affected_resources": list(affected_resources or ([resource] if resource else [])),
            "timeout_ms": clamped_ms,
        }
        if project_id:
            payload["project_id"] = project_id
        if mission_id:
            payload["mission_id"] = mission_id
        if operation_id:
            payload["operation_id"] = operation_id
        if confirmation_id:
            payload["confirmation_id"] = confirmation_id
        if params is not None:
            payload["params"] = dict(params)

        try:
            raw = await server.send_reverse_request(
                "permission.request_approval",
                payload,
                timeout_ms=clamped_ms + 5_000,
            )
        except BaseException as exc:
            raise _map_rpc_error(exc) from exc
        if not isinstance(raw, dict) or not raw.get("decision"):
            raise PermissionBridgeUnavailableError(
                "Resposta inválida de permission.request_approval (decision em falta)."
            )
        return raw

    @staticmethod
    async def approve_request(
        request_id: str,
        *,
        user: str = "human_operator",
        decision: str = "allow_once",
        project_id: str | None = None,
        mission_id: str | None = None,
        expected_action: str | None = None,
        expected_operation_id: str | None = None,
        user_confirmation: str | None = None,
        via_ui_gateway: bool = False,
        timeout_ms: int = 10_000,
        rpc_server: Any | None = None,
    ) -> dict[str, Any]:
        server = _action_bus._resolve_rpc_server(rpc_server)
        if server is None:
            raise PermissionBridgeUnavailableError(
                "PermissionGateway Rust indisponível para aprovar pedido."
            )
        payload: dict[str, Any] = {
            "request_id": request_id,
            "user": user,
            "decision": decision,
            "via_ui_gateway": bool(via_ui_gateway),
        }
        if project_id:
            payload["project_id"] = project_id
        if mission_id:
            payload["mission_id"] = mission_id
        if expected_action:
            payload["expected_action"] = expected_action
        if expected_operation_id:
            payload["expected_operation_id"] = expected_operation_id
        if user_confirmation is not None:
            payload["user_confirmation"] = user_confirmation

        try:
            raw = await server.send_reverse_request(
                "permission.approve",
                payload,
                timeout_ms=timeout_ms,
            )
        except BaseException as exc:
            raise _map_rpc_error(exc) from exc
        if not isinstance(raw, dict):
            raise PermissionBridgeUnavailableError("Resposta inválida de permission.approve.")
        return raw

    @staticmethod
    async def deny_request(
        request_id: str,
        *,
        user: str = "human_operator",
        reason: str = "Recusado pelo utilizador.",
        project_id: str | None = None,
        mission_id: str | None = None,
        timeout_ms: int = 10_000,
        rpc_server: Any | None = None,
    ) -> dict[str, Any]:
        server = _action_bus._resolve_rpc_server(rpc_server)
        if server is None:
            raise PermissionBridgeUnavailableError(
                "PermissionGateway Rust indisponível para recusar pedido."
            )
        payload: dict[str, Any] = {
            "request_id": request_id,
            "user": user,
            "reason": reason,
        }
        if project_id:
            payload["project_id"] = project_id
        if mission_id:
            payload["mission_id"] = mission_id
        try:
            raw = await server.send_reverse_request(
                "permission.deny",
                payload,
                timeout_ms=timeout_ms,
            )
        except BaseException as exc:
            raise _map_rpc_error(exc) from exc
        if not isinstance(raw, dict):
            raise PermissionBridgeUnavailableError("Resposta inválida de permission.deny.")
        return raw

    @staticmethod
    async def get_pending(
        *,
        timeout_ms: int = 10_000,
        rpc_server: Any | None = None,
    ) -> list[dict[str, Any]]:
        server = _action_bus._resolve_rpc_server(rpc_server)
        if server is None:
            raise PermissionBridgeUnavailableError(
                "PermissionGateway Rust indisponível para listar pedidos pendentes."
            )
        try:
            raw = await server.send_reverse_request(
                "permission.get_pending",
                {},
                timeout_ms=timeout_ms,
            )
        except BaseException as exc:
            raise _map_rpc_error(exc) from exc
        if isinstance(raw, dict) and isinstance(raw.get("requests"), list):
            return list(raw["requests"])
        if isinstance(raw, list):
            return list(raw)
        raise PermissionBridgeUnavailableError("Resposta inválida de permission.get_pending.")

    @staticmethod
    async def get_status(
        request_id: str,
        *,
        timeout_ms: int = 10_000,
        rpc_server: Any | None = None,
    ) -> dict[str, Any]:
        server = _action_bus._resolve_rpc_server(rpc_server)
        if server is None:
            raise PermissionBridgeUnavailableError(
                "PermissionGateway Rust indisponível para consultar estado do pedido."
            )
        try:
            raw = await server.send_reverse_request(
                "permission.get_status",
                {"request_id": request_id},
                timeout_ms=timeout_ms,
            )
        except BaseException as exc:
            raise _map_rpc_error(exc) from exc
        if not isinstance(raw, dict):
            raise PermissionBridgeUnavailableError("Resposta inválida de permission.get_status.")
        return raw
