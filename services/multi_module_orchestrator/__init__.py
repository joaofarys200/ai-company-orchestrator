"""Phase 6 Multi-Module & Multi-Agent Orchestrator Package."""

from services.multi_module_orchestrator.contracts import (
    AGENT_SPECIALISTS,
    MAX_PLAN_DEPTH,
    MAX_PLAN_STEPS,
    SWARM_ROLE_PRESETS,
    CompositePlanSpec,
    PlanStepSpec,
    PlanValidationError,
    compute_execution_waves,
    decompose_goal_to_swarm_steps,
    validate_composite_plan,
)
from services.multi_module_orchestrator.persistence import (
    OrchestrationRunStore,
    RunCheckpoint,
    RunRecord,
    StepRuntimeRecord,
)
from services.multi_module_orchestrator.orchestrator import MultiModuleOrchestrator

__all__ = [
    "AGENT_SPECIALISTS",
    "CompositePlanSpec",
    "MAX_PLAN_DEPTH",
    "MAX_PLAN_STEPS",
    "MultiModuleOrchestrator",
    "OrchestrationRunStore",
    "PlanStepSpec",
    "PlanValidationError",
    "RunCheckpoint",
    "RunRecord",
    "SWARM_ROLE_PRESETS",
    "StepRuntimeRecord",
    "compute_execution_waves",
    "decompose_goal_to_swarm_steps",
    "validate_composite_plan",
]
