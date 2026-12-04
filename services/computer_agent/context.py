"""Structured Computer Environment Context with Observed / Inferred / Expected separation."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import time
from typing import Any


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(slots=True)
class ObservationFrame:
    """Lightweight summary of a single captured environment frame (never stores unbounded raw pixels)."""

    frame_id: str
    captured_at: float
    captured_iso: str
    surface: str
    capture_method: str
    capture_available: bool
    frame_sha256: str | None = None
    frame_dhash: str | None = None
    delta_score: float = 0.0
    width: int = 0
    height: int = 0
    bytes_captured: int = 0
    active_window_title: str = ""
    browser_url: str = ""
    unavailable_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "captured_at": self.captured_at,
            "captured_iso": self.captured_iso,
            "surface": self.surface,
            "capture_method": self.capture_method,
            "capture_available": self.capture_available,
            "frame_sha256": self.frame_sha256,
            "frame_dhash": self.frame_dhash,
            "delta_score": round(float(self.delta_score), 4),
            "width": self.width,
            "height": self.height,
            "bytes_captured": self.bytes_captured,
            "active_window_title": self.active_window_title,
            "browser_url": self.browser_url,
            "unavailable_reason": self.unavailable_reason,
        }


@dataclass(slots=True)
class ObservedEnvironmentState:
    """Directly measured state reported by real adapters (never inferred guesses)."""

    surface: str = "unknown"
    capture_method: str = "none"
    capture_available: bool = False
    input_available: bool = False
    active_window_title: str = ""
    active_window_bounds: dict[str, int] | None = None
    visible_windows: list[str] = field(default_factory=list)
    focused_element: dict[str, Any] | None = None
    ui_elements: list[dict[str, Any]] = field(default_factory=list)
    browser_url: str = ""
    browser_title: str = ""
    dom_elements: list[dict[str, Any]] = field(default_factory=list)
    dom_text_excerpt: str = ""
    screen_size: dict[str, int] = field(default_factory=lambda: {"width": 0, "height": 0})
    frame_sha256: str | None = None
    frame_dhash: str | None = None
    frame_delta_score: float = 0.0
    screenshot_data_url: str | None = None
    numbered_targets: list[dict[str, Any]] = field(default_factory=list)
    last_observed_at: float = 0.0
    last_observed_iso: str = ""
    stale: bool = True
    unavailable_reason: str | None = None
    observation_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "surface": self.surface,
            "capture_method": self.capture_method,
            "capture_available": self.capture_available,
            "input_available": self.input_available,
            "active_window_title": self.active_window_title,
            "active_window_bounds": dict(self.active_window_bounds) if self.active_window_bounds else None,
            "visible_windows": list(self.visible_windows),
            "focused_element": dict(self.focused_element) if self.focused_element else None,
            "ui_elements": list(self.ui_elements[:30]),
            "browser_url": self.browser_url,
            "browser_title": self.browser_title,
            "dom_elements": list(self.dom_elements[:40]),
            "dom_text_excerpt": self.dom_text_excerpt[:800],
            "screen_size": dict(self.screen_size),
            "frame_sha256": self.frame_sha256,
            "frame_dhash": self.frame_dhash,
            "frame_delta_score": round(float(self.frame_delta_score), 4),
            "screenshot_data_url": self.screenshot_data_url if self.capture_available else None,
            "numbered_targets": list(self.numbered_targets[:40]),
            "last_observed_at": self.last_observed_at,
            "last_observed_iso": self.last_observed_iso,
            "stale": self.stale,
            "unavailable_reason": self.unavailable_reason,
            "observation_errors": list(self.observation_errors[-5:]),
        }


@dataclass(slots=True)
class InferredEnvironmentState:
    """Explicitly separated interpretation/inference derived from observed signals."""

    active_context_kind: str = "unavailable"
    interactive_targets_count: int = 0
    surface_ready_for_interaction: bool = False
    confidence: float = 0.0
    uncertainty: float = 1.0
    limitations: list[str] = field(default_factory=list)
    summary: str = "Ambiente ainda não observado."

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_context_kind": self.active_context_kind,
            "interactive_targets_count": self.interactive_targets_count,
            "surface_ready_for_interaction": self.surface_ready_for_interaction,
            "confidence": round(max(0.0, min(1.0, float(self.confidence))), 3),
            "uncertainty": round(max(0.0, min(1.0, float(self.uncertainty))), 3),
            "limitations": list(self.limitations),
            "summary": self.summary,
        }


@dataclass(slots=True)
class ExpectedEnvironmentState:
    """Expectations declared by the active plan before or after a Computer Agent action."""

    expected_window_title_contains: str | None = None
    expected_url_contains: str | None = None
    expected_element_present: str | None = None
    expected_text_present: str | None = None
    expected_visual_change: bool = False
    verification_status: str = "NOT_CHECKED"
    divergences: list[str] = field(default_factory=list)
    checked_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "expected_window_title_contains": self.expected_window_title_contains,
            "expected_url_contains": self.expected_url_contains,
            "expected_element_present": self.expected_element_present,
            "expected_text_present": self.expected_text_present,
            "expected_visual_change": self.expected_visual_change,
            "verification_status": self.verification_status,
            "divergences": list(self.divergences),
            "checked_at": self.checked_at,
        }


@dataclass(slots=True)
class ComputerActionRecord:
    """Auditable record of a Computer Agent interaction attempt."""

    action_id: str
    operation: str
    method: str
    target: str
    status: str
    verified: bool
    pre_frame_sha256: str | None = None
    post_frame_sha256: str | None = None
    delta_score: float = 0.0
    permission_request_id: str | None = None
    reason: str = ""
    timestamp: str = field(default_factory=_utc_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "operation": self.operation,
            "method": self.method,
            "target": self.target,
            "status": self.status,
            "verified": self.verified,
            "pre_frame_sha256": self.pre_frame_sha256,
            "post_frame_sha256": self.post_frame_sha256,
            "delta_score": round(float(self.delta_score), 4),
            "permission_request_id": self.permission_request_id,
            "reason": self.reason,
            "timestamp": self.timestamp,
        }


class ComputerEnvironmentContext:
    """Maintains continuous Computer Agent context without conflating observed, inferred, and expected state."""

    def __init__(self, *, max_history: int = 24, max_recent_actions: int = 20, stale_after_seconds: float = 10.0) -> None:
        self._max_history = max(4, min(int(max_history), 100))
        self._max_recent_actions = max(4, min(int(max_recent_actions), 100))
        self.stale_after_seconds = max(1.0, float(stale_after_seconds))
        self.observed = ObservedEnvironmentState()
        self.inferred = InferredEnvironmentState()
        self.expected = ExpectedEnvironmentState()
        self.loop_running: bool = False
        self.loop_paused: bool = False
        self.loop_interval_ms: int = 1000
        self.frames_captured_total: int = 0
        self.observation_history: deque[ObservationFrame] = deque(maxlen=self._max_history)
        self.recent_actions: deque[ComputerActionRecord] = deque(maxlen=self._max_recent_actions)

    def mark_stale_if_needed(self, now: float | None = None) -> bool:
        ts = now if now is not None else time.monotonic()
        if self.observed.last_observed_at <= 0:
            self.observed.stale = True
            return True
        is_stale = (ts - self.observed.last_observed_at) > self.stale_after_seconds
        self.observed.stale = is_stale
        if is_stale and "Observação expirada (stale)." not in self.inferred.limitations:
            self.inferred.limitations = [*self.inferred.limitations, "Observação expirada (stale)."]
            self.inferred.uncertainty = max(self.inferred.uncertainty, 0.75)
            self.inferred.confidence = min(self.inferred.confidence, 0.25)
        return is_stale

    def apply_observation(
        self,
        observed: ObservedEnvironmentState,
        frame: ObservationFrame | None = None,
    ) -> None:
        self.observed = observed
        self.observed.stale = False
        if frame is not None:
            self.observation_history.append(frame)
            if frame.capture_available:
                self.frames_captured_total += 1
        self._recompute_inference()

    def _recompute_inference(self) -> None:
        obs = self.observed
        limitations: list[str] = []
        targets = (
            len(obs.numbered_targets)
            if obs.numbered_targets
            else len(obs.dom_elements) + len(obs.ui_elements)
        )

        if not obs.capture_available:
            limitations.append(
                obs.unavailable_reason or "Captura visual real indisponível neste contexto."
            )
        if not obs.input_available:
            limitations.append("Controlo de input direto indisponível na superfície atual.")
        if obs.surface == "windows_uia" and not obs.ui_elements and not obs.focused_element:
            limitations.append("Árvore UI Automation vazia ou sem acesso à sessão interativa.")
        if obs.surface == "desktop_win32" and not obs.active_window_title:
            limitations.append("Sem janela em primeiro plano detetada pelo SO.")

        if obs.capture_available and obs.input_available:
            confidence = 0.9 if targets > 0 or obs.browser_url or obs.active_window_title else 0.7
            context_kind = obs.surface
            ready = True
        elif obs.capture_available or targets > 0 or bool(obs.visible_windows):
            confidence = 0.55 if obs.capture_available else 0.35
            context_kind = f"{obs.surface}_partial"
            ready = bool(obs.input_available and (targets > 0 or obs.surface == "browser_dom"))
        else:
            confidence = 0.05
            context_kind = "unavailable"
            ready = False

        uncertainty = round(1.0 - confidence, 3)
        if ready:
            target_label = obs.browser_url or obs.active_window_title or obs.surface
            summary = f"Superfície `{obs.surface}` observada ({target_label}); {targets} elemento(s) estruturado(s)."
        elif limitations:
            summary = f"Perceção limitada ({obs.surface}): {limitations[0]}"
        else:
            summary = "Contexto visual limitado."

        self.inferred = InferredEnvironmentState(
            active_context_kind=context_kind,
            interactive_targets_count=targets,
            surface_ready_for_interaction=ready,
            confidence=confidence,
            uncertainty=uncertainty,
            limitations=limitations,
            summary=summary,
        )

    def evaluate_expected(
        self,
        expectations: dict[str, Any] | None,
        *,
        pre_frame_sha256: str | None = None,
        post_frame_sha256: str | None = None,
        delta_score: float = 0.0,
    ) -> ExpectedEnvironmentState:
        exp = expectations or {}
        if not exp:
            self.expected = ExpectedEnvironmentState(
                verification_status="NOT_CHECKED",
                checked_at=_utc_iso(),
            )
            return self.expected

        obs = self.observed
        divergences: list[str] = []
        unverifiable = False

        title_need = str(exp.get("expected_window_title_contains") or "").strip()
        if title_need:
            haystack = f"{obs.active_window_title} {obs.browser_title} {' '.join(obs.visible_windows)}".lower()
            if not haystack.strip():
                unverifiable = True
                divergences.append(f"Sem títulos de janela observáveis para verificar `{title_need}`.")
            elif title_need.lower() not in haystack:
                divergences.append(
                    f"Título esperado `{title_need}` ausente (observado: `{obs.active_window_title or obs.browser_title}`)."
                )

        url_need = str(exp.get("expected_url_contains") or "").strip()
        if url_need:
            if not obs.browser_url:
                unverifiable = True
                divergences.append(f"Sem URL observável no browser para verificar `{url_need}`.")
            elif url_need.lower() not in obs.browser_url.lower():
                divergences.append(
                    f"URL esperada `{url_need}` diverge da observada (`{obs.browser_url}`)."
                )

        elem_need = str(exp.get("expected_element_present") or "").strip()
        if elem_need:
            all_elems = obs.dom_elements + obs.ui_elements
            if obs.focused_element:
                all_elems.append(obs.focused_element)
            elem_blob = " ".join(
                f"{e.get('selector', '')} {e.get('name', '')} {e.get('automation_id', '')} {e.get('text', '')} {e.get('id', '')}"
                for e in all_elems
            ).lower()
            if not all_elems:
                unverifiable = True
                divergences.append(f"Sem elementos estruturados observáveis para confirmar `{elem_need}`.")
            elif elem_need.lower() not in elem_blob:
                divergences.append(f"Elemento esperado `{elem_need}` não encontrado no estado observado.")

        text_need = str(exp.get("expected_text_present") or "").strip()
        if text_need:
            text_blob = f"{obs.dom_text_excerpt} {obs.active_window_title} {obs.browser_title}".lower()
            if not text_blob.strip():
                unverifiable = True
                divergences.append(f"Sem texto observável para confirmar `{text_need}`.")
            elif text_need.lower() not in text_blob:
                divergences.append(f"Texto esperado `{text_need}` ausente do estado observado.")

        want_change = bool(exp.get("expected_visual_change", False))
        if want_change:
            if not obs.capture_available:
                unverifiable = True
                divergences.append("Mudança visual esperada não verificável porque a captura visual está indisponível.")
            elif pre_frame_sha256 and post_frame_sha256 and pre_frame_sha256 == post_frame_sha256 and delta_score <= 0.001:
                divergences.append("Frame visual permaneceu idêntico após a ação mutável.")

        status = "SATISFIED"
        if divergences:
            status = "UNVERIFIABLE" if unverifiable and not obs.capture_available else "DIVERGED"

        self.expected = ExpectedEnvironmentState(
            expected_window_title_contains=title_need or None,
            expected_url_contains=url_need or None,
            expected_element_present=elem_need or None,
            expected_text_present=text_need or None,
            expected_visual_change=want_change,
            verification_status=status,
            divergences=divergences,
            checked_at=_utc_iso(),
        )
        return self.expected

    def record_action(self, record: ComputerActionRecord) -> None:
        self.recent_actions.append(record)

    def to_dict(self) -> dict[str, Any]:
        self.mark_stale_if_needed()
        return {
            "observed_state": self.observed.to_dict(),
            "inferred_state": self.inferred.to_dict(),
            "expected_state": self.expected.to_dict(),
            "perception_loop": {
                "running": self.loop_running,
                "paused": self.loop_paused,
                "interval_ms": self.loop_interval_ms,
                "frames_captured_total": self.frames_captured_total,
                "history_count": len(self.observation_history),
            },
            "recent_observations": [f.to_dict() for f in list(self.observation_history)[-8:]],
            "recent_actions": [a.to_dict() for a in list(self.recent_actions)[-10:]],
        }
