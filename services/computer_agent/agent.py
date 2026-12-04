"""Phase 6 Computer Agent Coordinator: hybrid UI/DOM/Desktop interaction + continuous perception."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import json
from typing import Any, Callable
import uuid

from services.computer_agent.backends import (
    DesktopWin32Backend,
    PlaywrightDomBackend,
    WindowsUiaBackend,
    classify_computer_action_risk,
    detect_dangerous_computer_input,
)
from services.computer_agent.context import (
    ComputerActionRecord,
    ComputerEnvironmentContext,
    ObservedEnvironmentState,
)
from services.computer_agent.perception import (
    ContinuousPerceptionLoop,
    compute_frame_delta,
)


@dataclass(slots=True)
class ComputerActionExecutionResult:
    """Structured outcome returned by ComputerAgent.interact()."""

    ok: bool
    status: str  # SUCCEEDED | WAITING_APPROVAL | REJECTED | PRECONDITION_FAILED | VERIFICATION_FAILED | UNAVAILABLE | FAILED
    operation: str
    method: str
    target: str
    error_code: str | None = None
    message: str = ""
    permission_request_id: str | None = None
    observed_before: dict[str, Any] | None = None
    observed_after: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    delta_score: float = 0.0
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "operation": self.operation,
            "method": self.method,
            "target": self.target,
            "error_code": self.error_code,
            "message": self.message,
            "permission_request_id": self.permission_request_id,
            "delta_score": round(float(self.delta_score), 4),
            "verification": self.verification,
            "observed_before": self.observed_before,
            "observed_after": self.observed_after,
            "details": dict(self.details),
        }


def _params_signature(operation: str, method: str, params: dict[str, Any]) -> str:
    canonical = {
        "operation": str(operation or "").strip().lower(),
        "method": str(method or "").strip().lower(),
        "target": str(
            params.get("selector")
            or params.get("automation_id")
            or params.get("control_name")
            or params.get("url")
            or params.get("target")
            or ""
        ).strip(),
        "x": params.get("x"),
        "y": params.get("y"),
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class ComputerAgent:
    """Hybrid Computer Agent supporting continuous visual perception and verified UI/desktop execution."""

    READ_ONLY_OPS = {"perceive", "observe", "wait_for_change", "query"}
    MUTATING_OPS = {
        "click",
        "double_click",
        "right_click",
        "type",
        "hotkey",
        "navigate",
        "invoke_control",
        "focus_window",
        "scroll",
    }

    def __init__(
        self,
        *,
        desktop_backend: DesktopWin32Backend | None = None,
        uia_backend: WindowsUiaBackend | None = None,
        browser_backend: PlaywrightDomBackend | None = None,
        context: ComputerEnvironmentContext | None = None,
        permission_evaluator: Callable[..., Any] | None = None,
        on_context_update: Callable[[dict[str, Any]], Any] | None = None,
        preferred_surface: str = "auto",
    ) -> None:
        self.desktop = desktop_backend or DesktopWin32Backend()
        self.uia = uia_backend or WindowsUiaBackend()
        self.browser = browser_backend or PlaywrightDomBackend(headless=True)
        self.context = context or ComputerEnvironmentContext()
        self._permission_evaluator = permission_evaluator
        self._on_context_update = on_context_update
        self._preferred_surface = preferred_surface
        self._last_url: str | None = None
        self._consumed_grants: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self.perception_loop = ContinuousPerceptionLoop(
            probe_fn=self._probe_current_surface,
            context=self.context,
            on_update=on_context_update,
        )

    async def _probe_current_surface(self) -> dict[str, Any]:
        surface = self._preferred_surface
        if surface == "browser_dom" or (surface == "auto" and self.browser.has_active_page):
            return await self.browser.observe(url=self._last_url)
        if surface == "windows_uia":
            return await self.uia.observe()
        if surface == "desktop_win32":
            return await self.desktop.observe()

        # Auto hybrid probing: check browser if open, else merge Win32 desktop + Windows UIA metadata.
        desktop_obs = await self.desktop.observe()
        try:
            uia_obs = await self.uia.observe()
        except Exception:
            uia_obs = {}

        merged = dict(desktop_obs)
        if isinstance(uia_obs, dict) and uia_obs.get("ui_elements"):
            merged["ui_elements"] = list(uia_obs.get("ui_elements") or [])
            merged["focused_element"] = uia_obs.get("focused_element")
            if not merged.get("capture_available") and uia_obs.get("capture_available"):
                merged["surface"] = "windows_uia"
                merged["capture_method"] = uia_obs.get("capture_method", "windows_uia_tree")
                merged["capture_available"] = True
                merged["input_available"] = bool(uia_obs.get("input_available", True))
                merged["active_window_title"] = (
                    merged.get("active_window_title") or uia_obs.get("active_window_title") or ""
                )
        return merged

    async def perceive(
        self,
        *,
        surface: str = "auto",
        url: str | None = None,
        expectations: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Observe real environment state across requested or active surface and evaluate optional expectations."""
        surf = str(surface or "auto").strip().lower()
        if url:
            self._last_url = url
            raw = await self.browser.observe(url=url, auto_start=True)
            if raw.get("capture_available") or self.browser.has_active_page:
                self._preferred_surface = "browser_dom"
            prev_sha = self.context.observed.frame_sha256
            prev_dhash = self.context.observed.frame_dhash
            obs = ObservedEnvironmentState(
                surface=str(raw.get("surface") or "browser_dom"),
                capture_method=str(raw.get("capture_method") or "playwright_dom"),
                capture_available=bool(raw.get("capture_available", False)),
                input_available=bool(raw.get("input_available", False)),
                active_window_title=str(raw.get("active_window_title") or ""),
                browser_url=str(raw.get("browser_url") or ""),
                browser_title=str(raw.get("browser_title") or ""),
                dom_elements=list(raw.get("dom_elements") or []),
                dom_text_excerpt=str(raw.get("dom_text_excerpt") or ""),
                screen_size=dict(raw.get("screen_size") or {"width": 0, "height": 0}),
                frame_sha256=raw.get("frame_sha256"),
                frame_dhash=raw.get("frame_dhash"),
                frame_delta_score=compute_frame_delta(
                    prev_sha, prev_dhash, raw.get("frame_sha256"), raw.get("frame_dhash")
                ),
                unavailable_reason=raw.get("unavailable_reason"),
            )
            import time
            from services.computer_agent.context import ObservationFrame, _utc_iso

            now_mono = time.monotonic()
            obs.last_observed_at = now_mono
            obs.last_observed_iso = _utc_iso()
            frame = ObservationFrame(
                frame_id=f"frm_{uuid.uuid4().hex[:12]}",
                captured_at=now_mono,
                captured_iso=obs.last_observed_iso,
                surface=obs.surface,
                capture_method=obs.capture_method,
                capture_available=obs.capture_available,
                frame_sha256=obs.frame_sha256,
                frame_dhash=obs.frame_dhash,
                delta_score=obs.frame_delta_score,
                width=int(obs.screen_size.get("width") or 0),
                height=int(obs.screen_size.get("height") or 0),
                bytes_captured=len(raw.get("image_bytes") or b""),
                active_window_title=obs.active_window_title,
                browser_url=obs.browser_url,
                unavailable_reason=obs.unavailable_reason,
            )
            self.context.apply_observation(obs, frame)
            await self.perception_loop._emit_update()
        else:
            prev_pref = self._preferred_surface
            if surf != "auto":
                self._preferred_surface = surf
            try:
                await self.perception_loop.capture_once()
            finally:
                keep_browser_pin = (
                    surf == "browser_dom"
                    and self.browser.is_backend_available()
                    and (self.browser.has_active_page or self.context.observed.capture_available)
                )
                if surf != "auto" and not keep_browser_pin:
                    self._preferred_surface = prev_pref

        if expectations:
            self.context.evaluate_expected(expectations)
        return self.context.to_dict()

    async def start_continuous_perception(self, *, interval_ms: int = 1000, surface: str = "auto") -> dict[str, Any]:
        if surface and surface != "auto":
            self._preferred_surface = surface
        await self.perception_loop.start(interval_ms=interval_ms)
        await self.perception_loop.capture_once()
        return self.context.to_dict()

    async def pause_continuous_perception(self) -> dict[str, Any]:
        await self.perception_loop.pause()
        return self.context.to_dict()

    async def resume_continuous_perception(self) -> dict[str, Any]:
        await self.perception_loop.resume()
        return self.context.to_dict()

    async def stop_continuous_perception(self) -> dict[str, Any]:
        await self.perception_loop.stop()
        return self.context.to_dict()

    def _select_interaction_method(
        self,
        operation: str,
        params: dict[str, Any],
        requested_method: str = "auto",
    ) -> str:
        req = str(requested_method or "auto").strip().lower()
        if req in {"browser_dom", "windows_uia", "desktop_win32", "application_api"}:
            return req
        if operation == "navigate" or params.get("url") or params.get("selector") or self.browser.has_active_page:
            return "browser_dom"
        if params.get("automation_id") or params.get("control_name") or operation == "invoke_control":
            return "windows_uia"
        return "desktop_win32"

    async def _authorize_mutation(
        self,
        *,
        operation: str,
        method: str,
        params: dict[str, Any],
        permission_request_id: str | None,
        caller_role: str,
        rpc_server: Any | None,
    ) -> tuple[bool, str | None, str | None, str]:
        """Fail-closed authorization gate before ANY Computer Agent mutation."""
        policy_danger = detect_dangerous_computer_input(operation, params)
        if policy_danger:
            return False, None, "PERMISSION_BLOCKED_BY_POLICY", policy_danger

        risk_level = classify_computer_action_risk(operation, {**params, "surface": method})
        if risk_level == "CRITICAL_MUTATION":
            return False, None, "PERMISSION_BLOCKED_BY_POLICY", "Operação crítica no ambiente computacional bloqueada."

        sig = _params_signature(operation, method, params)
        if permission_request_id:
            prev_sig = self._consumed_grants.get(permission_request_id)
            if prev_sig is not None:
                return (
                    False,
                    permission_request_id,
                    "PERMISSION_REUSED",
                    f"Autorização `{permission_request_id}` já foi consumida (replay bloqueado).",
                )

        if self._permission_evaluator is not None:
            res = self._permission_evaluator(
                action="computer.interact",
                operation=operation,
                method=method,
                params=params,
                risk_level=risk_level,
                permission_request_id=permission_request_id,
                caller_role=caller_role,
                signature=sig,
            )
            if asyncio.iscoroutine(res):
                res = await res
            if not isinstance(res, dict) or not res.get("allowed"):
                code = str((res or {}).get("code") or "PERMISSION_REQUIRED")
                msg = str((res or {}).get("reason") or "Autorização negada ou em falta no PermissionGateway.")
                req_id = (res or {}).get("request_id") or permission_request_id
                return False, req_id, code, msg
            final_id = str(res.get("request_id") or permission_request_id or "") or None
            if final_id:
                self._consumed_grants[final_id] = sig
            return True, final_id, None, "Autorizado."

        # Production fail-closed PermissionBridgeClient verification.
        from workers.common.permission_client import PermissionBridgeClient

        if not PermissionBridgeClient.is_available(rpc_server):
            return (
                False,
                permission_request_id,
                "PERMISSION_GATEWAY_UNAVAILABLE",
                "PermissionGateway indisponível: interação Computer Agent bloqueada por segurança.",
            )

        if permission_request_id is None:
            created = await PermissionBridgeClient.create_request(
                tool_name="computer.interact",
                action="computer.interact",
                requested_operation=f"{method}:{operation}",
                resource=str(
                    params.get("selector")
                    or params.get("automation_id")
                    or params.get("url")
                    or params.get("target")
                    or f"{method}:{operation}"
                ),
                reason=f"ComputerAgent solicitou `{operation}` via `{method}`.",
                risk_level=risk_level,
                affected_resources=["computer", method, operation],
                params={"operation": operation, "method": method, **params},
                rpc_server=rpc_server,
            )
            status = str(created.get("status") or "").upper()
            req_id = str(created.get("request_id") or "") or None
            if status in {"APPROVED", "AVAILABLE"} and req_id:
                self._consumed_grants[req_id] = sig
                return True, req_id, None, "Autorizado pelo PermissionGateway."
            if status in {"BLOCKED_BY_POLICY", "DENIED", "EXPIRED"}:
                return False, req_id, "PERMISSION_BLOCKED_BY_POLICY", str(created.get("reason") or "Bloqueado por política.")
            return (
                False,
                req_id,
                "PERMISSION_APPROVAL_REQUIRED",
                str(created.get("reason") or "Aguardar aprovação humana explícita para interação no computador."),
            )

        grant_info = await PermissionBridgeClient.get_status(
            permission_request_id,
            rpc_server=rpc_server,
        )
        grant_status = str(grant_info.get("status") or "").upper()
        if grant_status != "APPROVED":
            return (
                False,
                permission_request_id,
                f"PERMISSION_{grant_status or 'NOT_APPROVED'}",
                f"Grant `{permission_request_id}` não está aprovado (estado atual: {grant_status or 'DESCONHECIDO'}).",
            )
        self._consumed_grants[permission_request_id] = sig
        return True, permission_request_id, None, "Autorizado via grant aprovado."

    async def interact(
        self,
        *,
        operation: str,
        params: dict[str, Any] | None = None,
        preconditions: dict[str, Any] | None = None,
        postconditions: dict[str, Any] | None = None,
        method: str = "auto",
        permission_request_id: str | None = None,
        caller_role: str = "ai",
        rpc_server: Any | None = None,
    ) -> ComputerActionExecutionResult:
        """Execute a single governed Computer Agent operation with pre- and post-action verification."""
        async with self._lock:
            op = str(operation or "").strip().lower()
            action_params = dict(params or {})
            target_desc = str(
                action_params.get("selector")
                or action_params.get("automation_id")
                or action_params.get("control_name")
                or action_params.get("url")
                or action_params.get("target")
                or (f"({action_params.get('x')},{action_params.get('y')})" if "x" in action_params else op)
            )
            chosen_method = self._select_interaction_method(op, action_params, method)

            if op in self.READ_ONLY_OPS:
                if op == "wait_for_change":
                    changed, frame = await self.perception_loop.wait_for_change(
                        timeout_seconds=float(action_params.get("timeout_seconds") or 5.0),
                        min_delta=float(action_params.get("min_delta") or 0.01),
                    )
                    ctx_snap = self.context.to_dict()
                    ok = changed if frame and frame.capture_available else False
                    status = "SUCCEEDED" if ok else ("UNAVAILABLE" if frame and not frame.capture_available else "VERIFICATION_FAILED")
                    return ComputerActionExecutionResult(
                        ok=ok,
                        status=status,
                        operation=op,
                        method=chosen_method,
                        target=target_desc,
                        error_code=None if ok else (None if status == "VERIFICATION_FAILED" else "CAPTURE_UNAVAILABLE"),
                        message="Mudança visual observada." if ok else "Sem mudança visual confirmada.",
                        observed_after=ctx_snap["observed_state"],
                        delta_score=frame.delta_score if frame else 0.0,
                    )
                snap = await self.perceive(
                    surface=chosen_method if chosen_method != "application_api" else "auto",
                    url=action_params.get("url"),
                    expectations=postconditions or preconditions,
                )
                cap_ok = bool(snap["observed_state"].get("capture_available"))
                return ComputerActionExecutionResult(
                    ok=cap_ok,
                    status="SUCCEEDED" if cap_ok else "UNAVAILABLE",
                    operation=op,
                    method=chosen_method,
                    target=target_desc,
                    error_code=None if cap_ok else "PERCEPTION_UNAVAILABLE",
                    message=snap["inferred_state"].get("summary") or "Observação concluída.",
                    observed_after=snap["observed_state"],
                    verification=snap["expected_state"],
                )

            if op not in self.MUTATING_OPS:
                return ComputerActionExecutionResult(
                    ok=False,
                    status="REJECTED",
                    operation=op,
                    method=chosen_method,
                    target=target_desc,
                    error_code="UNSUPPORTED_COMPUTER_OPERATION",
                    message=f"Operação `{op}` não é suportada pelo Computer Agent.",
                )

            # 1. Fail-closed authorization gate BEFORE touching any UI/OS surface.
            allowed, resolved_perm_id, err_code, auth_msg = await self._authorize_mutation(
                operation=op,
                method=chosen_method,
                params=action_params,
                permission_request_id=permission_request_id,
                caller_role=caller_role,
                rpc_server=rpc_server,
            )
            if not allowed:
                status = (
                    "WAITING_APPROVAL"
                    if err_code == "PERMISSION_APPROVAL_REQUIRED"
                    else ("UNAVAILABLE" if err_code == "PERMISSION_GATEWAY_UNAVAILABLE" else "REJECTED")
                )
                self.context.record_action(
                    ComputerActionRecord(
                        action_id=f"cact_{uuid.uuid4().hex[:10]}",
                        operation=op,
                        method=chosen_method,
                        target=target_desc,
                        status=status,
                        verified=False,
                        permission_request_id=resolved_perm_id,
                        reason=auth_msg,
                    )
                )
                return ComputerActionExecutionResult(
                    ok=False,
                    status=status,
                    operation=op,
                    method=chosen_method,
                    target=target_desc,
                    error_code=err_code,
                    message=auth_msg,
                    permission_request_id=resolved_perm_id,
                )

            # 2. Pre-action environment observation & precondition check.
            pre_surf = chosen_method if chosen_method != "application_api" else "auto"
            pre_ctx = await self.perceive(
                surface=pre_surf,
                url=action_params.get("url") if op != "navigate" and self.browser.has_active_page else None,
                expectations=preconditions,
            )
            pre_obs = pre_ctx["observed_state"]
            pre_sha = pre_obs.get("frame_sha256")
            if preconditions and pre_ctx["expected_state"].get("verification_status") != "SATISFIED":
                divs = "; ".join(pre_ctx["expected_state"].get("divergences") or [])
                self.context.record_action(
                    ComputerActionRecord(
                        action_id=f"cact_{uuid.uuid4().hex[:10]}",
                        operation=op,
                        method=chosen_method,
                        target=target_desc,
                        status="PRECONDITION_FAILED",
                        verified=False,
                        pre_frame_sha256=pre_sha,
                        permission_request_id=resolved_perm_id,
                        reason=divs or "Pré-condição não satisfeita.",
                    )
                )
                return ComputerActionExecutionResult(
                    ok=False,
                    status="PRECONDITION_FAILED",
                    operation=op,
                    method=chosen_method,
                    target=target_desc,
                    error_code="PRECONDITION_FAILED",
                    message=f"Pré-condição falhou antes da ação `{op}`: {divs}",
                    permission_request_id=resolved_perm_id,
                    observed_before=pre_obs,
                    verification=pre_ctx["expected_state"],
                )

            # For navigate, we don't require pre-existing open page; for other mutating ops, check surface readiness.
            if (
                op != "navigate"
                and not pre_obs.get("input_available")
                and chosen_method in {"desktop_win32", "windows_uia"}
            ):
                reason = pre_obs.get("unavailable_reason") or f"Superfície `{chosen_method}` indisponível para input."
                self.context.record_action(
                    ComputerActionRecord(
                        action_id=f"cact_{uuid.uuid4().hex[:10]}",
                        operation=op,
                        method=chosen_method,
                        target=target_desc,
                        status="UNAVAILABLE",
                        verified=False,
                        pre_frame_sha256=pre_sha,
                        permission_request_id=resolved_perm_id,
                        reason=reason,
                    )
                )
                return ComputerActionExecutionResult(
                    ok=False,
                    status="UNAVAILABLE",
                    operation=op,
                    method=chosen_method,
                    target=target_desc,
                    error_code="SURFACE_INPUT_UNAVAILABLE",
                    message=reason,
                    permission_request_id=resolved_perm_id,
                    observed_before=pre_obs,
                )

            # 3. Execute through selected controlled backend (never crash unhandled).
            try:
                if chosen_method == "browser_dom":
                    exec_res = await self.browser.execute(op, action_params)
                elif chosen_method == "windows_uia":
                    exec_res = await self.uia.execute(op, action_params)
                elif chosen_method == "desktop_win32":
                    exec_res = await self.desktop.execute(op, action_params)
                else:
                    exec_res = {"ok": False, "error": f"METHOD_NOT_IMPLEMENTED: {chosen_method}"}
            except Exception as exc:
                exec_res = {"ok": False, "error": str(exc) or exc.__class__.__name__}

            if not isinstance(exec_res, dict) or not exec_res.get("ok"):
                err = str((exec_res or {}).get("error") or "Falha na execução da ação computacional.")
                status = "UNAVAILABLE" if "UNAVAILABLE" in err else "FAILED"
                err_code = (
                    "BROWSER_BACKEND_UNAVAILABLE"
                    if "BROWSER_BACKEND_UNAVAILABLE" in err
                    else ("SURFACE_INPUT_UNAVAILABLE" if "UNAVAILABLE" in err else "COMPUTER_ACTION_EXECUTION_FAILED")
                )
                self.context.record_action(
                    ComputerActionRecord(
                        action_id=f"cact_{uuid.uuid4().hex[:10]}",
                        operation=op,
                        method=chosen_method,
                        target=target_desc,
                        status=status,
                        verified=False,
                        pre_frame_sha256=pre_sha,
                        permission_request_id=resolved_perm_id,
                        reason=err,
                    )
                )
                return ComputerActionExecutionResult(
                    ok=False,
                    status=status,
                    operation=op,
                    method=chosen_method,
                    target=target_desc,
                    error_code=err_code,
                    message=err,
                    permission_request_id=resolved_perm_id,
                    observed_before=pre_obs,
                    details=dict(exec_res or {}),
                )

            # 4. Post-action observation & verification against postconditions.
            await asyncio.sleep(0.05)
            post_surf = chosen_method if chosen_method != "application_api" else "auto"
            self._preferred_surface = post_surf if post_surf == "browser_dom" else self._preferred_surface
            post_ctx = await self.perceive(surface=post_surf)
            post_obs = post_ctx["observed_state"]
            post_sha = post_obs.get("frame_sha256")
            delta_score = compute_frame_delta(
                pre_sha,
                pre_obs.get("frame_dhash"),
                post_sha,
                post_obs.get("frame_dhash"),
            )

            # Fail closed if capture became unavailable after mutation (never assume success!).
            if not post_obs.get("capture_available"):
                msg = post_obs.get("unavailable_reason") or "Captura pós-ação indisponível; resultado não verificável."
                self.context.record_action(
                    ComputerActionRecord(
                        action_id=f"cact_{uuid.uuid4().hex[:10]}",
                        operation=op,
                        method=chosen_method,
                        target=target_desc,
                        status="VERIFICATION_FAILED",
                        verified=False,
                        pre_frame_sha256=pre_sha,
                        post_frame_sha256=post_sha,
                        delta_score=delta_score,
                        permission_request_id=resolved_perm_id,
                        reason=msg,
                    )
                )
                return ComputerActionExecutionResult(
                    ok=False,
                    status="VERIFICATION_FAILED",
                    operation=op,
                    method=chosen_method,
                    target=target_desc,
                    error_code="POST_ACTION_OBSERVATION_UNAVAILABLE",
                    message=msg,
                    permission_request_id=resolved_perm_id,
                    observed_before=pre_obs,
                    observed_after=post_obs,
                    delta_score=delta_score,
                    details=exec_res,
                )

            exp_state = self.context.evaluate_expected(
                postconditions,
                pre_frame_sha256=pre_sha,
                post_frame_sha256=post_sha,
                delta_score=delta_score,
            )
            verified = exp_state.verification_status in {"SATISFIED", "NOT_CHECKED"}
            final_status = "SUCCEEDED" if verified else "VERIFICATION_FAILED"
            final_msg = (
                f"Ação `{op}` executada via `{chosen_method}` e verificada no ambiente."
                if verified
                else "Pós-condição divergiu após ação: " + "; ".join(exp_state.divergences)
            )
            self.context.record_action(
                ComputerActionRecord(
                    action_id=f"cact_{uuid.uuid4().hex[:10]}",
                    operation=op,
                    method=chosen_method,
                    target=target_desc,
                    status=final_status,
                    verified=verified,
                    pre_frame_sha256=pre_sha,
                    post_frame_sha256=post_sha,
                    delta_score=delta_score,
                    permission_request_id=resolved_perm_id,
                    reason=final_msg,
                )
            )
            await self.perception_loop._emit_update()
            return ComputerActionExecutionResult(
                ok=verified,
                status=final_status,
                operation=op,
                method=chosen_method,
                target=target_desc,
                error_code=None if verified else "POSTCONDITION_DIVERGED",
                message=final_msg,
                permission_request_id=resolved_perm_id,
                observed_before=pre_obs,
                observed_after=post_obs,
                verification=exp_state.to_dict(),
                delta_score=delta_score,
                details=exec_res,
            )

    async def close(self) -> None:
        await self.perception_loop.stop()
        await self.browser.close()
