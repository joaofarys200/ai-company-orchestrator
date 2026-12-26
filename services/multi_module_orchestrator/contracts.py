"""Typed Contracts, Capability Compatibility, and DAG Validation for Phase 6 Orchestrator."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any


MAX_PLAN_STEPS = 25
MAX_PLAN_DEPTH = 8
MAX_RECOVERY_ATTEMPTS_PER_RUN = 3

VALID_MODULES = {
    "product",
    "design",
    "coding",
    "qa",
    "computer",
    "workflows",
    "missions",
    "study",
    "ai",
    "local_app",
}

ALLOWED_MODULES_BY_AGENT: dict[str, set[str]] = {
    "alex": {"product", "missions", "workflows", "study", "ai"},
    "clara": {"design", "computer", "coding", "ai"},
    "devon": {"coding", "workflows", "missions", "ai", "local_app"},
    "quinn": {"qa", "computer", "missions", "workflows", "coding"},
    "computer": {"computer", "local_app"},
}

ALLOWED_RISK_LEVELS = {
    "READ_ONLY",
    "LOW_RISK_MUTATION",
    "HIGH_RISK_MUTATION",
    "CRITICAL_MUTATION",
}

ALLOWED_RECOVERY_POLICIES = {
    "fail_closed",
    "compensate",
    "alternate_read_only",
    "retry_idempotent",
}

AGENT_SPECIALISTS: dict[str, dict[str, Any]] = {
    "alex": {
        "id": "alex",
        "name": "Alex",
        "role": "product_manager",
        "tag": "[ALEX]",
        "description": "Planeamento composto, requisitos, critérios de aceitação e coordenação produto.",
        "allowed_modules": sorted(ALLOWED_MODULES_BY_AGENT["alex"]),
    },
    "clara": {
        "id": "clara",
        "name": "Clara",
        "role": "product_designer",
        "tag": "[CLARA]",
        "description": "Design UI/UX, ergonomia visual e inspeção estruturada de interfaces.",
        "allowed_modules": sorted(ALLOWED_MODULES_BY_AGENT["clara"]),
    },
    "devon": {
        "id": "devon",
        "name": "Devon",
        "role": "software_engineer",
        "tag": "[DEVON]",
        "description": "Engenharia de código, criação/execução de workflows e integração técnica.",
        "allowed_modules": sorted(ALLOWED_MODULES_BY_AGENT["devon"]),
    },
    "quinn": {
        "id": "quinn",
        "name": "Quinn",
        "role": "quality_engineer",
        "tag": "[QUINN]",
        "description": "Verificação QA, validação de pós-condições e auditoria de evidências.",
        "allowed_modules": sorted(ALLOWED_MODULES_BY_AGENT["quinn"]),
    },
    "computer": {
        "id": "computer",
        "name": "Computer Agent",
        "role": "computer_operator",
        "tag": "[COMPUTER]",
        "description": "Perceção visual contínua e interação híbrida controlada no browser, UIA e desktop.",
        "allowed_modules": sorted(ALLOWED_MODULES_BY_AGENT["computer"]),
    },
}


class PlanValidationError(ValueError):
    """Raised when a composite multi-module plan violates completeness, DAG, depth, or security rules."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


SWARM_ROLE_PRESETS: dict[str, dict[str, Any]] = {
    "research": {
        "id": "research",
        "step_id": "sub_research",
        "label": "Pesquisa & Arquitetura",
        "title": "Pesquisar contexto, requisitos e melhores práticas",
        "owner_agent": "alex",
        "module": "product",
        "action": "product.analyze",
        "context_scope": "isolated:research",
        "expected_outputs": ["findings", "requirements", "risks"],
    },
    "coding": {
        "id": "coding",
        "step_id": "sub_coding",
        "label": "Engenharia & Código",
        "title": "Arquitetar e preparar plano técnico de implementação",
        "owner_agent": "devon",
        "module": "coding",
        "action": "coding.analyze",
        "context_scope": "isolated:coding",
        "expected_outputs": ["implementation_plan", "files_impacted", "code_proposal"],
    },
    "browser_qa": {
        "id": "browser_qa",
        "step_id": "sub_browser_qa",
        "label": "Validação Browser & QA",
        "title": "Definir critérios de verificação, edge-cases e testes",
        "owner_agent": "quinn",
        "module": "qa",
        "action": "qa.verify",
        "context_scope": "isolated:qa",
        "expected_outputs": ["verification_plan", "edge_cases", "qa_checklist"],
    },
    "computer_inspect": {
        "id": "computer_inspect",
        "step_id": "sub_computer_inspect",
        "label": "Perceção Visual do Ecrã",
        "title": "Observar contexto real da aplicação e browser ativos",
        "owner_agent": "computer",
        "module": "computer",
        "action": "computer.perceive",
        "context_scope": "isolated:computer",
        "expected_outputs": ["observed_state", "inferred_state"],
    },
    "document": {
        "id": "document",
        "step_id": "sub_document",
        "label": "Documento & Consolidação Final",
        "title": "Consolidar resultados dos subagentes no entregável final",
        "owner_agent": "clara",
        "module": "design",
        "action": "design.specify",
        "context_scope": "isolated:synthesis",
        "expected_outputs": ["final_document", "executive_summary", "next_actions"],
    },
}


@dataclass(slots=True)
class PlanStepSpec:
    """Single bounded step in a multi-module composite plan."""

    step_id: str
    title: str
    owner_agent: str
    module: str
    action: str
    depends_on: list[str] = field(default_factory=list)
    inputs: dict[str, Any] = field(default_factory=dict)
    expected_outputs: list[str] = field(default_factory=list)
    preconditions: dict[str, Any] = field(default_factory=dict)
    postconditions: dict[str, Any] = field(default_factory=dict)
    mutating: bool = False
    risk_level: str = "READ_ONLY"
    recovery_policy: str = "fail_closed"
    max_retries: int = 0
    compensating_step: dict[str, Any] | None = None
    timeout_seconds: float = 30.0
    context_scope: str = "isolated"
    subagent_role: str | None = None
    wave_index: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "title": self.title,
            "owner_agent": self.owner_agent,
            "module": self.module,
            "action": self.action,
            "depends_on": list(self.depends_on),
            "inputs": dict(self.inputs),
            "expected_outputs": list(self.expected_outputs),
            "preconditions": dict(self.preconditions),
            "postconditions": dict(self.postconditions),
            "mutating": self.mutating,
            "risk_level": self.risk_level,
            "recovery_policy": self.recovery_policy,
            "max_retries": self.max_retries,
            "compensating_step": dict(self.compensating_step) if self.compensating_step else None,
            "timeout_seconds": self.timeout_seconds,
            "context_scope": self.context_scope,
            "subagent_role": self.subagent_role,
            "wave_index": self.wave_index,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PlanStepSpec:
        mutating = bool(raw.get("mutating", False))
        risk_raw = str(raw.get("risk_level") or ("LOW_RISK_MUTATION" if mutating else "READ_ONLY")).strip().upper()
        recovery = str(raw.get("recovery_policy") or "fail_closed").strip().lower()
        return cls(
            step_id=str(raw.get("step_id") or "").strip(),
            title=str(raw.get("title") or "").strip(),
            owner_agent=str(raw.get("owner_agent") or "").strip().lower(),
            module=str(raw.get("module") or "").strip().lower(),
            action=str(raw.get("action") or "").strip(),
            depends_on=[str(d).strip() for d in (raw.get("depends_on") or []) if str(d).strip()],
            inputs=dict(raw.get("inputs") or {}),
            expected_outputs=[str(o).strip() for o in (raw.get("expected_outputs") or []) if str(o).strip()],
            preconditions=dict(raw.get("preconditions") or {}),
            postconditions=dict(raw.get("postconditions") or {}),
            mutating=mutating,
            risk_level=risk_raw,
            recovery_policy=recovery,
            max_retries=int(raw.get("max_retries") or 0),
            compensating_step=dict(raw["compensating_step"]) if isinstance(raw.get("compensating_step"), dict) else None,
            timeout_seconds=max(1.0, min(float(raw.get("timeout_seconds") or 30.0), 300.0)),
            context_scope=str(raw.get("context_scope") or "isolated").strip() or "isolated",
            subagent_role=str(raw.get("subagent_role")).strip() if raw.get("subagent_role") else None,
            wave_index=max(0, int(raw.get("wave_index") or 0)),
        )


@dataclass(slots=True)
class CompositePlanSpec:
    """Validated multi-module execution plan coordinated centrally by JARVIS OS."""

    plan_id: str
    goal: str
    steps: list[PlanStepSpec]
    max_depth: int = MAX_PLAN_DEPTH
    max_steps: int = MAX_PLAN_STEPS
    proposer: str = "orchestrator"
    requires_environment_verification: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "goal": self.goal,
            "steps": [s.to_dict() for s in self.steps],
            "max_depth": self.max_depth,
            "max_steps": self.max_steps,
            "proposer": self.proposer,
            "requires_environment_verification": self.requires_environment_verification,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CompositePlanSpec:
        steps_raw = raw.get("steps") if isinstance(raw.get("steps"), list) else []
        return cls(
            plan_id=str(raw.get("plan_id") or "").strip(),
            goal=str(raw.get("goal") or "").strip(),
            steps=[PlanStepSpec.from_dict(s) for s in steps_raw if isinstance(s, dict)],
            max_depth=int(raw.get("max_depth") or MAX_PLAN_DEPTH),
            max_steps=int(raw.get("max_steps") or MAX_PLAN_STEPS),
            proposer=str(raw.get("proposer") or "orchestrator").strip(),
            requires_environment_verification=bool(raw.get("requires_environment_verification", True)),
        )


def validate_composite_plan(
    plan: CompositePlanSpec,
    *,
    available_capabilities: set[str] | None = None,
) -> list[str]:
    """Validate plan completeness, specialist-module governance, DAG acyclicity, and bounded depth.

    Returns a valid topological execution order of `step_id`s or raises `PlanValidationError`.
    """
    if not plan.goal.strip():
        raise PlanValidationError("INCOMPLETE_PLAN_GOAL", "Objetivo global do plano composto está vazio.")

    if not plan.steps:
        raise PlanValidationError("EMPTY_PLAN_STEPS", "Plano composto sem etapas executáveis; especifica pelo menos um passo.")

    bounded_steps = min(MAX_PLAN_STEPS, max(1, int(plan.max_steps)))
    if len(plan.steps) > bounded_steps:
        raise PlanValidationError(
            "PLAN_STEPS_LIMIT_EXCEEDED",
            f"Plano excede o limite máximo de etapas ({len(plan.steps)} > {bounded_steps}).",
        )

    step_map: dict[str, PlanStepSpec] = {}
    for idx, step in enumerate(plan.steps):
        if not step.step_id:
            raise PlanValidationError("INVALID_STEP_ID", f"Etapa #{idx + 1} sem `step_id`.")
        if step.step_id in step_map:
            raise PlanValidationError("DUPLICATE_STEP_ID", f"`step_id` duplicado no plano: `{step.step_id}`.")
        if not step.title:
            raise PlanValidationError("INCOMPLETE_STEP_TITLE", f"Etapa `{step.step_id}` sem título.")
        if step.owner_agent not in AGENT_SPECIALISTS:
            raise PlanValidationError(
                "UNKNOWN_AGENT_SPECIALIST",
                f"Agente `{step.owner_agent}` na etapa `{step.step_id}` não pertence aos especialistas autorizados.",
            )
        if step.module not in VALID_MODULES:
            raise PlanValidationError("UNKNOWN_MODULE", f"Módulo desconhecido `{step.module}` na etapa `{step.step_id}`.")
        if step.module not in ALLOWED_MODULES_BY_AGENT[step.owner_agent]:
            raise PlanValidationError(
                "AGENT_MODULE_POLICY_MISMATCH",
                f"Agente `{step.owner_agent}` não está autorizado a operar diretamente no módulo `{step.module}` (usa a coordenação central/Computer Agent).",
            )
        if not step.action:
            raise PlanValidationError("INCOMPLETE_STEP_ACTION", f"Etapa `{step.step_id}` sem `action` especificada.")
        if available_capabilities is not None and step.action not in available_capabilities:
            raise PlanValidationError(
                "CAPABILITY_NOT_AVAILABLE",
                f"Ação `{step.action}` na etapa `{step.step_id}` não existe nas capacidades disponíveis.",
            )
        if step.risk_level not in ALLOWED_RISK_LEVELS:
            raise PlanValidationError(
                "INVALID_RISK_LEVEL",
                f"Nível de risco inválido `{step.risk_level}` na etapa `{step.step_id}`.",
            )
        if step.risk_level == "CRITICAL_MUTATION":
            raise PlanValidationError(
                "CRITICAL_MUTATION_FORBIDDEN",
                f"Etapa `{step.step_id}` classificada como CRITICAL_MUTATION é bloqueada por política.",
            )
        if step.mutating and step.risk_level == "READ_ONLY":
            raise PlanValidationError(
                "RISK_DOWNGRADE_REJECTED",
                f"Etapa mutável `{step.step_id}` não pode declarar risco `READ_ONLY`.",
            )
        if step.recovery_policy not in ALLOWED_RECOVERY_POLICIES:
            raise PlanValidationError(
                "INVALID_RECOVERY_POLICY",
                f"Política de recuperação inválida `{step.recovery_policy}` na etapa `{step.step_id}`.",
            )
        # Disallow blind retries on mutating steps without explicit idempotency flag.
        if step.mutating and step.max_retries > 0 and step.recovery_policy != "retry_idempotent":
            raise PlanValidationError(
                "UNSAFE_MUTATION_RETRY",
                f"Etapa mutável `{step.step_id}` não pode ter retry cego (`max_retries={step.max_retries}` sem `retry_idempotent`).",
            )
        step_map[step.step_id] = step

    # Build DAG & check dependencies + acyclicity + depth
    indegree: dict[str, int] = {sid: 0 for sid in step_map}
    dependents: dict[str, list[str]] = {sid: [] for sid in step_map}
    depth_of: dict[str, int] = {sid: 1 for sid in step_map}

    for sid, step in step_map.items():
        seen_deps: set[str] = set()
        for dep in step.depends_on:
            if dep == sid:
                raise PlanValidationError("SELF_DEPENDENCY_CYCLE", f"Etapa `{sid}` depende de si própria.")
            if dep not in step_map:
                raise PlanValidationError(
                    "MISSING_STEP_DEPENDENCY",
                    f"Etapa `{sid}` depende da etapa inexistente `{dep}`.",
                )
            if dep in seen_deps:
                continue
            seen_deps.add(dep)
            indegree[sid] += 1
            dependents[dep].append(sid)

    queue: deque[str] = deque([sid for sid, deg in indegree.items() if deg == 0])
    topo_order: list[str] = []
    bounded_depth = min(MAX_PLAN_DEPTH, max(1, int(plan.max_depth)))

    while queue:
        curr = queue.popleft()
        topo_order.append(curr)
        if depth_of[curr] > bounded_depth:
            raise PlanValidationError(
                "PLAN_DEPTH_EXCEEDED",
                f"Profundidade máxima do grafo excedida na etapa `{curr}` ({depth_of[curr]} > {bounded_depth}).",
            )
        for nxt in dependents[curr]:
            depth_of[nxt] = max(depth_of[nxt], depth_of[curr] + 1)
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)

    if len(topo_order) != len(step_map):
        cycle_nodes = [sid for sid, deg in indegree.items() if deg > 0]
        raise PlanValidationError(
            "DEPENDENCY_CYCLE_DETECTED",
            f"Ciclo de dependências detetado entre as etapas: {', '.join(cycle_nodes)}.",
        )

    return topo_order


def compute_execution_waves(
    plan: CompositePlanSpec,
    *,
    available_capabilities: set[str] | None = None,
) -> list[list[str]]:
    """Partition a validated DAG plan into deterministic parallel execution waves."""
    topo_order = validate_composite_plan(plan, available_capabilities=available_capabilities)
    step_map = {s.step_id: s for s in plan.steps}
    wave_of: dict[str, int] = {}
    for sid in topo_order:
        deps = step_map[sid].depends_on
        wave_of[sid] = 0 if not deps else max(wave_of[d] for d in deps) + 1

    max_wave = max(wave_of.values(), default=0)
    waves: list[list[str]] = [[] for _ in range(max_wave + 1)]
    for sid in topo_order:
        waves[wave_of[sid]].append(sid)
        step_map[sid].wave_index = wave_of[sid]
    return waves


def decompose_goal_to_swarm_steps(
    goal: str,
    *,
    roles: list[str] | None = None,
    include_browser_qa: bool = True,
    include_document_synthesis: bool = True,
) -> list[dict[str, Any]]:
    """Decompose a complex user goal into parallel isolated subagent waves + optional consolidation."""
    clean_goal = str(goal or "").strip()
    if len(clean_goal) < 4:
        raise PlanValidationError(
            "AMBIGUOUS_GOAL",
            "Objetivo demasiado curto para decomposição em Agent Swarm (mínimo 4 caracteres).",
        )

    requested_roles: list[str]
    if roles:
        requested_roles = [str(r).strip().lower() for r in roles if str(r).strip()]
    else:
        requested_roles = ["research", "coding"]
        if include_browser_qa:
            requested_roles.append("browser_qa")
        if include_document_synthesis:
            requested_roles.append("document")

    parallel_roles = [r for r in requested_roles if r in SWARM_ROLE_PRESETS and r != "document"]
    wants_document = ("document" in requested_roles) or (include_document_synthesis and roles is None)
    if not parallel_roles:
        parallel_roles = ["research", "coding"]

    steps: list[dict[str, Any]] = []
    wave0_ids: list[str] = []
    for role_key in parallel_roles:
        preset = SWARM_ROLE_PRESETS[role_key]
        sid = str(preset["step_id"])
        wave0_ids.append(sid)
        step_inputs: dict[str, Any] = {
            "goal": clean_goal,
            "subagent_role": role_key,
            "isolation_mode": "strict",
        }
        if role_key == "computer_inspect":
            step_inputs["surface"] = "auto"
        steps.append(
            {
                "step_id": sid,
                "title": f"{preset['label']}: {clean_goal[:90]}",
                "owner_agent": preset["owner_agent"],
                "module": preset["module"],
                "action": preset["action"],
                "depends_on": [],
                "inputs": step_inputs,
                "expected_outputs": list(preset["expected_outputs"]),
                "mutating": False,
                "risk_level": "READ_ONLY",
                "context_scope": preset["context_scope"],
                "subagent_role": role_key,
                "wave_index": 0,
            }
        )

    if wants_document:
        doc_preset = SWARM_ROLE_PRESETS["document"]
        steps.append(
            {
                "step_id": str(doc_preset["step_id"]),
                "title": f"{doc_preset['label']}: {clean_goal[:90]}",
                "owner_agent": doc_preset["owner_agent"],
                "module": doc_preset["module"],
                "action": doc_preset["action"],
                "depends_on": list(wave0_ids),
                "inputs": {
                    "goal": clean_goal,
                    "subagent_role": "document",
                    "consolidate_steps": list(wave0_ids),
                },
                "expected_outputs": list(doc_preset["expected_outputs"]),
                "mutating": False,
                "risk_level": "READ_ONLY",
                "context_scope": doc_preset["context_scope"],
                "subagent_role": "document",
                "wave_index": 1,
            }
        )

    return steps
