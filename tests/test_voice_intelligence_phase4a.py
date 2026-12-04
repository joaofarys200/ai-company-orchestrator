"""Voice & Study Audio Pipeline verification suite (Post-Phase 7 Local Voice cleanup).

Verifies that:
1. Legacy Local Voice modules (`voice_service.py`, `services/voice_tts.py`, `backend/services/voice_service.py`) are removed.
2. Active Gemini Live (`gemini_live.GeminiLiveService`) preserves VAD + energy/ZCR fallback, audio hardware
   diagnostics (`MICROPHONE_UNAVAILABLE`, `DEPENDENCY_MISSING`), API key fail-closed guard, native audio status,
   cooperative cancel/stop, clean shutdown without orphan threads/timers, and `VoiceWebSocketHandler` parity.
3. Active Study / Lecture / Video Whisper & sounddevice dependencies (`LectureRecorderService`, `LocalTranscriber`,
   `transcribe_audio_real`, `faster-whisper`) remain preserved and operational.
4. `DomainWorkerRuntime("voice")` exposes only the Gemini Live `voice` domain and emits `worker.event` frames.
"""

from __future__ import annotations

import asyncio
import importlib
import io
import json
import os
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

import gemini_live
from backend.services.voice_runtime import VoiceDirectiveService, normalize_voice_prompt
from backend.websocket.context import WebSocketSessionState
from backend.websocket.gateway import ConnectionManager
from backend.websocket.handlers.voice import VOICE_HANDLERS, VoiceWebSocketHandler
from gemini_live import GeminiLiveService, _compute_rms, _compute_zcr
from services.lecture_recorder import LectureRecorderService
from services.lecture_synthesizer import LocalTranscriber
import services.study_ai_engine as sae_mod
from websocket_schema import CLIENT_MESSAGE_TYPES
from workers.common.domain_bridge import WORKER_ROLE_DOMAINS, DomainWorkerRuntime
from workers.common.stdio_rpc import ProtocolFrameWriter


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))


def _speech_frame(freq: float = 180.0, amp: float = 5500.0, samples: int = 480) -> np.ndarray:
    t = np.arange(samples, dtype=np.float32) / 16000.0
    sig = amp * (0.7 * np.sin(2.0 * np.pi * freq * t) + 0.3 * np.sin(2.0 * np.pi * (freq * 2.1) * t))
    return np.clip(sig, -32768.0, 32767.0).astype(np.int16)


def test_legacy_local_voice_modules_are_removed_and_prompt_normalizer_consolidated():
    for removed in ("voice_service", "services.voice_tts", "backend.services.voice_service"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(removed)

    assert normalize_voice_prompt("ok, abro o Excel") == "Abre o Excel"
    assert normalize_voice_prompt("avas a pasta") == "Abre a pasta"


def test_gemini_live_vad_and_none_vad_fallback_handle_speech_and_silence_safely():
    fake_webrtcvad = SimpleNamespace(
        Vad=lambda _sens: SimpleNamespace(
            is_speech=lambda raw, _sr: int(
                np.sqrt(np.mean(np.frombuffer(raw, dtype=np.int16).astype(np.float32) ** 2))
            )
            >= 1200
        )
    )
    with patch.object(gemini_live, "webrtcvad", fake_webrtcvad):
        svc_rtc = GeminiLiveService(api_key="dummy-key-for-unit-test")
        assert svc_rtc.vad is not None
        assert svc_rtc.vad_backend_label == "webrtcvad+gemini_server_vad"
        svc_rtc.close()

    with patch.object(gemini_live, "webrtcvad", None):
        svc_fallback = GeminiLiveService(api_key="dummy-key-for-unit-test")
        assert svc_fallback.vad is None
        assert svc_fallback.vad_backend_label == "energy_zcr+gemini_server_vad"
        # mic_callback must never throw AttributeError when self.vad is None
        speech = _speech_frame(amp=2500.0)
        assert _compute_rms(speech) > 0.0
        assert _compute_zcr(speech) > 0.0
        svc_fallback.mic_callback(speech.reshape(-1, 1), 480, None, None)
        svc_fallback._playback_active = True
        svc_fallback._last_ai_audio_end = 0.0
        for _ in range(15):
            svc_fallback.mic_callback(_speech_frame(amp=5000.0).reshape(-1, 1), 480, None, None)
        svc_fallback.close()


def test_gemini_live_microphone_and_dependency_errors_reported_honestly():
    states: list[dict] = []
    svc_no_mic = GeminiLiveService(api_key="dummy-key", on_status_change=states.append)
    fake_sd_empty = SimpleNamespace(
        query_devices=lambda *a, **k: [],
        default=SimpleNamespace(device=(-1, -1)),
    )
    with patch.object(gemini_live, "sd", fake_sd_empty):
        ok_mic = svc_no_mic._open_audio_streams()
    assert ok_mic is False
    assert states[-1]["status"] == "error"
    assert states[-1]["error_code"] == "MICROPHONE_UNAVAILABLE"

    svc_no_dep = GeminiLiveService(api_key="dummy-key", on_status_change=states.append)
    with patch.object(gemini_live, "sd", None):
        ok_dep = svc_no_dep._open_audio_streams()
    assert ok_dep is False
    assert states[-1]["status"] == "error"
    assert states[-1]["error_code"] == "DEPENDENCY_MISSING"

    svc_no_key = GeminiLiveService(api_key="", on_status_change=states.append)
    assert svc_no_key.start(mode="hands_free", language="pt") is False
    assert states[-1]["status"] == "error"
    assert states[-1]["error_code"] == "GEMINI_API_KEY_MISSING"


def test_preserved_study_and_lecture_audio_whisper_pipeline(tmp_path: Path):
    # Verify Study/Lectures audio capture (`sounddevice`) and Whisper (`faster-whisper`) remain preserved
    wav_path = tmp_path / "lecture_sample.wav"
    samples = _speech_frame(amp=6000.0, samples=16000)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(samples.tobytes())

    recorder = LectureRecorderService(output_dir=str(tmp_path / "rec"))
    assert recorder.get_status()["is_recording"] is False

    class _FakeWhisperModel:
        def transcribe(self, _audio, language=None, **_kw):
            segs = [
                SimpleNamespace(
                    start=0.0,
                    end=1.0,
                    text="Arquitetura RAG e Study Engine ativos.",
                    no_speech_prob=0.05,
                    avg_logprob=-0.2,
                )
            ]
            info = SimpleNamespace(language=language or "pt", language_probability=0.98)
            return segs, info

    transcriber = LocalTranscriber(model_size="tiny")
    transcriber._model = _FakeWhisperModel()
    text, segments = transcriber.transcribe(str(wav_path), language="pt")
    assert "Study Engine" in text
    assert len(segments) == 1
    assert callable(sae_mod.transcribe_audio_real)


def test_hands_free_and_single_mode_switching_plus_handler_routes():
    assert set(VOICE_HANDLERS.keys()).issubset(CLIENT_MESSAGE_TYPES)

    svc = GeminiLiveService(api_key="test-key", mode="hands_free", language="auto")

    async def _run() -> list[dict]:
        cm = ConnectionManager()
        ws = _FakeWs()
        cm.connect(ws)
        callbacks = SimpleNamespace(get_voice_service=lambda: svc)
        handler = VoiceWebSocketHandler(cm, callbacks)  # type: ignore[arg-type]
        session = WebSocketSessionState()

        with patch.object(svc, "start", return_value=True) as mock_start, patch.object(svc, "stop") as mock_stop:
            await handler.toggle_voice(
                ws, {"type": "toggle_voice", "active": True, "mode": "hands_free", "language": "pt"}, session
            )
            mock_start.assert_called_once_with(mode="hands_free", language="pt")

            await handler.voice_set_mode(ws, {"type": "voice_set_mode", "mode": "single", "language": "en"}, session)
            assert svc.mode == "single"
            assert svc.language == "en"

            await handler.voice_get_status(ws, {"type": "voice_get_status"}, session)
            await handler.toggle_voice(ws, {"type": "toggle_voice", "active": False}, session)
            mock_stop.assert_called_once()
        return ws.sent

    events = asyncio.run(_run())
    statuses = [e for e in events if e.get("type") == "voice_status"]
    assert statuses[-1]["status"] == "offline"
    assert statuses[-1]["engine"] == "gemini_live"
    assert statuses[-1]["tts_available"] is False
    assert statuses[-1]["tts_backend"] == "gemini_live_native"
    svc.close()


def test_clean_shutdown_leaves_zero_orphan_timers_and_streams():
    stopped = {"mic": 0, "speaker": 0}

    def _mk_stream(kind: str):
        return SimpleNamespace(
            start=lambda: None,
            stop=lambda: stopped.__setitem__(kind, stopped[kind] + 1),
            close=lambda: None,
        )

    fake_sd = SimpleNamespace(
        InputStream=lambda **_k: _mk_stream("mic"),
        OutputStream=lambda **_k: _mk_stream("speaker"),
        query_devices=lambda *a, **k: [{"name": "Mock Mic", "max_input_channels": 1}] if not a else {"name": "Mock Mic", "max_input_channels": 1},
        default=SimpleNamespace(device=(0, 0)),
    )
    svc = GeminiLiveService(api_key="test-key", audio_driver=fake_sd)
    assert svc._open_audio_streams() is True
    assert svc.mic_stream is not None and svc.speaker_stream is not None
    assert svc.speak("Olá utilizador", blocking=False) is False  # inactive session schedules honest error timer
    svc.close()
    assert stopped["mic"] == 1
    assert stopped["speaker"] == 1
    assert svc.mic_stream is None
    assert svc.speaker_stream is None
    assert len(svc._pending_timers) == 0
    assert svc.status == "offline"


def test_voice_worker_runs_gemini_live_without_legacy_lecture_or_local_voice():
    assert WORKER_ROLE_DOMAINS["voice"] == ("voice",)
    with patch.dict(os.environ, {"ORCHESTRATOR_MODE": "local", "VOICE_MODE": "local"}, clear=False):
        runtime = DomainWorkerRuntime("voice")
        assert runtime.worker_type == "voice"
        assert runtime.domains == ("voice",)
        dispatcher = runtime._ensure_initialized()
        assert "voice_get_status" in dispatcher.message_types
        assert "get_lecture_status" not in dispatcher.message_types
        rt_svc = runtime._build_callbacks().get_voice_service()
        assert isinstance(rt_svc, GeminiLiveService)

    buf = io.StringIO()
    writer = ProtocolFrameWriter(buf)
    writer.send_worker_event({"type": "voice_status", "status": "listening", "engine": "gemini_live"})
    frame = json.loads(buf.getvalue().strip())
    assert frame["method"] == "worker.event"
    assert frame["params"]["event"]["type"] == "voice_status"
    assert frame["params"]["event"]["engine"] == "gemini_live"
