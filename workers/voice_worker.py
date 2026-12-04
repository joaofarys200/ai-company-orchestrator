"""JARVIS OS — Gemini Live Voice Pipeline Worker Role (`voice`).

Handles continuous duplex Gemini Live sessions, voice directives, and ActionBus bridging.
"""

from __future__ import annotations

from pathlib import Path

from workers.common.domain_bridge import DomainWorkerRuntime
from workers.common.stdio_rpc import WorkerRpcServer


def register_worker_handlers(
    server: WorkerRpcServer,
    *,
    project_root: str | Path | None = None,
) -> DomainWorkerRuntime:
    """Register Voice/Audio domain RPC handlers onto the worker stdio server."""
    runtime = DomainWorkerRuntime("voice", project_root=project_root)
    runtime.register_on_server(server)
    return runtime
