"""Decoupled runtime bridge preventing circular imports from agents and voice."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

_broadcast_fn: Callable[[dict[str, Any]], Awaitable[None]] | None = None
_broadcast_state_fn: Callable[[str], Awaitable[None]] | None = None
_on_file_update_fn: Callable[[str, str], None] | None = None
_get_services_fn: Callable[[], Any] | None = None


def register_runtime_hooks(
    *,
    broadcast: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    broadcast_state: Callable[[str], Awaitable[None]] | None = None,
    on_file_update: Callable[[str, str], None] | None = None,
    get_application_services: Callable[[], Any] | None = None,
) -> None:
    """Register active runtime hooks for agent, tool, and domain worker modules."""
    global _broadcast_fn, _broadcast_state_fn, _on_file_update_fn, _get_services_fn
    if broadcast is not None:
        _broadcast_fn = broadcast
    if broadcast_state is not None:
        _broadcast_state_fn = broadcast_state
    if on_file_update is not None:
        _on_file_update_fn = on_file_update
    if get_application_services is not None:
        _get_services_fn = get_application_services


async def emit_broadcast(message: dict[str, Any]) -> None:
    """Broadcast a structured event via the active runtime hook."""
    if _broadcast_fn is not None:
        await _broadcast_fn(message)


async def emit_broadcast_state(value: str) -> None:
    """Broadcast a runtime state update via the active runtime hook."""
    if _broadcast_state_fn is not None:
        await _broadcast_state_fn(value)


def emit_file_update(filename: str, content: str) -> None:
    """Emit a file update notification via the active runtime hook."""
    if _on_file_update_fn is not None:
        _on_file_update_fn(filename, content)


def get_application_services() -> Any | None:
    """Resolve current ApplicationServices via registered worker/runtime hook."""
    if _get_services_fn is not None:
        return _get_services_fn()
    return None
