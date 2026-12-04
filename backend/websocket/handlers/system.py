from __future__ import annotations

from typing import Any

from backend.websocket.context import WebSocketSessionState
from backend.websocket.contracts import MessageHandler
from backend.websocket.gateway import ConnectionManager
from backend.websocket.handlers import bind_handler_methods
from backend.websocket.handlers.common import WebSocketRuntimeCallbacks


SYSTEM_HANDLERS = {
    "get_planner_state": "get_planner_state",
    "get_ast_state": "get_ast_state",
    "computer_perceive": "computer_perceive",
    "orchestration_plan": "orchestration_plan",
    "orchestration_query": "orchestration_query",
    "orchestration_execute": "orchestration_execute",
    "orchestration_cancel": "orchestration_cancel",
}


class SystemWebSocketHandler:
    def __init__(
        self,
        project_context: Any,
        connections: ConnectionManager,
        callbacks: WebSocketRuntimeCallbacks,
    ) -> None:
        self.project_context = project_context
        self.connections = connections
        self.callbacks = callbacks

    def routes(self) -> dict[str, MessageHandler]:
        return bind_handler_methods(self, SYSTEM_HANDLERS)

    async def get_planner_state(
        self,
        websocket: Any,
        _message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        await self.connections.send(
            websocket,
            {
                "type": "planner_state",
                "data": (
                    self.callbacks.read_persistent_plan_state()
                ),
            },
        )

    async def get_ast_state(
        self,
        websocket: Any,
        message: dict,
        session: WebSocketSessionState,
    ) -> None:
        project_id = (
            message.get("project_id")
            or session.selected_project_id
        )
        ast_data = (
            self.project_context.load_index(project_id)
            if project_id
            else {}
        )
        await self.connections.send(
            websocket,
            {
                "type": "ast_state",
                "data": ast_data or None,
            },
        )

    @staticmethod
    def _build_orchestrator():
        from services.multi_module_orchestrator import MultiModuleOrchestrator
        from services.computer_agent import ComputerAgent

        async def _reject_unapproved_action(
            _action: str,
            _params: dict[str, Any],
            *,
            caller_role: str = "system",
            permission_request_id: str | None = None,
            **_kwargs: Any,
        ) -> dict[str, Any]:
            return {
                "state": "REJECTED",
                "caller_role": caller_role,
                "permission_request_id": permission_request_id,
                "error": {
                    "code": "ACTION_BUS_REQUIRED",
                    "message": "Execução de ações requer ActionBus Rust + PermissionGateway.",
                },
            }

        return MultiModuleOrchestrator(
            action_executor=_reject_unapproved_action,
            computer_agent=ComputerAgent(),
        )

    async def computer_perceive(
        self,
        websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        from services.computer_agent import ComputerAgent

        surface = str(message.get("surface") or "auto").strip()
        url = str(message.get("url") or "").strip() or None
        agent = ComputerAgent()
        try:
            ctx = await agent.perceive(surface=surface, url=url)
            ctx_dict = ctx.to_dict()
        finally:
            await agent.close()

        payload: dict[str, Any] = {
            "type": "computer_context_updated",
            "context": ctx_dict,
            "observed_state": ctx_dict.get("observed_state"),
            "inferred_state": ctx_dict.get("inferred_state"),
            "expected_state": ctx_dict.get("expected_state"),
        }
        if isinstance(message.get("request_id"), str):
            payload["request_id"] = message["request_id"]
        await self.connections.send(websocket, payload)

    async def orchestration_plan(
        self,
        websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        orchestrator = self._build_orchestrator()
        goal = str(message.get("goal") or "").strip()
        steps = list(message.get("steps") or [])
        proposer = str(message.get("proposer") or "alex").strip() or "alex"
        run_id = str(message.get("run_id") or "").strip() or None
        try:
            record = orchestrator.create_plan(
                goal=goal,
                steps=steps,
                proposer=proposer,
                caller_role="ui",
                run_id=run_id,
            )
            payload: dict[str, Any] = {
                "type": "orchestration_status",
                "run_id": record.run_id,
                "status": record.status,
                "progress_percentage": record.progress_percentage(),
                "run": record.to_dict(),
            }
        except Exception as exc:
            payload = {
                "type": "error",
                "code": getattr(exc, "code", "ORCHESTRATION_PLAN_FAILED"),
                "message": str(exc),
            }
        if isinstance(message.get("request_id"), str):
            payload["request_id"] = message["request_id"]
        await self.connections.send(websocket, payload)

    async def orchestration_query(
        self,
        websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        orchestrator = self._build_orchestrator()
        op = str(message.get("operation") or "list").strip().lower()
        run_id = str(message.get("run_id") or "").strip() or None
        limit = int(message.get("limit") or 20)
        try:
            if op == "get" and run_id:
                rec = orchestrator.store.load_run(run_id)
                payload: dict[str, Any] = {
                    "type": "orchestration_status",
                    "run_id": run_id,
                    "status": rec.status if rec else "NOT_FOUND",
                    "progress_percentage": rec.progress_percentage() if rec else 0,
                    "run": rec.to_dict() if rec else None,
                }
            else:
                runs = [r.to_dict() for r in orchestrator.store.list_runs(limit=limit)]
                latest = runs[0] if runs else None
                payload = {
                    "type": "orchestration_status",
                    "run_id": (latest or {}).get("run_id", ""),
                    "status": (latest or {}).get("status", "IDLE"),
                    "progress_percentage": (latest or {}).get("progress_percentage", 0),
                    "run": latest,
                    "runs": runs,
                }
        except Exception as exc:
            payload = {
                "type": "error",
                "code": getattr(exc, "code", "ORCHESTRATION_QUERY_FAILED"),
                "message": str(exc),
            }
        if isinstance(message.get("request_id"), str):
            payload["request_id"] = message["request_id"]
        await self.connections.send(websocket, payload)

    async def orchestration_execute(
        self,
        websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        payload: dict[str, Any] = {
            "type": "error",
            "code": "ACTION_BUS_REQUIRED",
            "message": "Execução de orquestração multi-módulo requer ActionBus Rust + PermissionGateway.",
        }
        if isinstance(message.get("request_id"), str):
            payload["request_id"] = message["request_id"]
        await self.connections.send(websocket, payload)

    async def orchestration_cancel(
        self,
        websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        orchestrator = self._build_orchestrator()
        run_id = str(message.get("run_id") or "").strip()
        reason = str(message.get("reason") or "cancelled_by_operator").strip()
        try:
            rec = await orchestrator.cancel_run(run_id, reason=reason)
            payload: dict[str, Any] = {
                "type": "orchestration_status",
                "run_id": rec.run_id,
                "status": rec.status,
                "progress_percentage": rec.progress_percentage(),
                "run": rec.to_dict(),
            }
        except Exception as exc:
            payload = {
                "type": "error",
                "code": getattr(exc, "code", "ORCHESTRATION_CANCEL_FAILED"),
                "message": str(exc),
            }
        if isinstance(message.get("request_id"), str):
            payload["request_id"] = message["request_id"]
        await self.connections.send(websocket, payload)
