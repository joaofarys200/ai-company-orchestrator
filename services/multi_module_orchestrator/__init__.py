"""Phase 6 Multi-Module & Multi-Agent Orchestrator Package."""

from services.multi_module_orchestrator.contracts import (
    AGENT_SPECIALISTS,
    MAX_PLAN_DEPTH,
    MAX_PLAN_STEPS,
    CompositePlanSpec,
    PlanStepSpec,
    PlanValidationError,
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
    "StepRuntimeRecord",
    "validate_composite_plan",
]
