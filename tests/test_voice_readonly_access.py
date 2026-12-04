import logging
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.services.voice_runtime import VoiceDirectiveService, VoiceRuntimeCallbacks
from backend.websocket.gateway import ConnectionManager
from gemini_live import GeminiLiveService


def _build_voice_runtime(
    *,
    open_local_application=None,
    run_orchestration_task=None,
) -> VoiceDirectiveService:
    open_fn = open_local_application or AsyncMock(return_value=(True, ""))
    run_fn = run_orchestration_task or AsyncMock()
    callbacks = VoiceRuntimeCallbacks(
        run_in_main_loop=lambda coro: coro,
        broadcast_state=AsyncMock(),
        run_orchestration_task=run_fn,
        open_local_application=open_fn,
    )
    return VoiceDirectiveService(
        services=SimpleNamespace(database=SimpleNamespace(create_session=lambda _p: SimpleNamespace(id=1))),
        connections=ConnectionManager(),
        callbacks=callbacks,
        conversation_history=[],
        logger=logging.getLogger("test.voice_readonly"),
    )


class VoiceReadOnlyAccessTests(unittest.IsolatedAsyncioTestCase):
    def test_gemini_exposes_observation_but_not_writes_by_default(self):
        with patch.dict(
            os.environ,
            {
                "VOICE_ALLOW_TOOLS": "false",
                "VOICE_ALLOW_READONLY_TOOLS": "true",
                "VOICE_CONFIRMATION_MODE": "true",
            },
            clear=False,
        ):
            service = GeminiLiveService("")
            self.assertTrue(service.is_tool_allowed("list_active_windows"))
            self.assertTrue(service.is_tool_allowed("capture_screen"))
            self.assertTrue(service.is_tool_allowed("read_file"))
            self.assertFalse(service.is_tool_allowed("write_file"))
            self.assertFalse(service.is_tool_allowed("execute_command"))

            declarations = service.get_gemini_tools()[0]["functionDeclarations"]
            names = {item["name"] for item in declarations}
            self.assertIn("list_active_windows", names)
            self.assertIn("capture_screen", names)
            self.assertNotIn("write_file", names)
            self.assertNotIn("execute_command", names)
            service.close()

    async def test_read_only_voice_requests_start_without_pending_confirmation(self):
        voice_rt = _build_voice_runtime()
        with patch.dict(os.environ, {"VOICE_AUTO_READONLY": "true"}, clear=False):
            with patch.object(
                voice_rt,
                "start_orchestration",
                new=AsyncMock(),
            ) as start:
                result = await voice_rt.handle_candidate(
                    "vagas de emprego", source="test"
                )

            self.assertEqual(result, "Consulta read-only iniciada.")
            start.assert_awaited_once_with("vagas de emprego")
            self.assertIsNone(voice_rt.pending_directive)

    async def test_opening_an_application_still_requires_confirmation(self):
        voice_rt = _build_voice_runtime()
        with patch.dict(
            os.environ,
            {
                "VOICE_AUTO_READONLY": "true",
                "VOICE_AUTO_EXECUTE_LOCAL_APPS": "false",
            },
            clear=False,
        ):
            with patch.object(
                voice_rt,
                "connections",
                SimpleNamespace(broadcast=AsyncMock()),
            ):
                result = await voice_rt.handle_candidate(
                    "abre o Excel", source="test"
                )

            self.assertIn("aguardar confirmacao", result)
            self.assertEqual(
                voice_rt.pending_directive["prompt"],
                "abre o Excel",
            )

    async def test_confirmed_application_is_opened_without_llm_round_trip(self):
        open_app = AsyncMock(return_value=(True, ""))
        start_orch = AsyncMock()
        voice_rt = _build_voice_runtime(
            open_local_application=open_app,
            run_orchestration_task=start_orch,
        )
        voice_rt.state.pending_directive = {
            "prompt": "abre o Excel",
            "source": "test",
            "created_at": time.time(),
        }
        with patch.object(
            voice_rt,
            "connections",
            SimpleNamespace(broadcast=AsyncMock()),
        ):
            result = await voice_rt.confirm("confirmo", source="test")

        self.assertEqual(result, "Aplicacao aberta.")
        open_app.assert_awaited_once()
        start_orch.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
