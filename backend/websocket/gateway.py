from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from typing import Any

from backend.message_protocol import normalize_ws_message
from backend.websocket.context import current_response_request_id


def resolve_under_base(base_dir: str, requested_path: str):
    base = os.path.realpath(os.path.abspath(base_dir))
    candidate = os.path.realpath(
        os.path.abspath(os.path.join(base, requested_path))
    )
    try:
        if os.path.commonpath([base, candidate]) != base:
            return None
    except ValueError:
        return None
    return candidate


def serialize_server_message(message: dict) -> str:
    normalized = normalize_ws_message(message)
    request_id = current_response_request_id()
    if request_id:
        normalized["request_id"] = request_id
    return json.dumps(normalized, ensure_ascii=False)


@dataclass(slots=True)
class ConnectionManager:
    connections: set[Any] = field(default_factory=set)
    broadcast_hooks: list[Any] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.connections)

    def connect(self, websocket: Any) -> None:
        self.connections.add(websocket)

    def disconnect(self, websocket: Any) -> None:
        self.connections.discard(websocket)

    def add_broadcast_hook(self, hook: Any) -> None:
        if hook not in self.broadcast_hooks:
            self.broadcast_hooks.append(hook)

    def remove_broadcast_hook(self, hook: Any) -> None:
        if hook in self.broadcast_hooks:
            self.broadcast_hooks.remove(hook)

    async def send(self, websocket: Any, message: dict) -> None:
        await websocket.send(serialize_server_message(message))

    async def broadcast(self, message: dict) -> None:
        payload = serialize_server_message(message)
        for connection in list(self.connections):
            try:
                await connection.send(payload)
            except Exception:
                self.disconnect(connection)
        for hook in list(self.broadcast_hooks):
            try:
                res = hook(message)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass
