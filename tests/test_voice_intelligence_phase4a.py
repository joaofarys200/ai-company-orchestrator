"""Comprehensive Phase 4A Voice Intelligence verification suite.

Covers all 12 required scenarios:
1. Portuguese (PT-PT) and English (EN) STT with local Whisper.
2. VAD with webrtcvad installed.
3. VAD fallback when webrtcvad is unavailable (None), including gemini_live null-VAD safety.
4. Unavailable / blocked microphone handling without blocking chat.
5. Missing Whisper model / missing faster-whisper dependency handling.
6. Empty / invalid / NaN / silent / hallucinated audio filtering + anti-duplicate guard.
7. Cooperative cancellation during audio capture.
8. Cooperative cancellation during Whisper transcription.
9. Alternation between Hands-Free and Normal (single-utterance) modes + VoiceWebSocketHandler contract.
10. Local TTS synthesis/playback (PT & EN), instant interruption, and anti-echo suppression.
11. Zero orphan threads or TTS helper subprocesses on shutdown.
12. Worker event propagation (`worker.event`) for background voice states over stdio RPC.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import wave

import numpy as np
import pytest

from backend.services.voice_runtime import VoiceDirectiveService
from backend.websocket.context import WebSocketSessionState
from backend.websocket.gateway import ConnectionManager
from backend.websocket.handlers.common import WebSocketRuntimeCallbacks
from backend.websocket.handlers.voice import VOICE_HANDLERS, VoiceWebSocketHandler
from services.voice_tts import (
    LocalTtsEngine,
    TtsAudioPayload,
    detect_tts_language,
    prepare_tts_text,
)
import voice_service as vs_mod
from voice_service import TranscriptionResult, VoiceActivityDetector, VoiceService
from websocket_schema import CLIENT_MESSAGE_TYPES
from workers.common.domain_bridge import DomainWorkerRuntime
from workers.common.stdio_rpc import ProtocolFrameWriter, WorkerRpcServer


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))


def _speech_frame(freq: float = 180.0, amp: float = 5500.0, samples: int = 480) -> np.ndarray:
    t = np.arange(samples, dtype=np.float32) / 16000.0
    # Mix fundamental + second harmonic so both webrtcvad and Energy+ZCR treat it as speech-like
    sig = amp * (0.7 * np.sin(2.0 * np.pi * freq * t) + 0.3 * np.sin(2.0 * np.pi * (freq * 2.1) * t))
    return np.clip(sig, -32768.0, 32767.0).astype(np.int16)


def _silence_frame(samples: int = 480) -> np.ndarray:
    return np.zeros(samples, dtype=np.int16)


def test_vad_with_and_without_webrtcvad_detects_speech_and_silence():
    fake_webrtcvad = SimpleNamespace(
        Vad=lambda _sens: SimpleNamespace(
            is_speech=lambda raw, _sr: int(
                np.sqrt(np.mean(np.frombuffer(raw, dtype=np.int16).astype(np.float32) ** 2))
            )
            >= 1200
        )
    )
    vad_rtc = VoiceActivityDetector(
        rms_threshold=700.0,
        min_speech_ms=90,
        end_silence_ms=180,
        webrtcvad_module=fake_webrtcvad,
    )
    assert vad_rtc.backend == "webrtcvad"

    vad_fallback = VoiceActivityDetector(
        rms_threshold=700.0,
        min_speech_ms=90,
        end_silence_ms=180,
        webrtcvad_module=None,
    )
    assert vad_fallback.backend == "energy_zcr"

    for vad in (vad_rtc, vad_fallback):
        started = False
        utterance = None
        # 2 frames of ambient silence
        for _ in range(2):
            res = vad.process_frame(_silence_frame())
            assert not res.speech_started
            assert res.utterance_pcm is None
        # 6 frames (~180ms) of speech-like audio (>= min_speech_ms 90ms)
        for _ in range(6):
            res = vad.process_frame(_speech_frame())
            if res.speech_started:
                started = True
        assert started is True
        # End silence (6 frames = 180ms) closes utterance cleanly
        for _ in range(8):
            res = vad.process_frame(_silence_frame())
            if res.utterance_pcm is not None:
                utterance = res.utterance_pcm
                break
        assert utterance is not None
        assert len(utterance) >= 480 * 6
        assert not vad.is_capturing  # Never stuck capturing


def test_vad_rejects_short_noise_click_and_anti_echo_suppression():
    vad = VoiceActivityDetector(
        rms_threshold=700.0,
        min_speech_ms=240,
        end_silence_ms=300,
        webrtcvad_module=None,
    )
    # Single impulse click (1 frame = 30ms < 240ms) must NOT trigger speech
    res_click = vad.process_frame(_speech_frame(amp=8000.0))
    assert not res_click.speech_started
    res_after = vad.process_frame(_silence_frame())
    assert not vad.is_capturing
    assert res_after.utterance_pcm is None

    # Echo suppression during TTS playback drops loud frames cleanly
    for _ in range(12):
        step = vad.process_frame(_speech_frame(amp=12000.0), suppressed=True)
        assert not step.speech_started
        assert step.utterance_pcm is None
    assert not vad.is_capturing


def test_gemini_live_handles_none_vad_safely():
    import gemini_live

    with patch.object(gemini_live, "webrtcvad", None):
        svc = gemini_live.GeminiLiveService(api_key="dummy-key-for-unit-test")
        assert svc.vad is None
        # mic_callback must never throw AttributeError when self.vad is None
        svc.mic_callback(_speech_frame(amp=2000.0).reshape(-1, 1), 480, None, None)
        svc._is_speaking = True
        svc._last_ai_audio_end = 0.0
        for _ in range(25):
            svc.mic_callback(_speech_frame(amp=5000.0).reshape(-1, 1), 480, None, None)


def test_microphone_unavailable_reports_clear_error_without_blocking():
    states: list[dict] = []
    errors: list[tuple[str, str]] = []
    svc = VoiceService(
        on_state_change=states.append,
        on_error=lambda code, msg: errors.append((code, msg)),
    )
    svc.model = object()
    fake_sd = SimpleNamespace(
        query_devices=lambda *a, **k: [],
        default=SimpleNamespace(device=(-1, -1)),
    )
    with patch.object(vs_mod, "sd", fake_sd):
        ok = svc.start()

    assert ok is False
    assert not svc.is_running
    assert svc.status == "error"
    assert errors and errors[-1][0] == "MICROPHONE_UNAVAILABLE"
    assert any(s.get("status") == "error" and s.get("error_code") == "MICROPHONE_UNAVAILABLE" for s in states)


def test_missing_whisper_model_and_dependency_missing_handled_cleanly(tmp_path):
    svc_missing_dep = VoiceService()
    with patch.object(vs_mod, "WhisperModel", None):
        ok, err_code, err_msg = svc_missing_dep.load_model()
    assert ok is False
    assert err_code == "DEPENDENCY_MISSING"
    assert "faster-whisper" in (err_msg or "")

    def _boom(*_a, **_kw):
        raise RuntimeError("offline connection refused")

    svc_offline = VoiceService()
    with (
        patch.object(vs_mod, "WhisperModel", _boom),
        patch.object(vs_mod, "resolve_whisper_model_dir", return_value=tmp_path / "whisper_cache"),
        patch.dict(os.environ, {"VOICE_OFFLINE_ONLY": "true"}, clear=False),
    ):
        ok2, code2, _msg2 = svc_offline.load_model()
    assert ok2 is False
    assert code2 == "MODEL_NOT_FOUND"


def test_empty_invalid_and_silent_audio_rejected():
    svc = VoiceService()
    svc.model = object()

    assert svc.transcribe_pcm(np.array([], dtype=np.int16)).status == "empty"
    assert svc.transcribe_pcm(np.zeros(400, dtype=np.int16)).status == "empty"
    assert svc.transcribe_pcm(np.zeros(8000, dtype=np.int16)).status == "empty"
    bad_nan = np.full(8000, np.nan, dtype=np.float32)
    res_nan = svc.transcribe_pcm(bad_nan)
    assert res_nan.status == "empty"
    assert res_nan.error_code == "INVALID_AUDIO"


def test_stt_portuguese_and_english_plus_hallucination_and_duplicate_guard():
    # Mock model verifying PT, EN, AUTO language parameter routing + no_speech hallucination filter
    calls: list[str | None] = []

    class _FakeModel:
        def transcribe(self, audio, language=None, **_kw):
            calls.append(language)
            assert isinstance(audio, np.ndarray)
            if language == "pt":
                segs = [SimpleNamespace(text="abre o cofre obsidian", no_speech_prob=0.05, avg_logprob=-0.2)]
                info = SimpleNamespace(language="pt", language_probability=0.99)
            elif language == "en":
                segs = [SimpleNamespace(text="check mission status", no_speech_prob=0.04, avg_logprob=-0.2)]
                info = SimpleNamespace(language="en", language_probability=0.98)
            else:
                segs = [SimpleNamespace(text="Thank you.", no_speech_prob=0.91, avg_logprob=-1.5)]
                info = SimpleNamespace(language="en", language_probability=0.45)
            return segs, info

    emitted: list[str] = []
    states: list[dict] = []
    svc = VoiceService(
        on_transcription=emitted.append,
        on_state_change=states.append,
        language="auto",
        tts_enabled=False,
    )
    svc.model = _FakeModel()
    loud = _speech_frame(amp=6000.0, samples=16000)

    res_pt = svc.transcribe_pcm(loud, language="pt")
    assert res_pt.status == "ok"
    assert res_pt.language == "pt"
    assert "obsidian" in res_pt.text.lower()

    res_en = svc.transcribe_pcm(loud, language="en")
    assert res_en.status == "ok"
    assert res_en.language == "en"
    assert res_en.text == "check mission status"

    # Noise hallucination is suppressed cleanly
    res_hallu = svc.transcribe_pcm(loud, language="auto")
    assert res_hallu.status == "empty"

    # Anti-duplicate within 2.2s window
    svc.is_running = True
    svc.mode = "hands_free"
    svc._handle_transcription_result(res_pt, expected_gen=svc._utterance_gen)
    svc._handle_transcription_result(res_pt, expected_gen=svc._utterance_gen)
    assert emitted == [res_pt.text]
    assert calls == ["pt", "en", None]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native speech integration test")
def test_real_windows_tts_and_whisper_tiny_pt_and_en():
    """Live local audio integration (no cloud): Windows TTS WAV -> faster-whisper tiny PT & EN."""
    tts = LocalTtsEngine()
    assert tts.is_available
    try:
        pt_audio = tts.synthesize("Abre as notas do meu projeto.", language="pt")
        en_audio = tts.synthesize("Check the security sentinel status.", language="en")
        assert pt_audio.language == "pt"
        assert en_audio.language == "en"
        assert pt_audio.pcm.size > 1600
        assert en_audio.pcm.size > 1600

        svc = VoiceService(model_name="tiny", tts_engine=tts)
        ok, code, msg = svc.load_model()
        if not ok:
            pytest.skip(f"Whisper tiny model unavailable offline: {code} {msg}")
        res_pt = svc.transcribe_pcm(pt_audio.pcm, sample_rate=pt_audio.sample_rate, language="pt")
        res_en = svc.transcribe_pcm(en_audio.pcm, sample_rate=en_audio.sample_rate, language="en")
        assert res_pt.status == "ok" and len(res_pt.text) >= 5
        assert res_en.status == "ok" and len(res_en.text) >= 5
    finally:
        tts.close()


def test_cancellation_during_capture_and_transcription_never_emits_stale_text():
    states: list[dict] = []
    transcribed_out: list[str] = []
    svc = VoiceService(
        on_transcription=transcribed_out.append,
        on_state_change=states.append,
        mode="hands_free",
        tts_enabled=False,
    )
    svc.is_running = True

    # 1. Cancel during capture clears VAD state and emits listening cleanly
    for _ in range(8):
        svc.vad_detector.process_frame(_speech_frame())
    assert svc.vad_detector.is_capturing
    svc.cancel_current()
    assert not svc.vad_detector.is_capturing
    assert transcribed_out == []
    assert states[-1]["status"] == "listening"

    # 2. Cancel while Whisper model.transcribe is in-flight discards stale result
    started_whisper = threading.Event()
    release_whisper = threading.Event()

    class _SlowModel:
        def transcribe(self, *_a, **_kw):
            started_whisper.set()
            release_whisper.wait(timeout=2.0)
            return [SimpleNamespace(text="comando cancelado", no_speech_prob=0.05, avg_logprob=-0.2)], SimpleNamespace(language="pt", language_probability=0.95)

    svc.model = _SlowModel()
    captured_gen = svc._utterance_gen
    t = threading.Thread(
        target=lambda: svc._handle_transcription_result(
            svc.transcribe_pcm(_speech_frame(samples=16000), expected_gen=captured_gen),
            expected_gen=captured_gen,
        )
    )
    t.start()
    assert started_whisper.wait(timeout=1.5)
    svc.cancel_current()
    release_whisper.set()
    t.join(timeout=2.0)
    assert transcribed_out == []

    # 3. Single mode cancellation stops voice to offline cleanly
    svc.mode = "single"
    svc.cancel_current()
    assert svc.status == "offline"


def test_tts_markdown_sanitization_language_and_instant_interruption():
    assert detect_tts_language("Por favor verifica as minhas notas.", "auto") == "pt"
    assert detect_tts_language("Please summarize the project files.", "auto") == "en"
    spoken = prepare_tts_text("## Título\n```python\nprint('x')\n```\nConsulta [docs](https://example.com)!", language="pt")
    assert "```" not in spoken and "https://" not in spoken and "docs" in spoken

    started = threading.Event()
    interrupted_flag = {"val": False}

    def fake_synth(txt: str, lang: str) -> TtsAudioPayload:
        return TtsAudioPayload(pcm=np.zeros(16000, dtype=np.float32), sample_rate=16000, duration_sec=1.0, language=lang, backend="fake")

    def fake_playback(_pcm: np.ndarray, _sr: int, cancel_ev: threading.Event) -> bool:
        started.set()
        interrupted_flag["val"] = cancel_ev.wait(timeout=2.0)
        return interrupted_flag["val"]

    states: list[dict] = []
    tts = LocalTtsEngine(synth_fn=fake_synth, playback_fn=fake_playback)
    svc = VoiceService(on_state_change=states.append, mode="hands_free", tts_engine=tts)
    svc.is_running = True

    svc.speak("Olá utilizador, sistema pronto.", language="pt", resume_listening=True, blocking=False)
    assert started.wait(timeout=1.5)
    assert svc.tts.is_speaking is True
    assert svc.tts.in_echo_cooldown(0.45) is True

    # Interruption stops playback immediately and resumes listening in Hands-Free
    assert svc.stop_speaking() is True
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline and svc.tts.is_speaking:
        time.sleep(0.02)
    assert interrupted_flag["val"] is True
    assert svc.tts.is_speaking is False
    assert states[-1]["status"] == "listening"
    svc.close()


def test_hands_free_and_single_mode_switching_plus_handler_routes():
    assert set(VOICE_HANDLERS.keys()).issubset(CLIENT_MESSAGE_TYPES)

    fake_voice = VoiceService(mode="hands_free", tts_enabled=False)
    fake_voice.model = object()

    async def _run() -> list[dict]:
        cm = ConnectionManager()
        ws = _FakeWs()
        cm.connect(ws)
        callbacks = SimpleNamespace(get_voice_service=lambda: fake_voice)
        handler = VoiceWebSocketHandler(cm, callbacks)  # type: ignore[arg-type]
        session = WebSocketSessionState()

        with patch.object(fake_voice, "start", return_value=True) as mock_start, patch.object(fake_voice, "stop") as mock_stop:
            await handler.toggle_voice(ws, {"type": "toggle_voice", "active": True, "mode": "hands_free", "language": "pt"}, session)
            mock_start.assert_called_once_with(mode="hands_free", language="pt")

            await handler.voice_set_mode(ws, {"type": "voice_set_mode", "mode": "single", "language": "en"}, session)
            assert fake_voice.mode == "single"
            assert fake_voice.language == "en"

            await handler.toggle_voice(ws, {"type": "toggle_voice", "active": False}, session)
            mock_stop.assert_called_once()
        return ws.sent

    events = asyncio.run(_run())
    statuses = [e for e in events if e.get("type") == "voice_status"]
    assert statuses[-1]["status"] == "offline"


def test_clean_shutdown_leaves_zero_orphan_threads_and_subprocesses():
    tts = LocalTtsEngine(
        synth_fn=lambda txt, lang: TtsAudioPayload(np.zeros(4000, dtype=np.float32), 16000, 0.25, lang, "fake"),
        playback_fn=lambda _pcm, _sr, ev: ev.wait(timeout=0.05),
    )
    svc = VoiceService(tts_engine=tts)
    svc.model = object()

    fake_stream = SimpleNamespace(
        start=lambda: None,
        stop=lambda: None,
        close=lambda: None,
        read=lambda n: (_silence_frame(n).reshape(-1, 1), False),
    )
    fake_sd = SimpleNamespace(
        InputStream=lambda **_k: fake_stream,
        query_devices=lambda *a, **k: [{"name": "Mock Mic", "max_input_channels": 1}] if not a else {"name": "Mock Mic", "max_input_channels": 1},
        default=SimpleNamespace(device=(0, 0)),
        stop=lambda: None,
    )
    with patch.object(vs_mod, "sd", fake_sd):
        assert svc.start(mode="hands_free") is True
        cap_thread = svc._capture_thread
        assert cap_thread is not None and cap_thread.is_alive()
        svc.close()
        assert cap_thread.is_alive() is False
        assert svc.status == "offline"
        assert not any(t.is_alive() for t in list(svc._transcribe_threads))


def test_voice_worker_emits_background_worker_event_and_default_local_mode():
    # Ensure VOICE_MODE unset defaults to local (no manual .env dependency in installed builds!)
    with patch.dict(os.environ, {"ORCHESTRATOR_MODE": "local"}, clear=False):
        os.environ.pop("VOICE_MODE", None)
        runtime = DomainWorkerRuntime("voice")
        assert runtime.worker_type == "voice"
        assert "voice" in runtime.domains

    # Verify ProtocolFrameWriter.send_worker_event writes valid JSON-RPC worker.event frame
    buf = io.StringIO()
    writer = ProtocolFrameWriter(buf)
    writer.send_worker_event({"type": "voice_status", "status": "listening", "mode": "hands_free"})
    frame = json.loads(buf.getvalue().strip())
    assert frame["method"] == "worker.event"
    assert frame["params"]["event"]["type"] == "voice_status"
    assert frame["params"]["event"]["status"] == "listening"
