"""Domain dispatcher & StdioTransportGateway characterization tests (post-server.py removal)."""

from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from backend.application_services import ApplicationServices
from backend.transport_gateway import StdioTransportGateway
from backend.websocket.dispatcher import WebSocketDispatcher
from backend.websocket.gateway import ConnectionManager
from backend.websocket.handlers.chat import ChatWebSocketHandler
from backend.websocket.handlers.coding import CodingSessionWebSocketHandler
from backend.websocket.handlers.common import WebSocketResponder, WebSocketRuntimeCallbacks
from backend.websocket.handlers.projects import ProjectWebSocketHandler
from backend.websocket.handlers.voice import VoiceWebSocketHandler
from workers.common.domain_bridge import WORKER_ROLE_DOMAINS, DomainWorkerRuntime


class FakeProjectContextService:
    def __init__(self):
        self.projects = []
        self.preview_calls = []
        self.save_calls = []
        self.payload_calls = []

    def list_projects(self):
        return list(self.projects)

    def project_payload(self, project_id, reindex=False):
        self.payload_calls.append((project_id, reindex))
        return {
            "project_id": project_id,
            "project_name": project_id,
            "root_path": f"workspace/projects/{project_id}",
            "symbols": {"files": []},
        }

    def preview_project(self, project_id, output_callback):
        self.preview_calls.append(project_id)
        output_callback("[preview] ready\n")
        return {
            "running": True,
            "preview_url": "http://127.0.0.1:8123/",
        }

    def save_project_file(
        self,
        project_id,
        filename,
        content,
        expected_sha256,
    ):
        self.save_calls.append((project_id, filename, content, expected_sha256))
        return {
            "project_id": project_id,
            "filename": filename,
            "sha256": "b" * 64,
            "size_bytes": len(content.encode("utf-8")),
        }


class FakeCodingSessionService:
    def __init__(self):
        self.create_calls = []
        self.apply_calls = []

    def latest(self, _project_id):
        return None

    async def create_assisted_session(self, project_id, objective):
        self.create_calls.append((project_id, objective))
        return SimpleNamespace(
            to_dict=lambda: {
                "session_id": "session-1",
                "project_id": project_id,
                "objective": objective,
                "status": "PLANNED",
            }
        )

    def apply_session(self, project_id, session_id):
        self.apply_calls.append((project_id, session_id))
        return SimpleNamespace(
            to_dict=lambda: {
                "session_id": session_id,
                "project_id": project_id,
                "status": "SUCCEEDED",
            }
        )


class FakeMissionPlanner:
    def list_missions(self, _project_id):
        return []


class StdioDomainCharacterizationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.projects = FakeProjectContextService()
        self.coding = FakeCodingSessionService()
        self.planner = FakeMissionPlanner()
        self.connections = ConnectionManager()
        self.command_handler = AsyncMock()
        self.voice_service = SimpleNamespace(start=Mock(), stop=Mock())
        self.sent: list[dict] = []

        services = ApplicationServices(
            database=SimpleNamespace(
                get_compounding_rules=lambda: [],
                get_architecture_memory=lambda: [],
                get_engineering_decisions=lambda: [],
            ),
            agents=SimpleNamespace(active_template_name="builder_swarm"),
            sandbox=SimpleNamespace(),
            model_harness=SimpleNamespace(),
            project_context=self.projects,
            coding_sessions=self.coding,
            mission_planner=self.planner,
            mission_executor=SimpleNamespace(),
            mission_autonomy=SimpleNamespace(),
            sentinel_watchdog=SimpleNamespace(),
            study_service=SimpleNamespace(),
        )
        callbacks = WebSocketRuntimeCallbacks(
            handle_slash_command=self.command_handler,
            parse_file_context=lambda prompt: prompt,
            run_orchestration_task=AsyncMock(),
            broadcast_state=AsyncMock(),
            run_in_main_loop=lambda coro: asyncio.create_task(coro) if asyncio.iscoroutine(coro) else None,
            normalize_template_name=lambda v: str(v),
            build_template_payload=lambda v: {"type": "template_changed", "template_name": v},
            read_persistent_plan_state=lambda: {},
            get_voice_service=lambda: self.voice_service,
            conversation_history=[],
        )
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
        logger = SimpleNamespace()
        dispatcher.register_many(
            ChatWebSocketHandler(services.agents, services.database, self.connections, callbacks, logger).routes(),
            domain="chat",
        )
        dispatcher.register_many(
            ProjectWebSocketHandler(services.project_context, services.sandbox, responder, callbacks, logger).routes(),
            domain="project",
        )
        dispatcher.register_many(
            CodingSessionWebSocketHandler(services.coding_sessions, responder, model_harness=services.model_harness).routes(),
            domain="coding",
        )
        dispatcher.register_many(
            VoiceWebSocketHandler(self.connections, callbacks).routes(),
            domain="voice",
        )
        self.gateway = StdioTransportGateway(
            dispatcher=dispatcher,
            logger=logger,
            on_broadcast=lambda msg: self.sent.append(msg),
        )

        async def _capture(msg: dict) -> None:
            self.sent.append(msg)

        self.gateway.send_message = _capture  # type: ignore[method-assign]
        self.connections.add_broadcast_hook(_capture)

    async def run_messages(self, *messages: dict) -> list[dict]:
        for msg in messages:
            await self.gateway._handle_raw_line(json.dumps(msg))
        await asyncio.sleep(0)
        return list(self.sent)

    async def test_slash_directive_routes_to_command_handler(self) -> None:
        await self.run_messages({"type": "directive", "text": "/help"})
        self.command_handler.assert_awaited_once_with(
            "/help",
            self.gateway.virtual_client,
            1,
        )

    async def test_open_project_calls_project_services_and_emits_snapshot(self) -> None:
        messages = await self.run_messages({"type": "open_project", "project_id": "demo"})
        self.assertEqual(self.projects.payload_calls, [("demo", False)])
        message_types = [message["type"] for message in messages]
        self.assertIn("project_context", message_types)
        self.assertIn("ast_state", message_types)
        self.assertIn("coding_session", message_types)
        self.assertIn("mission_list", message_types)

    async def test_run_project_calls_selected_project_preview(self) -> None:
        messages = await self.run_messages({"type": "run_project", "project_id": "demo"})
        self.assertEqual(self.projects.preview_calls, ["demo"])
        status = [message for message in messages if message["type"] == "project_status"][-1]
        self.assertEqual(
            status,
            {
                "type": "project_status",
                "running": True,
                "preview_url": "http://127.0.0.1:8123/",
            },
        )

    async def test_save_project_file_calls_service_and_emits_result(self) -> None:
        digest = "a" * 64
        messages = await self.run_messages(
            {
                "type": "save_project_file",
                "project_id": "demo",
                "filename": "app.js",
                "content": "const ok = true;\n",
                "expected_sha256": digest,
            }
        )
        self.assertEqual(
            self.projects.save_calls,
            [("demo", "app.js", "const ok = true;\n", digest)],
        )
        result = [message for message in messages if message["type"] == "project_file_save_result"][-1]
        self.assertTrue(result["ok"])
        self.assertEqual(result["filename"], "app.js")

    async def test_create_coding_session_calls_service_and_emits_session(self) -> None:
        messages = await self.run_messages(
            {
                "type": "create_coding_session",
                "project_id": "demo",
                "objective": "Corrigir o filtro",
            }
        )
        self.assertEqual(self.coding.create_calls, [("demo", "Corrigir o filtro")])
        session_message = [
            message for message in messages if message["type"] == "coding_session" and message.get("data")
        ][-1]
        self.assertEqual(session_message["data"]["status"], "PLANNED")

    async def test_toggle_voice_calls_runtime_voice_service(self) -> None:
        messages = await self.run_messages(
            {"type": "toggle_voice", "active": True},
            {"type": "toggle_voice", "active": False},
        )
        self.voice_service.start.assert_called_once_with()
        self.voice_service.stop.assert_called_once_with()
        statuses = [message["status"] for message in messages if message["type"] == "voice_status"]
        self.assertEqual(statuses[-2:], ["idle", "offline"])

    def test_production_worker_runtimes_cover_domain_routing_without_legacy_server(self) -> None:
        self.assertEqual(set(WORKER_ROLE_DOMAINS.keys()), {"ai", "study", "mission", "voice"})
        ai_rt = DomainWorkerRuntime("ai")
        dispatcher = ai_rt._ensure_initialized()
        self.assertEqual(dispatcher.domain_for("directive"), "chat")
        self.assertEqual(dispatcher.domain_for("open_project"), "project")
        self.assertEqual(dispatcher.domain_for("create_coding_session"), "coding")


if __name__ == "__main__":
    unittest.main()
