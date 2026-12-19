"""Comprehensive Phase 1 verification suite: Gemini Live as sole voice engine.

Covers:
1. Gemini Live setup schema (input/output transcriptions, compression, resumption).
2. Handling all live server events (setupComplete, inputTranscription, outputTranscription,
   modelTurn audio/thought filtering, interrupted, turnComplete, toolCallCancellation,
   sessionResumptionUpdate, goAway).
3. Real barge-in buffer clearing, pre-roll flush, and echo-suppression gating.
4. VoiceWebSocketHandler contract compatibility (toggle_voice, voice_set_mode,
   voice_set_language, voice_cancel, voice_speak, voice_stop_speaking,
   voice_resume_listening, voice_get_status).
5. DomainWorkerRuntime("voice") guarantees: no silent fallback to Local Voice even when
   ORCHESTRATOR_MODE=local / VOICE_MODE=local, explicit error on missing GEMINI_API_KEY,
   and runtime_bridge hook registration.
6. End-to-end stdio JSON-RPC integration across 5+ consecutive conversational turns,
   interruption, goAway session resumption, expired handle recovery, and clean shutdown
   using a real local loopback WebSocket server.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
import websockets

import backend.runtime_bridge as runtime_bridge
from backend.websocket.context import WebSocketSessionState
from backend.websocket.gateway import ConnectionManager
from backend.websocket.handlers.voice import VoiceWebSocketHandler
import gemini_live as gl_mod
from gemini_live import GeminiLiveService
from workers.common.domain_bridge import DomainWorkerRuntime


def _pcm_chunk_b64(samples: int = 320, value: int = 4000) -> str:
    arr = np.full(samples, value, dtype=np.int16)
    return base64.b64encode(arr.tobytes()).decode("ascii")


class _FakeStream:
    def __init__(self, **_kwargs: Any) -> None:
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


def _fake_audio_driver(*, device_name: str = "Mock Mic (Realtek)", has_input: bool = True):
    devices = (
        [{"name": "Sound Mapper", "max_input_channels": 2, "max_output_channels": 0},
         {"name": device_name, "max_input_channels": 2, "max_output_channels": 0}]
        if has_input
        else [{"name": "Speakers Only", "max_input_channels": 0, "max_output_channels": 2}]
    )

    class _Pair:
        def __getitem__(self, idx: int) -> int:
            return [1 if has_input else -1, 0][idx]

    def _query_devices(index: int | None = None, kind: str | None = None):
        if index is None:
            return devices
        return devices[int(index)]

    return SimpleNamespace(
        InputStream=lambda **kw: _FakeStream(**kw),
        OutputStream=lambda **kw: _FakeStream(**kw),
        query_devices=_query_devices,
        default=SimpleNamespace(device=_Pair()),
    )


def test_probe_audio_devices_supports_sounddevice_input_output_pair():
    driver = _fake_audio_driver(device_name="Realtek Default Mic", has_input=True)
    svc = GeminiLiveService("key-1", audio_driver=driver)
    ok, code, msg = svc._probe_audio_devices()
    assert ok is True
    assert code is None and msg is None
    assert svc._device_name == "Realtek Default Mic"

    no_mic = GeminiLiveService("key-1", audio_driver=_fake_audio_driver(has_input=False))
    ok2, code2, msg2 = no_mic._probe_audio_devices()
    assert ok2 is False
    assert code2 == "MICROPHONE_UNAVAILABLE"
    assert "microfone" in (msg2 or "").lower()


def test_build_setup_payload_includes_transcriptions_compression_and_resumption():
    svc = GeminiLiveService("test-key", voice_name="Puck", mode="hands_free", language="pt")
    p1 = svc.build_setup_payload()
    setup1 = p1["setup"]
    assert setup1["model"] == "models/gemini-3.1-flash-live-preview"
    assert setup1["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert setup1["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Puck"
    assert setup1["inputAudioTranscription"] == {}
    assert setup1["outputAudioTranscription"] == {}
    assert setup1["contextWindowCompression"] == {"slidingWindow": {}}
    assert setup1["sessionResumption"] == {}

    svc._resumption_handle = "handle-abc"
    svc._resumption_resumable = True
    p2 = svc.build_setup_payload()
    assert p2["setup"]["sessionResumption"] == {"handle": "handle-abc"}


def test_server_events_transcriptions_interruption_turn_complete_and_thought_filtering():
    statuses: list[dict[str, Any]] = []
    transcripts: list[dict[str, Any]] = []
    svc = GeminiLiveService(
        "test-key",
        on_status_change=statuses.append,
        on_transcript=transcripts.append,
    )
    svc.is_running = True

    async def _run() -> None:
        await svc.handle_server_message({"setupComplete": {}})
        assert svc._setup_complete is True
        assert statuses[-1]["status"] == "listening"

        # User spoken delta transcripts
        await svc.handle_server_message(
            {"serverContent": {"inputTranscription": {"text": "Cria um "}}}
        )
        await svc.handle_server_message(
            {"serverContent": {"inputTranscription": {"text": "workflow."}}}
        )

        # Model replies: should flush user transcript BEFORE emitting audio/assistant text, and skip thoughts
        await svc.handle_server_message(
            {
                "serverContent": {
                    "modelTurn": {
                        "parts": [
                            {"text": "Internal thought trace", "thought": True},
                            {"inlineData": {"mimeType": "audio/pcm", "data": _pcm_chunk_b64(480)}},
                        ]
                    },
                    "outputTranscription": {"text": "Com certeza."},
                }
            }
        )
        await svc.handle_server_message(
            {
                "serverContent": {
                    "outputTranscription": {"text": " Qual é o título?"},
                }
            }
        )
        assert svc.is_speaking is True
        assert len(svc.speaker_buffer) == 960
        assert statuses[-1]["status"] == "speaking"

        # Interrupt mid-turn: speaker buffer must be cleared immediately and state returned to listening
        await svc.handle_server_message(
            {
                "serverContent": {
                    "interrupted": True,
                    "modelTurn": {
                        "parts": [
                            {"inlineData": {"mimeType": "audio/pcm", "data": _pcm_chunk_b64(480)}}
                        ]
                    },
                }
            }
        )
        assert len(svc.speaker_buffer) == 0
        assert svc.is_speaking is False
        assert statuses[-1]["status"] == "listening"
        assert statuses[-1]["interrupted"] is True

        # Finish turn cleanly
        await svc.handle_server_message(
            {
                "sessionResumptionUpdate": {
                    "newHandle": "handle-turn-2",
                    "resumable": True,
                },
                "serverContent": {"turnComplete": True},
            }
        )

    asyncio.run(_run())
    assert svc._resumption_handle == "handle-turn-2"
    assert svc._resumption_resumable is True
    assert transcripts == [
        {"role": "user", "sender": "UTILIZADOR", "text": "Cria um workflow.", "engine": "gemini_live", "final": True},
        {"role": "assistant", "sender": "JARVIS", "text": "Com certeza. Qual é o título?", "engine": "gemini_live", "final": True},
    ]
    assert all("Internal thought trace" not in item["text"] for item in transcripts)


def test_tool_call_cancellation_cancels_inflight_task():
    sent_frames: list[dict[str, Any]] = []

    class _FakeWs:
        async def send(self, payload: str) -> None:
            sent_frames.append(json.loads(payload))

    svc = GeminiLiveService("test-key")
    svc.is_running = True
    svc.ws = _FakeWs()

    async def _slow_tool(_name: str, _args: dict[str, Any]) -> str:
        await asyncio.sleep(5.0)
        return "done"

    async def _run() -> None:
        with patch.object(svc, "is_tool_allowed", return_value=True), patch.object(
            svc, "execute_voice_control_tool", side_effect=_slow_tool
        ), patch.object(svc, "is_voice_control_tool", return_value=True):
            await svc.handle_server_message(
                {
                    "toolCall": {
                        "functionCalls": [
                            {"id": "call-cancel-1", "name": "voice_prepare_directive", "args": {"prompt": "test"}}
                        ]
                    }
                }
            )
            await asyncio.sleep(0.02)
            assert "call-cancel-1" in svc._inflight_tool_tasks
            task = svc._inflight_tool_tasks["call-cancel-1"]
            await svc.handle_server_message({"toolCallCancellation": {"ids": ["call-cancel-1"]}})
            await asyncio.sleep(0.02)
            assert task.cancelled() or task.done()
            assert svc.active_tool_count == 0
            assert sent_frames == []

    asyncio.run(_run())


def test_local_barge_in_clears_buffer_and_flushes_preroll_and_prevents_idle_flood():
    loop = asyncio.new_event_loop()
    statuses: list[dict[str, Any]] = []
    svc = GeminiLiveService("test-key", on_status_change=statuses.append)
    svc.loop = loop
    svc.send_queue = asyncio.Queue()
    svc.ws = object()
    svc.is_running = True
    svc._setup_complete = True
    svc.echo_suppression = True
    svc.interrupt_min_speech_ms = 40
    svc.interrupt_cooldown_ms = 0
    svc.interrupt_rms_threshold = 700.0
    svc.vad = SimpleNamespace(is_speech=lambda _raw, _sr: True)

    async def _drive() -> int:
        svc.loop = asyncio.get_running_loop()
        svc.send_queue = asyncio.Queue()

        # Enqueue audio chunk during an in-progress turn -> marks speaking once
        svc._turn_in_progress = True
        svc.play_audio_chunk((np.full(320, 1200, dtype=np.int16)).tobytes())
        await asyncio.sleep(0)

        # Simulate speaker playback + silence bleed in mic -> suppressed without flooding statuses
        quiet = np.zeros(320, dtype=np.int16)
        count_before = len(statuses)
        for _ in range(10):
            svc.mic_callback(quiet, 320, None, None)
        await asyncio.sleep(0)
        assert len(statuses) == count_before
        assert svc.send_queue.qsize() == 0

        # Sustained user speech triggers barge-in: clears buffer & flushes pre-roll + frame
        t = np.arange(320, dtype=np.float32) / 16000.0
        loud_voice = (6000.0 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.int16)
        svc.mic_callback(loud_voice, 320, None, None)
        svc.mic_callback(loud_voice, 320, None, None)
        await asyncio.sleep(0)
        assert len(svc.speaker_buffer) == 0
        assert svc._discard_turn_audio is True

        # Stale Turn 1 audio chunks arriving BEFORE server interrupted=True must stay discarded!
        stale_chunk = _pcm_chunk_b64(320, 900)
        await svc.handle_server_message(
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm", "data": stale_chunk}}]}}}
        )
        assert len(svc.speaker_buffer) == 0

        # Server interrupted=True resets suppression so Turn 2 audio plays cleanly!
        await svc.handle_server_message({"serverContent": {"interrupted": True}})
        assert svc._discard_turn_audio is False
        await svc.handle_server_message(
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm", "data": stale_chunk}}]}}}
        )
        assert len(svc.speaker_buffer) == 640

        # Post-turnComplete buffer-drain barge-in must clear buffer WITHOUT muting subsequent Turn 3
        await svc.handle_server_message({"serverContent": {"turnComplete": True}})
        assert svc._turn_in_progress is False
        svc.interrupt_last_at = 0.0
        svc.mic_callback(loud_voice, 320, None, None)
        svc.mic_callback(loud_voice, 320, None, None)
        await asyncio.sleep(0)
        assert len(svc.speaker_buffer) == 0
        assert svc._discard_turn_audio is False
        await svc.handle_server_message(
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm", "data": stale_chunk}}]}}}
        )
        assert len(svc.speaker_buffer) == 640
        return svc.send_queue.qsize()

    queued = loop.run_until_complete(_drive())
    loop.close()
    assert queued >= 2
    assert any(st["status"] == "listening" and st.get("interrupted") is True for st in statuses)


def test_missing_api_key_fails_closed_without_local_fallback():
    statuses: list[dict[str, Any]] = []
    with patch.dict(
        os.environ,
        {
            "ORCHESTRATOR_MODE": "local",
            "VOICE_MODE": "local",
            "VOICE_PREFER_CLOUD": "false",
            "GEMINI_API_KEY": "",
        },
        clear=False,
    ):
        runtime = DomainWorkerRuntime("voice")
        dispatcher = runtime._ensure_initialized()
        handler = dispatcher._handlers["voice_get_status"]
        assert handler is not None

        svc = GeminiLiveService("", on_status_change=statuses.append)
        started = svc.start(mode="hands_free", language="pt")
        assert started is False
        assert statuses[-1]["status"] == "error"
        assert statuses[-1]["error_code"] == "GEMINI_API_KEY_MISSING"
        assert statuses[-1]["engine"] == "gemini_live"

        # Worker always builds GeminiLiveService even when ORCHESTRATOR_MODE=local & VOICE_MODE=local
        callbacks = runtime._build_callbacks()
        rt_voice = callbacks.get_voice_service()
        assert isinstance(rt_voice, GeminiLiveService)
        assert rt_voice.api_key == ""


def test_voice_websocket_handler_full_contract_with_gemini_live():
    svc = GeminiLiveService("key-ok", mode="hands_free", language="auto")

    async def _run() -> list[dict[str, Any]]:
        cm = ConnectionManager()

        class _Ws:
            def __init__(self) -> None:
                self.sent: list[dict[str, Any]] = []

            async def send(self, txt: str) -> None:
                self.sent.append(json.loads(txt))

        ws = _Ws()
        cm.connect(ws)
        callbacks = SimpleNamespace(get_voice_service=lambda: svc)
        handler = VoiceWebSocketHandler(cm, callbacks)  # type: ignore[arg-type]
        sess = WebSocketSessionState()

        with patch.object(svc, "start", return_value=True) as mock_start, patch.object(svc, "stop") as mock_stop:
            await handler.toggle_voice(
                ws, {"type": "toggle_voice", "active": True, "mode": "hands_free", "language": "pt"}, sess
            )
            mock_start.assert_called_once_with(mode="hands_free", language="pt")

            # voice_set_mode must NOT raise TypeError when calling start(mode=..., language=...)
            await handler.voice_set_mode(
                ws, {"type": "voice_set_mode", "mode": "single", "language": "en"}, sess
            )
            assert svc.mode == "single"
            assert svc.language == "en"

            await handler.voice_set_language(ws, {"type": "voice_set_language", "language": "pt"}, sess)
            assert svc.language == "pt"

            await handler.voice_get_status(ws, {"type": "voice_get_status"}, sess)
            await handler.voice_stop_speaking(ws, {"type": "voice_stop_speaking"}, sess)
            await handler.voice_resume_listening(ws, {"type": "voice_resume_listening"}, sess)
            await handler.voice_cancel(ws, {"type": "voice_cancel"}, sess)

            # voice_speak when inactive emits honest non-blocking error without local TTS
            await handler.voice_speak(ws, {"type": "voice_speak", "text": "Teste"}, sess)

            await handler.toggle_voice(ws, {"type": "toggle_voice", "active": False}, sess)
            mock_stop.assert_called_once()
        svc.close()
        return ws.sent

    events = asyncio.run(_run())
    statuses = [e for e in events if e.get("type") == "voice_status"]
    assert len(statuses) >= 6
    assert all(st.get("engine") == "gemini_live" for st in statuses)
    assert all(st.get("tts_available") is False for st in statuses)


def test_runtime_bridge_hooks_registered_on_domain_worker_init():
    runtime = DomainWorkerRuntime("voice")
    runtime._ensure_initialized()
    assert runtime_bridge.get_application_services() is runtime._services


def test_integration_domain_worker_voice_multi_turn_goaway_and_resumption_e2e():
    """Real DomainWorkerRuntime('voice') + local WebSocket server testing 5 turns, interruption, goAway & expiry."""
    recorded_setups: list[dict[str, Any]] = []
    turn_counter = {"n": 0}
    audio_b64 = _pcm_chunk_b64(320, 1500)

    async def _run_e2e() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        async def _ws_handler(websocket: Any) -> None:
            raw_setup = await websocket.recv()
            setup = json.loads(raw_setup)
            recorded_setups.append(setup)
            conn_idx = len(recorded_setups)
            resumption_cfg = setup.get("setup", {}).get("sessionResumption", {})

            # Conn #2 carries a stale handle if conn_idx == 3 simulation?
            # We test:
            # - Conn 1: setup -> Turn 1..5 -> interrupted on Turn 3 -> sessionResumptionUpdate -> goAway
            # - Conn 2: verifies resumption handle sent -> Turn 6 -> closed cleanly
            if conn_idx == 2 and resumption_cfg.get("handle") == "handle-force-expire":
                await websocket.close(code=1008, reason="handle expired")
                return

            await websocket.send(json.dumps({"setupComplete": {}}))

            if conn_idx == 1:
                await websocket.send(
                    json.dumps(
                        {
                            "sessionResumptionUpdate": {
                                "newHandle": "handle-live-001",
                                "resumable": True,
                            }
                        }
                    )
                )
                # Drive 5 consecutive spoken turns cleanly
                for i in range(1, 6):
                    turn_counter["n"] = i
                    await websocket.send(
                        json.dumps({"serverContent": {"inputTranscription": {"text": f"Pergunta {i}"}}})
                    )
                    if i == 3:
                        await websocket.send(
                            json.dumps(
                                {
                                    "serverContent": {
                                        "outputTranscription": {"text": "Resposta parcial"},
                                        "modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm", "data": audio_b64}}]},
                                    }
                                }
                            )
                        )
                        await websocket.send(json.dumps({"serverContent": {"interrupted": True}}))
                    await websocket.send(
                        json.dumps(
                            {
                                "serverContent": {
                                    "outputTranscription": {"text": f"Resposta {i} concluída."},
                                    "modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm", "data": audio_b64}}]},
                                    "turnComplete": True,
                                }
                            }
                        )
                    )
                    await asyncio.sleep(0.01)

                # Simulate server goAway after 5 turns
                await websocket.send(json.dumps({"goAway": {"timeLeft": "2s"}}))
                await asyncio.sleep(0.05)
                return

            if conn_idx == 2:
                await websocket.send(
                    json.dumps(
                        {
                            "serverContent": {
                                "inputTranscription": {"text": "Continuamos?"},
                                "outputTranscription": {"text": "Sessão retomada com sucesso."},
                                "turnComplete": True,
                            }
                        }
                    )
                )
                # Hold open until client closes cleanly
                try:
                    async for _ in websocket:
                        pass
                except websockets.exceptions.ConnectionClosed:
                    pass

        events: list[dict[str, Any]] = []
        server = await websockets.serve(_ws_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            fake_drv = _fake_audio_driver()
            runtime = DomainWorkerRuntime("voice")
            runtime._main_loop = asyncio.get_running_loop()

            with patch.dict(
                os.environ,
                {
                    "ORCHESTRATOR_MODE": "local",
                    "VOICE_MODE": "local",
                    "VOICE_PREFER_CLOUD": "false",
                    "GEMINI_API_KEY": "test-live-key",
                    "GEMINI_LIVE_WS_URL": f"ws://127.0.0.1:{port}",
                    "VOICE_CAPTURE_MODE": "hands_free",
                },
                clear=False,
            ), patch.object(gl_mod, "sd", fake_drv):
                runtime._ensure_initialized()
                callbacks = runtime._build_callbacks()

                def _capture_bg(ev: dict[str, Any]) -> None:
                    events.append(ev)

                # Attach a lightweight hook onto writer if rpc_srv isn't attached
                orig_emit = runtime._emit_background_event

                def _emit_wrapper(ev: dict[str, Any]) -> None:
                    events.append(ev)
                    orig_emit(ev)

                runtime._emit_background_event = _emit_wrapper  # type: ignore[method-assign]
                svc = callbacks.get_voice_service()
                assert isinstance(svc, GeminiLiveService)

                # Call toggle_voice active=True through the real dispatcher
                class _CapWs:
                    async def send(self, txt: str) -> None:
                        events.append(json.loads(txt))

                ws_client = _CapWs()
                await runtime._dispatcher.dispatch(
                    ws_client, {"type": "toggle_voice", "active": True}, runtime.session_state
                )

                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    if any("Sessão retomada" in e.get("content", "") for e in events if e.get("type") == "chat"):
                        break
                    await asyncio.sleep(0.05)

                await runtime._dispatcher.dispatch(
                    ws_client, {"type": "toggle_voice", "active": False}, runtime.session_state
                )
                status_snap = await runtime.rpc_voice_status(
                    SimpleNamespace(raise_if_cancelled=lambda: None), {}
                )
                assert svc.thread is None or not svc.thread.is_alive()
                return events, status_snap
        finally:
            server.close()
            await server.wait_closed()

    events, status_snap = asyncio.run(_run_e2e())

    # Verify setups: conn 1 had empty sessionResumption, conn 2 carried handle-live-001!
    assert len(recorded_setups) >= 2
    assert recorded_setups[0]["setup"]["sessionResumption"] == {}
    assert recorded_setups[1]["setup"]["sessionResumption"] == {"handle": "handle-live-001"}

    # Verify transitions connecting -> listening -> speaking -> interrupted listening -> offline
    voice_states = [e["status"] for e in events if e.get("type") == "voice_status"]
    assert "connecting" in voice_states
    assert "listening" in voice_states
    assert "speaking" in voice_states
    assert voice_states[-1] == "offline"
    assert any(e.get("interrupted") is True for e in events if e.get("type") == "voice_status")

    # Verify all 5+ turns & resumption turn arrived as chat messages
    chat_texts = [e.get("content", "") for e in events if e.get("type") == "chat"]
    for i in range(1, 6):
        assert any(f"Pergunta {i}" in t for t in chat_texts)
        assert any(f"Resposta {i} concluída." in t for t in chat_texts)
    assert any("Sessão retomada com sucesso." in t for t in chat_texts)
    assert status_snap["mode"] == "gemini_live"
    assert status_snap["active"] is False
    assert status_snap["voice_status"] == "offline"


def test_expired_resumption_handle_recovers_with_context():
    """When server rejects resumption handle before setupComplete, drops handle and seeds recent context."""
    setups: list[dict[str, Any]] = []

    async def _run() -> list[dict[str, Any]]:
        async def _ws_handler(websocket: Any) -> None:
            setup = json.loads(await websocket.recv())
            setups.append(setup)
            if len(setups) == 1:
                await websocket.close(code=1008, reason="resumption token expired")
                return
            await websocket.send(json.dumps({"setupComplete": {}}))
            await websocket.send(
                json.dumps({"serverContent": {"outputTranscription": {"text": "Nova sessão pronta."}, "turnComplete": True}})
            )
            try:
                async for _ in websocket:
                    pass
            except websockets.exceptions.ConnectionClosed:
                pass

        notices: list[dict[str, Any]] = []
        msgs: list[str] = []
        server = await websockets.serve(_ws_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            svc = GeminiLiveService(
                "test-key",
                audio_driver=_fake_audio_driver(),
                on_message=msgs.append,
                on_system_event=notices.append,
            )
            svc._resumption_handle = "stale-handle-999"
            svc._resumption_resumable = True
            svc._recent_turns.append(gl_mod.RecentTurn(role="user", text="Código secreto ZETA-9"))

            with patch.dict(os.environ, {"GEMINI_LIVE_WS_URL": f"ws://127.0.0.1:{port}"}, clear=False):
                assert svc.start() is True
                deadline = time.monotonic() + 6.0
                while time.monotonic() < deadline and not any("Nova sessão pronta." in m for m in msgs):
                    await asyncio.sleep(0.05)
                svc.stop()
                assert svc.thread is None or not svc.thread.is_alive()
            return notices
        finally:
            server.close()
            await server.wait_closed()

    notices = asyncio.run(_run())
    assert len(setups) >= 2
    assert setups[0]["setup"]["sessionResumption"] == {"handle": "stale-handle-999"}
    assert setups[1]["setup"]["sessionResumption"] == {}
    sys_instruction = setups[1]["setup"]["systemInstruction"]["parts"][0]["text"]
    assert "ZETA-9" in sys_instruction
    assert any("nova sessão" in n.get("content", "").lower() for n in notices)


def test_stdio_subprocess_voice_worker_boots_and_reports_gemini_live_status():
    """Real child process `python -m workers.worker_boot --worker voice` over NDJSON stdio JSON-RPC."""
    env = os.environ.copy()
    env["ORCHESTRATOR_MODE"] = "local"
    env["VOICE_MODE"] = "local"
    env["VOICE_PREFER_CLOUD"] = "false"
    env["GEMINI_API_KEY"] = ""

    proc = subprocess.Popen(
        [sys.executable, "-m", "workers.worker_boot", "--worker", "voice"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=os.getcwd(),
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        # 1. Read worker.ready
        ready = json.loads(proc.stdout.readline())
        assert ready["method"] == "worker.ready"
        assert ready["params"]["worker_type"] == "voice"

        # 2. worker.init
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": "init-1", "method": "worker.init", "params": {}}) + "\n")
        proc.stdin.flush()
        init_res = json.loads(proc.stdout.readline())
        assert init_res["id"] == "init-1"

        # 3. toggle_voice without key fails closed with explicit GEMINI_API_KEY_MISSING (NO Whisper fallback!)
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": "disp-1",
                    "method": "domain.dispatch",
                    "params": {"message": {"type": "toggle_voice", "active": True, "request_id": "req-v1"}},
                }
            )
            + "\n"
        )
        proc.stdin.flush()

        frames: list[dict[str, Any]] = []
        while True:
            line = proc.stdout.readline()
            assert line, "worker exited unexpectedly"
            frame = json.loads(line)
            frames.append(frame)
            if frame.get("id") == "disp-1":
                break

        # 4. voice.status must confirm gemini_live engine & error state
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": "st-1", "method": "voice.status", "params": {}}) + "\n")
        proc.stdin.flush()
        st_res = json.loads(proc.stdout.readline())
        assert st_res["id"] == "st-1"
        assert st_res["result"]["mode"] == "gemini_live"
        assert st_res["result"]["engine"] == "gemini_live"
        assert st_res["result"]["error_code"] == "GEMINI_API_KEY_MISSING"
        assert st_res["result"]["tts_available"] is False

        # 5. Clean shutdown
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": "shut-1", "method": "worker.shutdown", "params": {}}) + "\n")
        proc.stdin.flush()
        proc.wait(timeout=5.0)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)


def test_importing_gemini_live_does_not_load_dotenv_or_pollute_env():
    """Importing gemini_live must never read .env into os.environ (preserves Rust worker allowlist & test isolation)."""
    clean_env = {k: v for k, v in os.environ.items() if k not in {"GEMINI_API_KEY", "OBSIDIAN_VAULT_PATH", "VOICE_MODE"}}
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json, os, gemini_live; print(json.dumps({k: os.environ.get(k) for k in ['GEMINI_API_KEY','OBSIDIAN_VAULT_PATH','VOICE_MODE']}))",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=os.getcwd(),
        env=clean_env,
        timeout=15.0,
    )
    assert proc.returncode == 0, proc.stderr
    leaked = json.loads(proc.stdout.strip())
    assert leaked == {"GEMINI_API_KEY": None, "OBSIDIAN_VAULT_PATH": None, "VOICE_MODE": None}


def test_idle_ambient_noise_gate_blocks_room_silence_flushes_preroll_and_preserves_barge_in():
    """Hands-free noise gate prevents ambient low-RMS noise from flooding Gemini Live while preserving clean speech & barge-in."""
    with patch.dict(
        os.environ,
        {
            "VOICE_NOISE_GATE_ENABLED": "",
            "VOICE_NOISE_GATE_RMS_THRESHOLD": "",
            "VOICE_SPEECH_HANGOVER_MS": "",
            "VOICE_ECHO_COOLDOWN_MS": "",
        },
        clear=False,
    ):
        svc = GeminiLiveService("test-key", mode="hands_free")
        assert svc.noise_gate_enabled is True
        assert svc.noise_gate_rms_threshold == 220.0
        assert svc.speech_hangover_ms == 450.0
        assert svc.echo_cooldown_ms >= 350

        svc_single = GeminiLiveService("test-key", mode="single")
        assert svc_single.noise_gate_enabled is False
        svc_single.set_mode("hands_free", emit=False)
        assert svc_single.noise_gate_enabled is True

    # Setup prompt must guide Gemini Live to use computer_run_task(goal=...) for multi-step screen goals
    setup_text = svc.build_setup_payload()["setup"]["systemInstruction"]["parts"][0]["text"]
    assert "computer_run_task(goal=...)" in setup_text

    loop = asyncio.new_event_loop()
    svc.ws = object()
    svc.is_running = True
    svc._setup_complete = True
    svc.echo_suppression = True
    svc.interrupt_min_speech_ms = 40
    svc.interrupt_cooldown_ms = 0
    svc.interrupt_rms_threshold = 900.0
    svc.vad = SimpleNamespace(is_speech=lambda _raw, _sr: True)

    async def _drive() -> dict[str, int]:
        svc.loop = asyncio.get_running_loop()
        svc.send_queue = asyncio.Queue()

        # 1. Idle ambient low-RMS noise frames (well below 220 RMS) MUST NOT flood send_queue
        rng = np.random.default_rng(42)
        for _ in range(30):
            ambient = rng.integers(-90, 91, size=320, dtype=np.int16)
            svc.mic_callback(ambient, 320, None, None)
        await asyncio.sleep(0)
        ambient_queued = svc.send_queue.qsize()
        assert ambient_queued == 0
        assert len(svc._idle_preroll_frames) > 0

        # 2. Clean speech onset flushes pre-roll + speech frame without clipping
        t = np.arange(320, dtype=np.float32) / 16000.0
        normal_speech = (1500.0 * np.sin(2.0 * np.pi * 240.0 * t)).astype(np.int16)
        preroll_len_before = len(svc._idle_preroll_frames)
        svc.mic_callback(normal_speech, 320, None, None)
        await asyncio.sleep(0)
        onset_queued = svc.send_queue.qsize()
        assert onset_queued == preroll_len_before + 1

        # 3. Trailing silence streams ONLY during speech_hangover_ms (450ms -> 23 frames of 20ms), then closes gate
        quiet = np.zeros(320, dtype=np.int16)
        for _ in range(25):
            svc.mic_callback(quiet, 320, None, None)
        await asyncio.sleep(0)
        after_hangover = svc.send_queue.qsize()
        # Exactly ceil(450 / 20) = 23 hangover frames sent, last 2 muted
        assert after_hangover == onset_queued + 23

        for _ in range(40):
            svc.mic_callback(quiet, 320, None, None)
        await asyncio.sleep(0)
        after_long_silence = svc.send_queue.qsize()
        assert after_long_silence == after_hangover

        # 4. Barge-in during speaker playback still clears speaker_buffer & streams cleanly
        svc._turn_in_progress = True
        svc.play_audio_chunk(np.full(320, 1200, dtype=np.int16).tobytes())
        loud_barge = (6000.0 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.int16)
        svc.mic_callback(loud_barge, 320, None, None)
        svc.mic_callback(loud_barge, 320, None, None)
        await asyncio.sleep(0)
        assert len(svc.speaker_buffer) == 0
        after_barge = svc.send_queue.qsize()
        assert after_barge > after_long_silence

        return {
            "ambient": ambient_queued,
            "onset": onset_queued,
            "after_hangover": after_hangover,
            "after_barge": after_barge,
        }

    counts = loop.run_until_complete(_drive())
    loop.close()
    assert counts["ambient"] == 0
    assert counts["onset"] >= 4
    assert counts["after_barge"] > counts["after_hangover"]
