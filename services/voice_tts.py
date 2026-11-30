"""Local offline Text-to-Speech (TTS) engine for JARVIS OS.

Supports:
1. Windows Native Speech (WinRT OneCore + SAPI5) -> WAV PCM -> sounddevice playback (0 extra bundle size, PT-PT + EN offline).
2. Optional local Piper ONNX models when placed in ``models/piper`` or installed cleanly.
3. Injectable synth/playback hooks for deterministic unit testing and instant interruption (<30ms).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
import uuid
import wave

import numpy as np

try:
    import sounddevice as sd  # type: ignore
except Exception:  # pragma: no cover - optional in minimal headless environments
    sd = None  # type: ignore

try:
    from piper.voice import PiperVoice  # type: ignore
except Exception:  # pragma: no cover - optional neural backend
    PiperVoice = None  # type: ignore


_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:https?://|file://|/)[^\)]+\)")
_URL_RE = re.compile(r"https?://[^\s\)\]>]+", re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_MD_DECOR_RE = re.compile(r"(^|\s)[#>*_~]+(?=\s|\S)")
_WHITESPACE_RE = re.compile(r"\s+")

_PT_STOPWORDS_RE = re.compile(
    r"\b(?:que|não|nao|com|para|uma|uns|umas|dos|das|pelo|pela|está|estão|estou|olá|ola|"
    r"sim|obrigado|notas|ficheiro|projeto|sistema|você|tu|também|tambem|aqui|agora)\b",
    re.IGNORECASE,
)
_EN_STOPWORDS_RE = re.compile(
    r"\b(?:the|is|are|and|with|for|that|this|you|your|have|from|what|how|please|hello|"
    r"yes|notes|file|project|system|also|here|now|would|should)\b",
    re.IGNORECASE,
)
_PT_DIACRITIC_RE = re.compile(r"[çãõáàâéêíóôúÇÃÕÁÀÂÉÊÍÓÔÚ]")


def normalize_tts_language(language: str | None) -> str:
    raw = str(language or "auto").strip().lower()
    if raw.startswith("pt"):
        return "pt"
    if raw.startswith("en"):
        return "en"
    return "auto"


def detect_tts_language(
    text: str,
    preferred: str = "auto",
    *,
    fallback: str = "pt",
) -> str:
    norm_pref = normalize_tts_language(preferred)
    if norm_pref in ("pt", "en"):
        return norm_pref

    sample = str(text or "")[:600]
    pt_score = len(_PT_STOPWORDS_RE.findall(sample)) + (2 * len(_PT_DIACRITIC_RE.findall(sample)))
    en_score = len(_EN_STOPWORDS_RE.findall(sample))
    if pt_score > en_score:
        return "pt"
    if en_score > pt_score:
        return "en"
    fb = normalize_tts_language(fallback)
    return fb if fb in ("pt", "en") else "pt"


def prepare_tts_text(raw_text: str, *, max_chars: int = 850, language: str = "pt") -> str:
    """Convert rich Markdown/assistant output into clean natural prose safe for speech synthesis."""
    text = str(raw_text or "").strip()
    if not text:
        return ""

    code_note = (
        " Codigo disponível no painel de chat. "
        if detect_tts_language(text, language) == "pt"
        else " Code snippet available in chat. "
    )
    text = _CODE_BLOCK_RE.sub(code_note, text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _URL_RE.sub("", text)
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = re.sub(r"^\s*#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*•]+\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_~|>]+", " ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if not text:
        return ""

    if len(text) <= max_chars:
        return text

    clipped = text[:max_chars]
    last_stop = max(clipped.rfind(". "), clipped.rfind("! "), clipped.rfind("? "))
    if last_stop >= int(max_chars * 0.45):
        return clipped[: last_stop + 1].strip()
    last_space = clipped.rfind(" ")
    if last_space > 0:
        return clipped[:last_space].strip() + "..."
    return clipped.strip() + "..."


@dataclass(slots=True)
class TtsAudioPayload:
    pcm: np.ndarray
    sample_rate: int
    duration_sec: float
    language: str
    backend: str


def decode_wav_bytes(wav_bytes: bytes) -> tuple[np.ndarray, int, float]:
    """Decode RIFF PCM WAV bytes into float32 mono samples, sample_rate, duration_sec."""
    if not wav_bytes:
        raise ValueError("Empty WAV payload")
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = int(wf.getframerate() or 16000)
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)

    if not raw or framerate <= 0:
        raise ValueError("WAV contains no PCM frames")

    if sampwidth == 2:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 1:
        arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 4:
        arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth}")

    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)

    duration = float(len(arr)) / float(framerate)
    return arr.astype(np.float32, copy=False), framerate, duration


_PS_SYNTH_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Speech
[Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null

$asTaskStream = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethodDefinition } |
    Select-Object -First 1

$winrt = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
$sapi = New-Object System.Speech.Synthesis.SpeechSynthesizer

$winrtVoices = @()
foreach ($wv in [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices) {
    if ($null -ne $wv -and -not [string]::IsNullOrWhiteSpace($wv.Language)) {
        $winrtVoices += @{ lang = [string]$wv.Language; name = [string]$wv.DisplayName; voice = $wv }
    }
}
$sapiVoices = @()
foreach ($sv in $sapi.GetInstalledVoices()) {
    if ($null -ne $sv -and $sv.Enabled -and $null -ne $sv.VoiceInfo -and $null -ne $sv.VoiceInfo.Culture) {
        $sapiVoices += @{ lang = [string]$sv.VoiceInfo.Culture.Name; name = [string]$sv.VoiceInfo.Name }
    }
}

[Console]::Out.WriteLine("READY")
[Console]::Out.Flush()

while ($line = [Console]::In.ReadLine()) {
    if ($line -eq "QUIT") { break }
    $parts = $line.Split("|", 3)
    if ($parts.Count -lt 3) {
        [Console]::Out.WriteLine("ERR|invalid_request")
        [Console]::Out.Flush()
        continue
    }
    $reqLang = $parts[0].Trim().ToLowerInvariant()
    $outPath = $parts[1]
    $b64Text = $parts[2]
    try {
        $text = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64Text))
        $pickedWinrt = $winrtVoices | Where-Object { $_.lang.ToLowerInvariant().StartsWith($reqLang) } | Select-Object -First 1
        if ($null -ne $pickedWinrt) {
            $winrt.Voice = $pickedWinrt.voice
            $op = $winrt.SynthesizeTextToStreamAsync($text)
            $t = $asTaskStream.MakeGenericMethod([Windows.Media.SpeechSynthesis.SpeechSynthesisStream]).Invoke($null, @($op))
            $t.Wait()
            $stream = $t.Result
            $size = [uint32]$stream.Size
            $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
            $op2 = $reader.LoadAsync($size)
            $t2 = $asTaskStream.MakeGenericMethod([uint32]).Invoke($null, @($op2))
            $t2.Wait() | Out-Null
            $bytes = New-Object byte[] $size
            $reader.ReadBytes($bytes)
            [System.IO.File]::WriteAllBytes($outPath, $bytes)
            $reader.Dispose()
            $stream.Dispose()
            [Console]::Out.WriteLine("OK|winrt:" + $pickedWinrt.name)
            [Console]::Out.Flush()
            continue
        }

        $pickedSapi = $sapiVoices | Where-Object { $_.lang.ToLowerInvariant().StartsWith($reqLang) } | Select-Object -First 1
        if ($null -eq $pickedSapi -and $sapiVoices.Count -gt 0) {
            $pickedSapi = $sapiVoices[0]
        }
        if ($null -ne $pickedSapi) {
            $sapi.SelectVoice($pickedSapi.name)
            $sapi.SetOutputToWaveFile($outPath)
            $sapi.Speak($text)
            $sapi.SetOutputToNull()
            [Console]::Out.WriteLine("OK|sapi5:" + $pickedSapi.name)
            [Console]::Out.Flush()
            continue
        }

        if ($winrtVoices.Count -gt 0) {
            $winrt.Voice = $winrtVoices[0].voice
            $op = $winrt.SynthesizeTextToStreamAsync($text)
            $t = $asTaskStream.MakeGenericMethod([Windows.Media.SpeechSynthesis.SpeechSynthesisStream]).Invoke($null, @($op))
            $t.Wait()
            $stream = $t.Result
            $size = [uint32]$stream.Size
            $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
            $op2 = $reader.LoadAsync($size)
            $t2 = $asTaskStream.MakeGenericMethod([uint32]).Invoke($null, @($op2))
            $t2.Wait() | Out-Null
            $bytes = New-Object byte[] $size
            $reader.ReadBytes($bytes)
            [System.IO.File]::WriteAllBytes($outPath, $bytes)
            $reader.Dispose()
            $stream.Dispose()
            [Console]::Out.WriteLine("OK|winrt:" + $winrtVoices[0].name)
            [Console]::Out.Flush()
            continue
        }

        [Console]::Out.WriteLine("ERR|no_windows_voice_available")
        [Console]::Out.Flush()
    } catch {
        [Console]::Out.WriteLine("ERR|" + $_.Exception.Message.Replace("`r", " ").Replace("`n", " "))
        [Console]::Out.Flush()
    }
}
"""


class _WindowsNativeSpeechHelper:
    """Persistent hidden PowerShell WinRT/SAPI5 WAV synthesizer with zero orphan lifecycle."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._encoded_cmd = base64.b64encode(_PS_SYNTH_SCRIPT.encode("utf-16le")).decode("ascii")

    def _spawn_locked(self) -> subprocess.Popen[str]:
        if sys.platform != "win32":
            raise RuntimeError("Windows native TTS only runs on win32")
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        proc = subprocess.Popen(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-EncodedCommand",
                self._encoded_cmd,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creation_flags,
        )
        assert proc.stdout is not None
        ready_box: list[str] = []

        def _read_ready() -> None:
            try:
                ready_box.append(proc.stdout.readline().strip())  # type: ignore[union-attr]
            except Exception:
                ready_box.append("")

        t = threading.Thread(target=_read_ready, daemon=True)
        t.start()
        t.join(timeout=8.0)
        if not ready_box or ready_box[0] != "READY":
            self._terminate_proc(proc)
            raise RuntimeError("Windows TTS helper failed to initialize within 8s")
        self._proc = proc
        return proc

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[str] | None) -> None:
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.write("QUIT\n")
                proc.stdin.flush()
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=0.4)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass

    def synthesize_wav(self, text: str, language: str = "pt") -> tuple[bytes, str]:
        req_lang = "pt" if str(language).lower().startswith("pt") else "en"
        b64_text = base64.b64encode(text.encode("utf-8")).decode("ascii")
        fd, wav_path = tempfile.mkstemp(prefix="jarvis_tts_", suffix=".wav")
        os.close(fd)
        try:
            with self._lock:
                for attempt in range(2):
                    proc = self._proc
                    if proc is None or proc.poll() is not None:
                        proc = self._spawn_locked()
                    try:
                        assert proc.stdin is not None and proc.stdout is not None
                        proc.stdin.write(f"{req_lang}|{wav_path}|{b64_text}\n")
                        proc.stdin.flush()
                        resp_box: list[str] = []

                        def _read_line() -> None:
                            try:
                                resp_box.append(proc.stdout.readline().strip())  # type: ignore[union-attr]
                            except Exception:
                                resp_box.append("")

                        rt = threading.Thread(target=_read_line, daemon=True)
                        rt.start()
                        rt.join(timeout=15.0)
                        resp = resp_box[0] if resp_box else ""
                        if resp.startswith("OK|"):
                            backend_name = resp[3:] or "windows_native"
                            with open(wav_path, "rb") as fh:
                                wav_bytes = fh.read()
                            return wav_bytes, backend_name
                        if resp.startswith("ERR|"):
                            raise RuntimeError(resp[4:])
                        raise RuntimeError("Windows TTS helper timed out or closed unexpectedly")
                    except Exception:
                        self._terminate_proc(self._proc)
                        self._proc = None
                        if attempt == 1:
                            raise
            raise RuntimeError("Windows TTS synthesis failed")
        finally:
            try:
                if os.path.exists(wav_path):
                    os.remove(wav_path)
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        self._terminate_proc(proc)


class LocalTtsEngine:
    """Interruptible local TTS engine with anti-echo playback tracking and clean shutdown."""

    def __init__(
        self,
        *,
        default_language: str = "auto",
        synth_fn: Callable[[str, str], TtsAudioPayload] | None = None,
        playback_fn: Callable[[np.ndarray, int, threading.Event], bool] | None = None,
        on_speaking_start: Callable[[str, str], Any] | None = None,
        on_speaking_end: Callable[[bool], Any] | None = None,
        on_error: Callable[[str], Any] | None = None,
        piper_models_dir: str | Path | None = None,
    ) -> None:
        self.default_language = normalize_tts_language(default_language)
        self._custom_synth_fn = synth_fn
        self._custom_playback_fn = playback_fn
        self.on_speaking_start = on_speaking_start
        self.on_speaking_end = on_speaking_end
        self.on_error = on_error
        self.piper_models_dir = Path(piper_models_dir) if piper_models_dir else self._resolve_piper_dir()

        self._helper: _WindowsNativeSpeechHelper | None = (
            _WindowsNativeSpeechHelper() if (synth_fn is None and sys.platform == "win32") else None
        )
        self._piper_cache: dict[str, Any] = {}
        self._state_lock = threading.Lock()
        self._playback_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._speaking = False
        self._last_speaking_end_monotonic = 0.0
        self._active_utterance_id = ""
        self._active_thread: threading.Thread | None = None
        self._backend_name = self._detect_backend_label()

    @staticmethod
    def _resolve_piper_dir() -> Path | None:
        env_dir = str(os.getenv("VOICE_PIPER_MODELS_DIR") or "").strip()
        if env_dir and os.path.isdir(env_dir):
            return Path(env_dir)
        project_root = str(os.getenv("JARVIS_PROJECT_ROOT") or "").strip()
        if project_root:
            cand = Path(project_root) / "models" / "piper"
            if cand.is_dir():
                return cand
        return None

    def _detect_backend_label(self) -> str:
        if self._custom_synth_fn is not None:
            return "custom_local_tts"
        if PiperVoice is not None and self.piper_models_dir and list(self.piper_models_dir.glob("**/*.onnx")):
            return "piper_onnx"
        if sys.platform == "win32":
            return "windows_native_speech"
        return "unavailable"

    @property
    def is_available(self) -> bool:
        if self._custom_synth_fn is not None:
            return True
        if PiperVoice is not None and self.piper_models_dir and any(self.piper_models_dir.glob("**/*.onnx")):
            return True
        return sys.platform == "win32" and sd is not None

    @property
    def backend_name(self) -> str:
        return self._backend_name

    @property
    def is_speaking(self) -> bool:
        with self._state_lock:
            return self._speaking

    def in_echo_cooldown(self, cooldown_sec: float = 0.45) -> bool:
        with self._state_lock:
            if self._speaking:
                return True
            if self._last_speaking_end_monotonic <= 0:
                return False
            return (time.monotonic() - self._last_speaking_end_monotonic) < max(0.0, cooldown_sec)

    def _find_piper_model(self, lang: str) -> Path | None:
        if PiperVoice is None or self.piper_models_dir is None or not self.piper_models_dir.is_dir():
            return None
        prefix = "pt" if lang == "pt" else "en"
        for onnx_file in sorted(self.piper_models_dir.glob("**/*.onnx")):
            if onnx_file.name.lower().startswith(prefix):
                return onnx_file
        return None

    def synthesize(self, text: str, language: str = "auto") -> TtsAudioPayload:
        resolved_lang = detect_tts_language(text, language, fallback="pt")
        clean_text = prepare_tts_text(text, language=resolved_lang)
        if not clean_text:
            raise ValueError("Nothing speakable after markdown sanitization")

        if self._custom_synth_fn is not None:
            return self._custom_synth_fn(clean_text, resolved_lang)

        piper_model = self._find_piper_model(resolved_lang)
        if piper_model is not None and PiperVoice is not None:
            voice = self._piper_cache.get(str(piper_model))
            if voice is None:
                voice = PiperVoice.load(str(piper_model))
                self._piper_cache[str(piper_model)] = voice
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                voice.synthesize_wav(clean_text, wf)
            pcm, sr, dur = decode_wav_bytes(buf.getvalue())
            self._backend_name = f"piper:{piper_model.stem}"
            return TtsAudioPayload(pcm=pcm, sample_rate=sr, duration_sec=dur, language=resolved_lang, backend=self._backend_name)

        if self._helper is not None:
            wav_bytes, backend_name = self._helper.synthesize_wav(clean_text, resolved_lang)
            pcm, sr, dur = decode_wav_bytes(wav_bytes)
            self._backend_name = backend_name
            return TtsAudioPayload(pcm=pcm, sample_rate=sr, duration_sec=dur, language=resolved_lang, backend=backend_name)

        raise RuntimeError("Nenhuma engine TTS local disponível nesta plataforma.")

    def _play_pcm_interruptible(
        self,
        pcm: np.ndarray,
        sample_rate: int,
        cancel_ev: threading.Event,
    ) -> bool:
        """Play float32 PCM samples cleanly, returning True if interrupted before natural end."""
        if self._custom_playback_fn is not None:
            return bool(self._custom_playback_fn(pcm, sample_rate, cancel_ev))
        if sd is None:
            raise RuntimeError("sounddevice indisponível para reprodução de áudio TTS.")
        if cancel_ev.is_set():
            return True

        sd.stop()
        sd.play(pcm, samplerate=sample_rate, blocking=False)
        est_duration = max(0.05, float(len(pcm)) / float(max(1, sample_rate)))
        deadline = time.monotonic() + est_duration + 0.35
        while time.monotonic() < deadline:
            if cancel_ev.is_set():
                try:
                    sd.stop()
                except Exception:
                    pass
                return True
            try:
                stream = sd.get_stream()
                if stream is not None and not getattr(stream, "active", False):
                    return False
            except Exception:
                pass
            time.sleep(0.025)
        try:
            sd.stop()
        except Exception:
            pass
        return cancel_ev.is_set()

    def speak(
        self,
        text: str,
        *,
        language: str | None = None,
        blocking: bool = True,
        on_complete: Callable[[bool], Any] | None = None,
    ) -> str | None:
        """Synthesize and play text locally, interrupting any prior utterance cleanly."""
        target_lang = language or self.default_language
        resolved_lang = detect_tts_language(text, target_lang, fallback="pt")
        clean_text = prepare_tts_text(text, language=resolved_lang)
        if not clean_text:
            if on_complete:
                try:
                    on_complete(False)
                except Exception:
                    pass
            return None

        self.interrupt(wait=True)
        utterance_id = f"tts_{uuid.uuid4().hex[:10]}"
        cancel_ev = threading.Event()
        with self._state_lock:
            self._cancel_event = cancel_ev
            self._active_utterance_id = utterance_id

        def _worker() -> None:
            interrupted = False
            started_speaking = False
            try:
                payload = self.synthesize(clean_text, resolved_lang)
                if cancel_ev.is_set():
                    interrupted = True
                    return
                with self._state_lock:
                    if self._active_utterance_id != utterance_id or cancel_ev.is_set():
                        interrupted = True
                        return
                    self._speaking = True
                    started_speaking = True
                if self.on_speaking_start:
                    try:
                        self.on_speaking_start(clean_text, payload.language)
                    except Exception:
                        pass
                with self._playback_lock:
                    interrupted = self._play_pcm_interruptible(
                        payload.pcm, payload.sample_rate, cancel_ev
                    )
            except Exception as exc:
                interrupted = True
                if self.on_error:
                    try:
                        self.on_error(str(exc))
                    except Exception:
                        pass
            finally:
                with self._state_lock:
                    if started_speaking or self._active_utterance_id == utterance_id:
                        self._speaking = False
                        self._last_speaking_end_monotonic = time.monotonic()
                        if self._active_utterance_id == utterance_id:
                            self._active_utterance_id = ""
                if started_speaking and self.on_speaking_end:
                    try:
                        self.on_speaking_end(bool(interrupted))
                    except Exception:
                        pass
                if on_complete:
                    try:
                        on_complete(bool(interrupted))
                    except Exception:
                        pass

        if blocking:
            _worker()
            return utterance_id

        thread = threading.Thread(
            target=_worker,
            name=f"jarvis-tts-{utterance_id}",
            daemon=True,
        )
        with self._state_lock:
            self._active_thread = thread
        thread.start()
        return utterance_id

    def interrupt(self, *, wait: bool = False, timeout: float = 1.5) -> bool:
        """Stop active synthesis or audio playback immediately."""
        with self._state_lock:
            was_active = self._speaking or bool(self._active_utterance_id)
            self._cancel_event.set()
            thread = self._active_thread
            self._active_thread = None
        if sd is not None and self._custom_playback_fn is None:
            try:
                sd.stop()
            except Exception:
                pass
        if wait and thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.1, timeout))
        return was_active

    def close(self) -> None:
        self.interrupt(wait=True, timeout=1.5)
        if self._helper is not None:
            self._helper.close()
