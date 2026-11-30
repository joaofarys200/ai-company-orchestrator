"""Continuous Visual & Environment Perception Loop for Phase 6 Computer Agent."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import inspect
import io
import time
from typing import Any, Awaitable, Callable
import uuid

from services.computer_agent.context import (
    ComputerEnvironmentContext,
    ObservationFrame,
    ObservedEnvironmentState,
)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def compute_frame_hashes(image_bytes: bytes) -> tuple[str | None, str | None, int, int]:
    """Compute SHA-256 and 64-bit difference hash (dHash) from PNG/JPEG frame bytes."""
    if not image_bytes:
        return None, None, 0, 0
    sha = hashlib.sha256(image_bytes).hexdigest()
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            width, height = img.size
            gray = img.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
            pixels = (
                list(gray.get_flattened_data())
                if hasattr(gray, "get_flattened_data")
                else list(gray.getdata())
            )
            bits = 0
            idx = 0
            for row in range(8):
                base = row * 9
                for col in range(8):
                    if pixels[base + col] > pixels[base + col + 1]:
                        bits |= 1 << idx
                    idx += 1
            return sha, f"{bits:016x}", int(width), int(height)
    except Exception:
        return sha, None, 0, 0


def compute_frame_delta(
    prev_sha: str | None,
    prev_dhash: str | None,
    curr_sha: str | None,
    curr_dhash: str | None,
) -> float:
    """Return normalized perceptual/byte difference between two frames in [0.0, 1.0]."""
    if not prev_sha or not curr_sha:
        return 1.0 if curr_sha and curr_sha != prev_sha else 0.0
    if prev_sha == curr_sha:
        return 0.0
    if prev_dhash and curr_dhash and len(prev_dhash) == 16 and len(curr_dhash) == 16:
        try:
            diff_bits = (int(prev_dhash, 16) ^ int(curr_dhash, 16)).bit_count()
            return max(diff_bits / 64.0, 0.01)
        except ValueError:
            pass
    return 1.0


class ContinuousPerceptionLoop:
    """Bounded continuous perception loop updating ComputerEnvironmentContext."""

    MIN_INTERVAL_MS = 150
    MAX_INTERVAL_MS = 10_000
    DEFAULT_INTERVAL_MS = 1000

    def __init__(
        self,
        probe_fn: Callable[[], ObservedEnvironmentState | dict[str, Any] | Awaitable[ObservedEnvironmentState | dict[str, Any]]],
        context: ComputerEnvironmentContext | None = None,
        *,
        interval_ms: int = DEFAULT_INTERVAL_MS,
        max_frames_per_run: int = 240,
        idle_backoff_factor: float = 1.5,
        on_update: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._probe_fn = probe_fn
        self.context = context or ComputerEnvironmentContext()
        self.interval_ms = self._clamp_interval(interval_ms)
        self.context.loop_interval_ms = self.interval_ms
        self.max_frames_per_run = max(1, int(max_frames_per_run))
        self.idle_backoff_factor = max(1.0, min(float(idle_backoff_factor), 4.0))
        self._on_update = on_update

        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._pause_event = asyncio.Event()
        self._pause_event.set()
        self._capture_lock = asyncio.Lock()
        self._consecutive_failures = 0
        self._unchanged_streak = 0
        self._iterations = 0

    @classmethod
    def _clamp_interval(cls, interval_ms: int) -> int:
        return max(cls.MIN_INTERVAL_MS, min(int(interval_ms), cls.MAX_INTERVAL_MS))

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def is_paused(self) -> bool:
        return not self._pause_event.is_set()

    def set_interval_ms(self, interval_ms: int) -> int:
        self.interval_ms = self._clamp_interval(interval_ms)
        self.context.loop_interval_ms = self.interval_ms
        return self.interval_ms

    async def start(self, *, interval_ms: int | None = None) -> None:
        if interval_ms is not None:
            self.set_interval_ms(interval_ms)
        if self.is_running:
            self._pause_event.set()
            self.context.loop_paused = False
            return
        self._stop_event.clear()
        self._pause_event.set()
        self._iterations = 0
        self.context.loop_running = True
        self.context.loop_paused = False
        self._task = asyncio.create_task(self._run_loop(), name="computer_perception_loop")

    async def pause(self) -> None:
        self._pause_event.clear()
        self.context.loop_paused = True

    async def resume(self) -> None:
        self._pause_event.set()
        self.context.loop_paused = False

    async def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()
        self.context.loop_running = False
        self.context.loop_paused = False
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def capture_once(self) -> ObservationFrame:
        """Capture one real environment observation and update ComputerEnvironmentContext."""
        async with self._capture_lock:
            prev_sha = self.context.observed.frame_sha256
            prev_dhash = self.context.observed.frame_dhash
            now_mono = time.monotonic()
            now_iso = _utc_iso()
            frame_id = f"frm_{uuid.uuid4().hex[:12]}"

            try:
                raw_probe = self._probe_fn()
                if inspect.isawaitable(raw_probe):
                    raw_probe = await raw_probe
                if isinstance(raw_probe, ObservedEnvironmentState):
                    observed = raw_probe
                    raw_bytes = b""
                elif isinstance(raw_probe, dict):
                    raw_bytes = bytes(raw_probe.get("image_bytes") or b"")
                    observed = ObservedEnvironmentState(
                        surface=str(raw_probe.get("surface") or "unknown"),
                        capture_method=str(raw_probe.get("capture_method") or "none"),
                        capture_available=bool(raw_probe.get("capture_available", False)),
                        input_available=bool(raw_probe.get("input_available", False)),
                        active_window_title=str(raw_probe.get("active_window_title") or ""),
                        active_window_bounds=raw_probe.get("active_window_bounds"),
                        visible_windows=list(raw_probe.get("visible_windows") or []),
                        focused_element=raw_probe.get("focused_element"),
                        ui_elements=list(raw_probe.get("ui_elements") or []),
                        browser_url=str(raw_probe.get("browser_url") or ""),
                        browser_title=str(raw_probe.get("browser_title") or ""),
                        dom_elements=list(raw_probe.get("dom_elements") or []),
                        dom_text_excerpt=str(raw_probe.get("dom_text_excerpt") or ""),
                        screen_size=dict(raw_probe.get("screen_size") or {"width": 0, "height": 0}),
                        frame_sha256=raw_probe.get("frame_sha256"),
                        frame_dhash=raw_probe.get("frame_dhash"),
                        unavailable_reason=raw_probe.get("unavailable_reason"),
                        observation_errors=list(raw_probe.get("observation_errors") or []),
                    )
                    if raw_bytes:
                        sha, dhash, w, h = compute_frame_hashes(raw_bytes)
                        observed.frame_sha256 = sha or observed.frame_sha256
                        observed.frame_dhash = dhash or observed.frame_dhash
                        if w > 0 and h > 0:
                            observed.screen_size = {"width": w, "height": h}
                        observed.capture_available = observed.capture_available or bool(sha)
                else:
                    raise TypeError(f"Probe devolveu tipo inesperado: {type(raw_probe).__name__}")

                observed.last_observed_at = now_mono
                observed.last_observed_iso = now_iso
                delta = compute_frame_delta(
                    prev_sha,
                    prev_dhash,
                    observed.frame_sha256,
                    observed.frame_dhash,
                )
                observed.frame_delta_score = delta
                if observed.capture_available:
                    self._consecutive_failures = 0
                else:
                    self._consecutive_failures += 1

                if delta <= 0.001:
                    self._unchanged_streak += 1
                else:
                    self._unchanged_streak = 0

                frame = ObservationFrame(
                    frame_id=frame_id,
                    captured_at=now_mono,
                    captured_iso=now_iso,
                    surface=observed.surface,
                    capture_method=observed.capture_method,
                    capture_available=observed.capture_available,
                    frame_sha256=observed.frame_sha256,
                    frame_dhash=observed.frame_dhash,
                    delta_score=delta,
                    width=int(observed.screen_size.get("width") or 0),
                    height=int(observed.screen_size.get("height") or 0),
                    bytes_captured=int(len(raw_bytes)) if isinstance(raw_probe, dict) else 0,
                    active_window_title=observed.active_window_title,
                    browser_url=observed.browser_url,
                    unavailable_reason=observed.unavailable_reason,
                )
                self.context.apply_observation(observed, frame)
                await self._emit_update()
                return frame

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._consecutive_failures += 1
                err_msg = f"PERCEPTION_PROBE_FAILED: {exc}"
                observed = ObservedEnvironmentState(
                    surface=self.context.observed.surface,
                    capture_method="failed",
                    capture_available=False,
                    input_available=False,
                    last_observed_at=now_mono,
                    last_observed_iso=now_iso,
                    stale=True,
                    unavailable_reason=err_msg,
                    observation_errors=[*self.context.observed.observation_errors[-4:], err_msg],
                )
                frame = ObservationFrame(
                    frame_id=frame_id,
                    captured_at=now_mono,
                    captured_iso=now_iso,
                    surface=observed.surface,
                    capture_method="failed",
                    capture_available=False,
                    unavailable_reason=err_msg,
                )
                self.context.apply_observation(observed, frame)
                self.context.observed.stale = True
                await self._emit_update()
                return frame

    async def wait_for_change(
        self,
        *,
        baseline_sha256: str | None = None,
        timeout_seconds: float = 5.0,
        poll_interval_seconds: float = 0.25,
        min_delta: float = 0.01,
    ) -> tuple[bool, ObservationFrame | None]:
        """Poll real observations until a perceptible change occurs or timeout expires."""
        base_sha = baseline_sha256 or self.context.observed.frame_sha256
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        last_frame: ObservationFrame | None = None
        while time.monotonic() <= deadline:
            last_frame = await self.capture_once()
            if not last_frame.capture_available:
                return False, last_frame
            if base_sha and last_frame.frame_sha256 and last_frame.frame_sha256 != base_sha:
                if last_frame.delta_score >= min_delta or last_frame.frame_dhash is None:
                    return True, last_frame
            await asyncio.sleep(max(0.05, float(poll_interval_seconds)))
        return False, last_frame

    async def _emit_update(self) -> None:
        cb = self._on_update
        if cb is None:
            return
        try:
            res = cb(self.context.to_dict())
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    async def _run_loop(self) -> None:
        try:
            while not self._stop_event.is_set() and self._iterations < self.max_frames_per_run:
                await self._pause_event.wait()
                if self._stop_event.is_set():
                    break
                await self.capture_once()
                self._iterations += 1

                # Apply controlled adaptive backoff when surface stays idle or unavailable.
                mult = 1.0
                if self._consecutive_failures >= 3:
                    mult = min(3.0, self.idle_backoff_factor * 1.5)
                elif self._unchanged_streak >= 4:
                    mult = self.idle_backoff_factor
                delay_s = min(self.MAX_INTERVAL_MS / 1000.0, (self.interval_ms / 1000.0) * mult)

                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay_s)
                    break
                except asyncio.TimeoutError:
                    continue
        except asyncio.CancelledError:
            pass
        finally:
            self.context.loop_running = False
            self.context.loop_paused = False
