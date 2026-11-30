"""Local-first Voice Engine for JARVIS OS (VAD + Whisper STT + Local TTS Coordinator).

Provides:
- WebRTC VAD with dependency-free Energy + Zero-Crossing-Rate fallback (never crashes if webrtcvad=None).
- Local faster-whisper Speech-to-Text supporting PT-PT, EN, and Auto detection with offline error diagnostics.
- Coordinated Hands-Free & Push-to-Talk (single) capture modes with acoustic anti-echo and TTS interruption.
- Cooperative cancellation during both audio capture and Whisper transcription, plus zero-leak shutdown.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable
import uuid

import numpy as np

from backend.services.voice_service import normalize_voice_prompt
from services.voice_tts import LocalTtsEngine, normalize_tts_language

try:
    import sounddevice as sd  # type: ignore
except Exception:  # pragma: no cover - gracefully handled when audio driver missing
    sd = None  # type: ignore

try:
    import webrtcvad  # type: ignore
except Exception:  # pragma: no cover - optional dependency fallback supported
    webrtcvad = None  # type: ignore

try:
    from faster_whisper import WhisperModel  # type: ignore
except Exception:  # pragma: no cover - gracefully reported as DEPENDENCY_MISSING
    WhisperModel = None  # type: ignore


logger = logging.getLogger("jarvis.voice")

VALID_VOICE_STATES = frozenset(
    {
        "offline",
        "preparing",
        "listening",
        "capturing",
        "transcribing",
        "transcribed",
        "thinking",
        "speaking",
        "idle",
        "error",
    }
)

_WHISPER_HALLUCINATIONS = frozenset(
    {
        "",
        ".",
        "..",
        "...",
        "thank you",
        "thank you.",
        "thanks for watching",
        "thanks for watching.",
        "you",
        "obrigado.",
        "obrigada.",
        "subtitles by the amara.org community",
        "legendas pela comunidade",
    }
)


def normalize_voice_language(language: str | None) -> str:
    raw = str(language or os.getenv("VOICE_LANGUAGE") or "auto").strip().lower()
    if raw in ("", "auto", "detect"):
        return "auto"
    if raw.startswith("pt"):
        return "pt"
    if raw.startswith("en"):
        return "en"
    return "auto"


def normalize_voice_mode(mode: str | None) -> str:
    raw = str(mode or os.getenv("VOICE_CAPTURE_MODE") or "hands_free").strip().lower()
    if raw in ("single", "normal", "ptt", "push_to_talk", "manual"):
        return "single"
    return "hands_free"


def resolve_whisper_model_dir() -> Path:
    """Resolve persistent local Whisper model directory independent of CWD or .env."""
    for env_key in ("VOICE_MODEL_DIR", "WHISPER_MODEL_DIR"):
        override = str(os.getenv(env_key) or "").strip()
        if override:
            return Path(override)

    resource_root = str(os.getenv("JARVIS_RESOURCE_ROOT") or "").strip()
    if resource_root:
        bundled = Path(resource_root) / "models" / "whisper"
        if bundled.is_dir():
            return bundled

    data_root = str(os.getenv("JARVIS_DATA_DIR") or os.getenv("JARVIS_PROJECT_ROOT") or "").strip()
    if data_root:
        return Path(data_root) / "models" / "whisper"

    local_app_data = str(os.getenv("LOCALAPPDATA") or "").strip()
    if local_app_data:
        return Path(local_app_data) / "JarvisOS" / "models" / "whisper"

    return Path.home() / ".cache" / "jarvis" / "whisper"


@dataclass(slots=True)
class VadStepResult:
    is_speech_frame: bool
    rms: float
    zcr: float
    speech_started: bool
    utterance_pcm: np.ndarray | None
    peak_rms: float


@dataclass(slots=True)
class TranscriptionResult:
    text: str
    language: str
    probability: float
    status: str = "ok"  # ok | empty | cancelled | error
    error_code: str | None = None
    error_message: str | None = None


class VoiceActivityDetector:
    """Resilient speech/silence frame classifier with WebRTC-VAD + Energy/ZCR fallback."""

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        frame_ms: int = 30,
        sensitivity: int = 2,
        rms_threshold: float = 650.0,
        min_speech_ms: int = 240,
        end_silence_ms: int = 1140,
        max_utterance_ms: int = 25000,
        webrtcvad_module: Any = webrtcvad,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.frame_ms = int(frame_ms)
        self.frame_samples = int(self.sample_rate * self.frame_ms / 1000)
        self.sensitivity = max(0, min(3, int(sensitivity)))
        self.base_rms_threshold = max(80.0, float(rms_threshold))
        self.min_speech_frames = max(2, int(round(float(min_speech_ms) / self.frame_ms)))
        self.silence_limit_frames = max(6, int(round(float(end_silence_ms) / self.frame_ms)))
        self.max_utterance_frames = max(
            self.min_speech_frames + 10,
            int(round(float(max_utterance_ms) / self.frame_ms)),
        )

        self._vad: Any = None
        if webrtcvad_module is not None:
            try:
                self._vad = webrtcvad_module.Vad(self.sensitivity)
            except Exception as exc:
                logger.warning("Failed initializing webrtcvad, falling back to energy+ZCR VAD: %s", exc)
                self._vad = None

        self.backend = "webrtcvad" if self._vad is not None else "energy_zcr"
        self._preroll: deque[np.ndarray] = deque(maxlen=6)
        self._voiced_frames: list[np.ndarray] = []
        self._onset_frames: list[np.ndarray] = []
        self._speech_active = False
        self._silence_count = 0
        self._speech_count_in_utt = 0
        self._peak_rms = 0.0
        self._noise_floor = max(60.0, self.base_rms_threshold * 0.25)

    def reset(self) -> None:
        self._preroll.clear()
        self._voiced_frames.clear()
        self._onset_frames.clear()
        self._speech_active = False
        self._silence_count = 0
        self._speech_count_in_utt = 0
        self._peak_rms = 0.0

    @property
    def is_capturing(self) -> bool:
        return self._speech_active

    @staticmethod
    def compute_metrics(samples_int16: np.ndarray) -> tuple[float, float]:
        if samples_int16.size == 0:
            return 0.0, 0.0
        arr_f = samples_int16.astype(np.float32)
        rms = float(np.sqrt(np.mean(arr_f * arr_f)))
        if arr_f.size < 2:
            return rms, 0.0
        centered = arr_f - float(np.mean(arr_f))
        signs = centered >= 0.0
        crossings = float(np.count_nonzero(signs[1:] != signs[:-1]))
        zcr = crossings / float(arr_f.size - 1)
        return rms, zcr

    def classify_frame(self, samples_int16: np.ndarray) -> tuple[bool, float, float]:
        """Return (is_speech, rms, zcr) cleanly with or without webrtcvad."""
        rms, zcr = self.compute_metrics(samples_int16)
        adaptive_threshold = max(self.base_rms_threshold, min(self._noise_floor * 2.4, self.base_rms_threshold * 2.2))

        if self._vad is not None:
            raw_bytes = samples_int16.astype(np.int16, copy=False).tobytes()
            vad_hit = False
            try:
                vad_hit = bool(self._vad.is_speech(raw_bytes, self.sample_rate))
            except Exception:
                vad_hit = False
            is_speech = vad_hit and rms >= adaptive_threshold
        else:
            # Energy + speech-band Zero-Crossing-Rate heuristic when webrtcvad is unavailable.
            # Human voiced/unvoiced speech typically spans ~0.018..0.38 ZCR; DC rumble (<0.015)
            # or high-frequency static/clicks (>0.45 unless strong amplitude) are filtered out.
            speech_zcr_ok = (0.015 <= zcr <= 0.42) or (rms >= adaptive_threshold * 2.5 and zcr <= 0.55)
            is_speech = (rms >= adaptive_threshold) and speech_zcr_ok

        if not is_speech and not self._speech_active:
            self._noise_floor = (0.94 * self._noise_floor) + (0.06 * min(rms, self.base_rms_threshold * 1.5))

        return is_speech, rms, zcr

    def process_frame(self, indata: np.ndarray, *, suppressed: bool = False) -> VadStepResult:
        """Process one 30ms int16 mono frame and optionally return completed utterance PCM."""
        samples = np.asarray(indata, dtype=np.int16).reshape(-1)
        if suppressed:
            # Acoustic echo gate active (TTS playing or cooldown tail): drop echo cleanly.
            self.reset()
            rms, zcr = self.compute_metrics(samples)
            return VadStepResult(False, rms, zcr, False, None, 0.0)

        is_speech, rms, zcr = self.classify_frame(samples)
        speech_started = False
        utterance_pcm: np.ndarray | None = None
        utterance_peak = self._peak_rms

        if not self._speech_active:
            self._preroll.append(samples.copy())
            if is_speech:
                self._onset_frames.append(samples.copy())
                self._peak_rms = max(self._peak_rms, rms)
                if len(self._onset_frames) >= self.min_speech_frames:
                    self._speech_active = True
                    speech_started = True
                    self._voiced_frames = list(self._preroll) + list(self._onset_frames)
                    self._onset_frames.clear()
                    self._silence_count = 0
                    self._speech_count_in_utt = len(self._voiced_frames)
            else:
                self._onset_frames.clear()
                self._peak_rms = 0.0
        else:
            self._voiced_frames.append(samples.copy())
            self._peak_rms = max(self._peak_rms, rms)
            if is_speech:
                self._silence_count = 0
                self._speech_count_in_utt += 1
            else:
                self._silence_count += 1

            reached_silence = self._silence_count >= self.silence_limit_frames
            reached_max_len = len(self._voiced_frames) >= self.max_utterance_frames
            if reached_silence or reached_max_len:
                if self._speech_count_in_utt >= self.min_speech_frames and self._voiced_frames:
                    utterance_pcm = np.concatenate(self._voiced_frames).astype(np.int16, copy=False)
                    utterance_peak = self._peak_rms
                self.reset()

        return VadStepResult(
            is_speech_frame=is_speech,
            rms=rms,
            zcr=zcr,
            speech_started=speech_started,
            utterance_pcm=utterance_pcm,
            peak_rms=utterance_peak,
        )


class VoiceService:
    """Thread-safe local speech pipeline (capture, VAD, Whisper STT, TTS & anti-echo)."""

    def __init__(
        self,
        on_speech_start: Callable[[], Any] | None = None,
        on_speech_end: Callable[[], Any] | None = None,
        on_transcribing: Callable[[], Any] | None = None,
        on_transcription: Callable[[str], Any] | None = None,
        on_state_change: Callable[[dict[str, Any]], Any] | None = None,
        on_error: Callable[[str, str], Any] | None = None,
        on_level: Callable[[float], Any] | None = None,
        model_name: str | None = None,
        language: str | None = None,
        mode: str | None = None,
        tts_enabled: bool | None = None,
        tts_engine: LocalTtsEngine | None = None,
    ) -> None:
        self.on_speech_start = on_speech_start
        self.on_speech_end = on_speech_end
        self.on_transcribing = on_transcribing
        self.on_transcription = on_transcription
        self.on_state_change = on_state_change
        self.on_error = on_error
        self.on_level = on_level

        self.model_name = (model_name or os.getenv("VOICE_MODEL") or "tiny").strip() or "tiny"
        self.language = normalize_voice_language(language)
        self.last_detected_language = "pt" if self.language != "en" else "en"
        self.mode = normalize_voice_mode(mode)
        self.tts_enabled = (
            bool(tts_enabled)
            if tts_enabled is not None
            else str(os.getenv("VOICE_TTS_ENABLED", "true")).strip().lower() not in ("0", "false", "no", "off")
        )
        self.device = (os.getenv("WHISPER_DEVICE") or "cpu").strip() or "cpu"
        self.compute_type = (os.getenv("WHISPER_COMPUTE_TYPE") or "int8").strip() or "int8"

        self.sample_rate = 16000
        self.block_duration_ms = 30
        self.block_size = int(self.sample_rate * self.block_duration_ms / 1000)

        self.device_index = self._env_opt_int("VOICE_DEVICE_INDEX")
        self.input_gain = self._env_float("VOICE_GAIN", 1.0, 0.1, 10.0)
        self.default_sensitivity = 2
        self.vad_sensitivity = self._env_int("VOICE_VAD_SENSITIVITY", self.default_sensitivity, 0, 3)
        default_rms = self._env_float("VOICE_INTERRUPT_RMS_THRESHOLD", 650.0, 50.0, 32768.0)
        self.rms_threshold = self._env_float("VOICE_RMS_THRESHOLD", default_rms, 50.0, 32768.0)
        self.min_speech_ms = self._env_int("VOICE_MIN_SPEECH_MS", 240, 60, 3000)
        self.end_silence_ms = self._env_int("VOICE_END_SILENCE_MS", 1140, 300, 4000)
        self.max_utterance_ms = self._env_int("VOICE_MAX_UTTERANCE_MS", 25000, 3000, 60000)
        self.echo_cooldown_sec = self._env_float("VOICE_ECHO_COOLDOWN_MS", 450.0, 0.0, 3000.0) / 1000.0
        self.echo_suppression = str(os.getenv("VOICE_ECHO_SUPPRESSION", "true")).strip().lower() not in (
            "0",
            "false",
            "no",
            "off",
        )

        self.vad_detector = VoiceActivityDetector(
            sample_rate=self.sample_rate,
            frame_ms=self.block_duration_ms,
            sensitivity=self.vad_sensitivity,
            rms_threshold=self.rms_threshold,
            min_speech_ms=self.min_speech_ms,
            end_silence_ms=self.end_silence_ms,
            max_utterance_ms=self.max_utterance_ms,
        )
        # Preserve legacy attribute for callers inspecting `.vad`
        self.vad = self.vad_detector._vad

        self.tts: LocalTtsEngine = tts_engine or LocalTtsEngine(
            default_language=self.language,
            on_speaking_start=self._handle_tts_start,
            on_speaking_end=self._handle_tts_end,
            on_error=self._handle_tts_error,
        )
        if tts_engine is not None:
            self.tts.on_speaking_start = self._handle_tts_start
            self.tts.on_speaking_end = self._handle_tts_end
            self.tts.on_error = self._handle_tts_error

        self.model: Any = None
        self._model_lock = threading.Lock()
        self._lifecycle_lock = threading.RLock()
        self._stream: Any = None
        self._capture_thread: threading.Thread | None = None
        self._transcribe_threads: set[threading.Thread] = set()
        self._stop_event = threading.Event()
        self._utterance_cancel_event = threading.Event()
        self._utterance_gen = 0
        self._awaiting_reply = False
        self._speaking = False
        self._resume_listening_after_tts = False
        self._is_running = False
        self._status = "offline"
        self._last_error_code: str | None = None
        self._last_error: str | None = None
        self._device_name: str = ""
        self._last_emitted_text = ""
        self._last_emitted_at = 0.0
        self._last_level_emit_at = 0.0

    @property
    def is_running(self) -> bool:
        return self._is_running

    @is_running.setter
    def is_running(self, value: bool) -> None:
        self._is_running = bool(value)

    @property
    def status(self) -> str:
        return self._status

    @staticmethod
    def _env_int(name: str, default: int, min_v: int, max_v: int) -> int:
        raw = os.getenv(name)
        if raw is None or not raw.strip():
            return default
        try:
            return max(min_v, min(max_v, int(float(raw))))
        except Exception:
            return default

    @staticmethod
    def _env_float(name: str, default: float, min_v: float, max_v: float) -> float:
        raw = os.getenv(name)
        if raw is None or not raw.strip():
            return default
        try:
            return max(min_v, min(max_v, float(raw)))
        except Exception:
            return default

    @staticmethod
    def _env_opt_int(name: str) -> int | None:
        raw = os.getenv(name)
        if raw is None or not raw.strip():
            return None
        try:
            return int(raw.strip())
        except Exception:
            return None

    def get_status_payload(
        self,
        *,
        status: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "voice_status",
            "status": status or self._status,
            "mode": self.mode,
            "language": self.language,
            "detected_language": self.last_detected_language,
            "model": self.model_name,
            "vad_backend": self.vad_detector.backend,
            "tts_available": bool(self.tts.is_available and self.tts_enabled),
            "tts_backend": self.tts.backend_name,
            "device_name": self._device_name,
            "hands_free": self.mode == "hands_free",
            "speaking": self._speaking,
        }
        if self._last_error_code:
            payload["error_code"] = self._last_error_code
        if self._last_error:
            payload["error"] = self._last_error
        if extra:
            payload.update(extra)
        return payload

    def _emit_status(self, new_status: str, **extra: Any) -> None:
        if new_status in VALID_VOICE_STATES:
            self._status = new_status
        payload = self.get_status_payload(status=new_status, extra=extra)
        if self.on_state_change is not None:
            try:
                self.on_state_change(payload)
                return
            except Exception as exc:
                logger.debug("on_state_change callback failed: %s", exc)
        # Legacy callback fallback when caller didn't attach on_state_change
        if new_status == "capturing" and self.on_speech_start:
            self._safe_call(self.on_speech_start)
        elif new_status == "transcribing" and self.on_transcribing:
            self._safe_call(self.on_transcribing)
        elif new_status in ("idle", "offline") and self.on_speech_end:
            self._safe_call(self.on_speech_end)

    @staticmethod
    def _safe_call(fn: Callable[..., Any], *args: Any) -> None:
        try:
            fn(*args)
        except Exception as exc:
            logger.debug("Voice callback error: %s", exc)

    def _report_error(self, error_code: str, message: str, *, stop_capture: bool = True) -> None:
        self._last_error_code = error_code
        self._last_error = message
        if stop_capture:
            self._is_running = False
            self._awaiting_reply = False
            self._stop_event.set()
        self._emit_status("error", error_code=error_code, error=message)
        if self.on_error:
            self._safe_call(self.on_error, error_code, message)

    def set_language(self, language: str) -> dict[str, Any]:
        self.language = normalize_voice_language(language)
        if self.language in ("pt", "en"):
            self.last_detected_language = self.language
        self.tts.default_language = normalize_tts_language(self.language)
        payload = self.get_status_payload()
        if self.on_state_change is not None:
            self._safe_call(self.on_state_change, payload)
        return payload

    def set_mode(self, mode: str) -> dict[str, Any]:
        self.mode = normalize_voice_mode(mode)
        payload = self.get_status_payload()
        if self.on_state_change is not None:
            self._safe_call(self.on_state_change, payload)
        return payload

    def load_model(self) -> tuple[bool, str | None, str | None]:
        """Load Whisper STT model safely with offline fallback diagnostics."""
        with self._model_lock:
            if self.model is not None:
                return True, None, None
            if WhisperModel is None:
                return (
                    False,
                    "DEPENDENCY_MISSING",
                    "Dependência faster-whisper não instalada neste ambiente.",
                )

            model_dir = resolve_whisper_model_dir()
            model_dir.mkdir(parents=True, exist_ok=True)
            allow_download = str(os.getenv("VOICE_OFFLINE_ONLY", "false")).strip().lower() not in (
                "1",
                "true",
                "yes",
            )
            last_exc: Exception | None = None
            for local_only in ([True, False] if allow_download else [True]):
                try:
                    self.model = WhisperModel(
                        self.model_name,
                        device=self.device,
                        compute_type=self.compute_type,
                        download_root=str(model_dir),
                        local_files_only=local_only,
                    )
                    logger.info(
                        "Whisper model '%s' loaded (local_only=%s, dir=%s).",
                        self.model_name,
                        local_only,
                        model_dir,
                    )
                    return True, None, None
                except Exception as exc:
                    last_exc = exc
                    if local_only and allow_download:
                        continue
            err_detail = str(last_exc) if last_exc else "modelo indisponível"
            return (
                False,
                "MODEL_NOT_FOUND",
                f"Modelo Whisper '{self.model_name}' indisponível localmente ({err_detail}).",
            )

    def _probe_input_device(self) -> tuple[bool, str | None, str | None]:
        if sd is None:
            return False, "DEPENDENCY_MISSING", "Biblioteca sounddevice não disponível."
        try:
            devices = sd.query_devices()
            if self.device_index is not None:
                dev = sd.query_devices(self.device_index, kind="input")
                if int(dev.get("max_input_channels") or 0) <= 0:
                    return (
                        False,
                        "MICROPHONE_UNAVAILABLE",
                        f"O dispositivo configurado ({self.device_index}) não tem canal de microfone.",
                    )
                self._device_name = str(dev.get("name") or f"Device #{self.device_index}")
                return True, None, None

            default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else None
            if default_in is not None and int(default_in) >= 0:
                dev = sd.query_devices(int(default_in))
                if int(dev.get("max_input_channels") or 0) > 0:
                    self._device_name = str(dev.get("name") or "Microfone Padrão")
                    return True, None, None

            for idx, dev in enumerate(devices):
                if int(dev.get("max_input_channels") or 0) > 0:
                    self.device_index = idx
                    self._device_name = str(dev.get("name") or f"Input #{idx}")
                    return True, None, None

            return (
                False,
                "MICROPHONE_UNAVAILABLE",
                "Nenhum microfone físico ativo foi detetado no sistema.",
            )
        except Exception as exc:
            return (
                False,
                "MICROPHONE_UNAVAILABLE",
                f"Microfone indisponível ou bloqueado pelo sistema ({exc}).",
            )

    def _capture_loop(self) -> None:
        """Dedicated capture thread polling sounddevice.InputStream cleanly."""
        if sd is None:
            self._report_error("DEPENDENCY_MISSING", "Biblioteca sounddevice não disponível.")
            return

        stream = None
        try:
            stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=self.block_size,
                device=self.device_index,
            )
            with self._lifecycle_lock:
                self._stream = stream
            stream.start()
        except Exception as exc:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
            with self._lifecycle_lock:
                self._stream = None
            self._report_error(
                "MICROPHONE_UNAVAILABLE",
                f"Não foi possível abrir o microfone ({exc}).",
            )
            return

        try:
            while not self._stop_event.is_set() and self._is_running:
                try:
                    indata, _overflowed = stream.read(self.block_size)
                except Exception as exc:
                    if not self._stop_event.is_set():
                        self._report_error(
                            "MICROPHONE_UNAVAILABLE",
                            f"Falha durante a leitura do microfone ({exc}).",
                        )
                    break

                if self._stop_event.is_set() or not self._is_running:
                    break

                if self.input_gain != 1.0:
                    scaled = np.clip(
                        indata.astype(np.float32) * self.input_gain,
                        -32768.0,
                        32767.0,
                    ).astype(np.int16)
                else:
                    scaled = indata

                suppressed = (
                    self._awaiting_reply
                    or (
                        self.echo_suppression
                        and (self._speaking or self.tts.in_echo_cooldown(self.echo_cooldown_sec))
                    )
                )

                step = self.vad_detector.process_frame(scaled, suppressed=suppressed)

                if step.speech_started and not self._stop_event.is_set():
                    self._utterance_cancel_event.clear()
                    if self.on_speech_start:
                        self._safe_call(self.on_speech_start)
                    self._emit_status("capturing")

                if step.is_speech_frame and not suppressed and self.on_level is not None:
                    now_m = time.monotonic()
                    if (now_m - self._last_level_emit_at) >= 0.14:
                        self._last_level_emit_at = now_m
                        norm_lvl = min(1.0, step.rms / max(1.0, self.rms_threshold * 4.0))
                        self._safe_call(self.on_level, norm_lvl)

                if step.utterance_pcm is not None and not suppressed:
                    my_gen = self._utterance_gen
                    self._spawn_transcription(step.utterance_pcm, my_gen)
        finally:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
            with self._lifecycle_lock:
                if self._stream is stream:
                    self._stream = None

    def _spawn_transcription(self, pcm_int16: np.ndarray, capture_gen: int) -> None:
        if self._stop_event.is_set() or not self._is_running:
            return
        if self.mode == "single":
            # Stop capturing after grabbing the single push-to-talk utterance.
            self._is_running = False
            self._stop_event.set()
        if self.on_transcribing:
            self._safe_call(self.on_transcribing)
        self._emit_status("transcribing")
        cancel_ev = self._utterance_cancel_event

        def _worker() -> None:
            try:
                result = self.transcribe_pcm(
                    pcm_int16,
                    sample_rate=self.sample_rate,
                    language=self.language,
                    expected_gen=capture_gen,
                    cancel_event=cancel_ev,
                )
                self._handle_transcription_result(
                    result,
                    expected_gen=capture_gen,
                    cancel_event=cancel_ev,
                )
            finally:
                with self._lifecycle_lock:
                    self._transcribe_threads.discard(threading.current_thread())

        t = threading.Thread(
            target=_worker,
            name=f"jarvis-whisper-{uuid.uuid4().hex[:6]}",
            daemon=True,
        )
        with self._lifecycle_lock:
            self._transcribe_threads.add(t)
        t.start()

    def transcribe_pcm(
        self,
        pcm: np.ndarray,
        *,
        sample_rate: int = 16000,
        language: str | None = None,
        expected_gen: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> TranscriptionResult:
        """Validate, normalize and run Whisper STT on an in-memory PCM buffer."""
        active_cancel = cancel_event or self._utterance_cancel_event
        if expected_gen is not None and expected_gen != self._utterance_gen:
            return TranscriptionResult("", "pt", 0.0, status="cancelled")
        if active_cancel.is_set():
            return TranscriptionResult("", "pt", 0.0, status="cancelled")

        if pcm is None:
            return TranscriptionResult("", "pt", 0.0, status="empty")
        arr = np.asarray(pcm)
        if arr.size == 0 or arr.ndim > 2:
            return TranscriptionResult("", "pt", 0.0, status="empty")
        if arr.ndim == 2:
            arr = arr.mean(axis=1)

        if np.issubdtype(arr.dtype, np.integer):
            arr_f = arr.astype(np.float32) / 32768.0
        else:
            arr_f = arr.astype(np.float32, copy=False)

        if not np.all(np.isfinite(arr_f)):
            return TranscriptionResult("", "pt", 0.0, status="empty", error_code="INVALID_AUDIO")

        if int(sample_rate) > 0 and int(sample_rate) != 16000:
            x_old = np.linspace(0.0, 1.0, len(arr_f))
            x_new = np.linspace(0.0, 1.0, max(1, int(len(arr_f) * 16000 / int(sample_rate))))
            arr_f = np.interp(x_new, x_old, arr_f).astype(np.float32)

        # Reject sub-150ms bursts or pure digital silence before hitting Whisper
        if len(arr_f) < 2400:
            return TranscriptionResult("", "pt", 0.0, status="empty")
        rms_norm = float(np.sqrt(np.mean(arr_f * arr_f)))
        if rms_norm < 0.004:
            return TranscriptionResult("", "pt", 0.0, status="empty")

        ok_model, err_code, err_msg = self.load_model()
        if not ok_model or self.model is None:
            return TranscriptionResult(
                "",
                "pt",
                0.0,
                status="error",
                error_code=err_code or "MODEL_NOT_FOUND",
                error_message=err_msg or "Modelo Whisper indisponível.",
            )

        if expected_gen is not None and expected_gen != self._utterance_gen:
            return TranscriptionResult("", "pt", 0.0, status="cancelled")
        if active_cancel.is_set():
            return TranscriptionResult("", "pt", 0.0, status="cancelled")

        req_lang = normalize_voice_language(language or self.language)
        whisper_lang = None if req_lang == "auto" else req_lang

        try:
            segments, info = self.model.transcribe(
                arr_f,
                language=whisper_lang,
                beam_size=1,
                vad_filter=False,
                condition_on_previous_text=False,
            )
            seg_list = []
            no_speech_probs = []
            for seg in segments:
                if (expected_gen is not None and expected_gen != self._utterance_gen) or active_cancel.is_set():
                    return TranscriptionResult("", "pt", 0.0, status="cancelled")
                nsp = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
                alp = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
                if nsp > 0.78 and alp < -1.1:
                    continue
                txt_piece = str(getattr(seg, "text", "") or "").strip()
                if txt_piece:
                    seg_list.append(txt_piece)
                    no_speech_probs.append(nsp)

            if (expected_gen is not None and expected_gen != self._utterance_gen) or active_cancel.is_set():
                return TranscriptionResult("", "pt", 0.0, status="cancelled")

            raw_text = " ".join(seg_list).strip()
            cleaned = normalize_voice_prompt(raw_text).strip()
            if not cleaned or cleaned.lower() in _WHISPER_HALLUCINATIONS:
                return TranscriptionResult("", "pt", 0.0, status="empty")

            detected = str(getattr(info, "language", "") or whisper_lang or self.last_detected_language).lower()
            if detected.startswith("pt"):
                detected = "pt"
            elif detected.startswith("en"):
                detected = "en"
            else:
                detected = "pt" if req_lang != "en" else "en"
            prob = float(getattr(info, "language_probability", 0.9) or 0.9)
            return TranscriptionResult(cleaned, detected, prob, status="ok")
        except Exception as exc:
            return TranscriptionResult(
                "",
                "pt",
                0.0,
                status="error",
                error_code="TRANSCRIPTION_FAILED",
                error_message=f"Falha ao transcrever áudio: {exc}",
            )

    def _handle_transcription_result(
        self,
        result: TranscriptionResult,
        *,
        expected_gen: int,
        cancel_event: threading.Event | None = None,
    ) -> None:
        active_cancel = cancel_event or self._utterance_cancel_event
        if expected_gen != self._utterance_gen or active_cancel.is_set():
            self._emit_after_cancel()
            return

        if result.status == "error":
            self._report_error(
                result.error_code or "TRANSCRIPTION_FAILED",
                result.error_message or "Falha na transcrição Whisper.",
                stop_capture=(self.mode == "single"),
            )
            if self.mode == "hands_free" and self._is_running:
                # Keep Hands-Free responsive unless dependency/model completely missing
                if result.error_code in ("TRANSCRIPTION_FAILED",):
                    self._emit_status("listening")
            return

        if result.status in ("empty", "cancelled") or not result.text:
            if self.on_speech_end:
                self._safe_call(self.on_speech_end)
            if self.mode == "hands_free" and self._is_running:
                self._emit_status("listening")
            else:
                self._is_running = False
                self._emit_status("offline")
            return

        now_m = time.monotonic()
        if result.text.lower() == self._last_emitted_text.lower() and (now_m - self._last_emitted_at) < 2.2:
            # Anti-duplicate utterance guard
            if self.mode == "hands_free" and self._is_running:
                self._emit_status("listening")
            else:
                self._emit_status("offline")
            return

        self._last_emitted_text = result.text
        self._last_emitted_at = now_m
        self.last_detected_language = result.language

        if self.mode == "hands_free" and self._is_running:
            self._awaiting_reply = True

        self._emit_status(
            "transcribed",
            text=result.text,
            detected_language=result.language,
            auto_send=True,
        )
        if self.on_transcription is not None:
            self._safe_call(self.on_transcription, result.text)

        if self.mode == "hands_free" and self._is_running:
            self._emit_status("thinking", text=result.text, detected_language=result.language)
        else:
            self._is_running = False
            self._emit_status("offline")

    def _emit_after_cancel(self) -> None:
        if self.mode == "hands_free" and self._is_running and not self._stop_event.is_set():
            self._emit_status("listening")
        else:
            self._emit_status("offline")

    def _handle_tts_start(self, text: str, language: str) -> None:
        self._speaking = True
        self._awaiting_reply = False
        self.vad_detector.reset()
        self._emit_status("speaking", text=text, detected_language=language, speaking=True)

    def _handle_tts_end(self, interrupted: bool) -> None:
        self._speaking = False
        resume = self._resume_listening_after_tts and self.mode == "hands_free" and self._is_running
        self._resume_listening_after_tts = False
        if resume and not self._stop_event.is_set():
            self._emit_status("listening", speaking=False, interrupted=interrupted)
        elif self._is_running and self.mode == "hands_free" and not self._stop_event.is_set():
            self._emit_status("listening", speaking=False, interrupted=interrupted)
        else:
            self._emit_status("offline", speaking=False, interrupted=interrupted)

    def _handle_tts_error(self, message: str) -> None:
        self._speaking = False
        self._awaiting_reply = False
        logger.warning("Local TTS failed: %s", message)
        if self.mode == "hands_free" and self._is_running and not self._stop_event.is_set():
            self._emit_status("listening", speaking=False)
        else:
            self._emit_status("offline", speaking=False)

    def speak(
        self,
        text: str,
        *,
        language: str | None = None,
        resume_listening: bool = True,
        blocking: bool = False,
    ) -> str | None:
        """Speak assistant reply through LocalTtsEngine with anti-echo gating."""
        self._awaiting_reply = False
        if not self.tts_enabled or not self.tts.is_available:
            if resume_listening and self.mode == "hands_free" and self._is_running:
                self._emit_status("listening", speaking=False)
            return None
        self._resume_listening_after_tts = bool(resume_listening)
        target_lang = normalize_tts_language(language or self.language)
        if target_lang == "auto":
            target_lang = self.last_detected_language
        return self.tts.speak(text, language=target_lang, blocking=blocking)

    def stop_speaking(self) -> bool:
        """Interrupt active TTS audio playback immediately."""
        was_speaking = self.tts.interrupt(wait=False)
        self._speaking = False
        self._awaiting_reply = False
        if self.mode == "hands_free" and self._is_running and not self._stop_event.is_set():
            self._emit_status("listening", speaking=False, interrupted=True)
        else:
            self._emit_status("offline", speaking=False, interrupted=True)
        return was_speaking

    def resume_listening(self) -> None:
        """Clear waiting-for-reply lock and return Hands-Free to listening."""
        self._awaiting_reply = False
        self.vad_detector.reset()
        if self.mode == "hands_free" and self._is_running and not self._stop_event.is_set():
            self._emit_status("listening")
        elif not self._is_running:
            self._emit_status("offline")

    def cancel_current(self) -> None:
        """Cancel current capture, in-flight transcription, or active TTS without crashing."""
        self._utterance_gen += 1
        self._utterance_cancel_event.set()
        self._utterance_cancel_event = threading.Event()
        self._awaiting_reply = False
        self.vad_detector.reset()
        if self.tts.is_speaking:
            self.tts.interrupt(wait=False)
            self._speaking = False
        if self.mode == "single":
            self.stop()
            return
        self._emit_after_cancel()

    def start(self, *, mode: str | None = None, language: str | None = None) -> bool:
        """Start voice capture thread cleanly with upfront model & mic validation."""
        with self._lifecycle_lock:
            if mode is not None:
                self.mode = normalize_voice_mode(mode)
            if language is not None:
                self.set_language(language)

            if self._is_running and self._capture_thread and self._capture_thread.is_alive():
                self._awaiting_reply = False
                self._emit_status("listening")
                return True

            self._last_error_code = None
            self._last_error = None
            self._utterance_cancel_event.clear()
            self._stop_event.clear()
            self._awaiting_reply = False
            self.vad_detector.reset()

            self._emit_status("preparing")

            ok_mic, mic_code, mic_msg = self._probe_input_device()
            if not ok_mic:
                self._report_error(mic_code or "MICROPHONE_UNAVAILABLE", mic_msg or "Microfone indisponível.")
                return False

            ok_model, model_code, model_msg = self.load_model()
            if not ok_model:
                self._report_error(model_code or "MODEL_NOT_FOUND", model_msg or "Modelo Whisper indisponível.")
                return False

            self._is_running = True
            self._capture_thread = threading.Thread(
                target=self._capture_loop,
                name="jarvis-voice-capture",
                daemon=True,
            )
            self._capture_thread.start()
            self._emit_status("listening")
            return True

    def stop(self) -> None:
        """Stop microphone stream, cancel pending transcription/TTS, and join threads cleanly."""
        with self._lifecycle_lock:
            self._utterance_gen += 1
            self._utterance_cancel_event.set()
            self._utterance_cancel_event = threading.Event()
            self._stop_event.set()
            self._is_running = False
            self._awaiting_reply = False
            self._resume_listening_after_tts = False
            stream = self._stream
            cap_thread = self._capture_thread
            self._capture_thread = None
            trans_threads = list(self._transcribe_threads)

        self.tts.interrupt(wait=False)
        self._speaking = False

        # Wait briefly so _capture_loop exits its 30ms read() and closes the PortAudio
        # stream on the owning thread, avoiding concurrent C-level close races on Windows.
        if cap_thread is not None and cap_thread.is_alive() and cap_thread is not threading.current_thread():
            cap_thread.join(timeout=0.6)
            if cap_thread.is_alive() and stream is not None:
                try:
                    stream.abort()
                except Exception:
                    pass
                cap_thread.join(timeout=1.5)
        elif stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
            with self._lifecycle_lock:
                if self._stream is stream:
                    self._stream = None

        for t in trans_threads:
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=1.5)

        self.vad_detector.reset()
        self._emit_status("offline")

    def close(self) -> None:
        self.stop()
        self.tts.close()

    def toggle(self, active: bool, *, mode: str | None = None, language: str | None = None) -> bool:
        if active:
            return self.start(mode=mode, language=language)
        self.stop()
        return False
