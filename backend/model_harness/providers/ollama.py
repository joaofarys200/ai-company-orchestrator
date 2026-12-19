from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import httpx

from backend.model_harness.contracts import (
    ModelRequest,
    ModelRoute,
    ModelUsage,
    OutputFormat,
    ProviderResult,
    ToolCall,
)


ProviderEventCallback = Callable[
    [str, Mapping[str, Any], str],
    None,
]


@dataclass(frozen=True)
class OllamaExecutionOptions:
    """Provider-specific transport controls carried by ModelRequest."""

    connect_timeout: float | None = None
    read_timeout: float | None = None
    write_timeout: float | None = None
    pool_timeout: float | None = None
    readiness_timeout: float | None = None
    keep_alive: str | None = None
    require_readiness: bool = False
    require_done: bool = False
    allow_reduced_context_retry: bool = True
    output_character_limit: int | None = None
    event_callback: ProviderEventCallback | None = None
    cancellation_check: Callable[[], bool] | None = None

    def emit(
        self,
        event: str,
        metadata: Mapping[str, Any] | None = None,
        status: str = "OBSERVED",
    ) -> None:
        if self.event_callback is not None:
            self.event_callback(event, dict(metadata or {}), status)


class OllamaProviderResponseError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        partial_response: bool = False,
    ):
        super().__init__(message)
        self.partial_response = partial_response


class OllamaModelNotFoundError(OllamaProviderResponseError):
    pass


class OllamaIncompleteResponseError(OllamaProviderResponseError):
    pass


class OllamaOutputLimitError(OllamaProviderResponseError):
    pass


class OllamaStructuredOutputUnsupportedError(
    OllamaProviderResponseError
):
    pass


_OLLAMA_GPU_SEM = threading.Semaphore(1)

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_IMAGE_MAX_WIDTH = 1024
DEFAULT_OLLAMA_IMAGE_MAX_BYTES = 220_000


def prepare_ollama_image(
    image_input: bytes | str,
    *,
    max_width: int = DEFAULT_OLLAMA_IMAGE_MAX_WIDTH,
    max_bytes: int = DEFAULT_OLLAMA_IMAGE_MAX_BYTES,
    image_format: str = "JPEG",
    quality: int = 78,
) -> str:
    """Deterministically resize/compress an image to bounded base64 for Ollama `/api/chat`.

    Accepts raw PNG/JPEG bytes, raw base64 strings, or `data:image/...;base64,...` data URLs.
    Returns clean base64 (without a `data:` prefix) bounded to `max_width` and `max_bytes`.
    """
    if isinstance(image_input, (bytes, bytearray)):
        raw_bytes = bytes(image_input)
    elif isinstance(image_input, str):
        cleaned = image_input.strip()
        if not cleaned:
            raise ValueError("Imagem base64 vazia.")
        if cleaned.startswith("data:") and "," in cleaned:
            cleaned = cleaned.split(",", 1)[1].strip()
        try:
            raw_bytes = base64.b64decode(cleaned, validate=True)
        except Exception as exc:
            raise ValueError(f"Imagem base64 invalida: {exc}") from exc
    else:
        raise TypeError("prepare_ollama_image requer bytes ou string base64.")

    if not raw_bytes:
        raise ValueError("Imagem vazia.")

    target_max_width = max(64, int(max_width))
    target_max_bytes = max(8_192, int(max_bytes))
    fmt = "PNG" if str(image_format or "").strip().upper() == "PNG" else "JPEG"

    try:
        from PIL import Image
    except ImportError:
        if len(raw_bytes) > target_max_bytes:
            raise ValueError(
                f"Imagem excede limite ({len(raw_bytes)} > {target_max_bytes} bytes) e Pillow indisponivel."
            )
        return base64.b64encode(raw_bytes).decode("ascii")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as src_img:
            img = src_img.copy()
    except Exception as exc:
        raise ValueError(f"Nao foi possivel descodificar imagem: {exc}") from exc

    if fmt == "JPEG":
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
    elif img.mode not in ("RGB", "RGBA", "L"):
        img = img.convert("RGBA")

    w, h = img.size
    if w > target_max_width or h > target_max_width:
        scale = min(target_max_width / max(w, 1), target_max_width / max(h, 1))
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        img = img.resize(new_size, Image.Resampling.LANCZOS)

    def _encode(candidate_img: Any, q: int, encode_fmt: str) -> bytes:
        buf = io.BytesIO()
        if encode_fmt == "JPEG":
            rgb = candidate_img.convert("RGB") if candidate_img.mode != "RGB" else candidate_img
            rgb.save(buf, format="JPEG", quality=q, optimize=True)
        else:
            candidate_img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    qualities = (max(35, min(95, int(quality))), 64, 50, 38) if fmt == "JPEG" else (quality,)
    working = img
    encoded = b""
    for _scale_round in range(4):
        for q in qualities:
            encoded = _encode(working, q, fmt)
            if len(encoded) <= target_max_bytes:
                return base64.b64encode(encoded).decode("ascii")
        if fmt == "PNG":
            # Fall back to JPEG compression if lossless PNG exceeds byte budget
            for q in (76, 60, 45):
                encoded = _encode(working, q, "JPEG")
                if len(encoded) <= target_max_bytes:
                    return base64.b64encode(encoded).decode("ascii")
        cw, ch = working.size
        if cw <= 160 or ch <= 160:
            break
        working = working.resize(
            (max(1, int(cw * 0.75)), max(1, int(ch * 0.75))),
            Image.Resampling.LANCZOS,
        )

    return base64.b64encode(encoded).decode("ascii")


class _IncrementalJsonTracker:
    """Tracks top-level JSON object/array closure in O(N) over streamed chunks."""

    def __init__(self) -> None:
        self._started = False
        self._depth = 0
        self._in_string = False
        self._escape = False
        self._open_char = ""
        self._close_char = ""

    def reset(self) -> None:
        self._started = False
        self._depth = 0
        self._in_string = False
        self._escape = False
        self._open_char = ""
        self._close_char = ""

    def feed(self, chunk: str) -> bool:
        """Returns True when a top-level `{...}` or `[...]` structure closes."""
        closed = False
        for ch in chunk:
            if not self._started:
                if ch == "{":
                    self._started = True
                    self._depth = 1
                    self._open_char, self._close_char = "{", "}"
                elif ch == "[":
                    self._started = True
                    self._depth = 1
                    self._open_char, self._close_char = "[", "]"
                continue

            if self._escape:
                self._escape = False
                continue
            if ch == "\\" and self._in_string:
                self._escape = True
                continue
            if ch == '"':
                self._in_string = not self._in_string
                continue
            if self._in_string:
                continue

            if ch == self._open_char:
                self._depth += 1
            elif ch == self._close_char:
                self._depth -= 1
                if self._depth == 0:
                    self._started = False
                    closed = True
        return closed


class OllamaChatProvider:
    """The only production HTTP transport for local Ollama inference."""

    name = "ollama"

    def __init__(
        self,
        *,
        base_url: str | None = None,
        default_model: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        keep_alive: str | None = None,
    ):
        raw_url = (
            base_url
            or os.getenv("OLLAMA_BASE_URL")
            or "http://127.0.0.1:11434"
        ).rstrip("/")
        if "://localhost:" in raw_url:
            raw_url = raw_url.replace("://localhost:", "://127.0.0.1:")
        self.base_url = raw_url
        self.default_model = (
            default_model
            or os.getenv("OLLAMA_MODEL")
            or "qwen3.5:9b"
        ).strip()
        self.transport = transport
        self.keep_alive = (
            keep_alive
            or os.getenv("OLLAMA_KEEP_ALIVE")
            or "30m"
        )

    def _ensure_local_daemon_running(self) -> bool:
        """Starts local `ollama serve` with Flash Attention & Q8_0 KV cache if not running."""
        if self.transport is not None:
            return False
        if "127.0.0.1" not in self.base_url and "localhost" not in self.base_url:
            return False
        import shutil
        import subprocess
        from backend.process_utils import (
            hidden_startupinfo,
            log_process_event,
            no_window_creationflags,
            rotate_and_open_process_log_handle,
        )

        ollama_bin = shutil.which("ollama")
        if not ollama_bin:
            local_appdata = os.getenv("LOCALAPPDATA") or ""
            candidate = os.path.join(local_appdata, "Programs", "Ollama", "ollama.exe")
            if os.path.isfile(candidate):
                ollama_bin = candidate
        if not ollama_bin:
            return False
        env = os.environ.copy()
        env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
        env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
        creationflags = no_window_creationflags(allow_breakaway=True)
        fallback_flags = no_window_creationflags(allow_breakaway=False)

        log_fh = None
        try:
            log_fh = rotate_and_open_process_log_handle("ollama.log")
            stdout_target: Any = log_fh
            stderr_target: Any = subprocess.STDOUT
        except Exception:
            stdout_target = subprocess.DEVNULL
            stderr_target = subprocess.DEVNULL

        cmd = [ollama_bin, "serve"]
        popen_kwargs: dict[str, Any] = {
            "env": env,
            "stdout": stdout_target,
            "stderr": stderr_target,
            "stdin": subprocess.DEVNULL,
            "close_fds": True,
            "creationflags": creationflags,
        }
        if os.name == "nt":
            popen_kwargs["startupinfo"] = hidden_startupinfo()

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
            log_process_event(
                "ollama_start",
                target=ollama_bin,
                args=cmd,
                pid=getattr(proc, "pid", None),
                creationflags=creationflags,
                extra={"log_file": "ollama.log", "breakaway": True},
            )
            return True
        except OSError as exc:
            if fallback_flags != creationflags:
                try:
                    popen_kwargs["creationflags"] = fallback_flags
                    proc = subprocess.Popen(cmd, **popen_kwargs)
                    log_process_event(
                        "ollama_start",
                        target=ollama_bin,
                        args=cmd,
                        pid=getattr(proc, "pid", None),
                        creationflags=fallback_flags,
                        extra={"log_file": "ollama.log", "breakaway": False},
                    )
                    return True
                except Exception as fallback_exc:
                    log_process_event(
                        "ollama_start_failed",
                        target=ollama_bin,
                        args=cmd,
                        creationflags=fallback_flags,
                        extra={"error": f"{type(fallback_exc).__name__}: {fallback_exc}"},
                    )
                    return False
            log_process_event(
                "ollama_start_failed",
                target=ollama_bin,
                args=cmd,
                creationflags=creationflags,
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )
            return False
        except Exception as exc:
            log_process_event(
                "ollama_start_failed",
                target=ollama_bin,
                args=cmd,
                creationflags=creationflags,
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )
            return False
        finally:
            if log_fh is not None:
                try:
                    log_fh.close()
                except OSError:
                    pass

    async def _wait_for_daemon_ready(self, timeout_seconds: float = 15.0) -> bool:
        """Polls `/api/tags` until the newly spawned Ollama daemon finishes GPU discovery."""
        from backend.process_utils import log_process_event

        deadline = time.monotonic() + max(timeout_seconds, 1.0)
        probe_timeout = httpx.Timeout(connect=1.5, read=2.0, write=1.5, pool=1.5)
        while time.monotonic() < deadline:
            try:
                async with self._client(probe_timeout) as client:
                    resp = await client.get("/api/tags")
                    if resp.status_code == 200:
                        log_process_event(
                            "ollama_ready",
                            target="ollama",
                            args=["/api/tags"],
                            extra={"base_url": self.base_url},
                        )
                        return True
            except Exception:
                pass
            await asyncio.sleep(0.4)
        log_process_event(
            "ollama_wait_timeout",
            target="ollama",
            args=["/api/tags"],
            extra={"base_url": self.base_url, "timeout_seconds": timeout_seconds},
        )
        return False

    async def warmup(self, model: str | None = None) -> bool:
        if not _OLLAMA_GPU_SEM.acquire(blocking=False):
            return True
        try:
            return await self._warmup_unlocked(model=model)
        finally:
            _OLLAMA_GPU_SEM.release()

    async def _warmup_unlocked(self, model: str | None = None) -> bool:
        """Sends a lightweight warmup probe to preload model weights into memory/VRAM."""
        target_model = (model or self.default_model).strip()
        default_ctx = int(os.getenv("OLLAMA_NUM_CTX", "8192"))
        for attempt in range(2):
            try:
                timeout = httpx.Timeout(connect=5.0, read=45.0, write=5.0, pool=5.0)
                async with self._client(timeout) as client:
                    resp = await client.post(
                        "/api/generate",
                        json={
                            "model": target_model,
                            "prompt": "ping",
                            "keep_alive": self.keep_alive,
                            "options": {"num_predict": 1, "num_ctx": default_ctx},
                        },
                    )
                    return resp.status_code < 400
            except Exception:
                if attempt == 0 and self._ensure_local_daemon_running():
                    await self._wait_for_daemon_ready()
                    continue
                return False
        return False

    async def generate(
        self,
        request: ModelRequest,
        route: ModelRoute,
        _progress,
    ) -> ProviderResult:
        options = self._execution_options(request)
        timeout_budget = float(request.execution_constraints.timeout_seconds or 300.0)
        deadline = time.monotonic() + max(timeout_budget, 30.0)
        while True:
            if options.cancellation_check is not None and options.cancellation_check():
                raise asyncio.CancelledError("Ollama generation cancelled before GPU lock.")
            if _OLLAMA_GPU_SEM.acquire(blocking=False):
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for local Ollama GPU lock.")
            await asyncio.sleep(0.05)
        try:
            return await self._generate_unlocked(request, route, _progress)
        finally:
            _OLLAMA_GPU_SEM.release()

    async def _run_with_cancellation_check(
        self,
        coro: Any,
        cancellation_check: Callable[[], bool] | None,
        *,
        poll_interval: float = 0.025,
    ) -> Any:
        if cancellation_check is None:
            return await coro
        if cancellation_check():
            coro.close()
            raise asyncio.CancelledError("Ollama operation cancelled by caller.")
        op_task = asyncio.create_task(coro)

        async def _watch_cancel() -> None:
            while not op_task.done():
                if cancellation_check():
                    return
                await asyncio.sleep(poll_interval)

        watch_task = asyncio.create_task(_watch_cancel())
        try:
            done, _ = await asyncio.wait(
                {op_task, watch_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if watch_task in done and not op_task.done() and cancellation_check():
                op_task.cancel()
                await asyncio.gather(op_task, return_exceptions=True)
                raise asyncio.CancelledError("Ollama operation cancelled by caller.")
            return await op_task
        except BaseException:
            if not op_task.done():
                op_task.cancel()
                await asyncio.gather(op_task, return_exceptions=True)
            raise
        finally:
            if not watch_task.done():
                watch_task.cancel()
            await asyncio.gather(watch_task, return_exceptions=True)

    async def _generate_unlocked(
        self,
        request: ModelRequest,
        route: ModelRoute,
        _progress,
    ) -> ProviderResult:
        options = self._execution_options(request)
        if options.cancellation_check is not None and options.cancellation_check():
            raise asyncio.CancelledError("Ollama generation cancelled before request.")
        readiness: dict[str, Any] = {}
        if options.require_readiness:
            readiness = await self._run_with_cancellation_check(
                self.inspect_model(route.model, options),
                options.cancellation_check,
            )

        payload = self._payload(request, route, options)
        timeout = self._timeout(request, options)
        started_daemon = False
        reduced_ctx_retried = False
        while True:
            if options.cancellation_check is not None and options.cancellation_check():
                raise asyncio.CancelledError("Ollama generation cancelled before HTTP dispatch.")
            try:
                async with self._client(timeout) as client:
                    if route.streaming:
                        result = await self._run_with_cancellation_check(
                            self._generate_streaming(
                                client,
                                payload,
                                options,
                            ),
                            options.cancellation_check,
                        )
                    else:
                        result = await self._run_with_cancellation_check(
                            self._generate_buffered(
                                client,
                                payload,
                                options,
                            ),
                            options.cancellation_check,
                        )
                break
            except httpx.ConnectError:
                if options.cancellation_check is not None and options.cancellation_check():
                    raise asyncio.CancelledError("Ollama generation cancelled after connect error.")
                if not started_daemon and self._ensure_local_daemon_running():
                    started_daemon = True
                    await self._run_with_cancellation_check(
                        self._wait_for_daemon_ready(),
                        options.cancellation_check,
                    )
                    continue
                raise
            except httpx.HTTPStatusError as exc:
                if (
                    options.allow_reduced_context_retry
                    and not reduced_ctx_retried
                    and exc.response.status_code >= 500
                    and (payload.get("options") or {}).get("num_ctx", 0) > 4096
                ):
                    reduced_ctx_retried = True
                    options.emit(
                        "ollama_500_retry_with_reduced_context",
                        {
                            "old_ctx": payload["options"]["num_ctx"],
                            "new_ctx": 4096,
                            "error": str(exc),
                        },
                    )
                    payload = dict(payload)
                    payload["options"] = dict(payload["options"])
                    payload["options"]["num_ctx"] = 4096
                    await asyncio.sleep(1.0)
                    continue
                raise
        if readiness:
            return ProviderResult(
                raw_text=result.raw_text,
                usage=result.usage,
                tool_calls=result.tool_calls,
                warnings=result.warnings,
                metadata={**dict(result.metadata), "readiness": readiness},
            )
        return result

    async def list_models(
        self,
        *,
        timeout_seconds: float = 1.5,
    ) -> list[dict[str, Any]]:
        """List locally installed Ollama models via the official provider transport."""
        timeout = httpx.Timeout(
            connect=min(timeout_seconds, 1.5),
            read=timeout_seconds,
            write=min(timeout_seconds, 5.0),
            pool=min(timeout_seconds, 1.5),
        )
        async with self._client(timeout) as client:
            response = await client.get("/api/tags")
            response.raise_for_status()
            models = (response.json() or {}).get("models") or []
            return [m for m in models if isinstance(m, dict)]

    async def inspect_model(
        self,
        model: str,
        options: OllamaExecutionOptions | None = None,
    ) -> dict[str, Any]:
        options = options or OllamaExecutionOptions()
        started = time.perf_counter()
        result: dict[str, Any] = {
            "service_available": False,
            "model_exists": False,
            "model_loaded": None,
        }
        options.emit(
            "readiness_check_started",
            {"model": model},
        )
        timeout_seconds = options.readiness_timeout or min(
            options.read_timeout or 120.0,
            15.0,
        )
        timeout = httpx.Timeout(
            connect=options.connect_timeout or min(15.0, timeout_seconds),
            read=timeout_seconds,
            write=options.write_timeout or min(30.0, timeout_seconds),
            pool=options.pool_timeout or min(15.0, timeout_seconds),
        )
        status = "FAILED"
        try:
            async with self._client(timeout) as client:
                try:
                    response = await client.get("/api/tags")
                except httpx.ConnectError:
                    if self._ensure_local_daemon_running():
                        await self._wait_for_daemon_ready()
                        response = await client.get("/api/tags")
                    else:
                        raise
                response.raise_for_status()
                result["service_available"] = True
                models = (response.json() or {}).get("models") or []
                selected = next(
                    (
                        item
                        for item in models
                        if str(
                            item.get("name")
                            or item.get("model")
                            or ""
                        )
                        == model
                    ),
                    None,
                )
                if selected is None:
                    raise OllamaModelNotFoundError(
                        f"O modelo configurado '{model}' nao existe."
                    )
                result["model_exists"] = True
                details = selected.get("details") or {}
                result["model_metadata"] = {
                    "family": details.get("family"),
                    "parameter_size": details.get("parameter_size"),
                    "quantization_level": details.get(
                        "quantization_level"
                    ),
                    "size_bytes": selected.get("size"),
                }
                try:
                    running = await client.get("/api/ps")
                    running.raise_for_status()
                    loaded = (running.json() or {}).get("models") or []
                    result["model_loaded"] = any(
                        str(
                            item.get("name")
                            or item.get("model")
                            or ""
                        )
                        == model
                        for item in loaded
                    )
                except httpx.HTTPError:
                    result["model_loaded"] = None
            status = "COMPLETED"
            return result
        finally:
            result["duration"] = round(
                time.perf_counter() - started,
                4,
            )
            options.emit(
                "readiness_check_completed",
                result,
                status,
            )

    def _client(self, timeout: httpx.Timeout) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            transport=self.transport,
        )

    def _timeout(
        self,
        request: ModelRequest,
        options: OllamaExecutionOptions,
    ) -> httpx.Timeout:
        total = (
            options.read_timeout
            or request.execution_constraints.timeout_seconds
            or 120.0
        )
        return httpx.Timeout(
            connect=options.connect_timeout or min(4.0, total),
            read=total,
            write=options.write_timeout or min(30.0, total),
            pool=options.pool_timeout or min(5.0, total),
        )

    async def _generate_buffered(
        self,
        client: httpx.AsyncClient,
        payload: Mapping[str, Any],
        options: OllamaExecutionOptions,
    ) -> ProviderResult:
        options.emit("http_request_started", {"stream": False})
        response = await client.post("/api/chat", json=dict(payload))
        options.emit(
            "response_headers_received",
            {"status_code": response.status_code},
            "COMPLETED" if response.status_code < 400 else "FAILED",
        )
        self._raise_for_status(response, payload)
        envelope = response.json()
        return self._provider_result(envelope)

    async def _generate_streaming(
        self,
        client: httpx.AsyncClient,
        payload: Mapping[str, Any],
        options: OllamaExecutionOptions,
    ) -> ProviderResult:
        started = time.perf_counter()
        parts: list[str] = []
        calls: list[Mapping[str, Any]] = []
        metrics: dict[str, Any] = {}
        first_chunk_at: float | None = None
        first_content_at: float | None = None
        first_valid_json_at: float | None = None
        json_tracker = _IncrementalJsonTracker()
        output_length = 0
        last_chunk_at: float | None = None
        max_chunk_gap = 0.0
        chunk_count = 0
        response_bytes = 0
        done = False
        done_reason = ""

        options.emit("http_request_started", {"stream": True})
        async with client.stream(
            "POST",
            "/api/chat",
            json=dict(payload),
        ) as response:
            options.emit(
                "response_headers_received",
                {"status_code": response.status_code},
                "COMPLETED" if response.status_code < 400 else "FAILED",
            )
            if response.status_code >= 400:
                await response.aread()
                self._raise_for_status(response, payload)
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                now = time.perf_counter()
                chunk_count += 1
                response_bytes += len(line.encode("utf-8"))
                if first_chunk_at is None:
                    first_chunk_at = now
                    options.emit("first_response_byte")
                    options.emit("first_http_chunk")
                if last_chunk_at is not None:
                    max_chunk_gap = max(
                        max_chunk_gap,
                        now - last_chunk_at,
                    )
                last_chunk_at = now
                try:
                    chunk = json.loads(line)
                except ValueError as exc:
                    raise OllamaProviderResponseError(
                        "Ollama devolveu um chunk de streaming invalido.",
                        partial_response=bool(parts),
                    ) from exc
                if chunk.get("error"):
                    raise OllamaProviderResponseError(
                        "Ollama devolveu erro durante a geracao.",
                        partial_response=bool(parts),
                    )
                if options.cancellation_check is not None and options.cancellation_check():
                    raise asyncio.CancelledError("Ollama stream cancelled by caller.")
                message = chunk.get("message") or {}
                content = str(message.get("content") or "")
                if content:
                    if first_content_at is None:
                        first_content_at = now
                        options.emit("first_nonempty_content")
                    parts.append(content)
                    output_length += len(content)
                    if first_valid_json_at is None and json_tracker.feed(content):
                        try:
                            json.loads("".join(parts))
                        except (TypeError, ValueError):
                            json_tracker.reset()
                        else:
                            first_valid_json_at = now
                            options.emit("first_valid_json_object")
                raw_calls = message.get("tool_calls")
                if isinstance(raw_calls, list):
                    calls.extend(
                        item
                        for item in raw_calls
                        if isinstance(item, Mapping)
                    )
                options.emit(
                    "stream_progress",
                    {
                        "chunks": chunk_count,
                        "content_chars": output_length,
                        "delta": content,
                    },
                )
                if (
                    options.output_character_limit is not None
                    and output_length > options.output_character_limit
                ):
                    raise OllamaOutputLimitError(
                        "A resposta excedeu o limite configurado.",
                        partial_response=True,
                    )
                if chunk.get("done") is True:
                    done = True
                    done_reason = str(chunk.get("done_reason") or "")
                    metrics = {
                        key: chunk.get(key)
                        for key in (
                            "prompt_eval_count",
                            "prompt_eval_duration",
                            "eval_count",
                            "eval_duration",
                            "load_duration",
                            "total_duration",
                        )
                        if key in chunk
                    }
                    break

        if options.require_done and not done:
            raise OllamaIncompleteResponseError(
                "O streaming terminou sem done=true.",
                partial_response=bool(parts),
            )
        if done_reason.casefold() == "length":
            raise OllamaOutputLimitError(
                "O modelo terminou por atingir o limite de output.",
                partial_response=bool(parts),
            )
        stream_metrics = {
            "first_response_byte_ms": (
                round((first_chunk_at - started) * 1000, 3)
                if first_chunk_at is not None
                else None
            ),
            "first_chunk_ms": (
                round((first_chunk_at - started) * 1000, 3)
                if first_chunk_at is not None
                else None
            ),
            "first_content_ms": (
                round((first_content_at - started) * 1000, 3)
                if first_content_at is not None
                else None
            ),
            "first_valid_json_ms": (
                round((first_valid_json_at - started) * 1000, 3)
                if first_valid_json_at is not None
                else None
            ),
            "max_chunk_gap_ms": round(max_chunk_gap * 1000, 3),
            "chunk_count": chunk_count,
            "bytes_received": response_bytes,
            "content_characters": sum(len(part) for part in parts),
            "done": done,
            "done_reason": done_reason,
            **metrics,
        }
        options.emit("stream_completed", stream_metrics, "COMPLETED")
        envelope = {
            "message": {
                "content": "".join(parts),
                "tool_calls": calls,
            },
            **stream_metrics,
        }
        return self._provider_result(envelope)

    @staticmethod
    def _extract_error_detail(body: str) -> str:
        text = str(body or "").strip()
        if not text:
            return ""
        try:
            parsed = json.loads(text)
            if isinstance(parsed, Mapping) and parsed.get("error"):
                text = str(parsed["error"]).strip()
        except Exception:
            pass
        compact = " ".join(text.split())
        if len(compact) > 360:
            compact = compact[:357] + "..."
        return compact

    @staticmethod
    def _raise_for_status(
        response: httpx.Response,
        payload: Mapping[str, Any],
    ) -> None:
        if response.status_code < 400:
            return
        body = response.text
        has_schema = isinstance(payload.get("format"), Mapping)
        lowered = body.casefold()
        if has_schema and (
            "schema" in lowered
            and (
                "not supported" in lowered
                or "unsupported" in lowered
                or "invalid format" in lowered
            )
        ):
            raise OllamaStructuredOutputUnsupportedError(
                "O provider rejeitou structured output com JSON Schema."
            )
        detail = OllamaChatProvider._extract_error_detail(body)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if detail:
                raise httpx.HTTPStatusError(
                    f"{exc} ({detail})",
                    request=exc.request,
                    response=exc.response,
                ) from None
            raise

    def _provider_result(
        self,
        envelope: Mapping[str, Any],
    ) -> ProviderResult:
        message = envelope.get("message") or {}
        raw_text = str(message.get("content") or "")
        input_tokens = self._optional_int(
            envelope.get("prompt_eval_count")
        )
        output_tokens = self._optional_int(envelope.get("eval_count"))
        total_tokens = (
            input_tokens + output_tokens
            if input_tokens is not None and output_tokens is not None
            else None
        )
        warnings: list[str] = []
        if envelope.get("done") is False:
            warnings.append("ollama_response_not_done")
        return ProviderResult(
            raw_text=raw_text,
            usage=ModelUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
            ),
            tool_calls=self._tool_calls(message.get("tool_calls")),
            warnings=tuple(warnings),
            metadata={
                "done": envelope.get("done"),
                "done_reason": envelope.get("done_reason"),
                "total_duration": envelope.get("total_duration"),
                "load_duration": envelope.get("load_duration"),
                "prompt_eval_duration": envelope.get(
                    "prompt_eval_duration"
                ),
                "eval_duration": envelope.get("eval_duration"),
                "chunk_count": envelope.get("chunk_count"),
                "bytes_received": envelope.get("bytes_received"),
                "first_response_byte_ms": envelope.get(
                    "first_response_byte_ms"
                ),
                "first_chunk_ms": envelope.get("first_chunk_ms"),
                "first_content_ms": envelope.get("first_content_ms"),
                "first_valid_json_ms": envelope.get(
                    "first_valid_json_ms"
                ),
                "max_chunk_gap_ms": envelope.get("max_chunk_gap_ms"),
            },
        )

    def _payload(
        self,
        request: ModelRequest,
        route: ModelRoute,
        options: OllamaExecutionOptions | None = None,
    ) -> dict[str, Any]:
        user_prompt = self._user_prompt_with_context(request)
        messages = self._conversation_messages(request, user_prompt)
        payload: dict[str, Any] = {
            "model": route.model,
            "messages": messages,
            "stream": route.streaming,
            "think": route.thinking,
            "keep_alive": (
                options.keep_alive
                if options is not None and options.keep_alive
                else self.keep_alive
            ),
            "options": {
                "temperature": request.temperature,
                "num_ctx": request.max_context_tokens or int(os.getenv("OLLAMA_NUM_CTX", "8192")),
                "num_predict": request.max_output_tokens or int(os.getenv("OLLAMA_NUM_PREDICT", "4096")),
                "num_batch": int(os.getenv("OLLAMA_NUM_BATCH", "512")),
            },
        }
        thread_cfg = os.getenv("OLLAMA_NUM_THREAD")
        if thread_cfg and thread_cfg.isdigit():
            payload["options"]["num_thread"] = int(thread_cfg)
        else:
            payload["options"]["num_thread"] = min(8, max(2, (os.cpu_count() or 4) - 1))

        top_p = request.metadata.get("top_p")
        if isinstance(top_p, (int, float)) and not isinstance(top_p, bool):
            payload["options"]["top_p"] = float(top_p)
        seed = request.metadata.get("seed")
        if isinstance(seed, int) and not isinstance(seed, bool):
            payload["options"]["seed"] = seed

        expected = request.expected_output
        if expected is not None:
            if (
                expected.format == OutputFormat.JSON_SCHEMA
                and expected.schema is not None
            ):
                payload["format"] = dict(expected.schema)
            elif expected.format == OutputFormat.JSON:
                payload["format"] = "json"

        tool_schemas = request.metadata.get("tool_schemas")
        if request.allowed_tools and isinstance(tool_schemas, (list, tuple)):
            allowed = set(request.allowed_tools)
            selected = [
                dict(item)
                for item in tool_schemas
                if isinstance(item, Mapping)
                and self._tool_schema_name(item) in allowed
            ]
            if selected:
                payload["tools"] = selected
        return payload

    def _user_prompt_with_context(self, request: ModelRequest) -> str:
        user_prompt = request.user_prompt
        if not request.context.items:
            return user_prompt
        context_payload = [
            {
                "source": item.source,
                "kind": item.kind,
                "content": item.content,
                "inclusion_reason": item.inclusion_reason,
            }
            for item in request.context.items
        ]
        return (
            user_prompt
            + "\n\nAUTHORITATIVE_CONTEXT:\n"
            + json.dumps(
                context_payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )

    def _conversation_messages(
        self,
        request: ModelRequest,
        user_prompt: str,
    ) -> list[dict[str, Any]]:
        raw_messages = request.metadata.get("conversation_messages")
        if not isinstance(raw_messages, (list, tuple)):
            normalized = [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": user_prompt},
            ]
        else:
            normalized = []
            if request.system_prompt:
                normalized.append({
                    "role": "system",
                    "content": request.system_prompt,
                })
            for raw in raw_messages:
                if not isinstance(raw, Mapping):
                    continue
                message = self._normalize_conversation_message(raw)
                if message is not None:
                    normalized.append(message)
            if request.context.items:
                for message in reversed(normalized):
                    if message.get("role") == "user":
                        message["content"] = user_prompt
                        break
                else:
                    normalized.append({
                        "role": "user",
                        "content": user_prompt,
                    })
            if not normalized or all(
                item.get("role") == "system" for item in normalized
            ):
                normalized.append({"role": "user", "content": user_prompt})

        raw_images: list[bytes | str] = []
        if request.images:
            raw_images.extend(request.images)
        else:
            meta_images = request.metadata.get("images")
            if isinstance(meta_images, (list, tuple)):
                raw_images.extend(
                    item
                    for item in meta_images
                    if isinstance(item, (bytes, bytearray, str)) and item
                )
        if raw_images:
            max_w = self._optional_int(request.metadata.get("image_max_width")) or DEFAULT_OLLAMA_IMAGE_MAX_WIDTH
            max_b = self._optional_int(request.metadata.get("image_max_bytes")) or DEFAULT_OLLAMA_IMAGE_MAX_BYTES
            img_fmt = str(request.metadata.get("image_format") or "JPEG")
            encoded_images = [
                prepare_ollama_image(item, max_width=max_w, max_bytes=max_b, image_format=img_fmt)
                for item in raw_images
            ]
            for message in reversed(normalized):
                if message.get("role") == "user":
                    existing = list(message.get("images") or [])
                    message["images"] = [*existing, *encoded_images]
                    break
            else:
                normalized.append({
                    "role": "user",
                    "content": user_prompt,
                    "images": encoded_images,
                })
        return normalized

    @staticmethod
    def _normalize_conversation_message(
        raw: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        role = str(raw.get("role") or "").strip().lower()
        if role == "tool_result":
            role = "tool"
        if role not in {"system", "user", "assistant", "tool"}:
            return None
        content = raw.get("content", "")
        message: dict[str, Any] = {
            "role": role,
            "content": (
                OllamaChatProvider._text_content(content)
                if isinstance(content, list)
                else str(content)
            ),
        }
        if role == "assistant":
            raw_calls = raw.get("tool_calls")
            if not isinstance(raw_calls, list) and isinstance(content, list):
                raw_calls = [
                    {
                        "type": "function",
                        "function": {
                            "name": item.get("name"),
                            "arguments": item.get("input") or {},
                        },
                    }
                    for item in content
                    if isinstance(item, Mapping)
                    and item.get("type") == "tool_use"
                ]
            if isinstance(raw_calls, list) and raw_calls:
                message["tool_calls"] = raw_calls
        if role == "tool":
            tool_name = raw.get("name") or raw.get("tool_name")
            if tool_name:
                message["name"] = str(tool_name)
            call_id = raw.get("tool_call_id") or raw.get("tool_use_id")
            if call_id:
                message["tool_call_id"] = str(call_id)
        raw_msg_images = raw.get("images")
        if isinstance(raw_msg_images, (list, tuple)):
            encoded_msg_images = [
                prepare_ollama_image(item)
                for item in raw_msg_images
                if isinstance(item, (bytes, bytearray, str)) and item
            ]
            if encoded_msg_images:
                message["images"] = encoded_msg_images
        return message

    @staticmethod
    def _text_content(content: list[Any]) -> str:
        return "".join(
            str(item.get("text") or "")
            for item in content
            if isinstance(item, Mapping)
            and item.get("type") == "text"
        )

    @staticmethod
    def _execution_options(
        request: ModelRequest,
    ) -> OllamaExecutionOptions:
        value = request.execution_constraints.provider_payload
        return (
            value
            if isinstance(value, OllamaExecutionOptions)
            else OllamaExecutionOptions()
        )

    @staticmethod
    def _tool_schema_name(schema: Mapping[str, Any]) -> str:
        function = schema.get("function")
        if isinstance(function, Mapping):
            return str(function.get("name") or "")
        return str(schema.get("name") or "")

    @staticmethod
    def _tool_calls(raw_calls: Any) -> tuple[ToolCall, ...]:
        calls: list[ToolCall] = []
        for index, item in enumerate(
            raw_calls if isinstance(raw_calls, list) else ()
        ):
            if not isinstance(item, Mapping):
                continue
            function = item.get("function")
            if not isinstance(function, Mapping):
                continue
            name = str(function.get("name") or "").strip()
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except (TypeError, ValueError):
                    arguments = {}
            if not name or not isinstance(arguments, Mapping):
                continue
            calls.append(ToolCall(
                name=name,
                arguments=dict(arguments),
                call_id=str(item.get("id") or f"ollama-{index}"),
            ))
        return tuple(calls)

    @staticmethod
    def _optional_int(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None
