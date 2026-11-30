"""Dispatcher & StdioTransportGateway contract tests across all active domain handler maps."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import unittest
from dataclasses import MISSING, fields
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.application_services import ApplicationServices
from backend.transport_gateway import StdioTransportGateway
from backend.websocket.context import WebSocketSessionState
from backend.websocket.contracts import (
    EXPECTED_MESSAGE_TYPES,
    HandlerResult,
)
from backend.websocket.dispatcher import WebSocketDispatcher
from backend.websocket.errors import UnknownWebSocketMessageError
from backend.websocket.gateway import (
    ConnectionManager,
    serialize_server_message,
)
from backend.websocket.handlers.chat import (
    CHAT_HANDLERS,
    ChatWebSocketHandler,
)
from backend.websocket.handlers.coding import (
    CODING_HANDLERS,
    CodingSessionWebSocketHandler,
)
from backend.websocket.handlers.common import WebSocketRuntimeCallbacks
from backend.websocket.handlers.knowledge import (
    KNOWLEDGE_HANDLERS,
    KnowledgeWebSocketHandler,
)
from backend.websocket.handlers.lectures import (
    LECTURE_HANDLERS,
    LectureWebSocketHandler,
)
from backend.websocket.handlers.study import (
    STUDY_HANDLERS,
    StudyWebSocketHandler,
)
from backend.websocket.handlers.missions import (
    MISSION_HANDLERS,
    MissionWebSocketHandler,
)
from backend.websocket.handlers.projects import (
    PROJECT_HANDLERS,
    ProjectWebSocketHandler,
)
from backend.websocket.handlers.permissions import (
    PERMISSION_HANDLERS,
    PermissionGatewayWebSocketHandler,
)
from backend.websocket.handlers.sentinel import (
    SENTINEL_HANDLERS,
    SentinelWebSocketHandler,
)
from backend.websocket.handlers.system import (
    SYSTEM_HANDLERS,
    SystemWebSocketHandler,
)
from backend.websocket.handlers.voice import (
    VOICE_HANDLERS,
    VoiceWebSocketHandler,
)
from websocket_schema import CLIENT_MESSAGE_TYPES


DOMAIN_HANDLER_MAPS = {
    "chat": CHAT_HANDLERS,
    "voice": VOICE_HANDLERS,
    "project": PROJECT_HANDLERS,
    "coding": CODING_HANDLERS,
    "knowledge": KNOWLEDGE_HANDLERS,
    "system": SYSTEM_HANDLERS,
    "mission": MISSION_HANDLERS,
    "lectures": LECTURE_HANDLERS,
    "study": STUDY_HANDLERS,
    "sentinel": SENTINEL_HANDLERS,
    "permissions": PERMISSION_HANDLERS,
}

DOMAIN_HANDLER_CLASSES = (
    ChatWebSocketHandler,
    VoiceWebSocketHandler,
    ProjectWebSocketHandler,
    CodingSessionWebSocketHandler,
    KnowledgeWebSocketHandler,
    SystemWebSocketHandler,
    MissionWebSocketHandler,
    LectureWebSocketHandler,
    StudyWebSocketHandler,
    SentinelWebSocketHandler,
    PermissionGatewayWebSocketHandler,
)


def fake_services() -> ApplicationServices:
    placeholder = SimpleNamespace()
    return ApplicationServices(
        database=placeholder,
        agents=placeholder,
        sandbox=placeholder,
        model_harness=placeholder,
        project_context=placeholder,
        coding_sessions=placeholder,
        mission_planner=placeholder,
        mission_executor=placeholder,
        mission_autonomy=placeholder,
        sentinel_watchdog=placeholder,
        study_service=placeholder,
    )


def fake_callbacks() -> WebSocketRuntimeCallbacks:
    return WebSocketRuntimeCallbacks(
        handle_slash_command=AsyncMock(),
        parse_file_context=lambda prompt: prompt,
        run_orchestration_task=AsyncMock(),
        broadcast_state=AsyncMock(),
        run_in_main_loop=lambda _awaitable: None,
        normalize_template_name=lambda value: str(value),
        build_template_payload=lambda value: {
            "type": "template_changed",
            "template_name": value,
        },
        read_persistent_plan_state=lambda: {},
        get_voice_service=lambda: None,
        conversation_history=[],
    )


def _build_full_dispatcher(
    services: ApplicationServices,
    connections: ConnectionManager,
    callbacks: WebSocketRuntimeCallbacks,
) -> WebSocketDispatcher:
    dispatcher = WebSocketDispatcher(
        services=services,
        result_sender=connections.send,
        result_broadcaster=connections.broadcast,
    )
    responder = SimpleNamespace(connections=connections)
    logger = SimpleNamespace()
    dispatcher.register_many(
        ChatWebSocketHandler(services.agents, services.database, connections, callbacks, logger).routes(),
        domain="chat",
    )
    dispatcher.register_many(
        VoiceWebSocketHandler(connections, callbacks).routes(),
        domain="voice",
    )
    dispatcher.register_many(
        ProjectWebSocketHandler(services.project_context, services.sandbox, responder, callbacks, logger).routes(),
        domain="project",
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
        KnowledgeWebSocketHandler(services.agents, services.database, connections).routes(),
        domain="knowledge",
    )
    dispatcher.register_many(
        SystemWebSocketHandler(services.project_context, connections, callbacks).routes(),
        domain="system",
    )
    dispatcher.register_many(
        MissionWebSocketHandler(
            services.mission_planner,
            services.mission_executor,
            services.mission_autonomy,
            responder,
        ).routes(),
        domain="mission",
    )
    dispatcher.register_many(
        LectureWebSocketHandler(connections=connections, logger=logger).routes(),
        domain="lecture",
    )
    dispatcher.register_many(
        StudyWebSocketHandler(
            connections=connections,
            study_service=services.study_service,
            logger=logger,
        ).routes(),
        domain="study",
    )
    dispatcher.register_many(
        SentinelWebSocketHandler(watchdog=services.sentinel_watchdog, connections=connections).routes(),
        domain="sentinel",
    )
    dispatcher.register_many(
        PermissionGatewayWebSocketHandler(
            gateway=SimpleNamespace(register_broadcast_callback=lambda _cb: None),
            connections=connections,
        ).routes(),
        domain="permissions",
    )
    return dispatcher


class _MemoryVirtualSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))


class WebSocketDispatcherStructureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.services = fake_services()
        self.connections = ConnectionManager()
        self.dispatcher = _build_full_dispatcher(
            self.services,
            self.connections,
            fake_callbacks(),
        )

    def test_legacy_server_registry_and_raw_ws_gateway_removed(self) -> None:
        import backend.websocket.gateway as gw_mod

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("backend.websocket.registry")
        assert not hasattr(gw_mod, "WebSocketGateway")
        assert not hasattr(gw_mod, "is_ws_authorized")

    def test_canonical_types_match_protocol_and_every_type_is_unique(self) -> None:
        registered = [
            message_type
            for mapping in DOMAIN_HANDLER_MAPS.values()
            for message_type in mapping
        ]

        self.assertEqual(len(registered), len(set(registered)))
        self.assertEqual(frozenset(registered), EXPECTED_MESSAGE_TYPES)
        self.assertEqual(EXPECTED_MESSAGE_TYPES, frozenset(CLIENT_MESSAGE_TYPES))
        self.assertEqual(self.dispatcher.message_types, EXPECTED_MESSAGE_TYPES)

    def test_every_registered_handler_has_uniform_async_signature(self) -> None:
        for message_type, handler in self.dispatcher.handlers.items():
            with self.subTest(message_type=message_type):
                self.assertTrue(inspect.iscoroutinefunction(handler))
                parameters = list(inspect.signature(handler).parameters.values())
                self.assertEqual(
                    [parameter.name for parameter in parameters],
                    ["context", "payload"],
                )

    def test_duplicate_registration_is_rejected(self) -> None:
        async def handler(_context, _payload):
            return None

        dispatcher = WebSocketDispatcher(
            services=self.services,
            result_sender=self.connections.send,
            result_broadcaster=self.connections.broadcast,
        )
        dispatcher.register("directive", handler, domain="chat")

        with self.assertRaisesRegex(ValueError, "already registered"):
            dispatcher.register("directive", handler, domain="system")

    def test_unknown_message_has_a_typed_dispatch_error(self) -> None:
        with self.assertRaises(UnknownWebSocketMessageError):
            self._run_dispatch({"type": "not_registered"})

    def test_domain_handlers_receive_explicit_dependencies(self) -> None:
        for handler_class in DOMAIN_HANDLER_CLASSES:
            with self.subTest(handler=handler_class.__name__):
                parameters = inspect.signature(handler_class.__init__).parameters
                self.assertNotIn("services", parameters)

        for service_field in fields(ApplicationServices):
            self.assertIs(service_field.default, MISSING)
            self.assertIs(service_field.default_factory, MISSING)

    def test_messages_without_request_id_keep_the_existing_protocol(self) -> None:
        payload = json.loads(serialize_server_message({"type": "system", "content": "ok"}))
        self.assertEqual(payload, {"type": "system", "content": "ok"})

    def _run_dispatch(self, message: dict) -> None:
        return asyncio.run(
            self.dispatcher.dispatch(
                SimpleNamespace(),
                message,
                WebSocketSessionState(),
            )
        )


class WebSocketDispatcherRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_handler_result_preserves_request_id(self) -> None:
        connections = ConnectionManager()
        dispatcher = WebSocketDispatcher(
            services=fake_services(),
            result_sender=connections.send,
            result_broadcaster=connections.broadcast,
        )

        async def handler(context, payload):
            self.assertEqual(context.request_id, "request-42")
            self.assertEqual(payload["type"], "directive")
            return HandlerResult("system", {"content": "completed"})

        dispatcher.register("directive", handler, domain="chat")
        socket = _MemoryVirtualSocket()
        await dispatcher.dispatch(
            socket,
            {"type": "directive", "text": "status", "request_id": "request-42"},
            WebSocketSessionState(),
        )

        self.assertEqual(
            socket.sent,
            [{"type": "system", "content": "completed", "request_id": "request-42"}],
        )

    async def test_unknown_message_returns_normalized_error_over_stdio_gateway(self) -> None:
        sent, calls = await self._run_stdio_gateway(
            [{"type": "unknown_operation", "request_id": "unknown-request"}]
        )
        self.assertEqual(calls, [])
        self.assertEqual(sent[0]["type"], "system")
        self.assertIn("Mensagem IPC invalida", sent[0]["content"])
        self.assertEqual(sent[0]["request_id"], "unknown-request")

    async def test_handler_exception_does_not_abort_stdio_gateway(self) -> None:
        sent, calls = await self._run_stdio_gateway(
            [
                {"type": "directive", "text": "fail"},
                {"type": "directive", "text": "continue", "request_id": "request-after-error"},
            ]
        )
        self.assertEqual(calls, ["fail", "continue"])
        self.assertEqual(sent[0]["type"], "system")
        self.assertEqual(
            sent[-1],
            {"type": "system", "content": "continue", "request_id": "request-after-error"},
        )

    async def _run_stdio_gateway(self, messages: list[dict]) -> tuple[list[dict], list[str]]:
        connections = ConnectionManager()
        dispatcher = WebSocketDispatcher(
            services=fake_services(),
            result_sender=connections.send,
            result_broadcaster=connections.broadcast,
        )
        calls: list[str] = []

        async def handler(_context, payload):
            text = payload.get("text")
            calls.append(text)
            if text == "fail":
                raise RuntimeError("controlled handler failure")
            return HandlerResult("system", {"content": str(text)})

        dispatcher.register("directive", handler, domain="chat")
        sent: list[dict] = []
        gateway = StdioTransportGateway(
            dispatcher=dispatcher,
            logger=Mock(),
        )

        async def _capture(msg: dict) -> None:
            sent.append(msg)

        gateway.send_message = _capture  # type: ignore[method-assign]
        for message in messages:
            await gateway._handle_raw_line(json.dumps(message))
        return sent, calls


if __name__ == "__main__":
    unittest.main()
