"""Shared stdio JSON-RPC domain dispatcher bridge for Python sidecar workers.

Connects each specialized worker role (`ai`, `study`, `mission`, `voice`) to
its existing domain handlers (`WebSocketDispatcher` + `ApplicationServices`) over
authenticated Rust <-> Python NDJSON pipes without opening TCP sockets or WebSocket ports.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextvars import ContextVar
import importlib
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from backend.logging_config import get_logger
from backend.message_protocol import (
    WebSocketPayloadError,
    normalize_ws_message,
    system_message,
    validate_client_message,
)
from backend.websocket.context import (
    WebSocketSessionState,
    bind_response_request_id,
    reset_response_request_id,
)
from backend.websocket.dispatcher import WebSocketDispatcher
from backend.websocket.gateway import ConnectionManager
from backend.websocket.handlers.common import (
    WebSocketResponder,
    WebSocketRuntimeCallbacks,
)
from workers.common.stdio_rpc import TaskCancelledError, WorkerContext, WorkerRpcServer


WORKER_ROLE_DOMAINS: dict[str, tuple[str, ...]] = {
    "ai": ("chat", "coding", "project", "system"),
    "study": ("study", "lecture"),
    "mission": ("mission", "sentinel", "permissions"),
    "voice": ("voice",),
}

_active_ctx_var: ContextVar[WorkerContext | None] = ContextVar(
    "jarvis_worker_active_ctx",
    default=None,
)


def current_worker_context() -> WorkerContext | None:
    """Return the active `WorkerContext` for cooperative cancellation and Reverse RPC."""
    return _active_ctx_var.get()


class _WorkerEventStreamClient:
    """Virtual WebSocket client forwarding handler emissions directly over NDJSON `stream.chunk`."""

    def __init__(
        self,
        ctx: WorkerContext,
        request_id: str,
        sink: list[dict[str, Any]],
        seq_counter: list[int],
    ) -> None:
        self._ctx = ctx
        self._request_id = request_id
        self._sink = sink
        self._seq_counter = seq_counter

    async def send(self, payload: str | dict[str, Any]) -> None:
        await self.emit_raw(payload)

    async def emit_raw(self, payload: str | dict[str, Any]) -> None:
        if isinstance(payload, str):
            try:
                parsed: Any = json.loads(payload)
            except json.JSONDecodeError:
                parsed = {"type": "system", "content": payload}
        else:
            parsed = dict(payload)

        if not isinstance(parsed, dict):
            return

        event = normalize_ws_message(parsed) if isinstance(parsed.get("type"), str) else dict(parsed)
        if self._request_id and not event.get("request_id"):
            event["request_id"] = self._request_id

        self._sink.append(event)
        seq = self._seq_counter[0]
        self._seq_counter[0] += 1
        encoded = json.dumps(
            {"event": event},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        self._ctx.stream_chunk(seq, encoded)


class DomainWorkerRuntime:
    """Lazy-initialized domain execution runtime for a specialized Python worker role."""

    def __init__(
        self,
        worker_type: str,
        *,
        project_root: str | Path | None = None,
        dispatcher: WebSocketDispatcher | None = None,
        connections: ConnectionManager | None = None,
    ) -> None:
        if worker_type not in WORKER_ROLE_DOMAINS:
            raise ValueError(f"Unsupported domain worker role: {worker_type}")
        self.worker_type = worker_type
        env_project_root = os.environ.get("JARVIS_PROJECT_ROOT", "").strip()
        self.project_root = str(
            Path(project_root).resolve()
            if project_root is not None
            else (
                Path(env_project_root).resolve()
                if env_project_root
                else Path(__file__).resolve().parents[2]
            )
        )
        self.logger = get_logger(f"worker.{worker_type}")
        self.session_state = WebSocketSessionState()
        self.connections = connections or ConnectionManager()
        self._dispatcher = dispatcher
        self._services: Any = None
        self._conversation_history: list[dict[str, Any]] = []
        self._pending_background_tasks: set[asyncio.Task[Any]] = set()
        self._broadcast_lock = asyncio.Lock()
        self._main_loop: asyncio.AbstractEventLoop | None = None
        self._voice_runtime: Any = None
        self._voice_directive_service: Any = None
        self._voice_shutdown_registered = False
        self._rpc_server: WorkerRpcServer | None = None
        self._computer_agent: Any = None
        self._orchestrator: Any = None
        self._initialized = dispatcher is not None

    def _emit_background_event(self, event: dict[str, Any]) -> None:
        normalized = normalize_ws_message(event)
        # If an active RPC request has a stream_chunk broadcast hook, push into the
        # active loop cleanly; otherwise emit an unsolicited `worker.event` frame
        # directly over thread-safe NDJSON stdio to Rust -> Tauri UI.
        if self.connections.broadcast_hooks and self._main_loop is not None:
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is self._main_loop:
                task = running.create_task(self.connections.broadcast(normalized))
                self._pending_background_tasks.add(task)
                task.add_done_callback(self._pending_background_tasks.discard)
                return
            if not self._main_loop.is_closed():
                asyncio.run_coroutine_threadsafe(
                    self.connections.broadcast(normalized),
                    self._main_loop,
                )
                return

        from workers.common.stdio_rpc import get_active_rpc_server

        rpc_srv = get_active_rpc_server()
        if rpc_srv is not None:
            try:
                rpc_srv.writer.send_worker_event(normalized)
            except Exception as exc:
                self.logger.debug("worker_event_emit_failed err=%s", exc)

    def _register_runtime_bridge_hooks(self) -> None:
        from backend.runtime_bridge import register_runtime_hooks

        async def _runtime_broadcast(message: dict[str, Any]) -> None:
            if not isinstance(message, dict):
                return
            normalized = normalize_ws_message(message)
            if self.connections.broadcast_hooks and self._main_loop is not None:
                try:
                    running = asyncio.get_running_loop()
                except RuntimeError:
                    running = None
                if running is self._main_loop:
                    await self.connections.broadcast(normalized)
                    return
            self._emit_background_event(normalized)

        async def _runtime_broadcast_state(value: str) -> None:
            await _runtime_broadcast({"type": "state", "value": value})

        def _runtime_file_update(filename: str, content: str) -> None:
            self._emit_background_event(
                {"type": "file", "filename": filename, "content": content}
            )

        register_runtime_hooks(
            broadcast=_runtime_broadcast,
            broadcast_state=_runtime_broadcast_state,
            on_file_update=_runtime_file_update,
            get_application_services=lambda: self._services,
        )

    @property
    def domains(self) -> tuple[str, ...]:
        return WORKER_ROLE_DOMAINS[self.worker_type]

    def register_on_server(self, server: WorkerRpcServer) -> None:
        """Bind standard domain RPC methods onto the `WorkerRpcServer`."""
        server.register("domain.dispatch", self.rpc_domain_dispatch)
        server.register("domain.capabilities", self.rpc_capabilities)
        server.register("domain.initial_sync", self.rpc_initial_sync)
        server.register("domain.execute_action", self.rpc_execute_action)
        if self.worker_type == "ai":
            server.register("model.execute", self.rpc_model_execute)
            server.register("workflow.warmup", self.rpc_workflow_warmup)
            server.register("workflow.ai_interview", self.rpc_workflow_ai_interview)
            server.register("workflow.ai_generate", self.rpc_workflow_ai_generate)
            server.register("workflow.ai_modify", self.rpc_workflow_ai_modify)
            server.register("workflow.ai_propose_node", self.rpc_workflow_ai_propose_node)
            server.register("workflow.agent_step", self.rpc_workflow_agent_step)
            server.register("workflow.http_request", self.rpc_workflow_http_request)
            server.register("mcp.http_rpc", self.rpc_mcp_http_rpc)
            server.register("mcp.oauth_discover", self.rpc_mcp_oauth_discover)
            server.register("mcp.oauth_exchange", self.rpc_mcp_oauth_exchange)
        elif self.worker_type == "study":
            server.register("study.refresh_catalog", self.rpc_study_refresh_catalog)
        elif self.worker_type == "voice":
            server.register("voice.status", self.rpc_voice_status)

    def _build_callbacks(self) -> WebSocketRuntimeCallbacks:
        from backend.server_helpers import (
            build_template_payload,
            normalize_template_name,
            parse_file_context,
            read_persistent_plan_state,
        )

        async def _broadcast_state(value: str) -> None:
            await self.connections.broadcast({"type": "state", "value": value})

        def _run_in_main_loop(coro: Any) -> Any:
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(coro)
                self._pending_background_tasks.add(task)
                task.add_done_callback(self._pending_background_tasks.discard)
                return task
            except RuntimeError:
                return asyncio.run(coro)

        async def _run_orchestration_task(
            prompt: str,
            session_id: int,
            project_id: str | None = None,
            correlation_id: str | None = None,
            study_context: dict | None = None,
            chat_session_id: str | None = None,
            screen_context: dict | None = None,
        ) -> None:
            from backend.services.orchestration_runtime import (
                OrchestrationCallbacks,
                OrchestrationService,
            )
            from backend.services.model_service import ModelExecutionService

            svc = self._ensure_ai_services()
            orch = OrchestrationService(
                services=svc,
                models=ModelExecutionService(svc.model_harness),
                connections=self.connections,
                callbacks=OrchestrationCallbacks(
                    broadcast_state=_broadcast_state,
                    open_local_application=_open_local_app,
                    run_in_main_loop=_run_in_main_loop,
                    on_agent_message=lambda s, r, c: _run_in_main_loop(
                        self.connections.broadcast(
                            {"type": "chat", "sender": s.upper(), "role": r, "content": c}
                        )
                    ),
                    on_file_update=lambda f, c: _run_in_main_loop(
                        self.connections.broadcast(
                            {"type": "file_update", "filename": f, "content": c}
                        )
                    ),
                    on_kanban_update=lambda cid, st: _run_in_main_loop(
                        self.connections.broadcast(
                            {"type": "kanban_update", "card_id": cid, "status": st}
                        )
                    ),
                    build_template_payload=lambda name: build_template_payload(
                        name, agents_module=getattr(svc, "agents", None)
                    ),
                    get_computer_agent=self._computer_agent_instance,
                ),
                conversation_history=self._conversation_history,
                logger=self.logger,
            )
            await orch.run_task(
                prompt,
                session_id,
                project_id,
                correlation_id=correlation_id,
                study_context=study_context,
                chat_session_id=chat_session_id,
                screen_context=screen_context,
            )

        async def _handle_slash_command(
            command_str: str,
            websocket: Any,
            session_id: int,
            chat_session_id: str | None = None,
        ) -> None:
            from backend.services.chat_command_service import (
                ChatCommandCallbacks,
                ChatCommandService,
            )
            from backend.services.model_service import ModelExecutionService

            svc = self._ensure_ai_services()
            cmd = ChatCommandService(
                services=svc,
                models=ModelExecutionService(svc.model_harness),
                connections=self.connections,
                callbacks=ChatCommandCallbacks(
                    broadcast_state=_broadcast_state,
                    on_agent_message=lambda s, r, c: _run_in_main_loop(
                        self.connections.broadcast(
                            {"type": "chat", "sender": s.upper(), "role": r, "content": c}
                        )
                    ),
                    on_file_update=lambda f, c: _run_in_main_loop(
                        self.connections.broadcast(
                            {"type": "file_update", "filename": f, "content": c}
                        )
                    ),
                ),
                logger=self.logger,
            )
            await cmd.handle(
                command_str,
                websocket,
                session_id,
                chat_session_id=chat_session_id,
            )

        async def _open_local_app(app_request: Any) -> Any:
            from backend.services.local_app_service import (
                open_local_application,
            )

            return await open_local_application(
                app_request,
                working_directory=self.project_root,
            )

        def _emit_background_event(event: dict[str, Any]) -> None:
            self._emit_background_event(event)

        def _emit_transcript_event(transcript: dict[str, Any]) -> None:
            if not isinstance(transcript, dict):
                return
            text = str(transcript.get("text") or "").strip()
            if not text:
                return
            role_kind = str(transcript.get("role") or "").strip().lower()
            sender = "CLIENTE" if role_kind == "user" else "JARVIS"
            role_label = "Voz" if role_kind == "user" else "Gemini Live"
            self._emit_background_event(
                {
                    "type": "chat",
                    "sender": sender,
                    "role": role_label,
                    "content": text,
                }
            )

        def _get_voice_service() -> Any:
            if getattr(self, "_voice_runtime", None) is None:
                raw_mode = (os.getenv("VOICE_MODE") or "gemini_live").strip().lower() or "gemini_live"
                if raw_mode == "none":
                    return None
                if raw_mode == "local":
                    self.logger.info(
                        "local_voice_removed_using_gemini_live"
                    )
                api_key = str(os.getenv("GEMINI_API_KEY") or "").strip()
                if not api_key:
                    self.logger.warning("gemini_live_missing_api_key")
                try:
                    from backend.services.voice_runtime import (
                        VoiceDirectiveService,
                        VoiceRuntimeCallbacks,
                    )
                    from gemini_live import GeminiLiveService

                    if self._voice_directive_service is None:
                        voice_services = SimpleNamespace(
                            project_root=self.project_root,
                            database=SimpleNamespace(
                                create_session=lambda prompt: SimpleNamespace(id=1)
                            ),
                        )
                        voice_callbacks = VoiceRuntimeCallbacks(
                            run_in_main_loop=_run_in_main_loop,
                            broadcast_state=_broadcast_state,
                            run_orchestration_task=_run_orchestration_task,
                            open_local_application=_open_local_app,
                        )
                        self._voice_directive_service = VoiceDirectiveService(
                            services=voice_services,
                            connections=self.connections,
                            callbacks=voice_callbacks,
                            conversation_history=self._conversation_history,
                            logger=self.logger,
                        )

                    directive_svc = self._voice_directive_service

                    async def _on_voice_directive(prompt: str) -> Any:
                        from backend.services.voice_runtime import normalize_voice_prompt

                        return await directive_svc.handle_candidate_result(
                            normalize_voice_prompt(prompt),
                            source="gemini_live",
                        )

                    async def _on_voice_confirm(confirmation: str) -> Any:
                        return await directive_svc.confirm_result(
                            confirmation,
                            source="gemini_live",
                        )

                    async def _on_voice_cancel(cancel_phrase: str) -> Any:
                        return await directive_svc.cancel_result(
                            cancel_phrase,
                            source="gemini_live",
                        )

                    self._voice_runtime = GeminiLiveService(
                        api_key=api_key,
                        voice_name=os.getenv("GEMINI_LIVE_VOICE", "Puck"),
                        mode=os.getenv("VOICE_CAPTURE_MODE", "hands_free"),
                        language=os.getenv("VOICE_LANGUAGE", "auto"),
                        on_status_change=_emit_background_event,
                        on_transcript=_emit_transcript_event,
                        on_system_event=_emit_background_event,
                        on_voice_directive=_on_voice_directive,
                        on_voice_confirm=_on_voice_confirm,
                        on_voice_cancel=_on_voice_cancel,
                    )
                    directive_svc.state.service = self._voice_runtime
                    if not getattr(self, "_voice_shutdown_registered", False):
                        import atexit

                        def _cleanup_voice_rt() -> None:
                            rt = getattr(self, "_voice_runtime", None)
                            if rt is not None and callable(getattr(rt, "close", None)):
                                try:
                                    rt.close()
                                except Exception:
                                    pass
                            elif rt is not None and callable(getattr(rt, "stop", None)):
                                try:
                                    rt.stop()
                                except Exception:
                                    pass

                        atexit.register(_cleanup_voice_rt)
                        self._voice_shutdown_registered = True
                except Exception as exc:
                    self.logger.warning("voice_service_init_failed mode=gemini_live err=%s", exc)
                    self._voice_runtime = None
            return self._voice_runtime

        sandbox_dir = os.path.join(self.project_root, "sandbox_workspace")
        return WebSocketRuntimeCallbacks(
            handle_slash_command=_handle_slash_command,
            parse_file_context=lambda prompt: parse_file_context(
                prompt,
                project_root=self.project_root,
                sandbox_root=sandbox_dir,
                logger=self.logger,
            ),
            run_orchestration_task=_run_orchestration_task,
            broadcast_state=_broadcast_state,
            run_in_main_loop=_run_in_main_loop,
            normalize_template_name=normalize_template_name,
            build_template_payload=lambda name: build_template_payload(
                name,
                agents_module=getattr(self._services, "agents", None),
            ),
            read_persistent_plan_state=lambda: read_persistent_plan_state(
                os.path.join(self.project_root, ".jarvis_plan.json"),
                logger=self.logger,
            ),
            get_voice_service=_get_voice_service,
            conversation_history=self._conversation_history,
        )

    def _safe_import(self, module_name: str) -> Any:
        try:
            return importlib.import_module(module_name)
        except Exception as exc:
            self.logger.warning("worker module %s unavailable: %s", module_name, exc)
            return None

    def _ensure_ai_services(self) -> Any:
        if self._services is not None:
            return self._services

        from backend.model_harness import get_model_harness
        from intelligence.coding_session import CodingSessionService
        from intelligence.project_context import ProjectContextService

        database_mod = self._safe_import("database")
        agents_mod = self._safe_import("agents")
        sandbox_mod = SimpleNamespace(
            SANDBOX_DIR=os.path.join(self.project_root, "sandbox_dir"),
            stop_custom_project=lambda: None,
        )
        project_ctx = ProjectContextService()
        coding_sessions = CodingSessionService(project_ctx)

        self._services = SimpleNamespace(
            project_root=self.project_root,
            database=database_mod or SimpleNamespace(
                create_session=lambda prompt: SimpleNamespace(id=1, name=prompt),
                get_compounding_rules=lambda: [],
                get_architecture_memory=lambda: [],
                get_engineering_decisions=lambda: [],
            ),
            agents=agents_mod or SimpleNamespace(active_template_name="builder_swarm"),
            sandbox=sandbox_mod,
            model_harness=get_model_harness(),
            project_context=project_ctx,
            coding_sessions=coding_sessions,
            mission_planner=None,
            mission_executor=None,
            mission_autonomy=None,
            sentinel_watchdog=None,
            study_service=None,
        )
        return self._services

    def _ensure_initialized(self) -> WebSocketDispatcher:
        if self._initialized and self._dispatcher is not None:
            return self._dispatcher

        callbacks = self._build_callbacks()

        if self.worker_type == "study":
            from backend.websocket.handlers.lectures import LectureWebSocketHandler
            from backend.websocket.handlers.study import StudyWebSocketHandler
            from services.study_service import StudyService

            study_service = StudyService(workspace_root=self.project_root)
            try:
                from services.study_integration import StudyOrchestrationCoordinator

                setattr(
                    study_service,
                    "_study_coordinator",
                    StudyOrchestrationCoordinator(study_service),
                )
            except Exception:
                pass
            services = SimpleNamespace(
                project_root=self.project_root,
                study_service=study_service,
            )
            dispatcher = WebSocketDispatcher(
                services=services,
                result_sender=self.connections.send,
                result_broadcaster=self.connections.broadcast,
            )
            dispatcher.register_many(
                StudyWebSocketHandler(
                    connections=self.connections,
                    study_service=study_service,
                    logger=self.logger,
                ).routes(),
                domain="study",
            )
            dispatcher.register_many(
                LectureWebSocketHandler(
                    connections=self.connections,
                    logger=self.logger,
                ).routes(),
                domain="lecture",
            )
            self._services = services
            self._dispatcher = dispatcher

        elif self.worker_type == "voice":
            from backend.websocket.handlers.voice import VoiceWebSocketHandler

            services = SimpleNamespace(project_root=self.project_root)
            dispatcher = WebSocketDispatcher(
                services=services,
                result_sender=self.connections.send,
                result_broadcaster=self.connections.broadcast,
            )
            dispatcher.register_many(
                VoiceWebSocketHandler(self.connections, callbacks).routes(),
                domain="voice",
            )
            self._services = services
            self._dispatcher = dispatcher

        elif self.worker_type == "mission":
            from agents.mission_autonomy import MissionAutonomyController
            from agents.mission_executor import MissionExecutorService
            from agents.planner_engine import PersistentPlanner
            from backend.websocket.handlers.missions import MissionWebSocketHandler
            from backend.websocket.handlers.permissions import (
                PermissionGatewayWebSocketHandler,
            )
            from backend.websocket.handlers.sentinel import SentinelWebSocketHandler
            from intelligence.coding_session import CodingSessionService
            from intelligence.project_context import ProjectContextService
            from security.sentinel.watchdog import SentinelWatchdogService

            project_ctx = ProjectContextService()
            coding_sessions = CodingSessionService(project_ctx)
            mission_planner = PersistentPlanner(self.project_root)
            mission_executor = MissionExecutorService(
                self.project_root,
                mission_state=mission_planner.mission_state,
                coding_service=coding_sessions,
            )
            mission_autonomy = MissionAutonomyController(
                self.project_root,
                mission_state=mission_planner.mission_state,
                executor_service=mission_executor,
            )
            services = SimpleNamespace(
                project_root=self.project_root,
                project_context=project_ctx,
                coding_sessions=coding_sessions,
                mission_planner=mission_planner,
                mission_executor=mission_executor,
                mission_autonomy=mission_autonomy,
            )
            responder = WebSocketResponder(
                project_ctx,
                coding_sessions,
                mission_planner,
                self.connections,
            )
            dispatcher = WebSocketDispatcher(
                services=services,
                result_sender=self.connections.send,
                result_broadcaster=self.connections.broadcast,
            )
            dispatcher.register_many(
                MissionWebSocketHandler(
                    mission_planner,
                    mission_executor,
                    mission_autonomy,
                    responder,
                ).routes(),
                domain="mission",
            )
            dispatcher.register_many(
                SentinelWebSocketHandler(
                    watchdog=SentinelWatchdogService(),
                    connections=self.connections,
                ).routes(),
                domain="sentinel",
            )
            # Wire PermissionGatewayWebSocketHandler without injecting a local Python gateway
            # so production Rust worker mode delegates authoritatively via PermissionBridgeClient
            # (Rust PermissionGateway) with zero local-store bypass.
            dispatcher.register_many(
                PermissionGatewayWebSocketHandler(
                    gateway=None,
                    connections=self.connections,
                ).routes(),
                domain="permissions",
            )
            self._services = services
            self._dispatcher = dispatcher

        else:
            # "ai" role: chat + coding + project + system
            from backend.websocket.handlers.chat import ChatWebSocketHandler
            from backend.websocket.handlers.coding import CodingSessionWebSocketHandler
            from backend.websocket.handlers.knowledge import KnowledgeWebSocketHandler
            from backend.websocket.handlers.projects import ProjectWebSocketHandler
            from backend.websocket.handlers.system import SystemWebSocketHandler

            services = self._ensure_ai_services()
            responder = WebSocketResponder(
                services.project_context,
                services.coding_sessions,
                services.mission_planner,
                self.connections,
            )
            dispatcher = WebSocketDispatcher(
                services=services,
                result_sender=self.connections.send,
                result_broadcaster=self.connections.broadcast,
            )
            dispatcher.register_many(
                ChatWebSocketHandler(
                    services.agents,
                    services.database,
                    self.connections,
                    callbacks,
                    self.logger,
                ).routes(),
                domain="chat",
            )
            dispatcher.register_many(
                KnowledgeWebSocketHandler(
                    services.agents,
                    services.database,
                    self.connections,
                ).rag_routes(),
                domain="chat",
            )
            dispatcher.register_many(
                CodingSessionWebSocketHandler(
                    services.coding_sessions,
                    responder,
                    model_harness=services.model_harness,
                ).routes(),
                domain="coding",
            )
            dispatcher.register_many(
                ProjectWebSocketHandler(
                    services.project_context,
                    services.sandbox,
                    responder,
                    callbacks,
                    self.logger,
                ).routes(),
                domain="project",
            )
            dispatcher.register_many(
                SystemWebSocketHandler(
                    services.project_context,
                    self.connections,
                    callbacks,
                ).routes(),
                domain="system",
            )
            self._dispatcher = dispatcher

        self._initialized = True
        self._register_runtime_bridge_hooks()
        assert self._dispatcher is not None
        return self._dispatcher

    async def _await_pending_tasks_with_cancellation(
        self,
        ctx: WorkerContext,
        tasks_before: set[asyncio.Task[Any]],
    ) -> None:
        spawned = [
            t for t in self._pending_background_tasks if t not in tasks_before and not t.done()
        ]
        if not spawned:
            return
        cancel_waiter = asyncio.create_task(ctx.cancel_event.wait())
        try:
            gather_fut = asyncio.gather(*spawned, return_exceptions=True)
            done, _ = await asyncio.wait(
                {gather_fut, cancel_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_waiter in done:
                for t in spawned:
                    t.cancel()
                await asyncio.gather(*spawned, return_exceptions=True)
                raise TaskCancelledError("user_cancelled")
        finally:
            cancel_waiter.cancel()

    async def rpc_capabilities(
        self,
        _ctx: WorkerContext,
        _params: dict[str, Any],
    ) -> dict[str, Any]:
        dispatcher = self._ensure_initialized()
        return {
            "worker_type": self.worker_type,
            "domains": list(self.domains),
            "message_types": sorted(dispatcher.message_types),
        }

    async def rpc_domain_dispatch(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Dispatch a client message dictionary through this worker's domain handlers."""
        ctx.raise_if_cancelled()
        self._main_loop = asyncio.get_running_loop()
        raw_msg = params.get("message") if isinstance(params.get("message"), dict) else params
        message = dict(raw_msg or {})
        request_id = str(message.get("request_id") or ctx.request_id)
        message["request_id"] = request_id

        emitted_events: list[dict[str, Any]] = []
        seq_counter = [0]
        emitter = _WorkerEventStreamClient(ctx, request_id, emitted_events, seq_counter)

        msg_type = message.get("type")
        if bool(params.get("validate", True)):
            validation_err: str | None = None
            try:
                message = validate_client_message(message)
                if request_id and not message.get("request_id"):
                    message["request_id"] = request_id
                msg_type = message.get("type")
            except WebSocketPayloadError as exc:
                validation_err = str(exc)
            if validation_err:
                if isinstance(msg_type, str) and msg_type.startswith("study_"):
                    err_event = {
                        "type": "study_error",
                        "error": validation_err,
                        "message": validation_err,
                        "request_id": request_id,
                    }
                else:
                    err_event = system_message(
                        f"Mensagem IPC invalida: {validation_err}",
                        request_id=request_id,
                    )
                await emitter.emit_raw(err_event)
                return {
                    "status": "validation_error",
                    "worker_type": self.worker_type,
                    "request_id": request_id,
                    "events_emitted": len(emitted_events),
                    "events": emitted_events,
                }

        dispatcher = self._ensure_initialized()
        if isinstance(msg_type, str) and msg_type not in dispatcher.message_types:
            raise KeyError(
                f"Worker role '{self.worker_type}' does not own message type '{msg_type}'"
            )

        async def _broadcast_hook(msg: dict[str, Any]) -> None:
            await emitter.emit_raw(msg)

        token_ctx = _active_ctx_var.set(ctx)
        token_req = bind_response_request_id(request_id)
        self.connections.add_broadcast_hook(_broadcast_hook)
        tasks_before = set(self._pending_background_tasks)
        try:
            ctx.raise_if_cancelled()
            await dispatcher.dispatch(emitter, message, self.session_state)
            await self._await_pending_tasks_with_cancellation(ctx, tasks_before)
        finally:
            self.connections.remove_broadcast_hook(_broadcast_hook)
            reset_response_request_id(token_req)
            _active_ctx_var.reset(token_ctx)

        return {
            "status": "ok",
            "worker_type": self.worker_type,
            "request_id": request_id,
            "events_emitted": len(emitted_events),
            "events": emitted_events,
        }

    async def rpc_initial_sync(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Emit role-scoped initial hydration snapshots over `stream.chunk`."""
        ctx.raise_if_cancelled()
        dispatcher = self._ensure_initialized()
        request_id = str(params.get("request_id") or ctx.request_id)
        emitted_events: list[dict[str, Any]] = []
        seq_counter = [0]
        emitter = _WorkerEventStreamClient(ctx, request_id, emitted_events, seq_counter)

        sync_messages: list[dict[str, Any]] = []
        if self.worker_type == "ai":
            sync_messages.append({"type": "list_projects"})
        elif self.worker_type == "study":
            sync_messages.extend(
                [{"type": "study_list_documents"}, {"type": "study_list_collections"}]
            )
        elif self.worker_type == "mission":
            sync_messages.append(
                {"type": "mission_list", "project_id": params.get("project_id") or "ALL"}
            )

        token_req = bind_response_request_id(request_id)
        try:
            for msg in sync_messages:
                if msg["type"] in dispatcher.message_types:
                    await dispatcher.dispatch(
                        emitter,
                        {**msg, "request_id": request_id},
                        self.session_state,
                    )
        finally:
            reset_response_request_id(token_req)

        return {
            "status": "ok",
            "worker_type": self.worker_type,
            "request_id": request_id,
            "events_emitted": len(emitted_events),
            "events": emitted_events,
        }

    async def rpc_model_execute(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Direct Ollama / ModelHarness execution endpoint inside the AI worker."""
        ctx.raise_if_cancelled()
        from backend.model_harness import OutputFormat
        from backend.services.model_service import ModelExecutionService

        services = self._ensure_ai_services()
        model_service = ModelExecutionService(services.model_harness)
        fmt_raw = str(params.get("output_format") or "text").lower()
        schema = params.get("schema") if isinstance(params.get("schema"), Mapping) else None
        if fmt_raw == "json_schema" and schema is not None:
            fmt = OutputFormat.JSON_SCHEMA
        elif fmt_raw == "json":
            fmt = OutputFormat.JSON
            schema = None
        else:
            fmt = OutputFormat.TEXT
            schema = None
        response = await model_service.execute(
            provider=str(params.get("provider") or "ollama"),
            model=str(params.get("model") or "qwen2.5-coder:7b"),
            operation=str(params.get("operation") or "worker_chat"),
            system_prompt=str(params.get("system_prompt") or ""),
            user_prompt=str(params.get("user_prompt") or ""),
            conversation_messages=params.get("conversation_messages"),
            output_format=fmt,
            output_schema=schema,
            temperature=float(params.get("temperature") or 0.0),
            max_output_tokens=int(params.get("max_output_tokens") or 512),
            timeout_seconds=float(params.get("timeout_seconds") or 30.0),
            cancellation_check=lambda: ctx.is_cancelled,
        )
        return {
            "status": "ok",
            "provider": response.provider,
            "model": response.model,
            "raw_text": response.raw_text,
            "structured_output": response.structured_output,
        }

    def _workflow_ai_service(self) -> Any:
        from backend.services.model_service import ModelExecutionService
        from backend.services.workflow_ai_service import WorkflowAiService

        services = self._ensure_ai_services()
        return WorkflowAiService(ModelExecutionService(services.model_harness))

    async def _run_workflow_ai_rpc(
        self,
        op_name: str,
        ctx: WorkerContext,
        fn: Any,
        params: dict[str, Any],
        *,
        progress_callback: Callable[[str, str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        ctx.raise_if_cancelled()
        t0 = time.perf_counter()
        history_len = len(params.get("history") or []) if isinstance(params.get("history"), list) else 0
        sys.stderr.write(f"[AIWorker] workflow_ai_rpc_started op={op_name} history_len={history_len}\n")
        sys.stderr.flush()
        call_kwargs: dict[str, Any] = {
            "cancellation_check": lambda: ctx.is_cancelled,
        }
        if progress_callback is not None:
            call_kwargs["progress_callback"] = progress_callback
        try:
            result = await fn(params, **call_kwargs)
            ctx.raise_if_cancelled()
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            sys.stderr.write(
                f"[AIWorker] workflow_ai_rpc_failed op={op_name} elapsed_ms={elapsed_ms:.2f} "
                f"err_type={type(exc).__name__} err={exc}\n"
            )
            sys.stderr.flush()
            raise
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        status_val = result.get("status", "ok") if isinstance(result, dict) else "ok"
        sys.stderr.write(
            f"[AIWorker] workflow_ai_rpc_completed op={op_name} status={status_val} elapsed_ms={elapsed_ms:.2f}\n"
        )
        sys.stderr.flush()
        return result

    async def rpc_workflow_warmup(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        ctx.raise_if_cancelled()
        mode = os.getenv("ORCHESTRATOR_MODE", "local").strip().lower()
        if mode not in ("local", ""):
            return {"warmed": False, "reason": "non_local_mode"}
        t0 = time.perf_counter()
        try:
            services = self._ensure_ai_services()
            provider_impl = services.model_harness.providers.get("ollama")
            if hasattr(provider_impl, "inspect_model"):
                from backend.model_harness.contracts import OutputFormat
                from backend.services.model_service import ModelExecutionService

                ms = ModelExecutionService(services.model_harness)
                await ms.execute_local(
                    operation="workflow_warmup",
                    system_prompt="Responde apenas: ok",
                    user_prompt="ok",
                    output_format=OutputFormat.TEXT,
                    temperature=0.0,
                    max_output_tokens=16,
                    timeout_seconds=25.0,
                    thinking=False,
                    allow_recovery=False,
                    max_attempts=1,
                    extra_metadata={"skip_harness_rules": True},
                    cancellation_check=lambda: ctx.is_cancelled,
                )
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            sys.stderr.write(f"[AIWorker] workflow_warmup_completed elapsed_ms={elapsed_ms:.2f}\n")
            sys.stderr.flush()
            return {"warmed": True, "elapsed_ms": elapsed_ms}
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            sys.stderr.write(f"[AIWorker] workflow_warmup_skipped elapsed_ms={elapsed_ms:.2f} err={exc}\n")
            sys.stderr.flush()
            return {"warmed": False, "error": str(exc)}

    async def rpc_workflow_ai_interview(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._run_workflow_ai_rpc(
            "workflow.ai_interview",
            ctx,
            self._workflow_ai_service().ai_interview,
            params,
        )

    async def rpc_workflow_ai_generate(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        last_key: list[tuple[str, int, str]] = []

        def _on_progress(stage: str, message: str, metadata: dict[str, Any]) -> None:
            if ctx.is_cancelled:
                return
            nodes_cnt = int(metadata.get("nodes_detected") or 0)
            key = (stage, nodes_cnt, message)
            if last_key and last_key[-1] == key:
                return
            last_key[:] = [key]
            ctx.emit_progress(stage, 0.0, message=message, metadata=metadata)

        return await self._run_workflow_ai_rpc(
            "workflow.ai_generate",
            ctx,
            self._workflow_ai_service().ai_generate,
            params,
            progress_callback=_on_progress,
        )

    async def rpc_workflow_ai_modify(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._run_workflow_ai_rpc(
            "workflow.ai_modify",
            ctx,
            self._workflow_ai_service().ai_modify,
            params,
        )

    async def rpc_workflow_ai_propose_node(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._run_workflow_ai_rpc(
            "workflow.ai_propose_node",
            ctx,
            self._workflow_ai_service().ai_propose_node,
            params,
        )

    async def rpc_workflow_agent_step(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._run_workflow_ai_rpc(
            "workflow.agent_step",
            ctx,
            self._workflow_ai_service().execute_agent_step,
            params,
        )

    async def rpc_workflow_http_request(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        ctx.raise_if_cancelled()
        return await self._workflow_ai_service().execute_ssrf_safe_http(params)

    async def rpc_mcp_http_rpc(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute SSRF-validated MCP Streamable HTTP discovery or tool call."""
        from services.mcp_bridge import call_mcp_http_tool, discover_mcp_http_server

        ctx.raise_if_cancelled()
        op = str(params.get("operation") or "").strip().lower()
        url = str(params.get("url") or "").strip()
        headers = params.get("headers") if isinstance(params.get("headers"), dict) else {}
        timeout = float(params.get("timeout_seconds") or 25.0)
        if op == "discover":
            return await discover_mcp_http_server(
                url=url,
                headers=headers,
                timeout_seconds=timeout,
            )
        if op == "call_tool":
            tool_name = str(params.get("tool_name") or "").strip()
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            return await call_mcp_http_tool(
                url=url,
                tool_name=tool_name,
                arguments=arguments,
                headers=headers,
                timeout_seconds=timeout,
            )
        raise ValueError(f"Operação mcp.http_rpc desconhecida: {op}")

    async def rpc_mcp_oauth_discover(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Discover OAuth 2.0 metadata (RFC 9728 / RFC 8414 / DCR) for an SSRF-validated MCP origin."""
        from services.mcp_bridge import discover_oauth_metadata

        ctx.raise_if_cancelled()
        return await discover_oauth_metadata(
            mcp_url=str(params.get("mcp_url") or "").strip(),
            connector_id=str(params.get("connector_id") or "").strip(),
            preset_id=str(params.get("preset_id") or "").strip() or None,
            redirect_uri=str(params.get("redirect_uri") or "").strip(),
            client_name=str(params.get("client_name") or "JARVIS OS Desktop").strip(),
            client_id=str(params.get("client_id") or "").strip() or None,
            scopes=str(params.get("scopes") or "").strip() or None,
            timeout_seconds=float(params.get("timeout_seconds") or 15.0),
        )

    async def rpc_mcp_oauth_exchange(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Exchange an OAuth 2.0 PKCE authorization code for an access token."""
        from services.mcp_bridge import exchange_oauth_code

        ctx.raise_if_cancelled()
        return await exchange_oauth_code(
            token_endpoint=str(params.get("token_endpoint") or "").strip(),
            code=str(params.get("code") or "").strip(),
            redirect_uri=str(params.get("redirect_uri") or "").strip(),
            client_id=str(params.get("client_id") or "").strip(),
            client_secret=str(params.get("client_secret") or "").strip() or None,
            code_verifier=str(params.get("code_verifier") or "").strip(),
            timeout_seconds=float(params.get("timeout_seconds") or 20.0),
        )

    async def rpc_study_refresh_catalog(
        self,
        ctx: WorkerContext,
        _params: dict[str, Any],
    ) -> dict[str, Any]:
        ctx.raise_if_cancelled()
        self._ensure_initialized()
        svc = getattr(self._services, "study_service", None)
        docs = svc.list_documents() if svc is not None else []
        collections = svc.list_collections() if svc is not None else []
        return {
            "status": "ok",
            "documents_count": len(docs),
            "collections_count": len(collections),
        }

    async def rpc_voice_status(
        self,
        ctx: WorkerContext,
        _params: dict[str, Any],
    ) -> dict[str, Any]:
        ctx.raise_if_cancelled()
        self._main_loop = asyncio.get_running_loop()
        voice_rt = getattr(self, "_voice_runtime", None)
        active = bool(
            getattr(voice_rt, "is_running", getattr(voice_rt, "is_listening", False))
        )
        payload = (
            voice_rt.get_status_payload()
            if voice_rt is not None and callable(getattr(voice_rt, "get_status_payload", None))
            else {}
        )
        raw_mode = (os.getenv("VOICE_MODE") or "gemini_live").strip().lower()
        mode = "none" if raw_mode == "none" else "gemini_live"
        return {
            "status": "ok",
            "worker_type": "voice",
            **({k: v for k, v in payload.items() if k not in ("type", "status", "mode")}),
            "capture_mode": payload.get("mode", "hands_free"),
            "engine": payload.get("engine", mode),
            "mode": mode,
            "active": active,
            "voice_status": payload.get("status", "offline"),
        }

    async def rpc_execute_action(
        self,
        ctx: WorkerContext,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute one Action Bus validated envelope in the owning domain worker."""
        from workers.common.action_bus import (
            ActionResult,
            ActionState,
            bind_action_bus_trace,
        )

        ctx.raise_if_cancelled()
        self._main_loop = asyncio.get_running_loop()
        action = str(params.get("action") or "").strip()
        action_params = dict(params.get("params") or {})
        meta = dict(params.get("_action_bus") or {})
        request_id = str(meta.get("request_id") or ctx.request_id)
        operation_id = str(meta.get("operation_id") or "") or None
        caller_role = str(meta.get("caller_role") or "") or None
        hop_count = int(meta.get("hop_count") or 0)
        visited_roles = [
            str(r) for r in (meta.get("visited_roles") or []) if str(r).strip()
        ]

        with bind_action_bus_trace(meta):
            if self.worker_type == "ai":
                if action == "app.open_local":
                    res = await self._action_open_local_app(
                        request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()
                if action == "ai.orchestrate":
                    res = await self._action_ai_orchestrate(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()
                if action == "computer.perceive":
                    res = await self._action_computer_perceive(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()
                if action == "computer.interact":
                    res = await self._action_computer_interact(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params, meta
                    )
                    return res.to_dict()
                if action == "computer.run_task":
                    res = await self._action_computer_run_task(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()

            elif self.worker_type == "study":
                if action == "study.execute":
                    res = await self._action_study_execute(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()

            elif self.worker_type == "mission":
                if action == "mission.query":
                    res = await self._action_mission_query(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()
                if action == "mission.execute":
                    res = await self._action_mission_execute(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()
                if action == "orchestration.plan":
                    res = await self._action_orchestration_plan(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()
                if action == "orchestration.query":
                    res = await self._action_orchestration_query(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()
                if action == "orchestration.execute":
                    res = await self._action_orchestration_execute(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params, meta
                    )
                    return res.to_dict()
                if action == "orchestration.cancel":
                    res = await self._action_orchestration_cancel(
                        ctx, request_id, operation_id, caller_role, hop_count, visited_roles, action_params
                    )
                    return res.to_dict()

            return ActionResult(
                request_id=request_id,
                action=action or "unknown",
                state=ActionState.REJECTED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                error={
                    "code": "ACTION_NOT_OWNED_BY_WORKER",
                    "message": f"Worker '{self.worker_type}' não executa a ação '{action}'.",
                },
            ).to_dict()

    async def _action_open_local_app(
        self,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        from backend.services.local_app_service import resolve_and_open_local_application
        from workers.common.action_bus import ActionResult, ActionState

        target = params.get("app_request") or params.get("target") or params.get("prompt")
        outcome = await resolve_and_open_local_application(
            target,
            working_directory=self.project_root,
        )
        ok = bool(outcome.get("ok"))
        return ActionResult(
            request_id=request_id,
            action="app.open_local",
            state=ActionState.SUCCEEDED if ok else ActionState.FAILED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result=outcome if ok else None,
            error=(
                None
                if ok
                else {
                    "code": "LOCAL_APP_OPEN_FAILED",
                    "message": str(outcome.get("details") or "Falha ao abrir aplicação local."),
                }
            ),
        )

    async def _action_ai_orchestrate(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        from backend.services.model_service import ModelExecutionService
        from backend.services.orchestration_runtime import (
            OrchestrationCallbacks,
            OrchestrationService,
        )
        from backend.server_helpers import build_template_payload
        from workers.common.action_bus import ActionResult, ActionState

        self._ensure_initialized()
        svc = self._ensure_ai_services()
        prompt = str(params.get("prompt") or "").strip()
        if not prompt:
            return ActionResult.rejected(
                "ai.orchestrate",
                "Parâmetro 'prompt' obrigatório.",
                code="INVALID_PARAMS",
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )

        emitted: list[dict[str, Any]] = []
        seq = [0]
        emitter = _WorkerEventStreamClient(ctx, request_id, emitted, seq)

        async def _hook(msg: dict[str, Any]) -> None:
            await emitter.emit_raw(msg)

        async def _broadcast_state(val: str) -> None:
            await self.connections.broadcast({"type": "state", "value": val})

        async def _open_local(app_req: Any) -> Any:
            from backend.services.local_app_service import open_local_application

            return await open_local_application(app_req, working_directory=self.project_root)

        def _run_in_loop(coro: Any) -> Any:
            loop = asyncio.get_running_loop()
            t = loop.create_task(coro)
            self._pending_background_tasks.add(t)
            t.add_done_callback(self._pending_background_tasks.discard)
            return t

        ctx.emit_progress("running", 0.0, message="A iniciar orquestração AI.")
        self.connections.add_broadcast_hook(_hook)
        tasks_before = set(self._pending_background_tasks)
        try:
            orch = OrchestrationService(
                services=svc,
                models=ModelExecutionService(svc.model_harness),
                connections=self.connections,
                callbacks=OrchestrationCallbacks(
                    broadcast_state=_broadcast_state,
                    open_local_application=_open_local,
                    run_in_main_loop=_run_in_loop,
                    on_agent_message=lambda s, r, c: _run_in_loop(
                        self.connections.broadcast(
                            {"type": "chat", "sender": s.upper(), "role": r, "content": c}
                        )
                    ),
                    on_file_update=lambda f, c: _run_in_loop(
                        self.connections.broadcast(
                            {"type": "file_update", "filename": f, "content": c}
                        )
                    ),
                    on_kanban_update=lambda cid, st: _run_in_loop(
                        self.connections.broadcast(
                            {"type": "kanban_update", "card_id": cid, "status": st}
                        )
                    ),
                    build_template_payload=lambda name: build_template_payload(
                        name, agents_module=getattr(svc, "agents", None)
                    ),
                ),
                conversation_history=self._conversation_history,
                logger=self.logger,
            )
            await orch.run_task(
                prompt,
                int(params.get("session_id") or 1),
                params.get("project_id"),
                correlation_id=str(params.get("correlation_id") or request_id),
                study_context=params.get("study_context") if isinstance(params.get("study_context"), dict) else None,
                chat_session_id=params.get("chat_session_id"),
            )
            await self._await_pending_tasks_with_cancellation(ctx, tasks_before)
        except Exception as exc:
            return ActionResult(
                request_id=request_id,
                action="ai.orchestrate",
                state=ActionState.FAILED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                error={"code": "AI_ORCHESTRATION_FAILED", "message": str(exc)},
            )
        finally:
            self.connections.remove_broadcast_hook(_hook)

        return ActionResult(
            request_id=request_id,
            action="ai.orchestrate",
            state=ActionState.SUCCEEDED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result={
                "events_emitted": len(emitted),
                "events": emitted,
            },
        )

    async def _action_study_execute(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        from workers.common.action_bus import ActionResult, ActionState

        ctx.raise_if_cancelled()
        self._ensure_initialized()
        study_svc = getattr(self._services, "study_service", None)
        if study_svc is None:
            return ActionResult.unavailable(
                "study.execute",
                "StudyService não está inicializado no StudyWorker.",
                code="STUDY_SERVICE_UNAVAILABLE",
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )

        tool_name = str(params.get("tool_name") or "").strip()
        arguments = dict(params.get("arguments") or {})
        chat_session_id = params.get("chat_session_id")
        require_chat_session = bool(params.get("require_chat_session", False))

        if tool_name == "study_handle_directive":
            from services.study_integration import get_study_coordinator

            coord = get_study_coordinator(study_svc)
            study_res = await coord.handle_directive(
                prompt=str(arguments.get("prompt") or ""),
                chat_session_id=chat_session_id,
                correlation_id=str(arguments.get("correlation_id") or request_id),
                ui_study_context=arguments.get("ui_study_context") if isinstance(arguments.get("ui_study_context"), dict) else None,
                history=arguments.get("history") if isinstance(arguments.get("history"), list) else None,
                allow_background=False,
            )
            payload = study_res.to_dict()
            payload["study_card"] = study_res.to_study_card()
        else:
            from agents.study_tools import execute_study_tool

            raw_json = await execute_study_tool(
                tool_name,
                arguments,
                study_service=study_svc,
                chat_session_id=chat_session_id,
                require_chat_session=require_chat_session,
            )
            payload = json.loads(raw_json)

        status_upper = str(payload.get("status") or "").upper()
        if status_upper in {"FAILED", "ERROR"}:
            return ActionResult(
                request_id=request_id,
                action="study.execute",
                state=ActionState.FAILED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                error={
                    "code": str(payload.get("error_code") or "STUDY_EXECUTION_FAILED"),
                    "message": str(
                        payload.get("error_message")
                        or payload.get("summary_markdown")
                        or "Falha ao executar ação de estudo."
                    ),
                },
            )
        if status_upper == "NEEDS_CLARIFICATION":
            return ActionResult(
                request_id=request_id,
                action="study.execute",
                state=ActionState.REJECTED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                result=payload,
                error={
                    "code": str(payload.get("error_code") or "NEEDS_CLARIFICATION"),
                    "message": str(
                        payload.get("error_message")
                        or payload.get("summary_markdown")
                        or "Clarificação necessária."
                    ),
                },
            )

        return ActionResult(
            request_id=request_id,
            action="study.execute",
            state=ActionState.SUCCEEDED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result=payload,
        )

    async def _action_mission_query(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        from workers.common.action_bus import ActionResult, ActionState

        ctx.raise_if_cancelled()
        self._ensure_initialized()
        planner = getattr(self._services, "mission_planner", None)
        mission_state = getattr(planner, "mission_state", None) if planner else None
        if mission_state is None:
            return ActionResult.unavailable(
                "mission.query",
                "MissionStateStore não está inicializado no MissionWorker.",
                code="MISSION_STATE_UNAVAILABLE",
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )

        op = str(params.get("operation") or "list").strip()
        project_id = str(params.get("project_id") or "default-project").strip() or "default-project"
        mission_id = str(params.get("mission_id") or "").strip()

        if op == "get":
            try:
                loaded = await asyncio.to_thread(
                    mission_state.load_mission, project_id, mission_id
                )
            except Exception as exc:
                return ActionResult(
                    request_id=request_id,
                    action="mission.query",
                    state=ActionState.FAILED,
                    target_role=self.worker_type,
                    caller_role=caller_role,
                    operation_id=operation_id,
                    hop_count=hop_count,
                    visited_roles=visited_roles,
                    error={"code": "MISSION_NOT_FOUND", "message": str(exc)},
                )
            return ActionResult(
                request_id=request_id,
                action="mission.query",
                state=ActionState.SUCCEEDED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                result=loaded,
            )

        if project_id.upper() in {"ALL", "*"} and hasattr(planner, "list_all_missions"):
            missions = await asyncio.to_thread(planner.list_all_missions)
        elif project_id.upper() in {"ALL", "*"} and hasattr(mission_state, "list_all_missions"):
            missions = await asyncio.to_thread(mission_state.list_all_missions)
        elif hasattr(planner, "list_missions"):
            missions = await asyncio.to_thread(planner.list_missions, project_id)
        else:
            missions = await asyncio.to_thread(mission_state.list_missions, project_id)

        payload: dict[str, Any] = {
            "project_id": project_id,
            "missions": missions,
            "count": len(missions) if isinstance(missions, list) else 0,
        }
        return ActionResult(
            request_id=request_id,
            action="mission.query",
            state=ActionState.SUCCEEDED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result=payload,
        )

    async def _action_mission_execute(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        from workers.common.action_bus import ActionResult, ActionState

        ctx.raise_if_cancelled()
        self._ensure_initialized()
        planner = getattr(self._services, "mission_planner", None)
        mission_state = getattr(planner, "mission_state", None) if planner else None
        if mission_state is None:
            return ActionResult.unavailable(
                "mission.execute",
                "MissionStateStore não está inicializado no MissionWorker.",
                code="MISSION_STATE_UNAVAILABLE",
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )

        prompt = str(params.get("prompt") or "").strip()
        target_proj = str(params.get("project_id") or "default-project").strip() or "default-project"
        correlation_id = str(params.get("correlation_id") or request_id)
        title = str(params.get("title") or prompt[:80] or "Missão").strip()
        objective = str(params.get("objective") or prompt).strip()
        session_id = int(params.get("session_id") or 1)

        from intelligence.mission_understanding import (
            PreExecutionUnderstandingEngine,
            UnderstandingStatus,
        )
        from security.delivery_governance.decision_model import (
            DecisionEngine,
            TaskFeasibilityStatus,
        )

        decision = DecisionEngine.evaluate(prompt, project_id=target_proj, history=[])
        mission_id = f"m_{correlation_id}"
        understanding = PreExecutionUnderstandingEngine.analyze(
            prompt=prompt,
            mission_id=mission_id,
            project_context={"project_id": target_proj},
        )
        if understanding.status != UnderstandingStatus.READY and decision.feasibility != TaskFeasibilityStatus.PARTIALLY_FEASIBLE:
            return ActionResult(
                request_id=request_id,
                action="mission.execute",
                state=ActionState.REJECTED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                error={
                    "code": understanding.status.value,
                    "message": understanding.rejection_reason or "Missão bloqueada pelo Pre-Execution Intelligence.",
                },
            )

        proj_dir = os.path.join(mission_state.projects_root, target_proj)
        os.makedirs(proj_dir, exist_ok=True)
        await asyncio.to_thread(
            mission_state.create_mission,
            project_id=target_proj,
            title=title,
            objective=objective,
            description=f"Missão via Action Bus [Correlation: {correlation_id}]:\n{prompt}",
            current_phase="READY",
            metadata={
                "source": "action_bus",
                "correlation_id": correlation_id,
                "session_id": session_id,
                "understanding": understanding.to_dict(),
            },
            mission_id=mission_id,
        )
        wp_id = f"wp_{correlation_id}"
        crit_id = f"crit_{correlation_id}"
        await asyncio.to_thread(
            mission_state.create_work_package,
            project_id=target_proj,
            mission_id=mission_id,
            title=f"Execução: {title}",
            description=objective,
            type="GENERIC",
            work_package_id=wp_id,
            required=True,
            metadata={"correlation_id": correlation_id},
        )
        await asyncio.to_thread(
            mission_state.create_criterion,
            project_id=target_proj,
            mission_id=mission_id,
            owner_type="WORK_PACKAGE",
            owner_id=wp_id,
            description=f"Critério de execução concluída para '{title}'",
            required=True,
            criterion_id=crit_id,
        )
        latest = await asyncio.to_thread(mission_state.load_mission, target_proj, mission_id)
        await asyncio.to_thread(
            mission_state.set_mission_status,
            target_proj,
            mission_id,
            "READY",
            expected_version=latest["mission"]["version"],
        )

        return ActionResult(
            request_id=request_id,
            action="mission.execute",
            state=ActionState.SUCCEEDED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result={
                "status": "READY",
                "mission_id": mission_id,
                "project_id": target_proj,
                "work_package_id": wp_id,
                "message": f"Missão '{title}' ({mission_id}) criada e preparada em MissionWorker.",
            },
        )

    def _computer_agent_instance(self) -> Any:
        if self._computer_agent is None:
            from services.computer_agent import ComputerAgent

            self._computer_agent = ComputerAgent(
                on_context_update=lambda ctx_d: self._emit_background_event(
                    {"type": "computer_context_updated", "context": ctx_d}
                )
            )
        return self._computer_agent

    def _orchestrator_instance(self) -> Any:
        if self._orchestrator is None:
            from agents.agent_profiles import create_default_agent_profile_registry
            from services.multi_module_orchestrator import MultiModuleOrchestrator
            from services.multi_module_orchestrator.persistence import OrchestrationRunStore
            from workers.common.action_bus import ActionBusClient

            profiles = create_default_agent_profile_registry()

            class _WorkerActionBusAdapter:
                async def dispatch_action(self_adapter, action: str, params: dict[str, Any], **kwargs: Any) -> Any:
                    from workers.common.stdio_rpc import get_active_rpc_server

                    kwargs.setdefault("rpc_server", get_active_rpc_server())
                    return await ActionBusClient.dispatch_action(action, params, **kwargs)

            async def _specialist_runner(step: Any, inputs: dict[str, Any]) -> dict[str, Any]:
                # Integrate real AgentProfile + WorkflowAiService; never fabricate
                # synthetic success or degraded fallback when services fail or are uninitialized.
                try:
                    profile = profiles.get(step.owner_agent)
                    role_label = profile.role
                except KeyError:
                    role_label = step.owner_agent
                if self._services is None:
                    return {
                        "ok": False,
                        "status": "FAILED",
                        "error_code": "SPECIALIST_SERVICES_UNAVAILABLE",
                        "reason": "RuntimeServices não inicializado no worker para executar etapa de agente especialista.",
                        "agent_id": step.owner_agent,
                        "agent_role": role_label,
                        "module": step.module,
                        "action": step.action,
                    }
                try:
                    wf_ai = self._workflow_ai_service()
                    step_result = await wf_ai.execute_agent_step(
                        {
                            "agent_id": step.owner_agent if step.owner_agent != "computer" else "auto",
                            "task_kind": step.module.upper(),
                            "prompt": f"{step.title}: {json.dumps(inputs, ensure_ascii=False)}",
                            "upstream": inputs.get("upstream_outputs") or {},
                            "output_format": "json",
                        }
                    )
                    if not isinstance(step_result, dict):
                        return {
                            "ok": False,
                            "status": "FAILED",
                            "error_code": "SPECIALIST_INVALID_RESULT",
                            "reason": "WorkflowAiService.execute_agent_step devolveu resultado inválido.",
                            "agent_id": step.owner_agent,
                            "agent_role": role_label,
                            "module": step.module,
                            "action": step.action,
                        }
                    if step_result.get("ok") is False or str(step_result.get("status") or "").upper() == "FAILED":
                        return {
                            **step_result,
                            "ok": False,
                            "status": "FAILED",
                            "error_code": str(step_result.get("error_code") or "SPECIALIST_EXECUTION_FAILED"),
                            "reason": str(
                                step_result.get("reason")
                                or step_result.get("error")
                                or "Etapa de agente especialista falhou."
                            ),
                        }
                    return {"ok": True, **step_result}
                except Exception as exc:
                    return {
                        "ok": False,
                        "status": "FAILED",
                        "error_code": "SPECIALIST_EXECUTION_FAILED",
                        "reason": str(exc) or exc.__class__.__name__,
                        "agent_id": step.owner_agent,
                        "agent_role": role_label,
                        "module": step.module,
                        "action": step.action,
                    }

            _specialist_runner._jarvis_default_runner = True  # type: ignore[attr-defined]
            self._orchestrator = MultiModuleOrchestrator(
                store=OrchestrationRunStore(project_root=self.project_root),
                computer_agent=self._computer_agent_instance(),
                action_bus_client=_WorkerActionBusAdapter(),
                specialist_executor=_specialist_runner,
                event_emitter=lambda ev: self._emit_background_event(ev),
                project_root=self.project_root,
            )
        return self._orchestrator

    async def _action_computer_perceive(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        from workers.common.action_bus import ActionResult, ActionState

        ctx.raise_if_cancelled()
        agent = self._computer_agent_instance()
        continuous = params.get("continuous")
        surface = str(params.get("surface") or "auto")
        if continuous is True:
            ctx_dict = await agent.start_continuous_perception(
                interval_ms=int(params.get("interval_ms") or 1000),
                surface=surface,
            )
        else:
            if continuous is False and agent.perception_loop.is_running:
                await agent.stop_continuous_perception()
            ctx_dict = await agent.perceive(
                surface=surface,
                url=params.get("url"),
                expectations=params.get("expectations") if isinstance(params.get("expectations"), dict) else None,
            )

        observed = ctx_dict.get("observed_state") or {}
        self._emit_background_event({"type": "computer_context_updated", "context": ctx_dict})
        return ActionResult(
            request_id=request_id,
            action="computer.perceive",
            state=ActionState.SUCCEEDED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result={
                "capture_available": bool(observed.get("capture_available")),
                "surface": observed.get("surface"),
                "unavailable_reason": observed.get("unavailable_reason"),
                "context": ctx_dict,
            },
        )

    async def _action_computer_interact(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
        meta: dict[str, Any],
    ) -> Any:
        from workers.common.action_bus import ActionResult, ActionState
        from workers.common.stdio_rpc import get_active_rpc_server

        ctx.raise_if_cancelled()
        base_agent = self._computer_agent_instance()
        rust_perm_id = str(meta.get("permission_request_id") or "").strip() or None
        rpc_srv = get_active_rpc_server()

        # When dispatched through Rust ActionBus, Rust already authorized & consumed rust_perm_id.
        # Keep replay guard and dangerous-input detection active; never bypass when grant is missing.
        # Pass the per-call evaluator into interact() (inside self._lock) instead of mutating
        # shared instance state on base_agent, preventing concurrent request clobbering/leaks.
        call_evaluator: Any = None
        if rust_perm_id and meta.get("request_id"):
            async def _rust_bus_evaluator(**kwargs: Any) -> dict[str, Any]:
                supplied = str(kwargs.get("permission_request_id") or "").strip()
                if supplied and supplied == rust_perm_id:
                    return {
                        "allowed": True,
                        "request_id": rust_perm_id,
                        "authorizer": "rust_action_bus_permission_gateway",
                    }
                return {
                    "allowed": False,
                    "code": "PERMISSION_REQUIRED",
                    "reason": "Grant verificável do PermissionGateway em falta.",
                }

            call_evaluator = _rust_bus_evaluator

        interaction_params = dict(params.get("params") or {})
        for flat_key in (
            "target_id",
            "selector",
            "automation_id",
            "control_name",
            "url",
            "target",
            "text",
            "keys",
            "hotkey",
            "window_title",
            "x",
            "y",
            "delta_x",
            "delta_y",
            "clicks",
            "button",
            "surface",
        ):
            if flat_key in params and flat_key not in interaction_params:
                interaction_params[flat_key] = params[flat_key]

        outcome = await base_agent.interact(
            operation=str(params.get("operation") or ""),
            params=interaction_params,
            preconditions=params.get("preconditions") if isinstance(params.get("preconditions"), dict) else None,
            postconditions=params.get("postconditions") if isinstance(params.get("postconditions"), dict) else None,
            method=str(params.get("method") or "auto"),
            permission_request_id=rust_perm_id,
            caller_role=caller_role or "ai",
            rpc_server=rpc_srv,
            permission_evaluator=call_evaluator,
        )
        res_dict = outcome.to_dict()
        res_dict["context"] = base_agent.context.to_dict()

        if outcome.status == "SUCCEEDED":
            state = ActionState.SUCCEEDED
        elif outcome.status == "WAITING_APPROVAL":
            state = ActionState.WAITING_APPROVAL
        elif outcome.status == "REJECTED":
            state = ActionState.REJECTED
        elif outcome.status == "UNAVAILABLE":
            state = ActionState.UNAVAILABLE
        else:
            state = ActionState.FAILED

        return ActionResult(
            request_id=request_id,
            action="computer.interact",
            state=state,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result=res_dict if outcome.ok else None,
            error=(
                None
                if outcome.ok
                else {
                    "code": outcome.error_code or outcome.status,
                    "message": outcome.message,
                    "details": res_dict,
                }
            ),
        )

    async def _action_computer_run_task(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        """Governed multi-step Computer Agent execution delegating to ChatMissionBridge._handle_computer_action.

        Every mutating desktop step inside `_handle_computer_action` independently obtains
        explicit HITL approval via Rust `PermissionGateway` (`request_approval` + `computer.interact`).
        """
        from backend.services.chat_mission_bridge import (
            ChatIntentType,
            ChatMissionBridge,
            ResolvedChatRequest,
        )
        from backend.services.model_service import ModelExecutionService
        from workers.common.action_bus import ActionResult, ActionState
        from workers.common.stdio_rpc import get_active_rpc_server

        ctx.raise_if_cancelled()
        goal = str(params.get("goal") or "").strip()
        if not goal:
            return ActionResult.rejected(
                "computer.run_task",
                "Parâmetro 'goal' obrigatório para computer.run_task.",
                code="INVALID_PARAMS",
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )
        if len(goal) > 2048:
            return ActionResult.rejected(
                "computer.run_task",
                "Parâmetro 'goal' excede o limite de 2048 caracteres.",
                code="INVALID_PARAMS",
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )

        raw_max_steps = params.get("max_steps")
        if raw_max_steps is None:
            max_steps = 5
        elif isinstance(raw_max_steps, bool) or not isinstance(raw_max_steps, int) or not (1 <= raw_max_steps <= 6):
            return ActionResult.rejected(
                "computer.run_task",
                "Parâmetro 'max_steps' deve ser um inteiro entre 1 e 6.",
                code="INVALID_PARAMS",
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )
        else:
            max_steps = raw_max_steps

        svc = self._ensure_ai_services()
        models = ModelExecutionService(svc.model_harness)
        correlation_id = str(operation_id or request_id)
        rpc_srv = get_active_rpc_server()
        emitted: list[dict[str, Any]] = []

        async def _hook(msg: dict[str, Any]) -> None:
            normalized = normalize_ws_message(msg) if isinstance(msg.get("type"), str) else dict(msg)
            if request_id and not normalized.get("request_id"):
                normalized["request_id"] = request_id
            emitted.append(normalized)
            if rpc_srv is not None:
                try:
                    rpc_srv.writer.send_worker_event(normalized)
                except Exception as emit_exc:
                    self.logger.debug("computer_run_task_event_emit_failed err=%s", emit_exc)

        async def _broadcast_state(val: str) -> None:
            await self.connections.broadcast({"type": "state", "value": val})

        bridge = ChatMissionBridge(
            mission_state=getattr(svc.mission_planner, "mission_state", None) if svc.mission_planner else None,  # type: ignore[arg-type]
            project_context=getattr(svc, "project_context", None),
            orchestration_service=SimpleNamespace(models=models),
            connections=self.connections,
            callbacks=SimpleNamespace(
                broadcast_state=_broadcast_state,
                get_computer_agent=self._computer_agent_instance,
            ),
            logger=self.logger,
        )

        resolved = ResolvedChatRequest(
            raw_prompt=goal,
            intent=ChatIntentType.COMPUTER_ACTION,
            title=goal[:80] or "Tarefa de Ecrã",
            objective=goal,
            planned_action="computer_agent_action",
            requires_mission=False,
            requires_model=True,
            requires_approval=True,
            context_reference={
                "screen_context": {
                    "active_domain": "screen",
                    "source": caller_role or "voice",
                }
            },
        )

        ctx.emit_progress("running", 0.0, message=f"A iniciar tarefa de computador: {goal[:80]}")
        token_ctx = _active_ctx_var.set(ctx)
        self.connections.add_broadcast_hook(_hook)
        try:
            outcome = await bridge._handle_computer_action(
                prompt=goal,
                resolved=resolved,
                correlation_id=correlation_id,
                screen_context={"active_domain": "screen", "source": caller_role or "voice"},
                max_steps=max_steps,
            )
        except (asyncio.CancelledError, TaskCancelledError):
            raise
        except Exception as exc:
            return ActionResult(
                request_id=request_id,
                action="computer.run_task",
                state=ActionState.FAILED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                result={
                    "status": "FAILED",
                    "goal": goal,
                    "steps_executed": [],
                    "steps_count": 0,
                    "correlation_id": correlation_id,
                    "events_emitted": len(emitted),
                },
                error={
                    "code": "COMPUTER_TASK_FAILED",
                    "message": str(exc) or exc.__class__.__name__,
                },
            )
        finally:
            self.connections.remove_broadcast_hook(_hook)
            _active_ctx_var.reset(token_ctx)

        outcome_dict = dict(outcome) if isinstance(outcome, Mapping) else {}
        status_upper = str(outcome_dict.get("status") or "FAILED").strip().upper()
        steps_executed = list(outcome_dict.get("steps_executed") or [])
        summary_text = str(
            outcome_dict.get("result")
            or outcome_dict.get("reason")
            or outcome_dict.get("error")
            or ""
        ).strip()

        base_payload: dict[str, Any] = {
            "status": status_upper,
            "goal": goal,
            "steps_executed": steps_executed,
            "steps_count": len(steps_executed),
            "summary": summary_text,
            "correlation_id": correlation_id,
            "events_emitted": len(emitted),
        }

        if status_upper == "COMPLETED":
            return ActionResult(
                request_id=request_id,
                action="computer.run_task",
                state=ActionState.SUCCEEDED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                result=base_payload,
            )

        if status_upper in {"REFUSED", "REJECTED", "WAITING_FOR_APPROVAL"}:
            reason_msg = summary_text or "Tarefa de computador recusada ou bloqueada pelo PermissionGateway."
            reason_lower = reason_msg.lower()
            if status_upper == "WAITING_FOR_APPROVAL":
                err_code = "PERMISSION_GATEWAY_UNAVAILABLE"
            elif "política" in reason_lower or "policy" in reason_lower or "bloquead" in reason_lower:
                err_code = "PERMISSION_BLOCKED_BY_POLICY"
            else:
                err_code = "PERMISSION_DENIED"
            return ActionResult(
                request_id=request_id,
                action="computer.run_task",
                state=ActionState.REJECTED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                result=base_payload,
                error={
                    "code": err_code,
                    "message": reason_msg,
                },
            )

        err_msg = summary_text or "Falha ao executar tarefa multi-passo no computador."
        return ActionResult(
            request_id=request_id,
            action="computer.run_task",
            state=ActionState.FAILED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result=base_payload,
            error={
                "code": "COMPUTER_TASK_FAILED",
                "message": err_msg,
            },
        )

    async def _action_orchestration_plan(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        from services.multi_module_orchestrator import PlanValidationError
        from workers.common.action_bus import ActionResult, ActionState

        ctx.raise_if_cancelled()
        orch = self._orchestrator_instance()
        try:
            auto_decompose = bool(params.get("auto_decompose", False))
            execution_mode = str(params.get("execution_mode") or ("parallel_swarm" if auto_decompose else "sequential"))
            max_concurrency = int(params.get("max_concurrency") or 4)
            reasoning_mode = str(params.get("reasoning_mode") or "auto")
            llm_provider = str(params.get("llm_provider") or "auto")
            if auto_decompose and not params.get("steps"):
                roles_raw = params.get("swarm_roles")
                roles_list = [str(r) for r in roles_raw] if isinstance(roles_raw, list) else None
                record = orch.create_swarm_plan(
                    goal=str(params.get("goal") or ""),
                    roles=roles_list,
                    include_browser_qa=bool(params.get("include_browser_qa", True)),
                    include_document_synthesis=bool(params.get("include_document_synthesis", True)),
                    max_concurrency=max_concurrency,
                    reasoning_mode=reasoning_mode,
                    llm_provider=llm_provider,
                    proposer=str(params.get("proposer") or "alex"),
                    caller_role=caller_role or "mission",
                    operation_id=operation_id,
                    run_id=params.get("run_id"),
                )
            else:
                record = orch.create_plan(
                    goal=str(params.get("goal") or ""),
                    steps=params.get("steps") if isinstance(params.get("steps"), list) else None,
                    proposer=str(params.get("proposer") or "alex"),
                    caller_role=caller_role or "mission",
                    operation_id=operation_id,
                    run_id=params.get("run_id"),
                    execution_mode=execution_mode,
                    max_concurrency=max_concurrency,
                    reasoning_mode=reasoning_mode,
                    llm_provider=llm_provider,
                )
        except PlanValidationError as exc:
            return ActionResult.rejected(
                "orchestration.plan",
                exc.message,
                code=exc.code,
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )

        run_dict = record.to_dict()
        self._emit_background_event(
            {
                "type": "orchestration_status",
                "run_id": record.run_id,
                "operation_id": operation_id,
                "status": record.status,
                "progress_percentage": record.progress_percentage(),
                "run": run_dict,
            }
        )
        return ActionResult(
            request_id=request_id,
            action="orchestration.plan",
            state=ActionState.SUCCEEDED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result={"run_id": record.run_id, "run": run_dict},
        )

    async def _action_orchestration_query(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        from workers.common.action_bus import ActionResult, ActionState

        ctx.raise_if_cancelled()
        orch = self._orchestrator_instance()
        op = str(params.get("operation") or "list").strip().lower()
        if op == "llm_status":
            return ActionResult(
                request_id=request_id,
                action="orchestration.query",
                state=ActionState.SUCCEEDED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                result=orch.get_llm_status(
                    reasoning_mode=str(params.get("reasoning_mode") or "auto"),
                    llm_provider=str(params.get("llm_provider") or "auto"),
                    max_concurrency=int(params.get("max_concurrency") or 4),
                ),
            )
        if op == "capabilities":
            return ActionResult(
                request_id=request_id,
                action="orchestration.query",
                state=ActionState.SUCCEEDED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                result=orch.list_capabilities(),
            )
        if op == "get":
            run_id = str(params.get("run_id") or "").strip()
            rec = orch.get_run(run_id)
            if rec is None:
                return ActionResult.rejected(
                    "orchestration.query",
                    f"Execução multi-módulo `{run_id}` não encontrada.",
                    code="ORCHESTRATION_RUN_NOT_FOUND",
                    request_id=request_id,
                    target_role=self.worker_type,
                    caller_role=caller_role,
                )
            run_dict = rec.to_dict()
            return ActionResult(
                request_id=request_id,
                action="orchestration.query",
                state=ActionState.SUCCEEDED,
                target_role=self.worker_type,
                caller_role=caller_role,
                operation_id=operation_id,
                hop_count=hop_count,
                visited_roles=visited_roles,
                result={"run_id": rec.run_id, "run": run_dict},
            )
        runs = orch.list_runs(limit=int(params.get("limit") or 20))
        return ActionResult(
            request_id=request_id,
            action="orchestration.query",
            state=ActionState.SUCCEEDED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result={"runs": runs, "count": len(runs)},
        )

    async def _action_orchestration_execute(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
        meta: dict[str, Any],
    ) -> Any:
        from services.multi_module_orchestrator import PlanValidationError
        from workers.common.action_bus import ActionResult, ActionState
        from workers.common.stdio_rpc import get_active_rpc_server

        ctx.raise_if_cancelled()
        orch = self._orchestrator_instance()
        rpc_srv = get_active_rpc_server()
        run_id = str(params.get("run_id") or "").strip() or None
        resume_flag = bool(params.get("resume", False)) or str(params.get("operation") or "").lower() == "resume"

        try:
            auto_decompose = bool(params.get("auto_decompose", False))
            execution_mode = str(params.get("execution_mode") or ("parallel_swarm" if auto_decompose else "sequential"))
            max_concurrency = int(params.get("max_concurrency") or 4)
            reasoning_mode = str(params.get("reasoning_mode") or "auto")
            llm_provider = str(params.get("llm_provider") or "auto")
            if run_id is None:
                if auto_decompose and not params.get("steps"):
                    roles_raw = params.get("swarm_roles")
                    roles_list = [str(r) for r in roles_raw] if isinstance(roles_raw, list) else None
                    record = orch.create_swarm_plan(
                        goal=str(params.get("goal") or ""),
                        roles=roles_list,
                        include_browser_qa=bool(params.get("include_browser_qa", True)),
                        include_document_synthesis=bool(params.get("include_document_synthesis", True)),
                        max_concurrency=max_concurrency,
                        reasoning_mode=reasoning_mode,
                        llm_provider=llm_provider,
                        proposer=str(params.get("proposer") or "alex"),
                        caller_role=caller_role or "mission",
                        operation_id=operation_id,
                    )
                else:
                    record = orch.create_plan(
                        goal=str(params.get("goal") or ""),
                        steps=params.get("steps") if isinstance(params.get("steps"), list) else None,
                        proposer=str(params.get("proposer") or "alex"),
                        caller_role=caller_role or "mission",
                        operation_id=operation_id,
                        execution_mode=execution_mode,
                        max_concurrency=max_concurrency,
                        reasoning_mode=reasoning_mode,
                        llm_provider=llm_provider,
                    )
                run_id = record.run_id
            elif orch.get_run(run_id) is None:
                return ActionResult.rejected(
                    "orchestration.execute",
                    f"Execução multi-módulo `{run_id}` não encontrada.",
                    code="ORCHESTRATION_RUN_NOT_FOUND",
                    request_id=request_id,
                    target_role=self.worker_type,
                    caller_role=caller_role,
                )

            grants = dict(params.get("permission_grants") or {})
            if resume_flag:
                final_run = await orch.resume_run(
                    run_id,
                    permission_grants=grants,
                    rpc_server=rpc_srv,
                )
            else:
                parallel_param = params.get("parallel_waves")
                final_run = await orch.execute_run(
                    run_id,
                    permission_grants=grants,
                    rpc_server=rpc_srv,
                    start_continuous_perception=bool(params.get("start_continuous_perception", False)),
                    perception_interval_ms=int(params.get("perception_interval_ms") or 1000),
                    parallel_waves=bool(parallel_param) if parallel_param is not None else None,
                    max_concurrency=max_concurrency if "max_concurrency" in params else None,
                    reasoning_mode=str(params["reasoning_mode"]) if "reasoning_mode" in params and params.get("reasoning_mode") else None,
                    llm_provider=str(params["llm_provider"]) if "llm_provider" in params and params.get("llm_provider") else None,
                )
        except PlanValidationError as exc:
            return ActionResult.rejected(
                "orchestration.execute",
                exc.message,
                code=exc.code,
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )

        run_dict = final_run.to_dict()
        if final_run.status == "SUCCEEDED":
            state = ActionState.SUCCEEDED
        elif final_run.status == "WAITING_APPROVAL":
            state = ActionState.WAITING_APPROVAL
        elif final_run.status == "CANCELLED":
            state = ActionState.CANCELLED
        else:
            state = ActionState.FAILED

        return ActionResult(
            request_id=request_id,
            action="orchestration.execute",
            state=state,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result={"run_id": final_run.run_id, "run": run_dict},
            error=(
                None
                if state in {ActionState.SUCCEEDED, ActionState.WAITING_APPROVAL}
                else {
                    "code": f"ORCHESTRATION_{final_run.status}",
                    "message": final_run.error or f"Orquestração terminou com estado `{final_run.status}`.",
                }
            ),
        )

    async def _action_orchestration_cancel(
        self,
        ctx: WorkerContext,
        request_id: str,
        operation_id: str | None,
        caller_role: str | None,
        hop_count: int,
        visited_roles: list[str],
        params: dict[str, Any],
    ) -> Any:
        from workers.common.action_bus import ActionResult, ActionState

        ctx.raise_if_cancelled()
        orch = self._orchestrator_instance()
        run_id = str(params.get("run_id") or "").strip()
        step_id = str(params.get("step_id") or "").strip() or None
        reason = str(params.get("reason") or "Cancelamento solicitado pelo operador.").strip()
        try:
            if step_id:
                cancelled = await orch.cancel_subagent(run_id, step_id, reason=reason)
            else:
                cancelled = await orch.cancel_run(run_id, reason=reason)
        except ValueError as exc:
            return ActionResult.rejected(
                "orchestration.cancel",
                str(exc),
                code="ORCHESTRATION_RUN_NOT_FOUND",
                request_id=request_id,
                target_role=self.worker_type,
                caller_role=caller_role,
            )
        run_dict = cancelled.to_dict()
        return ActionResult(
            request_id=request_id,
            action="orchestration.cancel",
            state=ActionState.SUCCEEDED,
            target_role=self.worker_type,
            caller_role=caller_role,
            operation_id=operation_id,
            hop_count=hop_count,
            visited_roles=visited_roles,
            result={"run_id": cancelled.run_id, "status": cancelled.status, "run": run_dict},
        )

