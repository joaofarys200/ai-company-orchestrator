"""Phase 6 Central Multi-Module & Multi-Agent Orchestrator."""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
import hashlib
import json
import time
from typing import Any, Awaitable, Callable
import uuid

from agents.agent_profiles import create_default_agent_profile_registry
from services.computer_agent.agent import ComputerAgent
from services.computer_agent.backends import classify_computer_action_risk
from services.multi_module_orchestrator.contracts import (
    AGENT_SPECIALISTS,
    MAX_RECOVERY_ATTEMPTS_PER_RUN,
    SWARM_ROLE_PRESETS,
    CompositePlanSpec,
    PlanStepSpec,
    PlanValidationError,
    compute_execution_waves,
    decompose_goal_to_swarm_steps,
    validate_composite_plan,
)
from services.multi_module_orchestrator.llm_swarm import (
    SwarmLlmPolicy,
    SwarmReasoningService,
    resolve_swarm_llm_policy,
)
from services.multi_module_orchestrator.persistence import (
    OrchestrationRunStore,
    RunRecord,
    StepRuntimeRecord,
)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


DEFAULT_CAPABILITIES: dict[str, dict[str, Any]] = {
    "product.analyze": {"mutating": False, "min_risk": "READ_ONLY", "dispatch": "specialist"},
    "design.specify": {"mutating": False, "min_risk": "READ_ONLY", "dispatch": "specialist"},
    "coding.analyze": {"mutating": False, "min_risk": "READ_ONLY", "dispatch": "specialist"},
    "qa.verify": {"mutating": False, "min_risk": "READ_ONLY", "dispatch": "specialist"},
    "computer.perceive": {"mutating": False, "min_risk": "READ_ONLY", "dispatch": "computer"},
    "computer.interact": {"mutating": True, "min_risk": "LOW_RISK_MUTATION", "dispatch": "computer"},
    "workflow.query": {"mutating": False, "min_risk": "READ_ONLY", "dispatch": "action_bus"},
    "workflow.create": {"mutating": True, "min_risk": "LOW_RISK_MUTATION", "dispatch": "action_bus"},
    "workflow.execute": {"mutating": True, "min_risk": "HIGH_RISK_MUTATION", "dispatch": "action_bus"},
    "mission.query": {"mutating": False, "min_risk": "READ_ONLY", "dispatch": "action_bus"},
    "mission.execute": {"mutating": True, "min_risk": "LOW_RISK_MUTATION", "dispatch": "action_bus"},
    "study.execute": {"mutating": True, "min_risk": "LOW_RISK_MUTATION", "dispatch": "action_bus"},
    "ai.orchestrate": {"mutating": True, "min_risk": "LOW_RISK_MUTATION", "dispatch": "action_bus"},
    "app.open_local": {"mutating": True, "min_risk": "HIGH_RISK_MUTATION", "dispatch": "action_bus"},
}


_RISK_ORDER = {
    "READ_ONLY": 0,
    "LOW_RISK_MUTATION": 1,
    "HIGH_RISK_MUTATION": 2,
    "CRITICAL_MUTATION": 3,
}


def _max_risk(a: str, b: str) -> str:
    return a if _RISK_ORDER.get(a, 3) >= _RISK_ORDER.get(b, 3) else b


class MultiModuleOrchestrator:
    """Central coordinator unifying Alex, Clara, Devon, Quinn, ComputerAgent, and domain workers."""

    def __init__(
        self,
        *,
        store: OrchestrationRunStore | None = None,
        computer_agent: ComputerAgent | None = None,
        action_bus_client: Any | None = None,
        permission_evaluator: Callable[..., Any] | None = None,
        specialist_executor: Callable[[PlanStepSpec, dict[str, Any]], dict[str, Any] | Awaitable[dict[str, Any]]] | None = None,
        event_emitter: Callable[[dict[str, Any]], Any] | None = None,
        capabilities: dict[str, dict[str, Any]] | None = None,
        swarm_reasoning_service: SwarmReasoningService | None = None,
        project_root: Any | None = None,
    ) -> None:
        self.store = store or OrchestrationRunStore()
        self.event_emitter = event_emitter
        self.capabilities = dict(capabilities or DEFAULT_CAPABILITIES)
        self.profiles = create_default_agent_profile_registry()
        self._action_bus = action_bus_client
        self._permission_evaluator = permission_evaluator
        self._specialist_executor = specialist_executor
        self._project_root = project_root
        self._swarm_reasoning = swarm_reasoning_service or SwarmReasoningService(
            project_root=project_root
        )
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._active_subagent_tasks: dict[tuple[str, str], asyncio.Task[Any]] = {}
        self._run_locks: dict[str, asyncio.Lock] = {}
        self._consumed_step_grants: dict[str, str] = {}

        if computer_agent is not None:
            self.computer_agent = computer_agent
        else:
            self.computer_agent = ComputerAgent(
                permission_evaluator=permission_evaluator,
                on_context_update=self._on_computer_context_updated,
            )

    async def _emit_event(self, payload: dict[str, Any]) -> None:
        cb = self.event_emitter
        if cb is None:
            return
        try:
            res = cb(payload)
            if asyncio.iscoroutine(res):
                await res
        except Exception:
            pass

    async def _on_computer_context_updated(self, ctx_payload: dict[str, Any]) -> None:
        await self._emit_event(
            {
                "type": "computer_context_updated",
                "timestamp": _utc_iso(),
                "context": ctx_payload,
            }
        )

    async def _emit_run_status(self, record: RunRecord) -> None:
        await self._emit_event(
            {
                "type": "orchestration_status",
                "run_id": record.run_id,
                "operation_id": record.operation_id,
                "status": record.status,
                "progress_percentage": record.progress_percentage(),
                "run": record.to_dict(),
                "timestamp": _utc_iso(),
            }
        )

    def _effective_step_risk(self, step: PlanStepSpec) -> str:
        cap = self.capabilities.get(step.action) or {}
        floor = str(cap.get("min_risk") or ("LOW_RISK_MUTATION" if step.mutating else "READ_ONLY"))
        if step.action == "computer.interact":
            comp_floor = classify_computer_action_risk(
                str(step.inputs.get("operation") or ""),
                dict(step.inputs.get("params") or step.inputs),
            )
            floor = _max_risk(floor, comp_floor)
        return _max_risk(floor, step.risk_level)

    def create_plan(
        self,
        *,
        goal: str,
        steps: list[dict[str, Any] | PlanStepSpec] | None = None,
        proposer: str = "alex",
        caller_role: str = "mission",
        operation_id: str | None = None,
        run_id: str | None = None,
        execution_mode: str = "sequential",
        max_concurrency: int = 4,
        reasoning_mode: str = "auto",
        llm_provider: str = "auto",
    ) -> RunRecord:
        """Build, validate, and persist an explicit multi-module plan without guessing missing structure."""
        clean_goal = str(goal or "").strip()
        if not clean_goal or len(clean_goal) < 4:
            raise PlanValidationError(
                "AMBIGUOUS_GOAL",
                "Objetivo demasiado vago ou vazio; especifica objetivo e etapas explícitas.",
            )

        if not steps:
            raise PlanValidationError(
                "INCOMPLETE_OR_AMBIGUOUS_PLAN",
                "Nenhuma etapa estruturada foi fornecida; o orquestrador não inventa passos implícitos sem especificação.",
            )

        parsed_steps = [
            s if isinstance(s, PlanStepSpec) else PlanStepSpec.from_dict(s)
            for s in steps
        ]
        plan = CompositePlanSpec(
            plan_id=f"plan_{uuid.uuid4().hex[:10]}",
            goal=clean_goal,
            steps=parsed_steps,
            proposer=proposer,
        )
        waves = compute_execution_waves(
            plan,
            available_capabilities=set(self.capabilities.keys()),
        )
        topo = [sid for wave in waves for sid in wave]

        # Enforce authoritative risk floors during plan creation (prevent risk downgrade at plan level).
        for step in plan.steps:
            cap = self.capabilities.get(step.action, {})
            step.mutating = bool(step.mutating or cap.get("mutating", False))
            step.risk_level = self._effective_step_risk(step)
            if step.risk_level == "CRITICAL_MUTATION":
                raise PlanValidationError(
                    "CRITICAL_MUTATION_FORBIDDEN",
                    f"Etapa `{step.step_id}` exige mutação crítica bloqueada por política.",
                )

        resolved_run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        norm_mode = "parallel_swarm" if str(execution_mode).strip().lower() == "parallel_swarm" else "sequential"
        bounded_conc = max(1, min(int(max_concurrency or 4), 6))
        llm_policy = resolve_swarm_llm_policy(
            reasoning_mode=reasoning_mode,
            llm_provider=llm_provider,
            max_concurrency=bounded_conc,
            project_root=self._swarm_reasoning.project_root,
        )
        ordered_steps = {
            sid: StepRuntimeRecord(
                step_id=st.step_id,
                title=st.title,
                owner_agent=st.owner_agent,
                module=st.module,
                action=st.action,
                depends_on=list(st.depends_on),
                mutating=st.mutating,
                risk_level=st.risk_level,
                wave_index=st.wave_index,
                subagent_id=f"sub_{resolved_run_id[-6:]}_{st.step_id}",
                context_scope=st.context_scope or f"isolated:{st.module}",
            )
            for sid in topo
            for st in (next(x for x in plan.steps if x.step_id == sid),)
        }

        record = RunRecord(
            run_id=resolved_run_id,
            operation_id=operation_id,
            plan=plan,
            status="PLANNED",
            proposer=proposer,
            caller_role=caller_role,
            step_records=ordered_steps,
            shared_context={
                "outputs": {},
                "audit": {
                    "proposer": proposer,
                    "caller_role": caller_role,
                    "topo_order": topo,
                    "waves": waves,
                    "execution_mode": norm_mode,
                    "max_concurrency": bounded_conc,
                },
            },
            environment_snapshot=self.computer_agent.context.to_dict(),
            execution_mode=norm_mode,
            max_concurrency=bounded_conc,
            active_wave=0,
            total_waves=max(1, len(waves)),
            reasoning_mode=llm_policy.reasoning_mode,
            llm_provider=llm_policy.requested_provider,
            resolved_provider=llm_policy.resolved_provider,
            resolved_model=llm_policy.resolved_model,
            llm_concurrency=llm_policy.llm_concurrency,
            vram_guard_active=llm_policy.vram_guard_active,
        )
        self.store.create_checkpoint(
            record,
            reason="Plano paralelo Agent Swarm validado" if norm_mode == "parallel_swarm" else "Plano multi-módulo validado",
            environment_snapshot=record.environment_snapshot,
        )
        return record

    def create_swarm_plan(
        self,
        *,
        goal: str,
        roles: list[str] | None = None,
        include_browser_qa: bool = True,
        include_document_synthesis: bool = True,
        max_concurrency: int = 4,
        reasoning_mode: str = "auto",
        llm_provider: str = "auto",
        proposer: str = "alex",
        caller_role: str = "mission",
        operation_id: str | None = None,
        run_id: str | None = None,
    ) -> RunRecord:
        """Decompose a large request into parallel isolated subagent waves and persist a swarm plan."""
        steps = decompose_goal_to_swarm_steps(
            goal,
            roles=roles,
            include_browser_qa=include_browser_qa,
            include_document_synthesis=include_document_synthesis,
        )
        return self.create_plan(
            goal=goal,
            steps=steps,
            proposer=proposer,
            caller_role=caller_role,
            operation_id=operation_id,
            run_id=run_id,
            execution_mode="parallel_swarm",
            max_concurrency=max_concurrency,
            reasoning_mode=reasoning_mode,
            llm_provider=llm_provider,
        )

    async def _authorize_step(
        self,
        *,
        run: RunRecord,
        step: PlanStepSpec,
        permission_grants: dict[str, str] | None,
        rpc_server: Any | None,
    ) -> tuple[bool, str | None, str | None, str, str | None]:
        """Enforce fail-closed PermissionGateway check with separate proposer/authorizer auditability."""
        effective_risk = self._effective_step_risk(step)
        if effective_risk == "CRITICAL_MUTATION":
            return False, None, "PERMISSION_BLOCKED_BY_POLICY", "Mutação crítica bloqueada por política.", None

        is_mutating = step.mutating or effective_risk != "READ_ONLY"
        if not is_mutating:
            return True, None, None, "Leitura autorizada.", "read_only_policy"

        grants_map = permission_grants or {}
        supplied_grant = grants_map.get(step.step_id) or (
            str(step.inputs.get("permission_request_id")).strip()
            if step.inputs.get("permission_request_id")
            else None
        )

        sig_raw = json.dumps(
            {
                "run_id": run.run_id,
                "step_id": step.step_id,
                "action": step.action,
                "module": step.module,
            },
            sort_keys=True,
        )
        step_sig = hashlib.sha256(sig_raw.encode("utf-8")).hexdigest()[:24]

        if supplied_grant:
            prev_owner = self._consumed_step_grants.get(supplied_grant)
            if prev_owner is not None:
                return (
                    False,
                    supplied_grant,
                    "PERMISSION_REUSED",
                    f"Grant `{supplied_grant}` já foi consumido em `{prev_owner}` (replay bloqueado).",
                    None,
                )

        if self._permission_evaluator is not None:
            res = self._permission_evaluator(
                run_id=run.run_id,
                step_id=step.step_id,
                action=step.action,
                module=step.module,
                owner_agent=step.owner_agent,
                params=step.inputs,
                risk_level=effective_risk,
                permission_request_id=supplied_grant,
                proposer=run.proposer,
                caller_role=run.caller_role,
                signature=step_sig,
            )
            if asyncio.iscoroutine(res):
                res = await res
            if not isinstance(res, dict) or not res.get("allowed"):
                code = str((res or {}).get("code") or "PERMISSION_REQUIRED")
                msg = str((res or {}).get("reason") or f"Aprovação necessária para etapa `{step.step_id}` ({step.action}).")
                return False, (res or {}).get("request_id") or supplied_grant, code, msg, None
            resolved_id = str(res.get("request_id") or supplied_grant or "") or None
            if resolved_id:
                self._consumed_step_grants[resolved_id] = f"{run.run_id}:{step.step_id}"
            return True, resolved_id, None, "Autorizado pelo PermissionGateway.", str(res.get("authorizer") or "permission_gateway")

        # Production Reverse-RPC fail-closed PermissionBridgeClient verification.
        from workers.common.permission_client import PermissionBridgeClient

        if not PermissionBridgeClient.is_available(rpc_server):
            return (
                False,
                supplied_grant,
                "PERMISSION_GATEWAY_UNAVAILABLE",
                f"PermissionGateway indisponível: etapa mutável `{step.step_id}` bloqueada.",
                None,
            )

        if supplied_grant is None:
            created = await PermissionBridgeClient.create_request(
                tool_name=step.action,
                action=step.action,
                requested_operation=f"{run.run_id}:{step.step_id}:{step.title}",
                resource=f"{step.module}:{step.step_id}",
                reason=f"Etapa `{step.step_id}` ({step.owner_agent} -> {step.action}) no plano `{run.plan.goal}`.",
                risk_level=effective_risk,
                affected_resources=[step.module, step.action, step.owner_agent],
                params=step.inputs,
                rpc_server=rpc_server,
            )
            status = str(created.get("status") or "").upper()
            req_id = str(created.get("request_id") or "") or None
            if status in {"APPROVED", "AVAILABLE"} and req_id:
                self._consumed_step_grants[req_id] = f"{run.run_id}:{step.step_id}"
                return True, req_id, None, "Autorizado.", "permission_gateway"
            if status in {"BLOCKED_BY_POLICY", "DENIED", "EXPIRED"}:
                return False, req_id, "PERMISSION_BLOCKED_BY_POLICY", str(created.get("reason") or "Bloqueado por política."), None
            return False, req_id, "PERMISSION_APPROVAL_REQUIRED", str(created.get("reason") or "Aguardar aprovação humana."), None

        info = await PermissionBridgeClient.get_status(supplied_grant, rpc_server=rpc_server)
        status = str(info.get("status") or "").upper()
        if status != "APPROVED":
            return False, supplied_grant, f"PERMISSION_{status or 'DENIED'}", f"Grant `{supplied_grant}` não aprovado ({status}).", None
        self._consumed_step_grants[supplied_grant] = f"{run.run_id}:{step.step_id}"
        return True, supplied_grant, None, "Grant verificado.", "permission_gateway"

    async def _run_specialist_fallback(
        self,
        step: PlanStepSpec,
        resolved_inputs: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            profile = self.profiles.get(step.owner_agent)
            agent_id = profile.id
            agent_role = profile.role
        except KeyError:
            meta = AGENT_SPECIALISTS.get(step.owner_agent, {})
            agent_id = step.owner_agent
            agent_role = str(meta.get("role") or step.owner_agent)

        if self._specialist_executor is None:
            return {
                "ok": False,
                "status": "FAILED",
                "error_code": "SPECIALIST_EXECUTOR_UNAVAILABLE",
                "reason": f"Nenhum executor especialista configurado para `{agent_id}` (`{step.action}`).",
                "agent_id": agent_id,
                "agent_role": agent_role,
                "module": step.module,
                "action": step.action,
            }

        out = self._specialist_executor(step, resolved_inputs)
        if asyncio.iscoroutine(out):
            out = await out
        if not isinstance(out, dict):
            return {
                "ok": False,
                "status": "FAILED",
                "error_code": "SPECIALIST_INVALID_OUTPUT",
                "reason": f"Executor especialista `{agent_id}` devolveu saída não estruturada.",
                "agent_id": agent_id,
                "agent_role": agent_role,
                "module": step.module,
                "action": step.action,
            }
        return dict(out)

    def _resolve_inputs(
        self,
        step: PlanStepSpec,
        shared_outputs: dict[str, Any],
        *,
        subagent_id: str | None = None,
    ) -> dict[str, Any]:
        """Build an isolated, deep-copied input payload for a subagent (no sibling state leak)."""
        resolved: dict[str, Any] = {}
        upstream_allowed = {
            dep: copy.deepcopy(shared_outputs[dep])
            for dep in step.depends_on
            if dep in shared_outputs
        }
        for k, v in step.inputs.items():
            if isinstance(v, str) and v.startswith("$step."):
                parts = v[len("$step."):].split(".", 1)
                dep_id = parts[0]
                if dep_id in upstream_allowed:
                    if len(parts) == 2 and isinstance(upstream_allowed[dep_id], dict):
                        resolved[k] = copy.deepcopy(upstream_allowed[dep_id].get(parts[1]))
                    else:
                        resolved[k] = copy.deepcopy(upstream_allowed[dep_id])
                    continue
            resolved[k] = copy.deepcopy(v)
        if upstream_allowed:
            resolved.setdefault("upstream_outputs", upstream_allowed)
        resolved["subagent_context"] = {
            "subagent_id": subagent_id or f"sub_{step.step_id}",
            "context_scope": step.context_scope or f"isolated:{step.module}",
            "wave_index": step.wave_index,
            "allowed_dependencies": list(step.depends_on),
        }
        return resolved

    def _verify_step_postconditions(
        self,
        step: PlanStepSpec,
        output: dict[str, Any],
    ) -> tuple[bool, str | None, dict[str, Any] | None]:
        post = step.postconditions or {}
        if not post:
            return True, None, output.get("verification") if isinstance(output.get("verification"), dict) else None

        required_keys = [str(k) for k in (post.get("required_output_keys") or []) if str(k).strip()]
        for key in required_keys:
            if key not in output or output.get(key) is None:
                return False, f"Pós-condição falhou: chave de saída obrigatória `{key}` ausente.", None

        env_checks = {
            k: v
            for k, v in post.items()
            if k
            in {
                "expected_window_title_contains",
                "expected_url_contains",
                "expected_element_present",
                "expected_text_present",
                "expected_visual_change",
            }
        }
        if env_checks:
            exp = self.computer_agent.context.evaluate_expected(env_checks)
            if exp.verification_status != "SATISFIED":
                return False, "Pós-condição ambiental divergiu: " + "; ".join(exp.divergences), exp.to_dict()
            return True, None, exp.to_dict()
        return True, None, output.get("verification") if isinstance(output.get("verification"), dict) else None

    async def _execute_single_step(
        self,
        *,
        run: RunRecord,
        step: PlanStepSpec,
        step_rec: StepRuntimeRecord,
        permission_grants: dict[str, str] | None,
        rpc_server: Any | None,
    ) -> bool:
        if run.cancel_requested:
            step_rec.status = "CANCELLED"
            step_rec.finished_at = _utc_iso()
            step_rec.error = run.cancel_reason or "Cancelado pelo utilizador/sistema."
            return False

        step_rec.status = "RUNNING"
        step_rec.started_at = _utc_iso()
        step_rec.executor = f"{step.owner_agent}:{step.module}"
        step_rec.live_logs.append(f"Subagente iniciado em contexto isolado ({step_rec.context_scope})")
        t0 = time.monotonic()
        await self._emit_run_status(run)

        allowed, grant_id, auth_err_code, auth_msg, authorizer = await self._authorize_step(
            run=run,
            step=step,
            permission_grants=permission_grants,
            rpc_server=rpc_server,
        )
        if not allowed:
            step_rec.permission_request_id = grant_id
            step_rec.status = "WAITING_APPROVAL" if auth_err_code == "PERMISSION_APPROVAL_REQUIRED" else "FAILED"
            step_rec.finished_at = _utc_iso()
            step_rec.duration_ms = int((time.monotonic() - t0) * 1000)
            step_rec.error = f"{auth_err_code}: {auth_msg}"
            step_rec.live_logs.append(f"Bloqueado pelo PermissionGateway: {auth_err_code}")
            run.status = "WAITING_APPROVAL" if step_rec.status == "WAITING_APPROVAL" else "FAILED"
            return False

        step_rec.permission_request_id = grant_id
        step_rec.authorizer = authorizer or "permission_gateway"

        if step.preconditions and step.action != "computer.interact":
            env_ctx = await self.computer_agent.perceive(expectations=step.preconditions)
            if env_ctx["expected_state"].get("verification_status") != "SATISFIED":
                divs = "; ".join(env_ctx["expected_state"].get("divergences") or [])
                step_rec.status = "FAILED"
                step_rec.finished_at = _utc_iso()
                step_rec.duration_ms = int((time.monotonic() - t0) * 1000)
                step_rec.verification = env_ctx["expected_state"]
                step_rec.error = f"PRECONDITION_FAILED: {divs}"
                return False

        step_rec.attempt_count += 1
        outputs_snapshot = copy.deepcopy(run.shared_context.get("outputs") or {})
        resolved_inputs = self._resolve_inputs(
            step,
            outputs_snapshot,
            subagent_id=step_rec.subagent_id,
        )
        cap_meta = self.capabilities.get(step.action) or {}
        dispatch_kind = str(cap_meta.get("dispatch") or "specialist")
        step_rec.live_logs.append(f"A executar `{step.action}` via `{dispatch_kind}`")

        try:
            if dispatch_kind == "computer":
                if step.action == "computer.perceive":
                    ctx_dict = await self.computer_agent.perceive(
                        surface=str(resolved_inputs.get("surface") or "auto"),
                        url=resolved_inputs.get("url"),
                        expectations=step.postconditions or step.preconditions,
                    )
                    output = {
                        "ok": bool(ctx_dict["observed_state"].get("capture_available")),
                        "context": ctx_dict,
                        "verification": ctx_dict.get("expected_state"),
                    }
                    if not output["ok"] and step.postconditions:
                        raise RuntimeError(
                            ctx_dict["observed_state"].get("unavailable_reason") or "Captura visual indisponível."
                        )
                else:
                    comp_res = await self.computer_agent.interact(
                        operation=str(resolved_inputs.get("operation") or ""),
                        params=dict(resolved_inputs.get("params") or resolved_inputs),
                        preconditions=step.preconditions,
                        postconditions=step.postconditions,
                        method=str(resolved_inputs.get("method") or "auto"),
                        permission_request_id=grant_id,
                        caller_role=run.caller_role,
                        rpc_server=rpc_server,
                    )
                    output = comp_res.to_dict()
                    if not comp_res.ok:
                        step_rec.verification = comp_res.verification
                        raise RuntimeError(f"{comp_res.error_code or comp_res.status}: {comp_res.message}")

            elif dispatch_kind == "action_bus":
                if self._action_bus is None and self._specialist_executor is None:
                    raise RuntimeError("ACTION_BUS_UNAVAILABLE: ActionBusClient não configurado para executar ação de domínio.")
                if self._action_bus is not None:
                    res = await self._action_bus.dispatch_action(
                        step.action,
                        resolved_inputs,
                        request_id=f"{run.run_id}:{step.step_id}",
                        permission_request_id=grant_id,
                        rpc_server=rpc_server,
                    )
                    res_dict = res.to_dict() if hasattr(res, "to_dict") else dict(res or {})
                    state_str = str(res_dict.get("state") or "").upper()
                    if state_str not in {"SUCCEEDED", "ACCEPTED", "RUNNING"}:
                        err_info = res_dict.get("error") if isinstance(res_dict.get("error"), dict) else {}
                        raise RuntimeError(str(err_info.get("message") or f"ActionBus falhou com estado `{state_str}`."))
                    output = {"ok": True, "action_result": res_dict, **(res_dict.get("result") or {})}
                else:
                    output = await self._run_specialist_fallback(step, resolved_inputs)
            else:
                # For parallel Agent Swarms with explicit subagent roles, use the adaptive hybrid
                # SwarmReasoningService (real local evidence + Gemini parallel / Ollama VRAM-safe LLM)
                # unless an explicit custom specialist_executor was injected (e.g., deterministic tests).
                use_hybrid_swarm_llm = (
                    run.execution_mode == "parallel_swarm"
                    and bool(step.subagent_role)
                    and (self._specialist_executor is None or getattr(self._specialist_executor, "_jarvis_default_runner", False))
                )
                if use_hybrid_swarm_llm:
                    policy = resolve_swarm_llm_policy(
                        reasoning_mode=run.reasoning_mode,
                        llm_provider=run.llm_provider,
                        max_concurrency=run.max_concurrency,
                        project_root=self._swarm_reasoning.project_root,
                    )
                    run.resolved_provider = policy.resolved_provider
                    run.resolved_model = policy.resolved_model
                    run.llm_concurrency = policy.llm_concurrency
                    run.vram_guard_active = policy.vram_guard_active
                    output = await self._swarm_reasoning.run_swarm_subagent(
                        role_key=str(step.subagent_role),
                        goal=run.plan.goal,
                        inputs=resolved_inputs,
                        policy=policy,
                        computer_context=run.environment_snapshot,
                        log_fn=step_rec.live_logs.append,
                    )
                else:
                    output = await self._run_specialist_fallback(step, resolved_inputs)

            if not isinstance(output, dict) or output.get("ok") is False or str(output.get("status") or "").upper() in {"FAILED", "REJECTED", "UNAVAILABLE", "ERROR"}:
                step_rec.outputs = dict(output) if isinstance(output, dict) else {"ok": False}
                err_code = str((output or {}).get("error_code") or (output or {}).get("status") or "STEP_EXECUTION_FAILED") if isinstance(output, dict) else "STEP_EXECUTION_FAILED"
                err_msg = str((output or {}).get("reason") or (output or {}).get("error") or (output or {}).get("message") or f"Etapa `{step.step_id}` falhou sem sucesso verificado.") if isinstance(output, dict) else "Saída de etapa inválida."
                raise RuntimeError(f"{err_code}: {err_msg}" if not err_msg.startswith(err_code) else err_msg)

            post_ok, post_err, ver_dict = self._verify_step_postconditions(step, output)
            step_rec.verification = ver_dict
            if not post_ok:
                raise RuntimeError(post_err or "Pós-condição da etapa não satisfeita.")

            step_rec.status = "SUCCEEDED"
            step_rec.finished_at = _utc_iso()
            step_rec.duration_ms = int((time.monotonic() - t0) * 1000)
            step_rec.outputs = copy.deepcopy(output)
            step_rec.live_logs.append(f"Concluído em {step_rec.duration_ms} ms")
            run.shared_context.setdefault("outputs", {})[step.step_id] = copy.deepcopy(output)
            return True

        except asyncio.CancelledError:
            step_rec.status = "CANCELLED"
            step_rec.finished_at = _utc_iso()
            step_rec.duration_ms = int((time.monotonic() - t0) * 1000)
            step_rec.error = "Cancelado durante execução."
            step_rec.live_logs.append("Subagente cancelado cooperativamente.")
            raise
        except Exception as exc:
            step_rec.status = "FAILED"
            step_rec.finished_at = _utc_iso()
            step_rec.duration_ms = int((time.monotonic() - t0) * 1000)
            step_rec.error = str(exc)
            step_rec.live_logs.append(f"Falha: {step_rec.error[:140]}")
            return False

    async def _apply_controlled_recovery(
        self,
        *,
        run: RunRecord,
        failed_step: PlanStepSpec,
        failed_rec: StepRuntimeRecord,
        permission_grants: dict[str, str] | None,
        rpc_server: Any | None,
    ) -> bool:
        """Apply bounded, non-blind failure recovery. Returns True ONLY if idempotent retry succeeded."""
        if len(run.recovery_events) >= MAX_RECOVERY_ATTEMPTS_PER_RUN:
            run.recovery_events.append(
                {
                    "step_id": failed_step.step_id,
                    "policy": failed_step.recovery_policy,
                    "outcome": "RECOVERY_BUDGET_EXHAUSTED",
                    "timestamp": _utc_iso(),
                }
            )
            return False

        policy = failed_step.recovery_policy
        if policy == "alternate_read_only":
            diag = await self.computer_agent.perceive()
            note = f"Diagnóstico read-only capturado ({diag['inferred_state'].get('summary')})."
            failed_rec.recovery_note = note
            run.recovery_events.append(
                {
                    "step_id": failed_step.step_id,
                    "policy": policy,
                    "outcome": "DIAGNOSTIC_CAPTURED",
                    "detail": note,
                    "timestamp": _utc_iso(),
                }
            )
            return False

        if policy == "retry_idempotent" and failed_rec.attempt_count <= min(1, failed_step.max_retries):
            run.recovery_events.append(
                {
                    "step_id": failed_step.step_id,
                    "policy": policy,
                    "outcome": "RETRYING_IDEMPOTENT",
                    "timestamp": _utc_iso(),
                }
            )
            retried = await self._execute_single_step(
                run=run,
                step=failed_step,
                step_rec=failed_rec,
                permission_grants=permission_grants,
                rpc_server=rpc_server,
            )
            return retried

        if policy == "compensate" and failed_step.compensating_step:
            comp_spec = PlanStepSpec.from_dict(failed_step.compensating_step)
            validate_composite_plan(
                CompositePlanSpec(plan_id="comp", goal="compensate", steps=[comp_spec]),
                available_capabilities=set(self.capabilities.keys()),
            )
            comp_rec = StepRuntimeRecord(
                step_id=comp_spec.step_id,
                title=comp_spec.title,
                owner_agent=comp_spec.owner_agent,
                module=comp_spec.module,
                action=comp_spec.action,
                mutating=comp_spec.mutating,
                risk_level=comp_spec.risk_level,
            )
            comp_ok = await self._execute_single_step(
                run=run,
                step=comp_spec,
                step_rec=comp_rec,
                permission_grants=permission_grants,
                rpc_server=rpc_server,
            )
            failed_rec.recovery_note = (
                f"Compensação `{comp_spec.step_id}` concluída."
                if comp_ok
                else f"Compensação `{comp_spec.step_id}` falhou: {comp_rec.error}"
            )
            run.recovery_events.append(
                {
                    "step_id": failed_step.step_id,
                    "policy": policy,
                    "outcome": "COMPENSATED" if comp_ok else "COMPENSATION_FAILED",
                    "compensating_step": comp_spec.step_id,
                    "detail": failed_rec.recovery_note,
                    "timestamp": _utc_iso(),
                }
            )
            return False

        run.recovery_events.append(
            {
                "step_id": failed_step.step_id,
                "policy": policy,
                "outcome": "FAIL_CLOSED_NO_BLIND_RETRY",
                "detail": failed_rec.error,
                "timestamp": _utc_iso(),
            }
        )
        return False

    def _build_final_summary(self, run: RunRecord) -> str:
        outputs = run.shared_context.get("outputs") or {}
        if "sub_document" in outputs and isinstance(outputs["sub_document"], dict):
            doc = outputs["sub_document"]
            for key in ("final_document", "analysis_markdown", "executive_summary", "summary", "raw_text", "content", "output"):
                val = doc.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()[:8000]
        parts: list[str] = []
        for sid, rec in run.step_records.items():
            if rec.status == "SUCCEEDED":
                out_text = ""
                if isinstance(rec.outputs, dict):
                    for key in ("final_document", "analysis_markdown", "summary", "executive_summary", "raw_text", "output", "content", "result"):
                        v = rec.outputs.get(key)
                        if isinstance(v, str) and v.strip():
                            out_text = v.strip()[:900]
                            break
                parts.append(f"### [{rec.owner_agent.upper()}] {rec.title}\n{out_text}" if out_text else f"- [{rec.owner_agent.upper()}] {rec.title} (concluído)")
            elif rec.status in {"FAILED", "WAITING_APPROVAL", "CANCELLED"}:
                parts.append(f"- [{rec.owner_agent.upper()}] {rec.title}: {rec.status}" + (f" ({rec.error})" if rec.error else ""))
        return "\n\n".join(parts) if parts else f"Execução concluída com estado {run.status}."

    async def execute_run(
        self,
        run_id: str,
        *,
        permission_grants: dict[str, str] | None = None,
        rpc_server: Any | None = None,
        start_continuous_perception: bool = False,
        perception_interval_ms: int = 1000,
        parallel_waves: bool | None = None,
        max_concurrency: int | None = None,
        reasoning_mode: str | None = None,
        llm_provider: str | None = None,
    ) -> RunRecord:
        """Execute a validated composite plan sequentially or in parallel DAG waves with isolated subagents."""
        run = self.store.load(run_id)
        if run is None:
            raise ValueError(f"Run `{run_id}` não encontrado.")

        current_task = asyncio.current_task()
        if current_task is not None:
            self._active_tasks[run.run_id] = current_task

        step_specs = {s.step_id: s for s in run.plan.steps}
        waves = compute_execution_waves(
            run.plan,
            available_capabilities=set(self.capabilities.keys()),
        )
        topo_order = [sid for wave in waves for sid in wave]
        use_parallel = (
            parallel_waves
            if parallel_waves is not None
            else (run.execution_mode == "parallel_swarm")
        )
        effective_concurrency = max(1, min(int(max_concurrency or run.max_concurrency or 4), 6))
        run.total_waves = max(1, len(waves))
        run.max_concurrency = effective_concurrency
        if use_parallel:
            run.execution_mode = "parallel_swarm"
        if reasoning_mode is not None or llm_provider is not None:
            updated_policy = resolve_swarm_llm_policy(
                reasoning_mode=reasoning_mode or run.reasoning_mode,
                llm_provider=llm_provider or run.llm_provider,
                max_concurrency=effective_concurrency,
                project_root=self._swarm_reasoning.project_root,
            )
            run.reasoning_mode = updated_policy.reasoning_mode
            run.llm_provider = updated_policy.requested_provider
            run.resolved_provider = updated_policy.resolved_provider
            run.resolved_model = updated_policy.resolved_model
            run.llm_concurrency = updated_policy.llm_concurrency
            run.vram_guard_active = updated_policy.vram_guard_active

        run_lock = self._run_locks.setdefault(run.run_id, asyncio.Lock())
        run.status = "RUNNING"
        self.store.save(run)
        await self._emit_run_status(run)

        if start_continuous_perception:
            await self.computer_agent.start_continuous_perception(interval_ms=perception_interval_ms)

        try:
            if use_parallel:
                sem = asyncio.Semaphore(effective_concurrency)
                for wave_idx, wave_step_ids in enumerate(waves):
                    run.active_wave = wave_idx
                    runnable: list[str] = []
                    abort_run = False
                    for sid in wave_step_ids:
                        step = step_specs[sid]
                        rec = run.step_records[sid]
                        rec.wave_index = wave_idx
                        if rec.status == "SUCCEEDED":
                            continue
                        if rec.status == "NEEDS_REVERIFICATION":
                            run.status = "FAILED"
                            run.error = (
                                f"Etapa mutável `{sid}` estava em execução antes de uma interrupção; "
                                "re-verificação humana explícita obrigatória antes de repetir mutação."
                            )
                            abort_run = True
                            break
                        if run.cancel_requested:
                            rec.status = "CANCELLED"
                            rec.finished_at = _utc_iso()
                            rec.error = run.cancel_reason or "Execução cancelada."
                            continue
                        dep_failed = [
                            dep
                            for dep in step.depends_on
                            if run.step_records[dep].status != "SUCCEEDED"
                        ]
                        if dep_failed:
                            rec.status = "SKIPPED_UPSTREAM_FAILED"
                            rec.finished_at = _utc_iso()
                            rec.error = f"Dependência(s) não concluída(s): {', '.join(dep_failed)}"
                            continue
                        runnable.append(sid)

                    if abort_run:
                        break
                    if not runnable:
                        continue

                    async def _run_wave_member(member_sid: str) -> None:
                        step = step_specs[member_sid]
                        rec = run.step_records[member_sid]
                        async with sem:
                            ok = await self._execute_single_step(
                                run=run,
                                step=step,
                                step_rec=rec,
                                permission_grants=permission_grants,
                                rpc_server=rpc_server,
                            )
                            if not ok and rec.status == "FAILED":
                                recovered = await self._apply_controlled_recovery(
                                    run=run,
                                    failed_step=step,
                                    failed_rec=rec,
                                    permission_grants=permission_grants,
                                    rpc_server=rpc_server,
                                )
                                if not recovered and not run.error:
                                    run.error = rec.error
                            async with run_lock:
                                run.environment_snapshot = self.computer_agent.context.to_dict()
                                self.store.create_checkpoint(
                                    run,
                                    reason=f"Onda {wave_idx + 1} · subagente `{member_sid}` ({rec.status})",
                                    environment_snapshot=run.environment_snapshot,
                                )
                                await self._emit_run_status(run)

                    wave_tasks: list[asyncio.Task[Any]] = []
                    for sid in runnable:
                        task = asyncio.create_task(_run_wave_member(sid))
                        self._active_subagent_tasks[(run.run_id, sid)] = task
                        wave_tasks.append(task)
                    try:
                        await asyncio.gather(*wave_tasks, return_exceptions=False)
                    except asyncio.CancelledError:
                        for t in wave_tasks:
                            if not t.done():
                                t.cancel()
                        await asyncio.gather(*wave_tasks, return_exceptions=True)
                        raise
                    finally:
                        for sid in runnable:
                            self._active_subagent_tasks.pop((run.run_id, sid), None)

                    if any(run.step_records[sid].status == "WAITING_APPROVAL" for sid in runnable):
                        run.status = "WAITING_APPROVAL"
                        self.store.save(run)
                        await self._emit_run_status(run)
                        return run
            else:
                for sid in topo_order:
                    step = step_specs[sid]
                    rec = run.step_records[sid]
                    run.active_wave = rec.wave_index
                    if rec.status == "SUCCEEDED":
                        continue
                    if rec.status == "NEEDS_REVERIFICATION":
                        run.status = "FAILED"
                        run.error = (
                            f"Etapa mutável `{sid}` estava em execução antes de uma interrupção; "
                            "re-verificação humana explícita obrigatória antes de repetir mutação."
                        )
                        break

                    if run.cancel_requested:
                        rec.status = "CANCELLED"
                        rec.finished_at = _utc_iso()
                        rec.error = run.cancel_reason or "Execução cancelada."
                        continue

                    dep_failed = [
                        dep
                        for dep in step.depends_on
                        if run.step_records[dep].status != "SUCCEEDED"
                    ]
                    if dep_failed:
                        rec.status = "SKIPPED_UPSTREAM_FAILED"
                        rec.finished_at = _utc_iso()
                        rec.error = f"Dependência(s) não concluída(s): {', '.join(dep_failed)}"
                        continue

                    ok = await self._execute_single_step(
                        run=run,
                        step=step,
                        step_rec=rec,
                        permission_grants=permission_grants,
                        rpc_server=rpc_server,
                    )
                    if not ok and rec.status == "FAILED":
                        recovered = await self._apply_controlled_recovery(
                            run=run,
                            failed_step=step,
                            failed_rec=rec,
                            permission_grants=permission_grants,
                            rpc_server=rpc_server,
                        )
                        if not recovered:
                            run.error = rec.error

                    run.environment_snapshot = self.computer_agent.context.to_dict()
                    self.store.create_checkpoint(
                        run,
                        reason=f"Após etapa `{sid}` ({rec.status})",
                        environment_snapshot=run.environment_snapshot,
                    )
                    await self._emit_run_status(run)

                    if rec.status == "WAITING_APPROVAL":
                        run.status = "WAITING_APPROVAL"
                        self.store.save(run)
                        await self._emit_run_status(run)
                        return run

            if run.cancel_requested:
                for rec in run.step_records.values():
                    if rec.status == "PENDING":
                        rec.status = "CANCELLED"
                        rec.finished_at = _utc_iso()
                run.status = "CANCELLED"
            elif any(r.status == "WAITING_APPROVAL" for r in run.step_records.values()):
                run.status = "WAITING_APPROVAL"
            elif any(r.status in {"FAILED", "NEEDS_REVERIFICATION"} for r in run.step_records.values()):
                run.status = "FAILED"
                if not run.error:
                    first_err = next((r.error for r in run.step_records.values() if r.error), None)
                    run.error = first_err or "Uma ou mais etapas falharam."
            else:
                run.status = "SUCCEEDED"

            run.final_summary = self._build_final_summary(run)
            run.environment_snapshot = self.computer_agent.context.to_dict()
            self.store.create_checkpoint(
                run,
                reason=f"Fim da execução ({run.status})",
                environment_snapshot=run.environment_snapshot,
            )
            await self._emit_run_status(run)
            return run
        except asyncio.CancelledError:
            run.cancel_requested = True
            run.status = "CANCELLED"
            for rec in run.step_records.values():
                if rec.status in {"PENDING", "RUNNING"}:
                    rec.status = "CANCELLED"
                    rec.finished_at = _utc_iso()
            self.store.create_checkpoint(run, reason="Execução cancelada")
            await self._emit_run_status(run)
            raise
        finally:
            self._active_tasks.pop(run.run_id, None)
            self._run_locks.pop(run.run_id, None)
            if start_continuous_perception:
                await self.computer_agent.stop_continuous_perception()

    async def cancel_subagent(
        self,
        run_id: str,
        step_id: str,
        reason: str = "Subagente cancelado pelo operador.",
    ) -> RunRecord:
        """Cooperatively cancel an individual subagent step inside an active parallel swarm."""
        run = self.store.load(run_id)
        if run is None:
            raise ValueError(f"Run `{run_id}` não encontrado.")
        rec = run.step_records.get(step_id)
        if rec is None:
            raise ValueError(f"Subagente `{step_id}` não encontrado em `{run_id}`.")
        sub_task = self._active_subagent_tasks.get((run_id, step_id))
        if sub_task is not None and not sub_task.done():
            sub_task.cancel()
        if rec.status in {"PENDING", "RUNNING", "WAITING_APPROVAL"}:
            rec.status = "CANCELLED"
            rec.finished_at = _utc_iso()
            rec.error = reason
            rec.live_logs.append(f"Cancelado individualmente: {reason}")
            self.store.create_checkpoint(run, reason=f"Subagente `{step_id}` cancelado")
            await self._emit_run_status(run)
        return run

    async def resume_run(
        self,
        run_id: str,
        *,
        permission_grants: dict[str, str] | None = None,
        rpc_server: Any | None = None,
    ) -> RunRecord:
        """Resume a persisted run ONLY after integrity verification and fresh environment observation."""
        run = self.store.load(run_id)
        if run is None:
            raise ValueError(f"Run `{run_id}` não encontrado.")
        if run.status in {"SUCCEEDED", "CANCELLED"}:
            return run

        # Re-verify current environment BEFORE any further mutation.
        fresh_env = await self.computer_agent.perceive()
        run.environment_snapshot = fresh_env

        for rec in run.step_records.values():
            if rec.status == "RUNNING":
                if rec.mutating:
                    rec.status = "NEEDS_REVERIFICATION"
                    rec.error = "Etapa mutável interrompida no crash; não repetida automaticamente."
                else:
                    rec.status = "PENDING"
            elif rec.status == "WAITING_APPROVAL" and permission_grants and rec.step_id in permission_grants:
                rec.status = "PENDING"
                rec.error = None

        self.store.create_checkpoint(
            run,
            reason="Retoma após re-observação do ambiente",
            environment_snapshot=fresh_env,
        )
        return await self.execute_run(
            run_id,
            permission_grants=permission_grants,
            rpc_server=rpc_server,
        )

    async def cancel_run(self, run_id: str, reason: str = "Cancelamento solicitado pelo operador.") -> RunRecord:
        """Cooperatively cancel an active or queued composite orchestration run."""
        run = self.store.load(run_id)
        if run is None:
            raise ValueError(f"Run `{run_id}` não encontrado.")
        run.cancel_requested = True
        run.cancel_reason = reason
        await self.computer_agent.stop_continuous_perception()
        active_task = self._active_tasks.get(run_id)
        if active_task is not None and not active_task.done() and active_task is not asyncio.current_task():
            active_task.cancel()
        if run.status not in {"SUCCEEDED", "CANCELLED"}:
            run.status = "CANCELLED"
            for rec in run.step_records.values():
                if rec.status in {"PENDING", "RUNNING", "WAITING_APPROVAL"}:
                    rec.status = "CANCELLED"
                    rec.finished_at = _utc_iso()
                    rec.error = reason
            self.store.create_checkpoint(run, reason=f"Cancelado: {reason}")
            await self._emit_run_status(run)
        return run

    def get_run(self, run_id: str) -> RunRecord | None:
        return self.store.load(run_id)

    def list_runs(self, *, limit: int = 20) -> list[dict[str, Any]]:
        return self.store.list_runs(limit=limit)

    def get_llm_status(
        self,
        *,
        reasoning_mode: str = "auto",
        llm_provider: str = "auto",
        max_concurrency: int = 4,
    ) -> dict[str, Any]:
        policy = resolve_swarm_llm_policy(
            reasoning_mode=reasoning_mode,
            llm_provider=llm_provider,
            max_concurrency=max_concurrency,
            project_root=self._swarm_reasoning.project_root,
        )
        return policy.to_dict()

    def list_capabilities(self) -> dict[str, Any]:
        return {
            "agents": AGENT_SPECIALISTS,
            "capabilities": dict(self.capabilities),
            "swarm_llm": self.get_llm_status(),
        }
