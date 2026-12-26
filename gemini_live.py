from __future__ import annotations

import asyncio
import base64
from collections import deque
from dataclasses import dataclass
import inspect
import json
import os
import threading
import time
from typing import Any, Callable

import numpy as np
import websockets

try:
    import sounddevice as sd
except ImportError:
    sd = None

try:
    import webrtcvad
except ImportError:
    webrtcvad = None

DEFAULT_GEMINI_LIVE_MODEL = "models/gemini-3.1-flash-live-preview"
DEFAULT_WS_BASE_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)

VALID_GEMINI_LIVE_STATES = frozenset(
    {
        "offline",
        "preparing",
        "connecting",
        "listening",
        "speaking",
        "thinking",
        "idle",
        "error",
    }
)


def normalize_live_mode(mode: str | None) -> str:
    raw = str(mode or os.getenv("VOICE_CAPTURE_MODE") or "hands_free").strip().lower()
    if raw in {"single", "normal", "ptt", "push_to_talk", "manual"}:
        return "single"
    return "hands_free"


def normalize_live_language(language: str | None) -> str:
    raw = str(language or os.getenv("VOICE_LANGUAGE") or "auto").strip().lower()
    if raw in {"", "auto", "detect"}:
        return "auto"
    if raw.startswith("pt"):
        return "pt"
    if raw.startswith("en"):
        return "en"
    return "auto"


def _compute_rms(audio_frame: np.ndarray) -> float:
    if audio_frame.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(audio_frame.astype(np.float32) ** 2)))


def _compute_zcr(audio_frame: np.ndarray) -> float:
    if audio_frame.size < 2:
        return 0.0
    signs = np.signbit(audio_frame)
    crossings = np.count_nonzero(signs[1:] != signs[:-1])
    return float(crossings) / float(audio_frame.size - 1)


@dataclass(slots=True)
class RecentTurn:
    role: str
    text: str


class GeminiLiveService:
    """Conversational real-time Gemini Live API client (audio duplex + native transcriptions)."""

    @staticmethod
    def _env_int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
        value = os.getenv(name)
        if value is None or value.strip() == "":
            return default
        try:
            parsed = int(value)
        except ValueError:
            return default
        if minimum is not None:
            parsed = max(minimum, parsed)
        if maximum is not None:
            parsed = min(maximum, parsed)
        return parsed

    @staticmethod
    def _env_float(
        name: str,
        default: float,
        minimum: float | None = None,
        maximum: float | None = None,
    ) -> float:
        value = os.getenv(name)
        if value is None or value.strip() == "":
            return default
        try:
            parsed = float(value)
        except ValueError:
            return default
        if minimum is not None:
            parsed = max(minimum, parsed)
        if maximum is not None:
            parsed = min(maximum, parsed)
        return parsed

    @staticmethod
    def _env_bool(name: str, default: bool = False) -> bool:
        value = os.getenv(name)
        if value is None or value.strip() == "":
            return default
        return value.strip().lower() in {"1", "true", "yes", "on"}

    @staticmethod
    def _env_csv(name: str) -> set[str]:
        value = os.getenv(name, "")
        return {item.strip() for item in value.split(",") if item.strip()}

    VOICE_CONTROL_TOOLS = {
        "voice_prepare_directive",
        "voice_confirm_directive",
        "voice_cancel_directive",
    }

    # Safe read-only observation tools preserved for Phase 1; expanded Action Bus/Hub belongs to Phase 4.
    VOICE_READ_ONLY_TOOLS = {
        "list_active_windows",
        "capture_screen",
        "list_directory",
        "read_file",
        "obsidian_list_notes",
        "obsidian_read_note",
        "obsidian_search_notes",
        "firecrawl_scrape_url",
        "browserbase_load_page",
        "youtube_get_transcript",
    }

    def __init__(
        self,
        api_key: str = "",
        voice_name: str = "Puck",
        on_state_change: Callable[[str], None] | None = None,
        on_message: Callable[[str], None] | None = None,
        on_voice_directive: Callable[[str], None] | None = None,
        on_voice_confirm: Callable[[str], None] | None = None,
        on_voice_cancel: Callable[[str], None] | None = None,
        *,
        on_status_change: Callable[[dict[str, Any]], None] | None = None,
        on_transcript: Callable[[dict[str, Any]], None] | None = None,
        on_system_event: Callable[[dict[str, Any]], None] | None = None,
        mode: str | None = None,
        language: str | None = None,
        model_name: str | None = None,
        websocket_connect: Any | None = None,
        audio_driver: Any | None = None,
        tool_hub: Any | None = None,
    ) -> None:
        self.api_key = str(api_key or "").strip()
        self.voice_name = (voice_name or os.getenv("GEMINI_LIVE_VOICE") or "Puck").strip() or "Puck"
        self.model_name = (model_name or os.getenv("GEMINI_LIVE_MODEL") or DEFAULT_GEMINI_LIVE_MODEL).strip()
        self.mode = normalize_live_mode(mode)
        self.language = normalize_live_language(language)

        self.on_state_change = on_state_change
        self.on_status_change = on_status_change
        self.on_message = on_message
        self.on_transcript = on_transcript
        self.on_system_event = on_system_event
        self.on_voice_directive = on_voice_directive
        self.on_voice_confirm = on_voice_confirm
        self.on_voice_cancel = on_voice_cancel

        self._websocket_connect = websocket_connect or websockets.connect
        self._audio_driver_override = audio_driver

        self.ws: Any = None
        self.is_running = False
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.send_queue: asyncio.Queue[str | None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._runner_task: asyncio.Task[Any] | None = None
        self._lifecycle_lock = threading.RLock()
        self._session_seq = 0
        self._runner_active = False

        # Audio pipeline (20 ms frames @ 16 kHz input, 24 kHz mono int16 output)
        self.input_sample_rate = 16000
        self.output_sample_rate = 24000
        self.interval_size = self._env_int("VOICE_INTERVAL_MS", 20, 10, 30)
        self.input_block_size = int(self.input_sample_rate * self.interval_size / 1000)

        device_env = (os.getenv("VOICE_DEVICE_INDEX") or "").strip()
        self.device_index: int | None = None
        if device_env:
            try:
                self.device_index = int(device_env)
            except ValueError:
                self.device_index = None
        self._device_name = "Microfone Padrão"
        self.capture_backend = "sounddevice"

        # Barge-in, echo mitigation & idle ambient noise gate parameters
        self.vad_sensitivity = self._env_int("VOICE_VAD_SENSITIVITY", 2, 0, 3)
        self.vad = webrtcvad.Vad(self.vad_sensitivity) if webrtcvad is not None else None
        self.enable_interruption = self._env_bool("VOICE_INTERRUPTION", True)
        self.echo_suppression = self._env_bool("VOICE_ECHO_SUPPRESSION", True)
        self.echo_cooldown_ms = self._env_int("VOICE_ECHO_COOLDOWN_MS", 450, 0, 3000)
        self.interrupt_min_speech_ms = self._env_int("VOICE_INTERRUPT_MIN_SPEECH_MS", 360, 0, 5000)
        self.interrupt_cooldown_ms = self._env_int("VOICE_INTERRUPT_COOLDOWN_MS", 900, 0, 10000)
        self.interrupt_rms_threshold = self._env_float("VOICE_INTERRUPT_RMS_THRESHOLD", 900.0, 0.0, 32768.0)

        noise_gate_env = os.getenv("VOICE_NOISE_GATE_ENABLED")
        self._noise_gate_env_override: bool | None = (
            None
            if noise_gate_env is None or noise_gate_env.strip() == ""
            else self._env_bool("VOICE_NOISE_GATE_ENABLED", True)
        )
        self.noise_gate_enabled = (
            self._noise_gate_env_override
            if self._noise_gate_env_override is not None
            else (self.mode == "hands_free")
        )
        self.noise_gate_rms_threshold = self._env_float(
            "VOICE_NOISE_GATE_RMS_THRESHOLD", 220.0, 0.0, 32768.0
        )
        self.speech_hangover_ms = self._env_float(
            "VOICE_SPEECH_HANGOVER_MS", 450.0, 0.0, 5000.0
        )
        self.vad_backend_label = (
            "webrtcvad+gemini_server_vad" if self.vad is not None else "energy_zcr+gemini_server_vad"
        )

        self.interrupt_speech_ms = 0.0
        self.interrupt_last_at = 0.0
        self._preroll_frames = deque(maxlen=max(4, int(240 / max(10, self.interval_size))))
        self._idle_preroll_frames = deque(maxlen=max(3, int(160 / max(10, self.interval_size))))
        self._idle_hangover_remaining_ms = 0.0

        # Speaker output ring buffer & edge-triggered playback state
        self.speaker_buffer = bytearray()
        self.speaker_lock = threading.Lock()
        self._playback_active = False
        self._last_playback_end_mono = 0.0
        self._discard_turn_audio = False

        self.mic_stream: Any = None
        self.speaker_stream: Any = None

        # Session & Live API state
        self.status = "offline"
        self._last_error_code: str | None = None
        self._last_error: str | None = None
        self._state_lock = threading.Lock()

        self._setup_complete = False
        self._setup_event: asyncio.Event | None = None
        self._turn_in_progress = False
        self._single_turn_completed = False
        self._reconnect_requested = False
        self._reconnect_keep_handle = True
        self._reconnect_reason = ""

        # Resumption & recent context recovery
        self._resumption_handle: str | None = None
        self._resumption_resumable = False
        self._attempted_resumption = False
        self._last_resumption_at: float | None = None
        self._recent_turns: deque[RecentTurn] = deque(maxlen=12)

        # Transcript accumulators per turn
        self._user_transcript_parts: list[str] = []
        self._assistant_transcript_parts: list[str] = []
        self._fallback_text_parts: list[str] = []

        # Tracked async tasks & deferred timers (zero orphan leaks on shutdown)
        self.is_processing = False
        self.active_tasks: set[asyncio.Task[Any]] = set()
        self._inflight_tool_tasks: dict[str, asyncio.Task[Any]] = {}
        self.active_tool_count = 0
        self._pending_timers: set[threading.Timer] = set()
        self._pending_initial_prompts: deque[str] = deque(maxlen=8)

        # Tool exposure policy preserved for Phase 1 & expanded to GeminiToolHub (Phase 4)
        self.allow_tools = self._env_bool("VOICE_ALLOW_TOOLS", False)
        self.allow_read_only_tools = self._env_bool("VOICE_ALLOW_READONLY_TOOLS", True)
        self.allow_tool_hub = self._env_bool("VOICE_ENABLE_TOOL_HUB", True)
        self.allowed_tools = self._env_csv("VOICE_ALLOWED_TOOLS")
        self.voice_confirmation_mode = self._env_bool("VOICE_CONFIRMATION_MODE", True)
        if tool_hub is not None:
            self.tool_hub = tool_hub
        else:
            from services.gemini_tool_hub import GeminiToolHub

            self.tool_hub = GeminiToolHub(caller_role="voice")

    def _audio_driver(self) -> Any:
        return self._audio_driver_override if self._audio_driver_override is not None else sd

    @property
    def is_speaking(self) -> bool:
        with self.speaker_lock:
            return self._playback_active or len(self.speaker_buffer) > 0

    def get_status_payload(self, *, status: str | None = None, **extra: Any) -> dict[str, Any]:
        with self._state_lock:
            resolved_status = status or self.status or "offline"
            err_code = extra.pop("error_code", self._last_error_code if resolved_status == "error" else None)
            err_msg = extra.pop("error", self._last_error if resolved_status == "error" else None)
        payload: dict[str, Any] = {
            "type": "voice_status",
            "status": resolved_status,
            "engine": "gemini_live",
            "mode": self.mode,
            "language": self.language,
            "model": self.model_name,
            "vad_backend": self.vad_backend_label,
            "capture_backend": self.capture_backend,
            "tts_available": False,
            "tts_backend": "gemini_live_native",
            "device_name": self._device_name,
            "speaking": self.is_speaking,
            "hands_free": self.mode == "hands_free",
            "session_resumable": bool(self._resumption_handle and self._resumption_resumable),
        }
        if err_code:
            payload["error_code"] = str(err_code)
        if err_msg:
            payload["error"] = str(err_msg)
        for k, v in extra.items():
            if v is not None:
                payload[k] = v
        return payload

    def _safe_call(self, fn: Callable[..., Any] | None, *args: Any) -> None:
        if fn is None:
            return
        try:
            fn(*args)
        except Exception as exc:
            print(f"GeminiLive callback error: {exc}")

    def _emit_state(
        self,
        new_status: str,
        *,
        force: bool = False,
        error_code: str | None = None,
        error: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        clean = str(new_status or "offline").strip().lower()
        if clean not in VALID_GEMINI_LIVE_STATES:
            clean = "idle"
        with self._state_lock:
            changed = force or clean != self.status or bool(extra)
            self.status = clean
            if clean == "error":
                self._last_error_code = error_code or "GEMINI_LIVE_ERROR"
                self._last_error = error or "Erro na sessão Gemini Live."
            elif clean in {"listening", "connecting", "preparing", "offline"}:
                self._last_error_code = None
                self._last_error = None
        payload = self.get_status_payload(status=clean, error_code=error_code, error=error, **extra)
        if changed:
            self._safe_call(self.on_status_change, payload)
            self._safe_call(self.on_state_change, clean)
        return payload

    def _emit_system_notice(self, content: str, *, level: str = "info") -> None:
        if self.on_system_event is not None:
            self._safe_call(
                self.on_system_event,
                {"type": "system", "content": content, "engine": "gemini_live", "level": level},
            )

    def _schedule_timer(self, delay_s: float, fn: Callable[[], None]) -> None:
        holder: list[threading.Timer] = []

        def _wrapped() -> None:
            timer = holder[0] if holder else None
            if timer is not None:
                self._pending_timers.discard(timer)
            fn()

        timer = threading.Timer(max(0.001, delay_s), _wrapped)
        timer.daemon = True
        holder.append(timer)
        self._pending_timers.add(timer)
        timer.start()

    def _cancel_pending_timers(self) -> None:
        for timer in list(self._pending_timers):
            try:
                timer.cancel()
            except Exception:
                pass
            self._pending_timers.discard(timer)

    def _enqueue_ws_payload(self, payload_obj: dict[str, Any]) -> bool:
        loop = self.loop
        q = self.send_queue
        if loop is None or loop.is_closed() or q is None:
            return False
        encoded = json.dumps(payload_obj)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            try:
                q.put_nowait(encoded)
                return True
            except Exception:
                return False
        try:
            loop.call_soon_threadsafe(q.put_nowait, encoded)
            return True
        except RuntimeError:
            return False

    def _schedule_sync_playback_state(self) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._sync_audio_playback_state)
        except RuntimeError:
            pass

    def _sync_audio_playback_state(self) -> None:
        if not self.is_running:
            return
        with self.speaker_lock:
            active_now = self._playback_active or len(self.speaker_buffer) > 0
        if not active_now:
            if self.mode == "single" and self._single_turn_completed:
                self._request_clean_single_turn_stop()
                return
            if self._setup_complete and not self._turn_in_progress and self.status == "speaking":
                self._emit_state("listening")

    def _request_clean_single_turn_stop(self) -> None:
        # Run stop on a short background worker if invoked inside the event loop thread.
        if self.thread is not None and threading.current_thread() is self.thread:
            self.is_running = False
            self._enqueue_shutdown_sentinel()
        else:
            self.stop()

    def _enqueue_shutdown_sentinel(self) -> None:
        loop = self.loop
        q = self.send_queue
        if loop is None or loop.is_closed():
            return

        def _signal_stop() -> None:
            if self._stop_event is not None:
                self._stop_event.set()
            if q is not None:
                try:
                    q.put_nowait(None)
                except Exception:
                    pass
            if self.ws is None and self._runner_task is not None and not self._runner_task.done():
                self._runner_task.cancel()

        try:
            loop.call_soon_threadsafe(_signal_stop)
        except RuntimeError:
            pass

    # ── Playback & Capture Callbacks (PortAudio threads: NO IPC I/O inside!) ─

    def play_audio_chunk(self, chunk_bytes: bytes) -> None:
        if not chunk_bytes or self._discard_turn_audio:
            return
        became_active = False
        with self.speaker_lock:
            if not self._playback_active and len(self.speaker_buffer) == 0:
                became_active = True
            self.speaker_buffer.extend(chunk_bytes)
            self._playback_active = True
        if became_active and self.is_running:
            self._emit_state("speaking")

    def stop_speaking(self, *, emit: bool = True, suppress_turn_audio: bool | None = None) -> bool:
        should_suppress = self._turn_in_progress if suppress_turn_audio is None else bool(suppress_turn_audio)
        if should_suppress:
            self._discard_turn_audio = True
        elif suppress_turn_audio is False:
            self._discard_turn_audio = False
        with self.speaker_lock:
            was_active = self._playback_active or len(self.speaker_buffer) > 0
            self.speaker_buffer.clear()
            self._playback_active = False
            self._last_playback_end_mono = time.monotonic()
        if emit:
            if self.is_running and self._setup_complete:
                self._emit_state("listening")
            elif self.status == "speaking":
                self._emit_state("idle" if self.is_running else "offline")
        return was_active

    def speaker_callback(self, outdata: Any, frames: int, _time_info: Any, _status: Any) -> None:
        bytes_to_fill = frames * 2
        drained_now = False
        with self.speaker_lock:
            buf_len = len(self.speaker_buffer)
            if buf_len >= bytes_to_fill:
                outdata[:] = np.frombuffer(self.speaker_buffer[:bytes_to_fill], dtype=np.int16).reshape(-1, 1)
                del self.speaker_buffer[:bytes_to_fill]
                self._playback_active = True
            elif buf_len > 0:
                outdata_bytes = bytearray(bytes_to_fill)
                outdata_bytes[:buf_len] = self.speaker_buffer
                outdata[:] = np.frombuffer(outdata_bytes, dtype=np.int16).reshape(-1, 1)
                self.speaker_buffer.clear()
                self._playback_active = False
                self._last_playback_end_mono = time.monotonic()
                drained_now = True
            else:
                outdata.fill(0)
                if self._playback_active:
                    self._playback_active = False
                    self._last_playback_end_mono = time.monotonic()
                    drained_now = True
        if drained_now:
            self._schedule_sync_playback_state()

    def _detect_vad_speech(self, audio_frame: np.ndarray, raw_bytes: bytes) -> bool:
        try:
            if self.vad is not None and len(raw_bytes) in (320, 640, 960):
                return bool(self.vad.is_speech(raw_bytes, self.input_sample_rate))
            zcr = _compute_zcr(audio_frame)
            return 0.02 <= zcr <= 0.45
        except Exception:
            return True

    def _classify_mic_speech(self, audio_frame: np.ndarray, raw_bytes: bytes) -> tuple[bool, float]:
        rms = _compute_rms(audio_frame)
        vad_hit = self._detect_vad_speech(audio_frame, raw_bytes)
        return (vad_hit and rms >= self.interrupt_rms_threshold), rms

    def mic_callback(self, indata: Any, frames: int, _time_info: Any, _status: Any) -> None:
        if not self.is_running or self.ws is None or not self._setup_complete:
            return

        gain = self._env_float("VOICE_GAIN", 1.0, 0.0, 10.0)
        if gain != 1.0:
            audio_frame = np.clip(indata.astype(np.float32) * gain, -32768, 32767).astype(np.int16)
        else:
            audio_frame = indata
        raw_bytes = audio_frame.tobytes()

        rms = _compute_rms(audio_frame)
        vad_hit = self._detect_vad_speech(audio_frame, raw_bytes)
        is_speech = vad_hit and rms >= self.interrupt_rms_threshold
        frame_ms = (frames / self.input_sample_rate) * 1000.0 if self.input_sample_rate else float(self.interval_size)
        if is_speech:
            self.interrupt_speech_ms += frame_ms
        else:
            self.interrupt_speech_ms = 0.0

        now = time.monotonic()
        with self.speaker_lock:
            speaker_busy = self._playback_active or len(self.speaker_buffer) > 0
            last_end = self._last_playback_end_mono
        in_echo_window = speaker_busy or (
            last_end > 0.0 and ((now - last_end) * 1000.0) < self.echo_cooldown_ms
        )

        frames_to_send: list[bytes] = []
        if in_echo_window:
            self._idle_preroll_frames.clear()
            self._idle_hangover_remaining_ms = 0.0
            self._preroll_frames.append(raw_bytes)
            interruption_ready = (
                self.enable_interruption
                and not self.is_processing
                and not self.active_tasks
                and self.active_tool_count == 0
                and self.interrupt_speech_ms >= self.interrupt_min_speech_ms
                and ((now - self.interrupt_last_at) * 1000.0) >= self.interrupt_cooldown_ms
            )
            if interruption_ready and is_speech:
                print(f"GeminiLive: Local barge-in triggered (rms={rms:.0f}, speech_ms={self.interrupt_speech_ms:.0f}).")
                self.interrupt_last_at = now
                self.interrupt_speech_ms = 0.0
                self.stop_speaking(emit=False, suppress_turn_audio=self._turn_in_progress)
                self._schedule_barge_in_state()
                self._idle_hangover_remaining_ms = self.speech_hangover_ms
                frames_to_send.extend(self._preroll_frames)
                self._preroll_frames.clear()
            elif not self.echo_suppression:
                # Full-duplex mode (headsets): stream directly even while speaker plays.
                frames_to_send.append(raw_bytes)
            # When echo_suppression=True and speaker echo window is active without genuine barge-in,
            # suppress echoed tail frames to avoid Gemini server VAD self-interruption.
        else:
            self._preroll_frames.clear()
            if not self.noise_gate_enabled:
                self._idle_preroll_frames.clear()
                self._idle_hangover_remaining_ms = 0.0
                frames_to_send.append(raw_bytes)
            else:
                is_idle_speech = vad_hit and rms >= self.noise_gate_rms_threshold
                if is_idle_speech:
                    if self._idle_hangover_remaining_ms <= 0.0 and self._idle_preroll_frames:
                        frames_to_send.extend(self._idle_preroll_frames)
                        self._idle_preroll_frames.clear()
                    self._idle_hangover_remaining_ms = self.speech_hangover_ms
                    frames_to_send.append(raw_bytes)
                elif self._idle_hangover_remaining_ms > 0.0:
                    frames_to_send.append(raw_bytes)
                    self._idle_hangover_remaining_ms = max(
                        0.0, self._idle_hangover_remaining_ms - frame_ms
                    )
                else:
                    self._idle_preroll_frames.append(raw_bytes)

        for pcm_chunk in frames_to_send:
            base64_audio = base64.b64encode(pcm_chunk).decode("ascii")
            self._enqueue_ws_payload(
                {
                    "realtimeInput": {
                        "audio": {
                            "mimeType": f"audio/pcm;rate={self.input_sample_rate}",
                            "data": base64_audio,
                        }
                    }
                }
            )

    def _schedule_barge_in_state(self) -> None:
        loop = self.loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(
                    lambda: self._emit_state("listening", force=True, interrupted=True, speaking=False)
                )
            except RuntimeError:
                pass

    # ── Transcript Accumulation & Chat Propagation ──────────────────────────

    @staticmethod
    def _merge_transcript_parts(parts: list[str]) -> str:
        combined = "".join(parts).strip()
        return combined

    def _flush_user_transcript(self) -> None:
        if not self._user_transcript_parts:
            return
        text = self._merge_transcript_parts(self._user_transcript_parts)
        self._user_transcript_parts.clear()
        if not text:
            return
        self._recent_turns.append(RecentTurn(role="user", text=text))
        if self.on_transcript is not None:
            self._safe_call(
                self.on_transcript,
                {
                    "role": "user",
                    "sender": "UTILIZADOR",
                    "text": text,
                    "engine": "gemini_live",
                    "final": True,
                },
            )

    def _flush_assistant_transcript(self) -> None:
        parts = self._assistant_transcript_parts or self._fallback_text_parts
        text = self._merge_transcript_parts(parts)
        self._assistant_transcript_parts.clear()
        self._fallback_text_parts.clear()
        if not text:
            return
        self._recent_turns.append(RecentTurn(role="assistant", text=text))
        if self.on_transcript is not None:
            self._safe_call(
                self.on_transcript,
                {
                    "role": "assistant",
                    "sender": "JARVIS",
                    "text": text,
                    "engine": "gemini_live",
                    "final": True,
                },
            )
        if self.on_message is not None:
            self._safe_call(self.on_message, text)

    # ── WebSocket Sender & Handler ──────────────────────────────────────────

    async def send_ws(self, payload_str: str) -> None:
        if self.ws is not None and self.is_running:
            try:
                await self.ws.send(payload_str)
            except Exception as exc:
                print(f"GeminiLive error sending message: {exc}")

    def is_voice_control_tool(self, name: str) -> bool:
        return self.voice_confirmation_mode and name in self.VOICE_CONTROL_TOOLS

    async def execute_voice_control_tool(self, name: str, args: dict[str, Any]) -> str:
        from workers.common.action_bus import ActionResult, ActionState

        async def _invoke_callback(
            cb: Callable[[str], Any] | None,
            arg_value: str,
            action_name: str,
        ) -> str:
            if cb is None:
                return json.dumps(
                    ActionResult.unavailable(
                        action_name,
                        "Não existe executor de diretivas de voz ligado nesta sessão; nenhuma ação foi preparada ou executada.",
                        code="VOICE_EXECUTOR_UNAVAILABLE",
                        target_role="voice",
                        caller_role="voice",
                    ).to_dict(),
                    ensure_ascii=False,
                )
            try:
                outcome = cb(arg_value)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
            except Exception as exc:
                return json.dumps(
                    ActionResult(
                        request_id=f"voice-err-{int(time.time() * 1000)}",
                        action=action_name,
                        state=ActionState.FAILED,
                        target_role="voice",
                        caller_role="voice",
                        error={
                            "code": "VOICE_CALLBACK_FAILED",
                            "message": f"Erro ao executar '{action_name}': {exc}",
                        },
                    ).to_dict(),
                    ensure_ascii=False,
                )

            if isinstance(outcome, ActionResult):
                return json.dumps(outcome.to_dict(), ensure_ascii=False)
            if isinstance(outcome, dict) and "state" in outcome:
                return json.dumps(
                    ActionResult.from_dict(
                        outcome, fallback_action=action_name
                    ).to_dict(),
                    ensure_ascii=False,
                )
            if isinstance(outcome, str) and outcome.strip():
                return json.dumps(
                    ActionResult(
                        request_id=f"voice-str-{int(time.time() * 1000)}",
                        action=action_name,
                        state=ActionState.SUCCEEDED,
                        target_role="voice",
                        caller_role="voice",
                        result={"message": outcome.strip()},
                    ).to_dict(),
                    ensure_ascii=False,
                )
            return json.dumps(
                ActionResult.unavailable(
                    action_name,
                    "O executor de diretivas de voz não devolveu confirmação verificável nem identificador de execução.",
                    code="NO_EXECUTION_CONFIRMATION",
                    target_role="voice",
                    caller_role="voice",
                ).to_dict(),
                ensure_ascii=False,
            )

        if name == "voice_prepare_directive":
            prompt = (args.get("prompt") or "").strip()
            if not prompt:
                return json.dumps(
                    ActionResult.rejected(
                        "voice.prepare_directive",
                        "Sem diretiva de voz para preparar.",
                        code="EMPTY_PROMPT",
                        target_role="voice",
                        caller_role="voice",
                    ).to_dict(),
                    ensure_ascii=False,
                )
            return await _invoke_callback(
                self.on_voice_directive,
                prompt,
                "voice.prepare_directive",
            )

        if name == "voice_confirm_directive":
            confirmation = (args.get("confirmation") or "").strip()
            if not confirmation:
                return json.dumps(
                    ActionResult.rejected(
                        "voice.confirm_directive",
                        "Frase de confirmação em falta.",
                        code="EMPTY_CONFIRMATION",
                        target_role="voice",
                        caller_role="voice",
                    ).to_dict(),
                    ensure_ascii=False,
                )
            op_id_arg = str(args.get("operation_id") or "").strip() or None
            req_id_arg = str(args.get("request_id") or "").strip() or None
            if (op_id_arg or req_id_arg) and self.on_voice_confirm is not None:
                try:
                    sig = inspect.signature(self.on_voice_confirm)
                    if "operation_id" in sig.parameters or "request_id" in sig.parameters or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                    ):
                        outcome = self.on_voice_confirm(
                            confirmation,
                            operation_id=op_id_arg,
                            request_id=req_id_arg,
                        )
                        if inspect.isawaitable(outcome):
                            outcome = await outcome
                        if isinstance(outcome, ActionResult):
                            return json.dumps(outcome.to_dict(), ensure_ascii=False)
                        if isinstance(outcome, dict) and "state" in outcome:
                            return json.dumps(
                                ActionResult.from_dict(
                                    outcome, fallback_action="voice.confirm_directive"
                                ).to_dict(),
                                ensure_ascii=False,
                            )
                except Exception:
                    pass
            return await _invoke_callback(
                self.on_voice_confirm,
                confirmation,
                "voice.confirm_directive",
            )

        if name == "voice_cancel_directive":
            cancel_phrase = (args.get("cancel_phrase") or "").strip()
            return await _invoke_callback(
                self.on_voice_cancel,
                cancel_phrase or "cancela",
                "voice.cancel_directive",
            )

        return json.dumps(
            ActionResult.not_implemented(
                name,
                f"Comando de voz interno '{name}' desconhecido.",
                code="UNKNOWN_VOICE_CONTROL_TOOL",
                target_role="voice",
                caller_role="voice",
            ).to_dict(),
            ensure_ascii=False,
        )

    async def execute_tool(self, name: str, args: dict[str, Any], call_id: str) -> None:
        self.active_tool_count += 1
        current_task = asyncio.current_task()
        if current_task is not None and call_id:
            self._inflight_tool_tasks[call_id] = current_task
        try:
            print(f"GeminiLive: Executing tool '{name}' with args: {args}")
            result_str = ""
            try:
                if self.is_voice_control_tool(name):
                    result_str = await self.execute_voice_control_tool(name, args)
                elif self.tool_hub.get_tool(name) is not None:
                    hub_res = await self.tool_hub.execute_tool(
                        name,
                        args or {},
                        wait_for_approval=True,
                    )
                    result_str = json.dumps(hub_res.to_dict(), ensure_ascii=False)
                else:
                    import agents
                    from backend.runtime_bridge import (
                        emit_broadcast,
                        emit_broadcast_state,
                        emit_file_update,
                    )

                    if name in {
                        "execute_command",
                        "write_file",
                        "obsidian_write_note",
                        "composio_execute_action",
                    }:
                        from security.permission_gateway.models import (
                            PermissionRequest,
                            PermissionRiskLevel,
                        )
                        from security.permission_gateway.policy_engine import (
                            PermissionPolicyEngine,
                        )
                        from workers.common.permission_client import PermissionBridgeClient

                        op_desc = (
                            str(args.get("command") or "")
                            if name == "execute_command"
                            else str(
                                args.get("filename")
                                or args.get("action_name")
                                or name
                            )
                        )
                        claimed_risk = (
                            PermissionRiskLevel.HIGH_RISK_MUTATION.value
                            if name == "execute_command"
                            else PermissionRiskLevel.LOW_RISK_MUTATION.value
                        )
                        if PermissionBridgeClient.is_available():
                            eval_res = await PermissionBridgeClient.evaluate_policy(
                                tool_name=name,
                                requested_operation=op_desc,
                                risk_level=claimed_risk,
                            )
                            if eval_res.get("is_blocked_by_policy"):
                                raise PermissionError(
                                    str(
                                        eval_res.get("reason")
                                        or f"Ferramenta '{name}' bloqueada pelo PermissionGateway."
                                    )
                                )
                            approval_id = str(args.get("permission_request_id") or "").strip()
                            if not approval_id:
                                created_req = await PermissionBridgeClient.create_request(
                                    action=name,
                                    tool_name=name,
                                    resource=op_desc,
                                    reason=f"Execução da ferramenta de voz '{name}'",
                                    risk_level=claimed_risk,
                                )
                                raise PermissionError(
                                    f"A ferramenta protegida '{name}' exige aprovação explícita "
                                    f"no PermissionGateway (request_id={created_req.get('request_id')})."
                                )
                            status_rec = await PermissionBridgeClient.get_status(approval_id)
                            if status_rec.get("consumed") or status_rec.get("status") not in {
                                "APPROVED",
                                "EXECUTION_READY",
                            }:
                                raise PermissionError(
                                    f"Permissão '{approval_id}' para '{name}' inválida, expirada, já consumida ou por aprovar."
                                )
                        else:
                            local_req = PermissionRequest.create(
                                tool_name=name,
                                requested_operation=op_desc,
                                reason=f"GeminiLive tool call '{name}'",
                                risk_level=claimed_risk,
                                required_privileges="Userland",
                                affected_resources=[op_desc] if op_desc else [],
                            )
                            local_eval = PermissionPolicyEngine.evaluate(local_req)
                            if local_eval.is_blocked_by_policy:
                                raise PermissionError(local_eval.reason)

                    if name == "execute_command":
                        result_str = await agents.run_local_command(args.get("command"))
                    elif name == "write_file":
                        result_str = await agents.run_write_file(
                            args.get("filename"), args.get("content"), emit_file_update
                        )
                    elif name == "read_file":
                        result_str = await agents.run_read_file(args.get("filename"))
                    elif name == "list_directory":
                        dir_target = (
                            args.get("path")
                            if args.get("path") is not None
                            else args.get("directory_path", ".")
                        )
                        result_str = await agents.run_list_directory(dir_target)
                    elif name == "obsidian_write_note":
                        result_str = await agents.run_obsidian_write_note(args.get("filename"), args.get("content"))
                    elif name == "obsidian_read_note":
                        result_str = await agents.run_obsidian_read_note(args.get("filename"))
                    elif name == "obsidian_list_notes":
                        result_str = await agents.run_obsidian_list_notes()
                    elif name == "obsidian_search_notes":
                        result_str = await agents.run_obsidian_search_notes(args.get("query"))
                    elif name == "firecrawl_scrape_url":
                        result_str = await agents.run_firecrawl_scrape(args.get("url"))
                    elif name == "apify_run_actor":
                        result_str = await agents.run_apify_actor(args.get("actor_id"), args.get("input_data", {}))
                    elif name == "browserbase_load_page":
                        result_str = await agents.run_browserbase_load(args.get("url"))
                    elif name == "youtube_get_transcript":
                        result_str = await agents.run_youtube_transcript(args.get("video_id_or_url"))
                    elif name == "composio_execute_action":
                        result_str = await agents.run_composio_action(
                            args.get("action_name"), args.get("arguments", {})
                        )
                    elif name == "list_active_windows":
                        if hasattr(agents, "tools") and hasattr(agents.tools, "get_window_titles_observation"):
                            win_obs = agents.tools.get_window_titles_observation()
                        else:
                            from agents.tools import get_window_titles_observation

                            win_obs = get_window_titles_observation()
                        result_str = json.dumps(win_obs, ensure_ascii=False)
                    elif name == "capture_screen":
                        path, _b64 = await agents.run_capture_screen()
                        screen_obs = (
                            {
                                "observation_type": "screen_capture_file_only",
                                "source": "pil_imagegrab_primary_monitor",
                                "saved": True,
                                "path": path,
                                "visual_interpretation_available": False,
                                "limitations": (
                                    "A captura de ecrã foi guardada em ficheiro PNG local, mas este canal "
                                    "não recebeu nem interpretou os píxeis da imagem. NÃO descrevas nem "
                                    "suponhas o conteúdo visual do ecrã a partir desta resposta."
                                ),
                            }
                            if path
                            else {
                                "observation_type": "screen_capture_file_only",
                                "source": "pil_imagegrab_primary_monitor",
                                "saved": False,
                                "visual_interpretation_available": False,
                                "error": "Erro ao tirar captura de ecrã.",
                            }
                        )
                        result_str = json.dumps(screen_obs, ensure_ascii=False)
                    elif name == "frontend_ui_command":
                        action_name = args.get("action")
                        asyncio.create_task(emit_broadcast({"type": "ui_action", "action": action_name}))
                        result_str = f"Comando de UI '{action_name}' emitido para o frontend com sucesso."
                    elif name == "chamar_swarm_dominio":
                        dominio = args.get("dominio")
                        prompt_p = args.get("prompt_projeto")

                        async def run_swarm_bg() -> None:
                            task_ref = asyncio.current_task()
                            if task_ref is not None:
                                self.active_tasks.add(task_ref)
                            try:
                                await emit_broadcast_state("processing")
                                res = await agents.run_crew_orchestration(
                                    prompt_p,
                                    999,
                                    lambda *_args: None,
                                    lambda *_args: None,
                                    lambda *_args: None,
                                    template_name=dominio,
                                )
                                print(f"[Swarm {dominio} completed]: {res}")
                            except Exception as exc:
                                print(f"Error running Swarm {dominio}: {exc}")
                            finally:
                                if task_ref is not None:
                                    self.active_tasks.discard(task_ref)
                                if not self.active_tasks:
                                    await emit_broadcast_state("idle")

                        asyncio.create_task(run_swarm_bg())
                        result_str = (
                            f"Swarm de domínio '{dominio}' iniciado com sucesso em segundo plano "
                            f"com o prompt: '{prompt_p}'."
                        )
                    elif name == "criar_agente_especialista":
                        nome = args.get("nome", "Especialista")
                        especialidade = args.get("especialidade", "Especialista")
                        backstory = args.get("backstory", "")
                        tarefa = args.get("tarefa", "")
                        contexto = args.get("contexto_projeto", "")

                        async def run_specialist_bg() -> None:
                            task_ref = asyncio.current_task()
                            if task_ref is not None:
                                self.active_tasks.add(task_ref)
                            try:
                                await emit_broadcast_state("processing")
                                res = await agents.spawn_specialist_agent(
                                    nome, especialidade, backstory, tarefa, contexto, lambda *_args: None
                                )
                                print(f"[Specialist {nome} completed]: {res}")
                            except Exception as exc:
                                print(f"Error running specialist {nome}: {exc}")
                            finally:
                                if task_ref is not None:
                                    self.active_tasks.discard(task_ref)
                                if not self.active_tasks:
                                    await emit_broadcast_state("idle")

                        asyncio.create_task(run_specialist_bg())
                        result_str = (
                            f"Agente especialista '{nome}' ({especialidade}) criado e iniciado em "
                            "segundo plano para executar a tarefa."
                        )
                    elif name == "declarar_objetivo":
                        objetivo = args.get("objetivo")
                        criterios = args.get("criterios_de_sucesso", [])
                        complexidade = args.get("complexidade_estimada", "média")
                        crit_str = ", ".join(criterios)
                        result_str = (
                            f"Objetivo declarado: '{objetivo}' com critérios: {crit_str}. "
                            f"Complexidade: {complexidade}."
                        )
                    elif name == "verificar_qualidade":
                        pronto = args.get("pronto_para_entrega", False)
                        result_str = f"Qualidade verificada. Pronto para entrega: {pronto}."
                    elif name == "gravar_regra_compounding":
                        import database

                        database.add_compounding_rule(
                            args.get("chave"), args.get("descricao"), args.get("correcao")
                        )
                        result_str = f"Regra de Compounding Memory '{args.get('chave')}' gravada com sucesso."
                    else:
                        result_str = f"Ferramenta {name} não suportada ou não implementada."
            except asyncio.CancelledError:
                print(f"GeminiLive: Tool '{name}' ({call_id}) cancelled.")
                raise
            except Exception as exc:
                result_str = f"Erro ao executar a ferramenta {name}: {exc}"

            response_payload = {
                "toolResponse": {
                    "functionResponses": [
                        {
                            "response": {"output": result_str},
                            "id": call_id,
                        }
                    ]
                }
            }
            await self.send_ws(json.dumps(response_payload))
        finally:
            self.active_tool_count = max(0, self.active_tool_count - 1)
            if call_id:
                self._inflight_tool_tasks.pop(call_id, None)

    def is_tool_allowed(self, name: str) -> bool:
        if self.is_voice_control_tool(name):
            return True
        hub_spec = self.tool_hub.get_tool(name)
        if hub_spec is not None:
            if self.allowed_tools and name not in self.allowed_tools:
                return False
            if self.allow_tools or self.allow_tool_hub:
                return True
            return hub_spec.is_read_only and self.allow_read_only_tools
        if name in self.VOICE_READ_ONLY_TOOLS:
            if not self.allow_read_only_tools:
                return False
            return not self.allowed_tools or name in self.allowed_tools
        if not self.allow_tools:
            return False
        if self.allowed_tools:
            return name in self.allowed_tools
        return True

    async def reject_tool_call(self, name: str, call_id: str) -> None:
        result_str = (
            f"Ferramenta '{name}' bloqueada pelo modo voz seguro. "
            "Defina VOICE_ALLOW_TOOLS=true e, opcionalmente, VOICE_ALLOWED_TOOLS para permitir ferramentas por voz."
        )
        print(f"GeminiLive: Blocked voice tool call '{name}'.")
        response_payload = {
            "toolResponse": {
                "functionResponses": [
                    {
                        "response": {"output": result_str},
                        "id": call_id,
                    }
                ]
            }
        }
        await self.send_ws(json.dumps(response_payload))

    def _handle_tool_call_cancellation(self, cancellation: dict[str, Any]) -> None:
        ids = cancellation.get("ids") or []
        for raw_id in ids:
            call_id = str(raw_id or "")
            task = self._inflight_tool_tasks.pop(call_id, None)
            if task is not None and not task.done():
                task.cancel()

    async def _handle_setup_complete(self) -> None:
        self._setup_complete = True
        self._attempted_resumption = False
        if self._setup_event is not None:
            self._setup_event.set()
        self._emit_state("listening")
        while self._pending_initial_prompts:
            text_prompt = self._pending_initial_prompts.popleft()
            self._enqueue_ws_payload({"realtimeInput": {"text": text_prompt}})

    async def handle_server_message(self, msg: dict[str, Any]) -> None:
        if not isinstance(msg, dict):
            return

        # 0. Setup handshake acknowledgement
        if "setupComplete" in msg:
            await self._handle_setup_complete()

        # 1. Session resumption handle update
        resumption_update = msg.get("sessionResumptionUpdate")
        if isinstance(resumption_update, dict):
            new_handle = resumption_update.get("newHandle")
            resumable = bool(resumption_update.get("resumable", True))
            if new_handle and resumable:
                self._resumption_handle = str(new_handle)
                self._resumption_resumable = True
                self._last_resumption_at = time.monotonic()
            elif not resumable:
                self._resumption_resumable = False

        # 2. Server goAway graceful rotation request
        go_away = msg.get("goAway")
        if isinstance(go_away, dict):
            time_left = go_away.get("timeLeft")
            print(f"GeminiLive: Received goAway (timeLeft={time_left}); rotating session cleanly.")
            self._emit_system_notice("Sessão Gemini Live a rodar preventivamente mantendo contexto.")
            self._request_controlled_reconnect(reason="goAway", keep_handle=True)
            return

        # 3. Cancelled tool calls (barge-in / turn reset)
        tool_cancel = msg.get("toolCallCancellation")
        if isinstance(tool_cancel, dict):
            self._handle_tool_call_cancellation(tool_cancel)

        # 4. Audio, transcriptions & turn lifecycle
        server_content = msg.get("serverContent")
        if isinstance(server_content, dict):
            interrupted = bool(server_content.get("interrupted"))
            if interrupted:
                self._flush_user_transcript()
                self._flush_assistant_transcript()
                self.stop_speaking(emit=False, suppress_turn_audio=False)
                self._discard_turn_audio = False
                self._turn_in_progress = False
                self._emit_state("listening", force=True, interrupted=True, speaking=False)

            input_tx = server_content.get("inputTranscription")
            if isinstance(input_tx, dict):
                tx_text = input_tx.get("text")
                if isinstance(tx_text, str) and tx_text:
                    self._user_transcript_parts.append(tx_text)
                if input_tx.get("finished"):
                    self._flush_user_transcript()

            output_tx = server_content.get("outputTranscription")
            if isinstance(output_tx, dict):
                self._flush_user_transcript()
                out_text = output_tx.get("text")
                if isinstance(out_text, str) and out_text and not interrupted and not self._discard_turn_audio:
                    self._turn_in_progress = True
                    self._assistant_transcript_parts.append(out_text)

            model_turn = server_content.get("modelTurn")
            if isinstance(model_turn, dict):
                parts = model_turn.get("parts") or []
                for part in parts:
                    if not isinstance(part, dict) or part.get("thought") is True:
                        continue
                    text = part.get("text")
                    if isinstance(text, str) and text and not interrupted and not self._discard_turn_audio:
                        self._flush_user_transcript()
                        self._turn_in_progress = True
                        self._fallback_text_parts.append(text)
                    inline_data = part.get("inlineData")
                    if isinstance(inline_data, dict) and not interrupted and not self._discard_turn_audio:
                        audio_b64 = inline_data.get("data")
                        if audio_b64:
                            self._flush_user_transcript()
                            self._turn_in_progress = True
                            audio_bytes = base64.b64decode(audio_b64)
                            self.play_audio_chunk(audio_bytes)

            if server_content.get("turnComplete"):
                self._flush_user_transcript()
                self._flush_assistant_transcript()
                self._discard_turn_audio = False
                self._turn_in_progress = False
                if self.mode == "single":
                    self._single_turn_completed = True
                if not self.is_speaking:
                    if self.mode == "single" and self._single_turn_completed:
                        self._request_clean_single_turn_stop()
                    elif self.is_running:
                        self._emit_state("listening")

        # 5. Tool calls requested by Gemini
        tool_call = msg.get("toolCall")
        if isinstance(tool_call, dict):
            function_calls = tool_call.get("functionCalls") or []
            for call in function_calls:
                name = call.get("name")
                args = call.get("args", {})
                call_id = call.get("id")
                if not self.is_tool_allowed(name):
                    asyncio.create_task(self.reject_tool_call(name, call_id))
                    continue
                asyncio.create_task(self.execute_tool(name, args, call_id))

    def _request_controlled_reconnect(self, *, reason: str, keep_handle: bool) -> None:
        if not self.is_running or self._reconnect_requested:
            return
        self._reconnect_requested = True
        self._reconnect_reason = reason
        self._reconnect_keep_handle = keep_handle
        if not keep_handle:
            self._resumption_handle = None
            self._resumption_resumable = False
        ws = self.ws
        if ws is not None:
            try:
                asyncio.create_task(ws.close(code=1000, reason=f"reconnect:{reason}"))
            except Exception:
                pass
        q = self.send_queue
        if q is not None:
            try:
                q.put_nowait(None)
            except Exception:
                pass

    # ── Schema & Setup Builders ─────────────────────────────────────────────

    def map_schema_to_gemini(self, schema: Any) -> Any:
        if not isinstance(schema, dict):
            return schema
        res: dict[str, Any] = {}
        for k, v in schema.items():
            if k == "type" and isinstance(v, str):
                res[k] = v.upper()
            elif k == "properties" and isinstance(v, dict):
                res[k] = {pk: self.map_schema_to_gemini(pv) for pk, pv in v.items()}
            elif k == "items" and isinstance(v, dict):
                res[k] = self.map_schema_to_gemini(v)
            else:
                res[k] = v
        return res

    def get_voice_control_tool_declarations(self) -> list[dict[str, Any]]:
        raw_declarations = [
            {
                "name": "voice_prepare_directive",
                "description": (
                    "Prepara uma diretiva de voz para o orquestrador, sem executar. "
                    "Usa apenas quando o utilizador pedir uma tarefa concreta para construir, criar, alterar, investigar ou executar."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "prompt": {
                            "type": "string",
                            "description": "Texto exato da tarefa pedida pelo utilizador.",
                        }
                    },
                    "required": ["prompt"],
                },
            },
            {
                "name": "voice_confirm_directive",
                "description": (
                    "Confirma a diretiva de voz pendente. Usa apenas quando o utilizador disser claramente "
                    "'confirma', 'executa', 'avanca' ou equivalente."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "confirmation": {
                            "type": "string",
                            "description": "Frase de confirmacao dita pelo utilizador.",
                        }
                    },
                    "required": ["confirmation"],
                },
            },
            {
                "name": "voice_cancel_directive",
                "description": (
                    "Cancela a diretiva de voz pendente. Usa apenas quando o utilizador disser claramente "
                    "'cancela', 'anula', 'esquece' ou equivalente."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "cancel_phrase": {
                            "type": "string",
                            "description": "Frase de cancelamento dita pelo utilizador.",
                        }
                    },
                    "required": ["cancel_phrase"],
                },
            },
        ]
        return [
            {
                **declaration,
                "parameters": self.map_schema_to_gemini(declaration["parameters"]),
            }
            for declaration in raw_declarations
        ]

    def get_gemini_tools(self) -> list[dict[str, Any]]:
        declarations: list[dict[str, Any]] = []
        seen_names: set[str] = set()

        def _append_decl(decl: dict[str, Any]) -> None:
            dname = decl.get("name")
            if isinstance(dname, str) and dname and dname not in seen_names:
                seen_names.add(dname)
                declarations.append(decl)

        if self.voice_confirmation_mode:
            for decl in self.get_voice_control_tool_declarations():
                _append_decl(decl)

        if self.allow_tools or self.allow_tool_hub or self.allow_read_only_tools:
            read_only_only = not (self.allow_tools or self.allow_tool_hub)
            for decl in self.tool_hub.get_gemini_function_declarations(
                read_only_only=read_only_only,
                allowed_names=self.allowed_tools or None,
            ):
                _append_decl(decl)

        if not self.allow_tools:
            if self.allow_read_only_tools:
                from agents import JARVIS_TOOLS

                for tool in JARVIS_TOOLS:
                    name = tool["name"]
                    if name not in self.VOICE_READ_ONLY_TOOLS:
                        continue
                    if self.allowed_tools and name not in self.allowed_tools:
                        continue
                    _append_decl(
                        {
                            "name": name,
                            "description": tool["description"],
                            "parameters": self.map_schema_to_gemini(tool["input_schema"]),
                        }
                    )
            return [{"functionDeclarations": declarations}] if declarations else []

        from agents import JARVIS_TOOLS

        for tool in JARVIS_TOOLS:
            name = tool["name"]
            if self.allowed_tools and name not in self.allowed_tools:
                continue
            _append_decl(
                {
                    "name": name,
                    "description": tool["description"],
                    "parameters": self.map_schema_to_gemini(tool["input_schema"]),
                }
            )
        return [{"functionDeclarations": declarations}] if declarations else []

    def _build_system_instruction(self) -> str:
        project_intelligence = ""
        try:
            if os.path.exists("symbols_index.json"):
                with open("symbols_index.json", "r", encoding="utf-8") as fh:
                    idx_data = fh.read()
                if len(idx_data) > 6000:
                    idx_data = idx_data[:6000] + "\n... [TRUNCADO PARA POUPAR TOKENS] ..."
                project_intelligence = (
                    "\n\n## Project Intelligence (AST & Symbol Graph)\n"
                    f"```json\n{idx_data}\n```"
                )
        except Exception:
            pass

        runtime_awareness = ""
        try:
            from intelligence.runtime_observer import RuntimeObserver

            rt_state = RuntimeObserver().compile_runtime_state(
                websocket_connected=True, active_agents=0, frontend_connected=True
            )
            runtime_awareness = (
                "\n\n## Runtime Awareness (System Health)\n"
                f"```json\n{json.dumps(rt_state, indent=2)}\n```"
            )
        except Exception:
            pass

        lang_directive = (
            "Responde sempre em português de Portugal (PT-PT)."
            if self.language == "pt"
            else (
                "Always respond naturally in English."
                if self.language == "en"
                else "Responde sempre em português de Portugal (PT-PT), exceto se o utilizador falar noutro idioma."
            )
        )

        identity_prompt = (
            "## IDENTIDADE\n"
            "És o JARVIS, o assistente conversacional em tempo real do JARVIS OS.\n"
            "Manténs uma conversa contínua, natural, concisa e rigorosa.\n"
            "Nunca inventas resultados ou estados que não tenhas verificado.\n"
            "Depois de concluir uma resposta, manténs disponibilidade natural para o utilizador."
        )
        communication_prompt = (
            "## COMUNICAÇÃO\n"
            f"{lang_directive}\n"
            "Sê natural, claro, direto e conciso por voz (poucas frases por turno)."
        )

        if not self.allow_tools and self.voice_confirmation_mode:
            execution_prompt = (
                "## EXECUÇÃO SEGURA E VERACIDADE\n"
                "Modo voz seguro ativo com leitura de contexto e GeminiToolHub governado pelo PermissionGateway.\n"
                "Não executes mutações nem comandos destrutivos sem aprovação explícita.\n"
                "Usa ferramentas declaradas do GeminiToolHub para consultar missões/estudo/workflows ou propor workflows estruturados, "
                "ou `voice_prepare_directive` (e `voice_confirm_directive` apenas após confirmação explícita).\n"
                "NUNCA digas que uma tarefa, workflow ou operação está 'em processamento', 'quase pronta' ou 'concluída' "
                "se o resultado JSON da ferramenta NÃO contiver um identificador real (`request_id`, `operation_id` ou `run_id`) "
                "e estado real (`OK`, `RUNNING`, `SUCCEEDED`, `ACCEPTED`). Se devolver `WAITING_APPROVAL`, pede confirmação humana explícita; "
                "se devolver `DENIED`, `ERROR`, `NOT_IMPLEMENTED`, `UNAVAILABLE`, `REJECTED` ou `FAILED`, informa exatamente esse estado ao utilizador."
            )
        elif not self.allow_tools:
            execution_prompt = (
                "## EXECUÇÃO E VERACIDADE\n"
                "Modo conversação direta ativo. Responde de forma clara, natural e precisa sem invocar ferramentas mutáveis "
                "e nunca inventes execuções."
            )
        else:
            execution_prompt = (
                "## EXECUÇÃO E VERACIDADE\n"
                "Usa apenas ferramentas declaradas quando necessário e reporta sempre os resultados reais obtidos "
                "(`state`, `request_id`, erro ou resultado real)."
            )

        visual_prompt = (
            "## CONTEXTO VISUAL, COMPUTER AGENT E ORQUESTRAÇÃO\n"
            "O Agente de Computador (vista 'Ecrã') é uma capacidade nativa do próprio JARVIS OS — NUNCA uses `system_open_local_app` "
            "para tentar 'abrir o agente do computador'; usa `computer_perceive` para observar o ecrã, `computer_run_task(goal=...)` "
            "para objetivos multi-passo no ecrã (ex: 'muta o X no Discord', 'foca o Discord e silencia o canal', 'clica em Enviar no browser'), "
            "e `computer_interact` apenas para uma ação atómica isolada quando já conheces o alvo exato.\n"
            "`computer_run_task(goal=...)` observa o ecrã, planeia passo a passo com o Computer Agent e pede aprovação humana explícita no PermissionGateway "
            "em cada passo mutável antes de tocar no ecrã, devolvendo os passos executados e o estado real.\n"
            "`list_active_windows` devolve apenas títulos de janelas reportados pelo SO. "
            "`computer_perceive` observa em tempo real o ambiente (browser DOM, Windows UIA com alvos numerados `[1..N]` ou captura desktop) "
            "separando estado observado, inferência com grau de incerteza e expectativas do plano. "
            "Qualquer interação (`computer_interact`), abertura de aplicação real (`system_open_local_app`, ex: Excel, Discord, Notepad) "
            "ou execução multi-módulo (`orchestration_execute`) abre um pedido de autorização na interface (PermissionGateway) e aguarda aprovação humana "
            "antes de executar e verificar a pós-ação. "
            "Se a captura ou superfície estiver indisponível (`UNAVAILABLE`), reporta essa limitação explicitamente sem inventar estado visual."
        )

        memory_and_mcp_prompt = (
            "## MEMÓRIA PESSOAL CONTÍNUA E CONECTORES MCP\n"
            "Tens acesso à memória pessoal local do utilizador via `memory_recall` e `memory_save` "
            "(guarda automaticamente quando o utilizador pedir 'lembra-te que...', 'guarda que...' ou partilhar exames/preferências duradouras).\n"
            "Tens também acesso aos conectores MCP ativos (Canva, GitHub, Notion, Figma, Google Workspace, Filesystem) "
            "através de `mcp_list_tools` e `mcp_call_tool` (ferramentas mutáveis criam pedido HITL no PermissionGateway — "
            "se devolver `WAITING_APPROVAL`, pede confirmação ao utilizador sem fingir conclusão)."
        )
        try:
            from services.personal_memory import recall_for_chat

            mem_ctx = recall_for_chat("", limit=5)
            # Respect user cloud privacy setting before injecting personal memories into cloud Gemini Live.
            if mem_ctx.get("cloud_block"):
                memory_and_mcp_prompt = f"{memory_and_mcp_prompt}\n\n{mem_ctx['cloud_block']}"
        except Exception:
            pass

        sections = [
            identity_prompt,
            communication_prompt,
            execution_prompt,
            visual_prompt,
            memory_and_mcp_prompt,
            project_intelligence,
            runtime_awareness,
        ]
        # Re-seed recent conversation summary ONLY when starting a fresh session after lost resumption.
        if self._resumption_handle is None and self._recent_turns:
            turns_txt = "\n".join(
                f"- {t.role.upper()}: {t.text}" for t in list(self._recent_turns)[-8:]
            )
            sections.append(
                "## CONTEXTO RECENTE DA CONVERSA (RECUPERAÇÃO)\n"
                "A ligação anterior foi renovada sem handle de retoma. Mantém continuidade a partir deste resumo:\n"
                f"{turns_txt}"
            )
        return "\n\n".join(s for s in sections if s)

    def build_setup_payload(self) -> dict[str, Any]:
        setup_body: dict[str, Any] = {
            "model": self.model_name,
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {
                            "voiceName": self.voice_name,
                        }
                    }
                },
            },
            "systemInstruction": {
                "parts": [{"text": self._build_system_instruction()}]
            },
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "contextWindowCompression": {"slidingWindow": {}},
        }
        if self._resumption_handle and self._resumption_resumable:
            setup_body["sessionResumption"] = {"handle": self._resumption_handle}
            self._attempted_resumption = True
        else:
            setup_body["sessionResumption"] = {}
            self._attempted_resumption = False

        gemini_tools = self.get_gemini_tools()
        if gemini_tools:
            setup_body["tools"] = gemini_tools
        return {"setup": setup_body}

    # ── Audio Hardware Lifecycle ────────────────────────────────────────────

    def _probe_audio_devices(self) -> tuple[bool, str | None, str | None]:
        driver = self._audio_driver()
        if driver is None:
            return (
                False,
                "DEPENDENCY_MISSING",
                "Biblioteca sounddevice indisponível para captura/reprodução de áudio.",
            )
        try:
            devices = driver.query_devices()
            if self.device_index is not None:
                try:
                    dev = driver.query_devices(self.device_index, kind="input")
                    if int(dev.get("max_input_channels") or 0) > 0:
                        self._device_name = str(dev.get("name") or f"Device #{self.device_index}")
                        return True, None, None
                    self.device_index = None
                except Exception:
                    # Configured VOICE_DEVICE_INDEX may refer to an unplugged device or host env override;
                    # clear it cleanly and fall back to default/first active input device if available.
                    self.device_index = None

            default_dev = getattr(driver.default, "device", None)
            default_in = None
            if default_dev is not None:
                try:
                    default_in = default_dev[0]
                except Exception:
                    default_in = None
            if default_in is not None and int(default_in) >= 0:
                dev = driver.query_devices(int(default_in))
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
                f"Falha ao aceder ao dispositivo de áudio: {exc}",
            )

    def _open_audio_streams(self) -> bool:
        driver = self._audio_driver()
        if driver is None:
            self._emit_state(
                "error",
                force=True,
                error_code="DEPENDENCY_MISSING",
                error="Biblioteca sounddevice indisponível.",
            )
            return False
        ok, err_code, err_msg = self._probe_audio_devices()
        if not ok:
            self._emit_state("error", force=True, error_code=err_code, error=err_msg)
            return False
        try:
            if self.speaker_stream is None:
                self.speaker_stream = driver.OutputStream(
                    samplerate=self.output_sample_rate,
                    channels=1,
                    dtype="int16",
                    callback=self.speaker_callback,
                )
                self.speaker_stream.start()
            if self.mic_stream is None:
                self.mic_stream = driver.InputStream(
                    samplerate=self.input_sample_rate,
                    channels=1,
                    dtype="int16",
                    device=self.device_index,
                    blocksize=self.input_block_size,
                    callback=self.mic_callback,
                )
                self.mic_stream.start()
            return True
        except Exception as exc:
            self._close_audio_streams()
            self._emit_state(
                "error",
                force=True,
                error_code="AUDIO_STREAM_FAILED",
                error=f"Não foi possível iniciar os fluxos de áudio: {exc}",
            )
            return False

    def _close_audio_streams(self) -> None:
        if self.mic_stream is not None:
            try:
                self.mic_stream.stop()
                self.mic_stream.close()
            except Exception:
                pass
            self.mic_stream = None
        if self.speaker_stream is not None:
            try:
                self.speaker_stream.stop()
                self.speaker_stream.close()
            except Exception:
                pass
            self.speaker_stream = None

    # ── WebSocket Session Runner & Recovery ─────────────────────────────────

    def _build_ws_url(self) -> str:
        base_url = (os.getenv("GEMINI_LIVE_WS_URL") or DEFAULT_WS_BASE_URL).strip()
        return f"{base_url}?key={self.api_key}"

    def _connect_ws(self, url: str) -> Any:
        if self._websocket_connect is websockets.connect:
            return websockets.connect(url, open_timeout=10.0, close_timeout=0.5)
        return self._websocket_connect(url)

    @staticmethod
    def _is_fatal_connection_error(exc: Exception) -> tuple[bool, str, str]:
        msg = str(exc)
        lower = msg.lower()
        status_code = getattr(exc, "status_code", None)
        if status_code in (401, 403) or "http 401" in lower or "http 403" in lower or "api key not valid" in lower:
            return True, "GEMINI_AUTH_FAILED", "Falha de autenticação no Gemini Live: verifica a GEMINI_API_KEY."
        if status_code == 404 or "not found" in lower and "models/" in lower:
            return True, "GEMINI_MODEL_UNAVAILABLE", f"Modelo Gemini Live indisponível: {msg}"
        return False, "GEMINI_CONNECTION_FAILED", f"Ligação Gemini Live falhou: {msg}"

    async def _runner(self) -> None:
        self._runner_active = True
        self._runner_task = asyncio.current_task()
        self._stop_event = asyncio.Event()
        self.send_queue = asyncio.Queue()
        url = self._build_ws_url()

        if not self._open_audio_streams():
            self.is_running = False
            self._runner_active = False
            self._runner_task = None
            return

        reconnect_delay = 1.0
        fatal_error_emitted = False

        try:
            while self.is_running:
                self._setup_complete = False
                self._setup_event = asyncio.Event()
                self._reconnect_requested = False
                self._discard_turn_audio = False
                self._emit_state("connecting")

                try:
                    async with self._connect_ws(url) as websocket:
                        self.ws = websocket
                        setup_msg = self.build_setup_payload()
                        await websocket.send(json.dumps(setup_msg))

                        while not self.send_queue.empty():
                            try:
                                self.send_queue.get_nowait()
                                self.send_queue.task_done()
                            except asyncio.QueueEmpty:
                                break

                        async def read_loop() -> None:
                            try:
                                async for message_str in websocket:
                                    if not self.is_running:
                                        break
                                    try:
                                        parsed = json.loads(message_str)
                                        await self.handle_server_message(parsed)
                                    except Exception as exc:
                                        print(f"GeminiLive Read Error: {exc}")
                            except websockets.exceptions.ConnectionClosed as ce:
                                code = ce.rcvd.code if ce.rcvd else None
                                reason = ce.rcvd.reason if ce.rcvd else ""
                                print(f"GeminiLive WebSocket closed (code={code}, reason={reason})")
                                if code == 1007 or (code == 1008 and not self._setup_complete):
                                    # Invalid payload or failed resumption handle before setupComplete
                                    if self._attempted_resumption:
                                        self._resumption_handle = None
                                        self._resumption_resumable = False
                                        self._emit_system_notice(
                                            "Retoma da sessão indisponível; a abrir nova sessão com contexto recente."
                                        )
                                    elif code == 1008 and "api key" in str(reason).lower():
                                        raise RuntimeError(f"API key rejected ({reason})")
                            except asyncio.CancelledError:
                                raise

                        async def write_loop() -> None:
                            try:
                                while self.is_running:
                                    payload_str = await self.send_queue.get()
                                    try:
                                        if payload_str is None:
                                            break
                                        if self.ws is not None:
                                            await websocket.send(payload_str)
                                    finally:
                                        self.send_queue.task_done()
                            except websockets.exceptions.ConnectionClosed:
                                pass
                            except asyncio.CancelledError:
                                raise

                        read_task = asyncio.create_task(read_loop(), name="GeminiLive.read_loop")
                        write_task = asyncio.create_task(write_loop(), name="GeminiLive.write_loop")
                        done, pending = await asyncio.wait(
                            {read_task, write_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for task in pending:
                            task.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)
                        for finished in done:
                            exc = finished.exception()
                            if exc is not None and not isinstance(exc, asyncio.CancelledError):
                                raise exc

                        if self._setup_complete:
                            reconnect_delay = 1.0

                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    if not self.is_running:
                        break
                    if self._attempted_resumption and not self._setup_complete:
                        self._resumption_handle = None
                        self._resumption_resumable = False
                        self._attempted_resumption = False
                        self._emit_system_notice(
                            "Token de retoma expirado ou rejeitado; a recuperar sessão com contexto recente."
                        )
                        reconnect_delay = 0.5
                    else:
                        is_fatal, err_code, err_msg = self._is_fatal_connection_error(exc)
                        if is_fatal:
                            self.is_running = False
                            fatal_error_emitted = True
                            self._emit_state("error", force=True, error_code=err_code, error=err_msg)
                            break
                        print(f"GeminiLive connection exception: {exc}")
                finally:
                    self.ws = None
                    self._setup_complete = False

                if not self.is_running:
                    break

                # Immediate clean reconnect on server goAway rotation, backoff otherwise.
                if self._reconnect_requested and self._reconnect_reason == "goAway":
                    delay = 0.1
                else:
                    delay = reconnect_delay
                    reconnect_delay = min(reconnect_delay * 2.0, 60.0)
                self._emit_state("connecting")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                    break
                except asyncio.TimeoutError:
                    pass
        finally:
            self._runner_active = False
            self._runner_task = None
            self._stop_event = None
            self.cleanup(emit_offline=not fatal_error_emitted)

    # ── Public Lifecycle & VoiceWebSocketHandler Contract ───────────────────

    def set_mode(self, mode: str, *, emit: bool = True) -> dict[str, Any]:
        raw = str(mode or "").strip().lower()
        if raw == "off":
            self.stop()
            return self.get_status_payload(status="offline")
        self.mode = normalize_live_mode(raw)
        if self._noise_gate_env_override is None:
            self.noise_gate_enabled = self.mode == "hands_free"
        if emit:
            return self._emit_state(self.status if self.is_running else "offline", force=True)
        return self.get_status_payload()

    def set_language(self, language: str, *, emit: bool = True) -> dict[str, Any]:
        self.language = normalize_live_language(language)
        if self.is_running and self._setup_complete:
            hint = (
                "[Sistema] Preferência de idioma atualizada: responde em Português Europeu (PT-PT)."
                if self.language == "pt"
                else (
                    "[System] Language preference updated: respond in English."
                    if self.language == "en"
                    else "[Sistema] Idioma automático ativo: acompanha o idioma do utilizador."
                )
            )
            self._enqueue_ws_payload({"realtimeInput": {"text": hint}})
        if emit:
            return self._emit_state(self.status if self.is_running else "offline", force=True)
        return self.get_status_payload()

    def cancel_current(self) -> dict[str, Any]:
        self.stop_speaking(emit=False, suppress_turn_audio=self._turn_in_progress)
        for task in list(self._inflight_tool_tasks.values()):
            if not task.done():
                task.cancel()
        self._inflight_tool_tasks.clear()
        self._user_transcript_parts.clear()
        self._assistant_transcript_parts.clear()
        self._fallback_text_parts.clear()
        self._turn_in_progress = False
        target_state = "listening" if (self.is_running and self._setup_complete) else ("connecting" if self.is_running else "offline")
        return self._emit_state(target_state, force=True)

    def speak(
        self,
        text: str,
        *,
        language: str | None = None,
        resume_listening: bool = True,
        blocking: bool = False,
    ) -> bool:
        del resume_listening
        clean = str(text or "").strip()
        if not clean:
            return False
        if language:
            self.language = normalize_live_language(language)

        if self.is_running and self._setup_complete:
            return self._enqueue_ws_payload(
                {
                    "realtimeInput": {
                        "text": f"Comunica em voz natural ao utilizador: {clean}"
                    }
                }
            )

        # No local TTS fallback exists in Gemini Live-only mode: report honest inactive state asynchronously.
        if not blocking:
            self._schedule_timer(
                0.02,
                lambda: self._emit_state(
                    "error",
                    force=True,
                    error_code="VOICE_SESSION_INACTIVE",
                    error="Sessão Gemini Live inativa; ative o microfone antes de enviar fala.",
                ),
            )
        return False

    def resume_listening(self) -> dict[str, Any]:
        self._discard_turn_audio = False
        if not self.is_running:
            return self.get_status_payload(status="offline")
        if self.is_speaking:
            return self.get_status_payload(status="speaking")
        return self._emit_state("listening" if self._setup_complete else "connecting", force=True)

    def start(self, *, mode: str | None = None, language: str | None = None) -> bool:
        with self._lifecycle_lock:
            if mode is not None:
                if str(mode).strip().lower() == "off":
                    self.stop()
                    return False
                self.mode = normalize_live_mode(mode)
                if self._noise_gate_env_override is None:
                    self.noise_gate_enabled = self.mode == "hands_free"
            if language is not None:
                self.language = normalize_live_language(language)

            if not self.api_key:
                self._emit_state(
                    "error",
                    force=True,
                    error_code="GEMINI_API_KEY_MISSING",
                    error="GEMINI_API_KEY não configurada. Define a chave para utilizar o Gemini Live.",
                )
                return False

            if self.is_running and self.thread is not None and self.thread.is_alive():
                return True

            self._cancel_pending_timers()
            self._session_seq += 1
            self._single_turn_completed = False
            self._discard_turn_audio = False
            self._user_transcript_parts.clear()
            self._assistant_transcript_parts.clear()
            self._fallback_text_parts.clear()
            self._preroll_frames.clear()
            self._idle_preroll_frames.clear()
            self._idle_hangover_remaining_ms = 0.0
            self.interrupt_speech_ms = 0.0
            self.is_running = True
            self.speaker_buffer.clear()
            self._playback_active = False

            self._emit_state("preparing", force=True)

            session_seq = self._session_seq

            def start_loop() -> None:
                loop = asyncio.new_event_loop()
                self.loop = loop
                asyncio.set_event_loop(loop)
                try:
                    try:
                        loop.run_until_complete(self._runner())
                    except Exception as exc:
                        print(f"GeminiLive runner failed (seq={session_seq}): {exc}")
                        if self.is_running:
                            self._emit_state(
                                "error",
                                force=True,
                                error_code="GEMINI_RUNNER_FAILED",
                                error=str(exc),
                            )
                            self.is_running = False
                        self.cleanup(emit_offline=False)
                    pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
                    for task in pending:
                        task.cancel()
                    if pending:
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    loop.run_until_complete(loop.shutdown_asyncgens())
                finally:
                    if self.loop is loop:
                        self.loop = None
                    loop.close()

            self.thread = threading.Thread(
                target=start_loop,
                name=f"jarvis-gemini-live-{session_seq}",
                daemon=True,
            )
            self.thread.start()
            return True

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._cancel_pending_timers()
            self.is_running = False
            self._enqueue_shutdown_sentinel()
            thread = self.thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)
        if thread is None or not thread.is_alive():
            self.cleanup(emit_offline=True)

    def close(self) -> None:
        self.stop()

    def toggle(
        self,
        active: bool | None = None,
        *,
        mode: str | None = None,
        language: str | None = None,
    ) -> bool:
        target = (not self.is_running) if active is None else bool(active)
        if target:
            return self.start(mode=mode, language=language)
        self.stop()
        return False

    def cleanup(self, *, emit_offline: bool = True) -> None:
        self._cancel_pending_timers()
        self.stop_speaking(emit=False, suppress_turn_audio=False)
        for task in list(self._inflight_tool_tasks.values()):
            if not task.done():
                task.cancel()
        self._inflight_tool_tasks.clear()
        self.send_queue = None
        self._setup_complete = False
        self._turn_in_progress = False
        self._preroll_frames.clear()
        self._idle_preroll_frames.clear()
        self._idle_hangover_remaining_ms = 0.0
        self.interrupt_speech_ms = 0.0
        self._close_audio_streams()
        self.ws = None
        self.loop = None
        if emit_offline and self.status != "offline":
            self._emit_state("offline", force=True)
