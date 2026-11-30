"""Shared Phase 2 Action Bus contract, trace propagation, and Reverse-RPC client."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
import enum
from typing import Any, Iterator
import uuid


class ActionState(str, enum.Enum):
    """Canonical lifecycle states for Action Bus operations (Phase 2)."""

    ACCEPTED = "ACCEPTED"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    REJECTED = "REJECTED"
    UNAVAILABLE = "UNAVAILABLE"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    CANCELLED = "CANCELLED"

    @property
    def is_terminal(self) -> bool:
        return self not in {
            ActionState.ACCEPTED,
            ActionState.RUNNING,
            ActionState.WAITING_APPROVAL,
        }


_ACTIVE_ACTION_TRACE: ContextVar[dict[str, Any] | None] = ContextVar(
    "jarvis_active_action_trace",
    default=None,
)


def utc_timestamp_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_active_action_trace() -> dict[str, Any] | None:
    """Return active inbound `_action_bus` trace metadata, if executing inside an action."""
    val = _ACTIVE_ACTION_TRACE.get()
    return dict(val) if isinstance(val, dict) else None


@contextmanager
def bind_action_bus_trace(trace_meta: dict[str, Any] | None) -> Iterator[None]:
    """Bind inbound `_action_bus` context so downstream Action Bus calls preserve hop/cycle info."""
    if not isinstance(trace_meta, dict) or not trace_meta:
        yield
        return
    normalized = {
        "parent_request_id": trace_meta.get("request_id") or trace_meta.get("parent_request_id"),
        "origin_request_id": trace_meta.get("origin_request_id") or trace_meta.get("request_id"),
        "hop_count": int(trace_meta.get("hop_count") or 0),
        "visited_roles": [
            str(r).strip()
            for r in (trace_meta.get("visited_roles") or [])
            if str(r).strip()
        ],
    }
    token = _ACTIVE_ACTION_TRACE.set(normalized)
    try:
        yield
    finally:
        _ACTIVE_ACTION_TRACE.reset(token)


@dataclass(slots=True)
class ActionResult:
    """Structured Phase 2 result returned by Action Bus dispatches, queries, and workers."""

    request_id: str
    action: str
    state: ActionState
    target_role: str | None = None
    caller_role: str | None = None
    result: Any = None
    error: dict[str, Any] | None = None
    operation_id: str | None = None
    timestamp: str = field(default_factory=utc_timestamp_iso)
    hop_count: int = 0
    visited_roles: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.state == ActionState.SUCCEEDED

    @property
    def is_async_in_progress(self) -> bool:
        return (
            self.state in {ActionState.ACCEPTED, ActionState.RUNNING}
            and bool(self.operation_id)
        )

    @property
    def is_terminal(self) -> bool:
        return self.state.is_terminal

    def error_message(self, default: str = "") -> str:
        if isinstance(self.error, dict):
            msg = str(self.error.get("message") or "").strip()
            if msg:
                return msg
        return default

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "request_id": self.request_id,
            "action": self.action,
            "state": self.state.value,
            "timestamp": self.timestamp,
            "hop_count": self.hop_count,
            "visited_roles": list(self.visited_roles),
        }
        if self.target_role is not None:
            payload["target_role"] = self.target_role
        if self.caller_role is not None:
            payload["caller_role"] = self.caller_role
        if self.result is not None:
            payload["result"] = self.result
        if self.error is not None:
            payload["error"] = dict(self.error)
        if self.operation_id is not None:
            payload["operation_id"] = self.operation_id
        return payload

    @classmethod
    def from_dict(
        cls,
        raw: dict[str, Any],
        *,
        fallback_action: str = "unknown",
        fallback_request_id: str | None = None,
    ) -> "ActionResult":
        raw_state = str(raw.get("state") or ActionState.FAILED.value).strip().upper()
        try:
            state = ActionState(raw_state)
        except ValueError:
            state = ActionState.FAILED
        raw_err = raw.get("error")
        err_dict = dict(raw_err) if isinstance(raw_err, dict) else None
        visited = raw.get("visited_roles")
        visited_list = (
            [str(item) for item in visited if str(item).strip()]
            if isinstance(visited, list)
            else []
        )
        return cls(
            request_id=str(
                raw.get("request_id")
                or fallback_request_id
                or f"act-{uuid.uuid4().hex[:12]}"
            ),
            action=str(raw.get("action") or fallback_action),
            state=state,
            target_role=(
                str(raw["target_role"]) if raw.get("target_role") is not None else None
            ),
            caller_role=(
                str(raw["caller_role"]) if raw.get("caller_role") is not None else None
            ),
            result=raw.get("result"),
            error=err_dict,
            operation_id=(
                str(raw["operation_id"]) if raw.get("operation_id") is not None else None
            ),
            timestamp=str(raw.get("timestamp") or utc_timestamp_iso()),
            hop_count=int(raw.get("hop_count") or 0),
            visited_roles=visited_list,
        )

    @classmethod
    def unavailable(
        cls,
        action: str,
        message: str,
        *,
        code: str = "ACTION_BUS_UNAVAILABLE",
        request_id: str | None = None,
        target_role: str | None = None,
        caller_role: str | None = None,
    ) -> "ActionResult":
        return cls(
            request_id=request_id or f"act-{uuid.uuid4().hex[:12]}",
            action=action,
            state=ActionState.UNAVAILABLE,
            target_role=target_role,
            caller_role=caller_role,
            error={"code": code, "message": message},
        )

    @classmethod
    def not_implemented(
        cls,
        action: str,
        message: str,
        *,
        code: str = "NOT_IMPLEMENTED",
        request_id: str | None = None,
        target_role: str | None = None,
        caller_role: str | None = None,
    ) -> "ActionResult":
        return cls(
            request_id=request_id or f"act-{uuid.uuid4().hex[:12]}",
            action=action,
            state=ActionState.NOT_IMPLEMENTED,
            target_role=target_role,
            caller_role=caller_role,
            error={"code": code, "message": message},
        )

    @classmethod
    def rejected(
        cls,
        action: str,
        message: str,
        *,
        code: str = "REJECTED",
        request_id: str | None = None,
        target_role: str | None = None,
        caller_role: str | None = None,
    ) -> "ActionResult":
        return cls(
            request_id=request_id or f"act-{uuid.uuid4().hex[:12]}",
            action=action,
            state=ActionState.REJECTED,
            target_role=target_role,
            caller_role=caller_role,
            error={"code": code, "message": message},
        )


def _resolve_rpc_server(rpc_server: Any | None = None) -> Any | None:
    if rpc_server is not None:
        return rpc_server
    from workers.common.stdio_rpc import get_active_rpc_server

    return get_active_rpc_server()


def _error_to_action_result(
    action: str,
    exc: BaseException,
    *,
    request_id: str,
    caller_role: str | None = None,
) -> ActionResult:
    code = getattr(exc, "code", None)
    msg = str(exc) or exc.__class__.__name__
    if isinstance(exc, (ConnectionError, BrokenPipeError)):
        return ActionResult.unavailable(
            action,
            msg,
            code="ACTION_BUS_TRANSPORT_UNAVAILABLE",
            request_id=request_id,
            caller_role=caller_role,
        )
    if isinstance(exc, TimeoutError):
        return ActionResult(
            request_id=request_id,
            action=action,
            state=ActionState.FAILED,
            caller_role=caller_role,
            error={"code": "ACTION_TIMEOUT", "message": msg},
        )
    if code in (-32602, -32003) or isinstance(exc, PermissionError):
        return ActionResult.rejected(
            action,
            msg,
            code=f"RPC_{code}" if code is not None else "REJECTED",
            request_id=request_id,
            caller_role=caller_role,
        )
    if code == -32601:
        return ActionResult.not_implemented(
            action,
            msg,
            code="METHOD_NOT_FOUND",
            request_id=request_id,
            caller_role=caller_role,
        )
    return ActionResult(
        request_id=request_id,
        action=action,
        state=ActionState.FAILED,
        caller_role=caller_role,
        error={
            "code": f"RPC_{code}" if code is not None else "ACTION_BUS_ERROR",
            "message": msg,
        },
    )


def _build_dispatch_payload(
    action: str,
    params: dict[str, Any] | None,
    *,
    request_id: str,
    async_mode: bool,
    timeout_ms: int,
    trace: dict[str, Any] | None,
    permission_request_id: str | None = None,
) -> dict[str, Any]:
    effective_trace = trace if trace is not None else get_active_action_trace()
    payload: dict[str, Any] = {
        "action": action,
        "params": dict(params or {}),
        "request_id": request_id,
        "async": bool(async_mode),
        "timeout_ms": int(timeout_ms),
    }
    if effective_trace:
        payload["trace"] = effective_trace
    if permission_request_id:
        payload["permission_request_id"] = str(permission_request_id).strip()
    return payload


class ActionBusClient:
    """Convenience async/sync facade for invoking Rust Action Bus Reverse-RPCs."""

    @staticmethod
    def is_available(rpc_server: Any | None = None) -> bool:
        return _resolve_rpc_server(rpc_server) is not None

    @staticmethod
    async def dispatch_action(
        action: str,
        params: dict[str, Any] | None = None,
        *,
        async_mode: bool = False,
        timeout_ms: int = 30_000,
        request_id: str | None = None,
        trace: dict[str, Any] | None = None,
        permission_request_id: str | None = None,
        rpc_server: Any | None = None,
    ) -> ActionResult:
        req_id = request_id or f"act-{uuid.uuid4().hex[:12]}"
        server = _resolve_rpc_server(rpc_server)
        caller_role = getattr(server, "worker_type", None) if server is not None else None
        if server is None:
            return ActionResult.unavailable(
                action,
                "Action Bus Rust indisponível neste processo (sem ligação Reverse-RPC ativa).",
                request_id=req_id,
            )

        payload = _build_dispatch_payload(
            action,
            params,
            request_id=req_id,
            async_mode=async_mode,
            timeout_ms=timeout_ms,
            trace=trace,
            permission_request_id=permission_request_id,
        )
        rpc_timeout_ms = int(timeout_ms) + 2_000 if not async_mode else max(5_000, int(timeout_ms))
        try:
            raw = await server.send_reverse_request(
                "action.dispatch",
                payload,
                timeout_ms=rpc_timeout_ms,
            )
        except BaseException as exc:
            return _error_to_action_result(
                action, exc, request_id=req_id, caller_role=caller_role
            )

        if not isinstance(raw, dict):
            return ActionResult(
                request_id=req_id,
                action=action,
                state=ActionState.FAILED,
                caller_role=caller_role,
                error={
                    "code": "INVALID_ACTION_BUS_RESPONSE",
                    "message": "Resposta do Action Bus inválida (objeto esperado).",
                },
            )
        return ActionResult.from_dict(
            raw, fallback_action=action, fallback_request_id=req_id
        )

    @staticmethod
    def dispatch_action_sync(
        action: str,
        params: dict[str, Any] | None = None,
        *,
        async_mode: bool = False,
        timeout_ms: int = 30_000,
        request_id: str | None = None,
        trace: dict[str, Any] | None = None,
        permission_request_id: str | None = None,
        rpc_server: Any | None = None,
    ) -> ActionResult:
        req_id = request_id or f"act-{uuid.uuid4().hex[:12]}"
        server = _resolve_rpc_server(rpc_server)
        caller_role = getattr(server, "worker_type", None) if server is not None else None
        if server is None:
            return ActionResult.unavailable(
                action,
                "Action Bus Rust indisponível neste processo (sem ligação Reverse-RPC ativa).",
                request_id=req_id,
            )
        payload = _build_dispatch_payload(
            action,
            params,
            request_id=req_id,
            async_mode=async_mode,
            timeout_ms=timeout_ms,
            trace=trace,
            permission_request_id=permission_request_id,
        )
        rpc_timeout_ms = int(timeout_ms) + 2_000 if not async_mode else max(5_000, int(timeout_ms))
        try:
            raw = server.send_reverse_request_sync(
                "action.dispatch",
                payload,
                timeout_ms=rpc_timeout_ms,
            )
        except BaseException as exc:
            return _error_to_action_result(
                action, exc, request_id=req_id, caller_role=caller_role
            )
        if not isinstance(raw, dict):
            return ActionResult(
                request_id=req_id,
                action=action,
                state=ActionState.FAILED,
                caller_role=caller_role,
                error={
                    "code": "INVALID_ACTION_BUS_RESPONSE",
                    "message": "Resposta do Action Bus inválida (objeto esperado).",
                },
            )
        return ActionResult.from_dict(
            raw, fallback_action=action, fallback_request_id=req_id
        )

    @staticmethod
    async def get_action_status(
        operation_id: str | None = None,
        *,
        request_id: str | None = None,
        timeout_ms: int = 10_000,
        rpc_server: Any | None = None,
    ) -> ActionResult:
        server = _resolve_rpc_server(rpc_server)
        req_ref = str(request_id or operation_id or f"act-{uuid.uuid4().hex[:12]}")
        if server is None:
            return ActionResult.unavailable(
                "action.status",
                "Action Bus Rust indisponível.",
                request_id=req_ref,
            )
        params: dict[str, Any] = {}
        if operation_id:
            params["operation_id"] = operation_id
        if request_id:
            params["request_id"] = request_id
        try:
            raw = await server.send_reverse_request(
                "action.status", params, timeout_ms=timeout_ms
            )
            return ActionResult.from_dict(
                raw if isinstance(raw, dict) else {},
                fallback_action="action.status",
                fallback_request_id=req_ref,
            )
        except BaseException as exc:
            return _error_to_action_result(
                "action.status",
                exc,
                request_id=req_ref,
                caller_role=getattr(server, "worker_type", None),
            )

    @staticmethod
    async def cancel_action(
        operation_id: str,
        *,
        reason: str = "user_cancelled",
        timeout_ms: int = 10_000,
        rpc_server: Any | None = None,
    ) -> ActionResult:
        server = _resolve_rpc_server(rpc_server)
        if server is None:
            return ActionResult.unavailable(
                "action.cancel",
                "Action Bus Rust indisponível.",
                request_id=operation_id,
            )
        try:
            raw = await server.send_reverse_request(
                "action.cancel",
                {"operation_id": operation_id, "reason": reason},
                timeout_ms=timeout_ms,
            )
            return ActionResult.from_dict(
                raw if isinstance(raw, dict) else {},
                fallback_action="action.cancel",
                fallback_request_id=operation_id,
            )
        except BaseException as exc:
            return _error_to_action_result(
                "action.cancel",
                exc,
                request_id=operation_id,
                caller_role=getattr(server, "worker_type", None),
            )

    @staticmethod
    async def get_setting(
        key: str,
        *,
        timeout_ms: int = 5_000,
        rpc_server: Any | None = None,
    ) -> dict[str, Any]:
        server = _resolve_rpc_server(rpc_server)
        if server is None:
            raise ConnectionError("Action Bus Rust indisponível para settings.get")
        res = await server.send_reverse_request(
            "settings.get", {"key": key}, timeout_ms=timeout_ms
        )
        return dict(res) if isinstance(res, dict) else {"key": key, "found": False, "value": None}

    @staticmethod
    async def set_setting(
        key: str,
        value: str | None,
        *,
        timeout_ms: int = 5_000,
        rpc_server: Any | None = None,
    ) -> dict[str, Any]:
        server = _resolve_rpc_server(rpc_server)
        if server is None:
            raise ConnectionError("Action Bus Rust indisponível para settings.set")
        res = await server.send_reverse_request(
            "settings.set", {"key": key, "value": value}, timeout_ms=timeout_ms
        )
        return dict(res) if isinstance(res, dict) else {"key": key, "updated": False}

    @staticmethod
    async def emit_ui_event(
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout_ms: int = 5_000,
        rpc_server: Any | None = None,
    ) -> dict[str, Any]:
        server = _resolve_rpc_server(rpc_server)
        if server is None:
            return {"emitted": False, "reason": "ACTION_BUS_UNAVAILABLE"}
        res = await server.send_reverse_request(
            "ui.emit_event",
            {"event_type": event_type, "payload": dict(payload or {})},
            timeout_ms=timeout_ms,
        )
        return dict(res) if isinstance(res, dict) else {"emitted": False}
