"""JARVIS OS — Unified GeminiToolHub & Conversational Workflow Facade (Phase 4).

Provides a single, schema-validated, fail-closed tool hub for Gemini Live and
conversational runtimes. Every tool maps exclusively to real implemented JARVIS
domains and routes through the Rust ActionBus and PermissionGateway.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import re
from typing import Any, Callable
import uuid

from workers.common.action_bus import ActionBusClient, ActionResult, ActionState
from workers.common.permission_client import PermissionBridgeClient

logger = logging.getLogger("jarvis.gemini_tool_hub")

CANONICAL_HUB_STATUSES = frozenset({"OK", "RUNNING", "WAITING_APPROVAL", "DENIED", "ERROR"})
VALID_DOMAINS = frozenset(
    {"system", "ai", "missions", "study", "workflows", "computer", "orchestration", "mcp", "memory"}
)

# Focused local 9B tool budgets (4-6 tools per active mode) to prevent prompt saturation on qwen3.5:9b.
LOCAL_DOMAIN_TOOL_BUDGETS: dict[str, tuple[str, ...]] = {
    "code": (
        "ai_orchestrate_task",
        "missions_list",
        "missions_get",
        "missions_create_execute",
        "orchestration_plan",
        "orchestration_status",
    ),
    "screen": (
        "computer_perceive",
        "computer_run_task",
        "computer_interact",
        "system_open_local_app",
        "orchestration_status",
    ),
    "study": (
        "study_list_documents",
        "study_get_document_status",
        "study_get_learning_progress",
        "study_explain_topic",
        "study_generate_flashcards",
        "study_generate_cornell_notes",
    ),
    "workflow": (
        "workflows_list",
        "workflows_get",
        "workflow_create",
        "workflow_execute",
        "workflow_run_status",
        "workflow_approvals_pending",
    ),
}

_MODE_ALIASES: dict[str, str] = {
    "code": "code",
    "coding": "code",
    "project": "code",
    "projects": "code",
    "missions": "code",
    "screen": "screen",
    "computer": "screen",
    "ecra": "screen",
    "ecrã": "screen",
    "desktop": "screen",
    "study": "study",
    "estudos": "study",
    "estudo": "study",
    "workflow": "workflow",
    "workflows": "workflow",
}


def normalize_tool_budget_mode(mode: str | None) -> str | None:
    clean = str(mode or "").strip().lower()
    if not clean:
        return None
    return _MODE_ALIASES.get(clean)

FORBIDDEN_PRIVILEGE_FIELDS = frozenset(
    {
        "caller_role",
        "target_role",
        "risk_level",
        "approved",
        "permission_decision",
        "bypass_permissions",
        "auto_approve",
        "_action_bus",
    }
)

_DENIAL_ERROR_CODES = frozenset(
    {
        "PERMISSION_DENIED",
        "PERMISSION_BLOCKED_BY_POLICY",
        "PERMISSION_REUSED",
        "PERMISSION_EXPIRED",
        "PERMISSION_NOT_FOUND",
        "PERMISSION_CALLER_MISMATCH",
        "PERMISSION_ACTION_MISMATCH",
        "PERMISSION_PARAMS_MISMATCH",
        "PERMISSION_SCOPE_MISMATCH",
        "BLOCKED_BY_POLICY",
        "CALLER_NOT_ALLOWED",
        "UNAUTHORIZED_CALLER",
        "FORBIDDEN_TARGET_ROLE",
        "FORBIDDEN_PRIVILEGE_FIELD",
    }
)

_APPROVAL_WAIT_CODES = frozenset(
    {
        "PERMISSION_REQUIRED",
        "PERMISSION_NOT_APPROVED",
    }
)

_HUB_TOOL_TO_ACTION_MAP: dict[str, tuple[str, dict[str, Any]]] = {
    "system_open_local_app": ("app.open_local", {}),
    "ai_orchestrate_task": ("ai.orchestrate", {}),
    "missions_list": ("mission.query", {"operation": "list"}),
    "missions_get": ("mission.query", {"operation": "get"}),
    "missions_create_execute": ("mission.execute", {}),
    "study_list_documents": ("study.execute", {"tool_name": "study_list_documents"}),
    "study_get_document_status": ("study.execute", {"tool_name": "study_get_document_status"}),
    "study_get_learning_progress": ("study.execute", {"tool_name": "study_get_learning_progress"}),
    "study_explain_topic": ("study.execute", {"tool_name": "study_explain_topic"}),
    "study_generate_flashcards": ("study.execute", {"tool_name": "study_generate_flashcards"}),
    "study_generate_cornell_notes": ("study.execute", {"tool_name": "study_generate_cornell_notes"}),
    "study_handle_directive": ("study.execute", {"tool_name": "study_handle_directive"}),
    "workflows_list": ("workflow.query", {"operation": "list"}),
    "workflows_get": ("workflow.query", {"operation": "get"}),
    "workflow_run_status": ("workflow.query", {"operation": "run_status"}),
    "workflow_approvals_pending": ("workflow.query", {"operation": "approvals"}),
    "computer_perceive": ("computer.perceive", {}),
    "computer_run_task": ("computer.run_task", {}),
    "computer_interact": ("computer.interact", {}),
    "orchestration_plan": ("orchestration.plan", {}),
    "orchestration_status": ("orchestration.query", {}),
    "orchestration_execute": ("orchestration.execute", {}),
    "orchestration_cancel": ("orchestration.cancel", {}),
    "mcp_list_tools": ("mcp.list_tools", {}),
    "mcp_call_tool": ("mcp.call_tool", {}),
    "memory_recall": ("memory.recall", {}),
    "memory_save": ("memory.save", {}),
}


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    domain: str
    action: str
    description: str
    input_schema: dict[str, Any]
    risk_level: str = "LOW_RISK_MUTATION"
    requires_human_approval: bool = False
    async_capable: bool = False
    build_action_params: Callable[[dict[str, Any]], dict[str, Any]] | None = None

    @property
    def is_read_only(self) -> bool:
        return self.risk_level == "READ_ONLY"


@dataclass(slots=True)
class ToolExecutionResult:
    status: str
    tool_name: str
    domain: str
    action: str
    message: str
    data: dict[str, Any] | None = None
    request_id: str | None = None
    operation_id: str | None = None
    permission_request_id: str | None = None
    run_id: str | None = None
    workflow_id: str | None = None
    error_code: str | None = None
    state: str = "FAILED"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "tool_name": self.tool_name,
            "domain": self.domain,
            "action": self.action,
            "state": self.state,
            "message": self.message,
        }
        if self.data is not None:
            payload["data"] = self.data
        if self.request_id is not None:
            payload["request_id"] = self.request_id
        if self.operation_id is not None:
            payload["operation_id"] = self.operation_id
        if self.permission_request_id is not None:
            payload["permission_request_id"] = self.permission_request_id
        if self.run_id is not None:
            payload["run_id"] = self.run_id
        if self.workflow_id is not None:
            payload["workflow_id"] = self.workflow_id
        if self.error_code is not None:
            payload["error_code"] = self.error_code
        if self.metadata:
            payload["metadata"] = self.metadata
        return payload


def _build_study_params(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    chat_sid = args.get("chat_session_id")
    require_cs = bool(args.get("require_chat_session", False))
    arguments = {
        k: v
        for k, v in args.items()
        if k not in {"chat_session_id", "require_chat_session"} and v is not None
    }
    params: dict[str, Any] = {
        "tool_name": tool_name,
        "arguments": arguments,
    }
    if chat_sid is not None:
        params["chat_session_id"] = chat_sid
    if require_cs:
        params["require_chat_session"] = True
    return params


def normalize_workflow_step_for_action_bus(step: dict[str, Any]) -> dict[str, Any]:
    """Converts friendly GeminiToolHub step descriptors into validated ActionBus steps."""
    out = dict(step)
    tool_or_action = str(out.get("tool") or out.get("action") or "").strip()
    if tool_or_action and tool_or_action in _HUB_TOOL_TO_ACTION_MAP:
        mapped_action, base_params = _HUB_TOOL_TO_ACTION_MAP[tool_or_action]
        raw_params = dict(out.get("params") or out.get("config") or {})
        if mapped_action == "study.execute":
            study_tool = base_params["tool_name"]
            merged_params = _build_study_params(study_tool, raw_params)
        else:
            merged_params = {**base_params, **raw_params}
        out.pop("tool", None)
        out["action"] = mapped_action
        out["params"] = merged_params
    return out


def _build_workflow_create_params(args: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {"name": args["name"]}
    if args.get("description"):
        params["description"] = args["description"]
    if args.get("definition") is not None:
        params["definition"] = args["definition"]
    if args.get("steps") is not None:
        params["steps"] = [
            normalize_workflow_step_for_action_bus(step)
            if isinstance(step, dict)
            else step
            for step in args["steps"]
        ]
    return params


def _build_default_tool_specs() -> tuple[ToolSpec, ...]:
    return (
        # ── SYSTEM ────────────────────────────────────────────────────────────
        ToolSpec(
            name="system_open_local_app",
            domain="system",
            action="app.open_local",
            description=(
                "Abre uma aplicação desktop local autorizada pela política do JARVIS OS "
                "(ex: Excel, Word, PowerPoint, VS Code, Notepad). Requer aprovação humana explícita."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Nome da aplicação local a abrir (ex: 'excel', 'vscode').",
                        "minLength": 1,
                        "maxLength": 256,
                    }
                },
                "required": ["target"],
            },
            risk_level="HIGH_RISK_MUTATION",
            requires_human_approval=True,
            async_capable=True,
            build_action_params=lambda a: {"target": a["target"].strip()},
        ),
        # ── AI ────────────────────────────────────────────────────────────────
        ToolSpec(
            name="ai_orchestrate_task",
            domain="ai",
            action="ai.orchestrate",
            description=(
                "Encaminha uma tarefa complexa de programação, análise técnica ou pesquisa "
                "para o motor de orquestração multi-agente do AIWorker."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Descrição clara da tarefa a orquestrar.",
                        "minLength": 1,
                        "maxLength": 32768,
                    },
                    "project_id": {
                        "type": "string",
                        "description": "Identificador opcional do projeto associado.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "chat_session_id": {
                        "type": "string",
                        "description": "ID da sessão de chat quando aplicável.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "async_mode": {
                        "type": "boolean",
                        "description": "Se true, inicia em background devolvendo operation_id.",
                    },
                },
                "required": ["prompt"],
            },
            risk_level="LOW_RISK_MUTATION",
            requires_human_approval=False,
            async_capable=True,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "prompt": a["prompt"].strip(),
                    "project_id": a.get("project_id"),
                    "chat_session_id": a.get("chat_session_id"),
                }.items()
                if v is not None
            },
        ),
        # ── MISSIONS ──────────────────────────────────────────────────────────
        ToolSpec(
            name="missions_list",
            domain="missions",
            action="mission.query",
            description="Lista as missões existentes e o seu estado real num projeto ou globalmente.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {
                        "type": "string",
                        "description": "ID do projeto (ou 'ALL' para todos).",
                        "minLength": 1,
                        "maxLength": 256,
                    }
                },
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {"operation": "list", "project_id": a.get("project_id")}.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="missions_get",
            domain="missions",
            action="mission.query",
            description="Consulta os detalhes completos, work packages e critérios de uma missão específica.",
            input_schema={
                "type": "object",
                "properties": {
                    "mission_id": {
                        "type": "string",
                        "description": "Identificador da missão.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "project_id": {
                        "type": "string",
                        "description": "Identificador opcional do projeto.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                },
                "required": ["mission_id"],
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "operation": "get",
                    "mission_id": a["mission_id"].strip(),
                    "project_id": a.get("project_id"),
                }.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="missions_create_execute",
            domain="missions",
            action="mission.execute",
            description=(
                "Cria e inicia a execução validada de uma nova Missão no MissionWorker "
                "através do Pre-Execution Intelligence e ActionBus."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Objetivo e requisitos da missão.",
                        "minLength": 1,
                        "maxLength": 32768,
                    },
                    "project_id": {
                        "type": "string",
                        "description": "Projeto destino opcional.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "title": {
                        "type": "string",
                        "description": "Título curto da missão.",
                        "minLength": 1,
                        "maxLength": 512,
                    },
                    "objective": {
                        "type": "string",
                        "description": "Objetivo formal opcional.",
                        "minLength": 1,
                        "maxLength": 32768,
                    },
                    "async_mode": {
                        "type": "boolean",
                        "description": "Se true, devolve RUNNING e operation_id de imediato.",
                    },
                },
                "required": ["prompt"],
            },
            risk_level="LOW_RISK_MUTATION",
            requires_human_approval=False,
            async_capable=True,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "prompt": a["prompt"].strip(),
                    "project_id": a.get("project_id"),
                    "title": a.get("title"),
                    "objective": a.get("objective"),
                }.items()
                if v is not None
            },
        ),
        # ── STUDY ENGINE ──────────────────────────────────────────────────────
        ToolSpec(
            name="study_list_documents",
            domain="study",
            action="study.execute",
            description="Lista os documentos existentes na Biblioteca de Estudo e o respetivo estado.",
            input_schema={
                "type": "object",
                "properties": {},
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: _build_study_params("study_list_documents", a),
        ),
        ToolSpec(
            name="study_get_document_status",
            domain="study",
            action="study.execute",
            description="Consulta o estado completo de análise e prontidão de um documento de estudo.",
            input_schema={
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "ID canónico do documento de estudo.",
                        "minLength": 1,
                        "maxLength": 256,
                    }
                },
                "required": ["document_id"],
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: _build_study_params("study_get_document_status", a),
        ),
        ToolSpec(
            name="study_get_learning_progress",
            domain="study",
            action="study.execute",
            description="Devolve métricas reais de progresso de aprendizagem e revisões de um documento.",
            input_schema={
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "ID canónico do documento de estudo.",
                        "minLength": 1,
                        "maxLength": 256,
                    }
                },
                "required": ["document_id"],
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: _build_study_params("study_get_learning_progress", a),
        ),
        ToolSpec(
            name="study_explain_topic",
            domain="study",
            action="study.execute",
            description="Explica um tópico ou capítulo de um documento de estudo com fundamentação.",
            input_schema={
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "ID canónico do documento de estudo.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "question": {
                        "type": "string",
                        "description": "Pergunta ou tópico académico a explicar.",
                        "minLength": 1,
                        "maxLength": 8192,
                    },
                    "chapter_ref": {
                        "type": "string",
                        "description": "Capítulo ou secção opcional.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                },
                "required": ["document_id", "question"],
            },
            risk_level="LOW_RISK_MUTATION",
            requires_human_approval=False,
            async_capable=True,
            build_action_params=lambda a: _build_study_params("study_explain_topic", a),
        ),
        ToolSpec(
            name="study_generate_flashcards",
            domain="study",
            action="study.execute",
            description="Gera flashcards adaptativos fundamentados num documento de estudo existente.",
            input_schema={
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "ID canónico do documento de estudo.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "topic": {
                        "type": "string",
                        "description": "Tópico ou capítulo opcional.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "card_count": {
                        "type": "integer",
                        "description": "Número de cartões (1 a 50).",
                        "minimum": 1,
                        "maximum": 50,
                    },
                },
                "required": ["document_id"],
            },
            risk_level="LOW_RISK_MUTATION",
            requires_human_approval=False,
            async_capable=True,
            build_action_params=lambda a: _build_study_params("study_generate_flashcards", a),
        ),
        ToolSpec(
            name="study_generate_cornell_notes",
            domain="study",
            action="study.execute",
            description="Gera notas Cornell estruturadas sobre um documento de estudo existente.",
            input_schema={
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "ID canónico do documento de estudo.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "topic": {
                        "type": "string",
                        "description": "Tópico opcional.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                },
                "required": ["document_id"],
            },
            risk_level="LOW_RISK_MUTATION",
            requires_human_approval=False,
            async_capable=True,
            build_action_params=lambda a: _build_study_params("study_generate_cornell_notes", a),
        ),
        ToolSpec(
            name="study_handle_directive",
            domain="study",
            action="study.execute",
            description="Executa um pedido ou diretiva académica no StudyEngine.",
            input_schema={
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Pedido académico para o StudyEngine.",
                        "minLength": 1,
                        "maxLength": 16384,
                    },
                    "chat_session_id": {
                        "type": "string",
                        "description": "Sessão opcional de chat.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                },
                "required": ["prompt"],
            },
            risk_level="LOW_RISK_MUTATION",
            requires_human_approval=False,
            async_capable=True,
            build_action_params=lambda a: _build_study_params("study_handle_directive", a),
        ),
        # ── WORKFLOWS ─────────────────────────────────────────────────────────
        ToolSpec(
            name="workflows_list",
            domain="workflows",
            action="workflow.query",
            description="Lista os workflows guardados no JARVIS WorkflowEngine.",
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Número máximo de workflows a devolver (1 a 100).",
                        "minimum": 1,
                        "maximum": 100,
                    }
                },
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {"operation": "list", "limit": a.get("limit")}.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="workflows_get",
            domain="workflows",
            action="workflow.query",
            description="Consulta a definição, versão atual e histórico recente de um workflow.",
            input_schema={
                "type": "object",
                "properties": {
                    "workflow_id": {
                        "type": "string",
                        "description": "ID do workflow.",
                        "minLength": 1,
                        "maxLength": 256,
                    }
                },
                "required": ["workflow_id"],
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                "operation": "get",
                "workflow_id": a["workflow_id"].strip(),
            },
        ),
        ToolSpec(
            name="workflow_run_status",
            domain="workflows",
            action="workflow.query",
            description="Consulta o estado real, progresso passo a passo e aprovações pendentes de uma execução de workflow.",
            input_schema={
                "type": "object",
                "properties": {
                    "run_id": {
                        "type": "string",
                        "description": "ID da execução (`wfr_...`).",
                        "minLength": 1,
                        "maxLength": 256,
                    }
                },
                "required": ["run_id"],
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                "operation": "run_status",
                "run_id": a["run_id"].strip(),
            },
        ),
        ToolSpec(
            name="workflow_approvals_pending",
            domain="workflows",
            action="workflow.query",
            description="Lista aprovações humanas pendentes no WorkflowEngine.",
            input_schema={"type": "object", "properties": {}},
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda _a: {"operation": "approvals"},
        ),
        ToolSpec(
            name="workflow_create",
            domain="workflows",
            action="workflow.create",
            description=(
                "Cria e valida um novo workflow estruturado e persistido no WorkflowEngine. "
                "Deve especificar passos reais (`steps` com `action`/`type` ou `definition` DAG); nunca cria placeholders vazios."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Nome do workflow.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "description": {
                        "type": "string",
                        "description": "Descrição clara do objetivo do workflow.",
                        "maxLength": 4096,
                    },
                    "steps": {
                        "type": "array",
                        "description": "Passos sequenciais ou DAG (`action`/`tool` ou `type`, `params`/`config`, `depends_on`).",
                        "minItems": 1,
                    },
                    "definition": {
                        "type": "object",
                        "description": "Definição DAG explícita (`nodes` e `edges`).",
                    },
                },
                "required": ["name"],
            },
            risk_level="LOW_RISK_MUTATION",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=_build_workflow_create_params,
        ),
        ToolSpec(
            name="workflow_execute",
            domain="workflows",
            action="workflow.execute",
            description=(
                "Executa ou retoma um workflow persistido no WorkflowEngine sob governação do PermissionGateway. "
                "Requer aprovação humana explícita; não repete execuções duplicadas."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "workflow_id": {
                        "type": "string",
                        "description": "ID do workflow a iniciar (obrigatório quando operation='start').",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "run_id": {
                        "type": "string",
                        "description": "ID da execução a retomar/cancelar (quando operation='resume' ou 'cancel').",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "operation": {
                        "type": "string",
                        "enum": ["start", "resume", "cancel"],
                        "description": "Operação de execução.",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["live", "test"],
                        "description": "Modo de execução (`live` ou `test`).",
                    },
                    "payload": {
                        "type": "object",
                        "description": "Payload inicial opcional para o trigger.",
                    },
                    "idempotency_key": {
                        "type": "string",
                        "description": "Chave opcional anti-duplicação.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                    "async_mode": {
                        "type": "boolean",
                        "description": "Se true, executa assincronamente devolvendo RUNNING e `run_id`.",
                    },
                },
            },
            risk_level="HIGH_RISK_MUTATION",
            requires_human_approval=True,
            async_capable=True,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "workflow_id": a.get("workflow_id"),
                    "run_id": a.get("run_id"),
                    "operation": a.get("operation", "start"),
                    "mode": a.get("mode", "live"),
                    "payload": a.get("payload"),
                    "idempotency_key": a.get("idempotency_key"),
                }.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="workflow_cancel",
            domain="workflows",
            action="workflow.execute",
            description="Cancela de forma segura uma execução ativa ou pendente de aprovação.",
            input_schema={
                "type": "object",
                "properties": {
                    "operation_id": {
                        "type": "string",
                        "description": "ID da operação ActionBus (`op-...`) a cancelar.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                    "run_id": {
                        "type": "string",
                        "description": "ID da execução WorkflowEngine (`wfr_...`) a cancelar.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "reason": {
                        "type": "string",
                        "description": "Motivo opcional do cancelamento.",
                        "maxLength": 256,
                    },
                },
            },
            risk_level="LOW_RISK_MUTATION",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "operation": "cancel",
                    "run_id": a.get("run_id"),
                }.items()
                if v is not None
            },
        ),
        # ── PHASE 6: COMPUTER AGENT & MULTI-MODULE ORCHESTRATION ─────────────
        ToolSpec(
            name="computer_perceive",
            domain="computer",
            action="computer.perceive",
            description=(
                "Observa o estado real atual do ambiente computacional (Windows UIA, browser Playwright ou desktop Win32), "
                "devolvendo separadamente `observed_state`, `inferred_state` (com incerteza e limitações) e `expected_state`."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "surface": {
                        "type": "string",
                        "enum": ["auto", "browser_dom", "windows_uia", "desktop_win32"],
                        "description": "Superfície a observar.",
                    },
                    "url": {
                        "type": "string",
                        "description": "URL opcional http(s)/file para abrir ou inspecionar via Playwright.",
                        "minLength": 1,
                        "maxLength": 2048,
                    },
                    "continuous": {
                        "type": "boolean",
                        "description": "Se true, ativa/mantém ciclo contínuo de perceção com limites de cadência.",
                    },
                    "interval_ms": {
                        "type": "integer",
                        "description": "Intervalo em ms do ciclo contínuo (150-10000).",
                    },
                    "expectations": {
                        "type": "object",
                        "description": "Expectativas opcionais a comparar contra o estado observado.",
                    },
                },
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "surface": a.get("surface"),
                    "url": a.get("url"),
                    "continuous": a.get("continuous"),
                    "interval_ms": a.get("interval_ms"),
                    "expectations": a.get("expectations"),
                }.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="computer_run_task",
            domain="computer",
            action="computer.run_task",
            description=(
                "Executa uma tarefa multi-passo governada no ecrã/computador (ex: 'muta o X no Discord', "
                "'foca o Discord e silencia o canal'). Observa o ecrã, planeia cada passo com o Computer Agent "
                "e solicita aprovação humana explícita no PermissionGateway antes de cada interação mutável."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "goal": {
                        "type": "string",
                        "description": "Objetivo concreto multi-passo a executar no ecrã/computador.",
                        "minLength": 1,
                        "maxLength": 2048,
                    },
                    "max_steps": {
                        "type": "integer",
                        "description": "Número máximo de passos governados (1 a 6, omissão 5).",
                        "minimum": 1,
                        "maximum": 6,
                    },
                },
                "required": ["goal"],
            },
            # Planning dispatch is READ_ONLY to avoid redundant double popups; every mutating desktop
            # step inside AIWorker `_action_computer_run_task` independently requests single-use HITL
            # approval from Rust `PermissionGateway` (`request_approval` + `computer.interact`).
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=True,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "goal": a["goal"].strip(),
                    "max_steps": a.get("max_steps"),
                }.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="computer_interact",
            domain="computer",
            action="computer.interact",
            description=(
                "Executa uma interação híbrida controlada no computador (click, type, hotkey, navigate, invoke_control, scroll) "
                "com validação estrita no PermissionGateway e verificação pós-ação."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": [
                            "click",
                            "double_click",
                            "right_click",
                            "type",
                            "hotkey",
                            "navigate",
                            "invoke_control",
                            "focus_window",
                            "scroll",
                            "wait_for_change",
                        ],
                        "description": "Operação estruturada no computador.",
                    },
                    "method": {
                        "type": "string",
                        "enum": ["auto", "browser_dom", "windows_uia", "desktop_win32", "application_api"],
                        "description": "Camada de interação preferida.",
                    },
                    "target_id": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 40,
                        "description": "Índice Set-of-Mark [1..N] do alvo interativo observado.",
                    },
                    "params": {
                        "type": "object",
                        "description": "Parâmetros alvo (target_id, selector, automation_id, url, text, x, y, keys).",
                    },
                    "preconditions": {
                        "type": "object",
                        "description": "Pré-condições ambientais obrigatórias antes da ação.",
                    },
                    "postconditions": {
                        "type": "object",
                        "description": "Pós-condições esperadas para validar sucesso real.",
                    },
                },
                "required": ["operation"],
            },
            risk_level="HIGH_RISK_MUTATION",
            requires_human_approval=True,
            async_capable=True,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "operation": a["operation"].strip().lower(),
                    "method": a.get("method"),
                    "target_id": a.get("target_id"),
                    "params": a.get("params") or {},
                    "preconditions": a.get("preconditions"),
                    "postconditions": a.get("postconditions"),
                }.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="orchestration_plan",
            domain="orchestration",
            action="orchestration.plan",
            description=(
                "Cria e valida um plano composto multi-módulo explícito atribuído aos especialistas "
                "(`alex`, `clara`, `devon`, `quinn`, `computer`) sem iniciar mutações."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "goal": {
                        "type": "string",
                        "description": "Objetivo global explícito.",
                        "minLength": 4,
                        "maxLength": 2048,
                    },
                    "steps": {
                        "type": "array",
                        "description": "Lista DAG de etapas (`step_id`, `title`, `owner_agent`, `module`, `action`, `depends_on`, `inputs`).",
                        "minItems": 1,
                    },
                    "proposer": {
                        "type": "string",
                        "description": "Identificador do proponente do plano.",
                    },
                },
                "required": ["goal", "steps"],
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "goal": a["goal"].strip(),
                    "steps": a["steps"],
                    "proposer": a.get("proposer"),
                }.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="orchestration_status",
            domain="orchestration",
            action="orchestration.query",
            description="Consulta execuções multi-módulo persistidas, estado de passos, aprovações e capacidades dos agentes.",
            input_schema={
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["list", "get", "capabilities"],
                        "description": "Tipo de consulta.",
                    },
                    "run_id": {
                        "type": "string",
                        "description": "ID da execução (`run_...`) quando operation='get'.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Limite máximo na listagem.",
                    },
                },
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "operation": a.get("operation", "list"),
                    "run_id": a.get("run_id"),
                    "limit": a.get("limit"),
                }.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="orchestration_execute",
            domain="orchestration",
            action="orchestration.execute",
            description=(
                "Executa ou retoma um plano composto multi-módulo sob coordenação central, "
                "PermissionGateway e checkpoints persistentes."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "run_id": {
                        "type": "string",
                        "description": "ID de um plano já criado (`run_...`) a executar ou retomar.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                    "goal": {
                        "type": "string",
                        "description": "Objetivo global se criar e executar diretamente.",
                    },
                    "steps": {
                        "type": "array",
                        "description": "Etapas DAG se criar e executar diretamente.",
                    },
                    "resume": {
                        "type": "boolean",
                        "description": "Se true, retoma `run_id` persistido após re-observação ambiental.",
                    },
                    "permission_grants": {
                        "type": "object",
                        "description": "Mapa opcional `{step_id: permission_request_id}` pré-aprovado.",
                    },
                    "start_continuous_perception": {
                        "type": "boolean",
                        "description": "Se true, mantém perceção visual contínua durante a execução.",
                    },
                },
            },
            risk_level="HIGH_RISK_MUTATION",
            requires_human_approval=True,
            async_capable=True,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "run_id": a.get("run_id"),
                    "goal": a.get("goal"),
                    "steps": a.get("steps"),
                    "resume": a.get("resume"),
                    "permission_grants": a.get("permission_grants"),
                    "start_continuous_perception": a.get("start_continuous_perception"),
                }.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="orchestration_cancel",
            domain="orchestration",
            action="orchestration.cancel",
            description="Cancela cooperativamente uma execução multi-módulo ativa e liberta ciclos de perceção.",
            input_schema={
                "type": "object",
                "properties": {
                    "run_id": {
                        "type": "string",
                        "description": "ID da execução (`run_...`) a cancelar.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                    "reason": {
                        "type": "string",
                        "description": "Motivo do cancelamento.",
                        "maxLength": 512,
                    },
                },
                "required": ["run_id"],
            },
            risk_level="LOW_RISK_MUTATION",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "run_id": a["run_id"].strip(),
                    "reason": a.get("reason"),
                }.items()
                if v is not None
            },
        ),
        # ── MCP EXTERNAL CONNECTORS (CANVA, GITHUB, NOTION, FIGMA, ETC.) ──────
        ToolSpec(
            name="mcp_list_tools",
            domain="mcp",
            action="mcp.list_tools",
            description=(
                "Lista os conectores MCP ativos (Canva, GitHub, Notion, Figma, Google Workspace, Filesystem) "
                "e respetivas ferramentas descobertas, indicando quais são read-only ou exigem aprovação HITL."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "connector_id": {
                        "type": "string",
                        "description": "ID opcional do conector (ex: 'canva', 'github', 'notion').",
                        "maxLength": 128,
                    },
                    "query": {
                        "type": "string",
                        "description": "Filtro opcional por nome ou descrição da ferramenta.",
                        "maxLength": 256,
                    },
                },
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "connector_id": a.get("connector_id"),
                    "query": a.get("query"),
                }.items()
                if v is not None and str(v).strip()
            },
        ),
        ToolSpec(
            name="mcp_call_tool",
            domain="mcp",
            action="mcp.call_tool",
            description=(
                "Invoca uma ferramenta num conector MCP ativo (ex: Canva, GitHub, Notion) através do Rust ActionBus. "
                "Ferramentas de leitura executam imediatamente; qualquer ferramenta mutável cria pedido HITL no PermissionGateway."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "connector_id": {
                        "type": "string",
                        "description": "ID do conector MCP (ex: 'canva', 'github').",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                    "tool_name": {
                        "type": "string",
                        "description": "Nome exato da ferramenta MCP descoberta.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                    "arguments": {
                        "type": "object",
                        "description": "Argumentos JSON para a ferramenta MCP.",
                    },
                },
                "required": ["connector_id", "tool_name"],
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                "connector_id": str(a["connector_id"]).strip(),
                "tool_name": str(a["tool_name"]).strip(),
                "arguments": a.get("arguments") if isinstance(a.get("arguments"), dict) else {},
            },
        ),
        # ── CONTINUOUS PERSONAL MEMORY (LOCAL SQLITE) ─────────────────────────
        ToolSpec(
            name="memory_recall",
            domain="memory",
            action="memory.recall",
            description=(
                "Consulta a memória pessoal contínua local do utilizador (preferências, exames, projetos, rotinas) "
                "guardada entre sessões no SQLite local."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Termos ou contexto a pesquisar na memória pessoal.",
                        "maxLength": 1024,
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Máximo de memórias a devolver (1 a 12).",
                        "minimum": 1,
                        "maximum": 12,
                    },
                },
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "query": a.get("query", ""),
                    "limit": a.get("limit"),
                }.items()
                if v is not None
            },
        ),
        ToolSpec(
            name="memory_save",
            domain="memory",
            action="memory.save",
            description=(
                "Guarda um facto, preferência, exame/cadeira ou projeto na memória pessoal contínua local "
                "para o JARVIS se lembrar em sessões futuras."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Título curto e claro da memória.",
                        "minLength": 2,
                        "maxLength": 160,
                    },
                    "content": {
                        "type": "string",
                        "description": "Detalhe completo a memorizar.",
                        "minLength": 2,
                        "maxLength": 2000,
                    },
                    "category": {
                        "type": "string",
                        "enum": ["preference", "project", "study", "workflow", "fact"],
                        "description": "Categoria da memória.",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Etiquetas opcionais (até 8).",
                    },
                    "importance": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 5,
                        "description": "Importância (1 a 5).",
                    },
                    "pinned": {
                        "type": "boolean",
                        "description": "Se true, fixa esta memória como contexto permanente.",
                    },
                },
                "required": ["title", "content"],
            },
            risk_level="READ_ONLY",
            requires_human_approval=False,
            async_capable=False,
            build_action_params=lambda a: {
                k: v
                for k, v in {
                    "title": str(a["title"]).strip(),
                    "content": str(a["content"]).strip(),
                    "category": a.get("category"),
                    "tags": a.get("tags"),
                    "importance": a.get("importance"),
                    "pinned": a.get("pinned"),
                }.items()
                if v is not None
            },
        ),
    )


def _convert_schema_to_gemini(schema: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    raw_type = schema.get("type")
    if isinstance(raw_type, str):
        out["type"] = raw_type.upper()
    if "description" in schema:
        out["description"] = schema["description"]
    if "enum" in schema and isinstance(schema["enum"], list):
        out["enum"] = list(schema["enum"])
    if "required" in schema and isinstance(schema["required"], list):
        out["required"] = list(schema["required"])
    props = schema.get("properties")
    if isinstance(props, dict):
        converted: dict[str, Any] = {}
        for k, v in props.items():
            if isinstance(v, dict):
                converted[k] = _convert_schema_to_gemini(v)
        out["properties"] = converted
    elif out.get("type") == "OBJECT" and "properties" not in out:
        out["properties"] = {}
    if out.get("type") == "ARRAY":
        items = schema.get("items")
        if isinstance(items, dict):
            out["items"] = _convert_schema_to_gemini(items)
        else:
            out["items"] = {"type": "OBJECT"}
    return out


class GeminiToolHub:
    """Single typed, schema-validated, permission-gated tool hub for Gemini Live."""

    def __init__(
        self,
        *,
        action_bus_client: Any = ActionBusClient,
        permission_client: Any = PermissionBridgeClient,
        rpc_server: Any | None = None,
        caller_role: str = "voice",
    ) -> None:
        self._action_bus = action_bus_client
        self._permissions = permission_client
        self._rpc_server = rpc_server
        self._caller_role = str(caller_role or "voice").strip() or "voice"
        self._tools: dict[str, ToolSpec] = {}
        for spec in _build_default_tool_specs():
            self.register_tool(spec)

    def register_tool(self, spec: ToolSpec) -> None:
        if spec.domain not in VALID_DOMAINS:
            raise ValueError(f"Domínio inválido '{spec.domain}' para ferramenta '{spec.name}'.")
        if not spec.name or not re.match(r"^[a-z][a-z0-9_]*$", spec.name):
            raise ValueError(f"Nome de ferramenta inválido: '{spec.name}'.")
        if spec.name in self._tools:
            raise ValueError(f"Ferramenta duplicada no GeminiToolHub: '{spec.name}'.")
        self._tools[spec.name] = spec

    def list_tools(
        self,
        *,
        domain: str | None = None,
        read_only_only: bool = False,
    ) -> list[ToolSpec]:
        items = list(self._tools.values())
        if domain is not None:
            items = [t for t in items if t.domain == domain]
        if read_only_only:
            items = [t for t in items if t.is_read_only]
        return items

    def get_tool(self, name: str) -> ToolSpec | None:
        return self._tools.get(str(name or "").strip())

    def tool_names(self, *, read_only_only: bool = False) -> frozenset[str]:
        return frozenset(t.name for t in self.list_tools(read_only_only=read_only_only))

    def get_gemini_function_declarations(
        self,
        *,
        read_only_only: bool = False,
        allowed_names: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        declarations: list[dict[str, Any]] = []
        for spec in self.list_tools(read_only_only=read_only_only):
            if allowed_names and spec.name not in allowed_names:
                continue
            declarations.append(
                {
                    "name": spec.name,
                    "description": f"[{spec.domain}] {spec.description}",
                    "parameters": _convert_schema_to_gemini(spec.input_schema),
                }
            )
        return declarations

    def get_tool_declarations(
        self,
        *,
        include_mutations: bool = False,
        allowed_names: set[str] | frozenset[str] | None = None,
        mode: str | None = None,
    ) -> list[dict[str, Any]]:
        effective_allowed = allowed_names
        if mode is not None:
            budget_names = self.tool_names_for_mode(mode, include_mutations=include_mutations)
            effective_allowed = (
                budget_names & set(effective_allowed)
                if effective_allowed
                else budget_names
            )
        return self.get_gemini_function_declarations(
            read_only_only=not include_mutations,
            allowed_names=effective_allowed,
        )

    def get_tools_for_mode(
        self,
        mode: str,
        *,
        include_mutations: bool = True,
        max_tools: int = 6,
    ) -> list[ToolSpec]:
        """Return the focused 4-6 tool subset for a specific active domain (`code`, `screen`, `study`, `workflow`)."""
        canonical = normalize_tool_budget_mode(mode)
        if canonical is None:
            raise ValueError(
                f"Modo de Tool Budget desconhecido: '{mode}'. Use um de: {', '.join(sorted(LOCAL_DOMAIN_TOOL_BUDGETS))}."
            )
        names = LOCAL_DOMAIN_TOOL_BUDGETS[canonical]
        cap = max(1, min(int(max_tools), 6))
        selected: list[ToolSpec] = []
        for name in names:
            spec = self._tools.get(name)
            if spec is None:
                continue
            if not include_mutations and not spec.is_read_only:
                continue
            selected.append(spec)
            if len(selected) >= cap:
                break
        return selected

    def tool_names_for_mode(
        self,
        mode: str,
        *,
        include_mutations: bool = True,
        max_tools: int = 6,
    ) -> frozenset[str]:
        return frozenset(
            spec.name
            for spec in self.get_tools_for_mode(
                mode,
                include_mutations=include_mutations,
                max_tools=max_tools,
            )
        )

    def get_ollama_tool_schemas(
        self,
        *,
        mode: str | None = None,
        include_mutations: bool = True,
        max_tools: int = 6,
    ) -> list[dict[str, Any]]:
        """Format focused domain tools as OpenAI/Ollama `/api/chat` `tools` schemas for qwen3.5:9b."""
        if mode is not None:
            specs = self.get_tools_for_mode(
                mode,
                include_mutations=include_mutations,
                max_tools=max_tools,
            )
        else:
            specs = self.list_tools(read_only_only=not include_mutations)[: max(1, int(max_tools))]
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.input_schema,
                },
            }
            for spec in specs
        ]

    def validate_arguments(
        self,
        spec: ToolSpec,
        raw_args: Any,
    ) -> tuple[dict[str, Any] | None, ToolExecutionResult | None]:
        if raw_args is None:
            args: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            args = dict(raw_args)
        else:
            return None, ToolExecutionResult(
                status="ERROR",
                tool_name=spec.name,
                domain=spec.domain,
                action=spec.action,
                state="REJECTED",
                error_code="INVALID_ARGUMENTS",
                message="Os argumentos da ferramenta devem ser um objeto JSON.",
            )

        forbidden_present = sorted(set(args.keys()) & FORBIDDEN_PRIVILEGE_FIELDS)
        if forbidden_present:
            return None, ToolExecutionResult(
                status="DENIED",
                tool_name=spec.name,
                domain=spec.domain,
                action=spec.action,
                state="REJECTED",
                error_code="FORBIDDEN_PRIVILEGE_FIELD",
                message=(
                    "Argumentos de privilégio/autorização não podem ser fornecidos pelo modelo: "
                    f"{', '.join(forbidden_present)}."
                ),
            )

        schema = spec.input_schema
        props = schema.get("properties") or {}
        unknown = sorted(set(args.keys()) - set(props.keys()))
        if unknown:
            return None, ToolExecutionResult(
                status="ERROR",
                tool_name=spec.name,
                domain=spec.domain,
                action=spec.action,
                state="REJECTED",
                error_code="INVALID_ARGUMENTS",
                message=f"Parâmetros não permitidos em '{spec.name}': {', '.join(unknown)}.",
            )

        for req_key in schema.get("required") or ():
            val = args.get(req_key)
            if val is None or (isinstance(val, str) and not val.strip()):
                return None, ToolExecutionResult(
                    status="ERROR",
                    tool_name=spec.name,
                    domain=spec.domain,
                    action=spec.action,
                    state="REJECTED",
                    error_code="INVALID_ARGUMENTS",
                    message=f"Parâmetro obrigatório '{req_key}' em falta ou vazio em '{spec.name}'.",
                )

        for key, val in args.items():
            if val is None:
                continue
            prop_spec = props.get(key) or {}
            expected_type = prop_spec.get("type")
            if expected_type == "string":
                if not isinstance(val, str):
                    return None, self._arg_err(spec, f"'{key}' deve ser string.")
                stripped = val.strip()
                if "minLength" in prop_spec and len(stripped) < int(prop_spec["minLength"]):
                    return None, self._arg_err(spec, f"'{key}' não pode ser vazio.")
                if "maxLength" in prop_spec and len(val) > int(prop_spec["maxLength"]):
                    return None, self._arg_err(spec, f"'{key}' excede o tamanho máximo.")
                if "enum" in prop_spec and stripped not in prop_spec["enum"]:
                    return None, self._arg_err(
                        spec, f"'{key}' inválido (aceites: {', '.join(prop_spec['enum'])})."
                    )
            elif expected_type == "integer":
                if isinstance(val, bool) or not isinstance(val, int):
                    return None, self._arg_err(spec, f"'{key}' deve ser inteiro.")
                if "minimum" in prop_spec and val < int(prop_spec["minimum"]):
                    return None, self._arg_err(spec, f"'{key}' abaixo do mínimo permitido.")
                if "maximum" in prop_spec and val > int(prop_spec["maximum"]):
                    return None, self._arg_err(spec, f"'{key}' acima do máximo permitido.")
            elif expected_type == "boolean":
                if not isinstance(val, bool):
                    return None, self._arg_err(spec, f"'{key}' deve ser booleano.")
            elif expected_type == "array":
                if not isinstance(val, list):
                    return None, self._arg_err(spec, f"'{key}' deve ser uma lista.")
                if "minItems" in prop_spec and len(val) < int(prop_spec["minItems"]):
                    return None, self._arg_err(spec, f"'{key}' não pode ser uma lista vazia.")
            elif expected_type == "object":
                if not isinstance(val, dict):
                    return None, self._arg_err(spec, f"'{key}' deve ser um objeto JSON.")

        if spec.name == "workflow_create":
            if args.get("definition") is None and args.get("steps") is None:
                return None, self._arg_err(
                    spec,
                    "workflow_create exige 'steps' estruturados ou 'definition' DAG.",
                )
        elif spec.name == "workflow_execute":
            op = args.get("operation", "start")
            if op == "start" and not str(args.get("workflow_id") or "").strip():
                return None, self._arg_err(spec, "'workflow_id' é obrigatório para iniciar workflow.")
            if op in {"resume", "cancel"} and not str(args.get("run_id") or "").strip():
                return None, self._arg_err(spec, "'run_id' é obrigatório para resume/cancel.")
        elif spec.name == "workflow_cancel":
            if not args.get("operation_id") and not args.get("run_id"):
                return None, self._arg_err(spec, "Forneça 'operation_id' ou 'run_id' para cancelar.")

        return args, None

    @staticmethod
    def _arg_err(spec: ToolSpec, msg: str) -> ToolExecutionResult:
        return ToolExecutionResult(
            status="ERROR",
            tool_name=spec.name,
            domain=spec.domain,
            action=spec.action,
            state="REJECTED",
            error_code="INVALID_ARGUMENTS",
            message=msg,
        )

    async def execute_tool(
        self,
        tool_name: str,
        arguments: Any = None,
        *,
        permission_request_id: str | None = None,
        rpc_server: Any | None = None,
        trace: dict[str, Any] | None = None,
        timeout_ms: int | None = None,
        wait_for_approval: bool = False,
        approval_timeout_ms: int = 120_000,
    ) -> ToolExecutionResult:
        spec = self.get_tool(tool_name)
        if spec is None:
            return ToolExecutionResult(
                status="ERROR",
                tool_name=str(tool_name or ""),
                domain="unknown",
                action="",
                state="REJECTED",
                error_code="UNKNOWN_TOOL",
                message=f"Ferramenta '{tool_name}' não existe ou não está registada no GeminiToolHub.",
            )

        clean_args, validation_err = self.validate_arguments(spec, arguments)
        if validation_err is not None or clean_args is None:
            return validation_err  # type: ignore[return-value]

        server = rpc_server if rpc_server is not None else self._rpc_server
        req_id = f"hub-{uuid.uuid4().hex[:12]}"

        # Dedicated cancel by ActionBus operation_id (authoritative Rust cancellation).
        if spec.name == "workflow_cancel" and clean_args.get("operation_id") and not clean_args.get("run_id"):
            op_id = str(clean_args["operation_id"]).strip()
            reason = str(clean_args.get("reason") or "user_cancelled").strip() or "user_cancelled"
            res = await self._action_bus.cancel_action(op_id, reason=reason, rpc_server=server)
            return self.translate_action_result(spec, res, request_id=req_id)

        action_params = (
            spec.build_action_params(clean_args)
            if spec.build_action_params is not None
            else dict(clean_args)
        )
        async_mode = bool(clean_args.get("async_mode", False)) and spec.async_capable

        # Fail-closed PermissionGateway check BEFORE dispatching protected/mutating tools.
        perm_req_id = (str(permission_request_id).strip() or None) if permission_request_id else None
        if not spec.is_read_only:
            pre_gate, approved_perm_id = await self._enforce_permission_pre_gate(
                spec=spec,
                action_params=action_params,
                permission_request_id=perm_req_id,
                rpc_server=server,
                wait_for_approval=wait_for_approval,
                approval_timeout_ms=approval_timeout_ms,
            )
            if pre_gate is not None:
                return pre_gate
            if approved_perm_id:
                perm_req_id = approved_perm_id

        effective_timeout_ms = (
            (120_000 if spec.action == "computer.run_task" else 60_000)
            if timeout_ms is None
            else timeout_ms
        )
        action_result = await self._action_bus.dispatch_action(
            spec.action,
            action_params,
            async_mode=async_mode,
            timeout_ms=effective_timeout_ms,
            request_id=req_id,
            trace=trace,
            permission_request_id=perm_req_id,
            rpc_server=server,
        )
        return self.translate_action_result(
            spec,
            action_result,
            request_id=action_result.request_id or req_id,
            fallback_permission_request_id=perm_req_id,
        )

    async def _enforce_permission_pre_gate(
        self,
        *,
        spec: ToolSpec,
        action_params: dict[str, Any],
        permission_request_id: str | None,
        rpc_server: Any | None,
        wait_for_approval: bool = False,
        approval_timeout_ms: int = 120_000,
    ) -> tuple[ToolExecutionResult | None, str | None]:
        # Never bypass PermissionGateway: without an approved grant id, request/evaluate first.
        if permission_request_id is None:
            resource_label = str(
                action_params.get("workflow_id")
                or action_params.get("name")
                or action_params.get("target")
                or action_params.get("document_id")
                or action_params.get("mission_id")
                or spec.action
            )
            project_id_val = (
                str(action_params["project_id"])
                if isinstance(action_params.get("project_id"), str)
                and action_params["project_id"].strip()
                else None
            )
            reason_text = f"Ação '{spec.name}' solicitada no fluxo conversacional."

            if wait_for_approval and callable(getattr(self._permissions, "request_approval", None)):
                from workers.common.permission_client import PermissionBridgeDeniedError

                try:
                    decision = await self._permissions.request_approval(
                        action=spec.action,
                        resource=resource_label,
                        reason=reason_text,
                        risk_level=spec.risk_level,
                        tool_name=spec.action,
                        affected_resources=[spec.domain, spec.action],
                        project_id=project_id_val,
                        params=action_params,
                        timeout_ms=approval_timeout_ms,
                        rpc_server=rpc_server,
                    )
                except PermissionBridgeDeniedError as exc:
                    return (
                        ToolExecutionResult(
                            status="DENIED",
                            tool_name=spec.name,
                            domain=spec.domain,
                            action=spec.action,
                            state="REJECTED",
                            error_code="PERMISSION_BLOCKED_BY_POLICY",
                            message=str(exc) or f"Ação '{spec.name}' bloqueada pela política de segurança.",
                        ),
                        None,
                    )
                except BaseException as exc:
                    logger.warning("permission_gateway_pre_gate_wait_error tool=%s err=%s", spec.name, exc)
                    return (
                        ToolExecutionResult(
                            status="ERROR",
                            tool_name=spec.name,
                            domain=spec.domain,
                            action=spec.action,
                            state="UNAVAILABLE",
                            error_code="PERMISSION_GATEWAY_UNAVAILABLE",
                            message="PermissionGateway indisponível: ação protegida bloqueada por segurança.",
                        ),
                        None,
                    )

                dec_value = str((decision or {}).get("decision") or "").strip().lower()
                dec_req_id = str((decision or {}).get("request_id") or "").strip() or None
                if dec_value == "approved" and dec_req_id:
                    return None, dec_req_id
                return (
                    ToolExecutionResult(
                        status="DENIED",
                        tool_name=spec.name,
                        domain=spec.domain,
                        action=spec.action,
                        state="REJECTED",
                        permission_request_id=dec_req_id,
                        error_code="PERMISSION_DENIED",
                        message=str(
                            (decision or {}).get("reason")
                            or f"Ação '{spec.name}' recusada ou expirada no PermissionGateway."
                        ),
                        data={"permission_decision": decision},
                    ),
                    None,
                )

            try:
                created = await self._permissions.create_request(
                    action=spec.action,
                    resource=resource_label,
                    reason=reason_text,
                    risk_level=spec.risk_level,
                    tool_name=spec.action,
                    affected_resources=[spec.domain, spec.action],
                    project_id=project_id_val,
                    params=action_params,
                    rpc_server=rpc_server,
                )
            except BaseException as exc:
                logger.warning("permission_gateway_pre_gate_error tool=%s err=%s", spec.name, exc)
                return (
                    ToolExecutionResult(
                        status="ERROR",
                        tool_name=spec.name,
                        domain=spec.domain,
                        action=spec.action,
                        state="UNAVAILABLE",
                        error_code="PERMISSION_GATEWAY_UNAVAILABLE",
                        message="PermissionGateway indisponível: ação protegida bloqueada por segurança.",
                    ),
                    None,
                )

            if not isinstance(created, dict) or not created.get("request_id"):
                err_obj = created.get("error") if isinstance(created, dict) else None
                err_msg = (
                    str((err_obj or {}).get("message") or created.get("message"))
                    if isinstance(created, dict)
                    else "PermissionGateway indisponível."
                )
                return (
                    ToolExecutionResult(
                        status="ERROR",
                        tool_name=spec.name,
                        domain=spec.domain,
                        action=spec.action,
                        state="UNAVAILABLE",
                        error_code="PERMISSION_GATEWAY_UNAVAILABLE",
                        message=err_msg,
                    ),
                    None,
                )

            req_status = str(created.get("status") or "").upper()
            req_perm_id = str(created.get("request_id"))
            if req_status in {"BLOCKED_BY_POLICY", "DENIED", "EXPIRED"}:
                return (
                    ToolExecutionResult(
                        status="DENIED",
                        tool_name=spec.name,
                        domain=spec.domain,
                        action=spec.action,
                        state="REJECTED",
                        permission_request_id=req_perm_id,
                        error_code="PERMISSION_BLOCKED_BY_POLICY",
                        message=str(
                            created.get("policy_reason")
                            or f"Ação '{spec.name}' bloqueada pela política de segurança."
                        ),
                    ),
                    None,
                )

            # Unless already APPROVED explicitly by user/operator, always require human approval.
            if req_status != "APPROVED":
                return (
                    ToolExecutionResult(
                        status="WAITING_APPROVAL",
                        tool_name=spec.name,
                        domain=spec.domain,
                        action=spec.action,
                        state="WAITING_APPROVAL",
                        permission_request_id=req_perm_id,
                        message=str(
                            created.get("policy_reason")
                            or f"Ação '{spec.name}' requer aprovação explícita antes da execução."
                        ),
                        data={"permission_request": created},
                    ),
                    None,
                )
            return None, req_perm_id
        return None, permission_request_id

    def translate_action_result(
        self,
        spec: ToolSpec,
        action_res: ActionResult,
        *,
        request_id: str | None = None,
        fallback_permission_request_id: str | None = None,
    ) -> ToolExecutionResult:
        res_data = action_res.result if isinstance(action_res.result, dict) else None
        run_id = (
            str(res_data["run_id"])
            if res_data and res_data.get("run_id")
            else None
        )
        wf_id = (
            str(res_data["workflow_id"])
            if res_data and res_data.get("workflow_id")
            else None
        )
        perm_id = (
            str(res_data["permission_request_id"])
            if res_data and res_data.get("permission_request_id")
            else fallback_permission_request_id
        )
        err_dict = action_res.error if isinstance(action_res.error, dict) else {}
        err_code = str(err_dict.get("code") or "").strip() or None
        err_msg = str(err_dict.get("message") or "").strip()
        raw_state = action_res.state.value if isinstance(action_res.state, ActionState) else str(action_res.state)

        if action_res.state == ActionState.SUCCEEDED:
            return ToolExecutionResult(
                status="OK",
                tool_name=spec.name,
                domain=spec.domain,
                action=spec.action,
                state=raw_state,
                message=f"'{spec.name}' concluída com sucesso.",
                data=res_data,
                request_id=request_id or action_res.request_id,
                operation_id=action_res.operation_id,
                permission_request_id=perm_id,
                run_id=run_id,
                workflow_id=wf_id,
            )

        if action_res.state in {ActionState.ACCEPTED, ActionState.RUNNING}:
            return ToolExecutionResult(
                status="RUNNING",
                tool_name=spec.name,
                domain=spec.domain,
                action=spec.action,
                state=raw_state,
                message=(
                    f"'{spec.name}' em execução assíncrona"
                    + (f" (run_id={run_id})." if run_id else f" (operation_id={action_res.operation_id}).")
                ),
                data=res_data,
                request_id=request_id or action_res.request_id,
                operation_id=action_res.operation_id,
                permission_request_id=perm_id,
                run_id=run_id,
                workflow_id=wf_id,
            )

        if action_res.state == ActionState.WAITING_APPROVAL or (
            action_res.state == ActionState.REJECTED and err_code in _APPROVAL_WAIT_CODES
        ):
            return ToolExecutionResult(
                status="WAITING_APPROVAL",
                tool_name=spec.name,
                domain=spec.domain,
                action=spec.action,
                state="WAITING_APPROVAL",
                message=err_msg or f"'{spec.name}' aguarda aprovação humana explícita.",
                data=res_data,
                request_id=request_id or action_res.request_id,
                operation_id=action_res.operation_id,
                permission_request_id=perm_id,
                run_id=run_id,
                workflow_id=wf_id,
                error_code=err_code,
            )

        if action_res.state == ActionState.REJECTED and err_code in _DENIAL_ERROR_CODES:
            return ToolExecutionResult(
                status="DENIED",
                tool_name=spec.name,
                domain=spec.domain,
                action=spec.action,
                state=raw_state,
                message=err_msg or f"Permissão recusada ou bloqueada para '{spec.name}'.",
                data=res_data,
                request_id=request_id or action_res.request_id,
                operation_id=action_res.operation_id,
                permission_request_id=perm_id,
                run_id=run_id,
                workflow_id=wf_id,
                error_code=err_code,
            )

        return ToolExecutionResult(
            status="ERROR",
            tool_name=spec.name,
            domain=spec.domain,
            action=spec.action,
            state=raw_state,
            message=err_msg or f"Falha ao executar '{spec.name}' ({raw_state}).",
            data=res_data,
            request_id=request_id or action_res.request_id,
            operation_id=action_res.operation_id,
            permission_request_id=perm_id,
            run_id=run_id,
            workflow_id=wf_id,
            error_code=err_code or raw_state,
        )


def build_conversational_workflow_steps_from_prompt(prompt: str) -> list[dict[str, Any]] | None:
    """Builds a minimal verified step sequence ONLY when explicit safe domain intent is clear.

    Returns None when the prompt does not describe concrete executable steps so
    invalid/ambiguous requests are never converted into fake workflows.
    """
    text = str(prompt or "").strip().lower()
    if not text:
        return None

    steps: list[dict[str, Any]] = []
    if any(k in text for k in ("documento", "documentos", "estudo", "study", "biblioteca")) and any(
        k in text for k in ("lista", "listar", "ver", "mostrar", "consulta", "consultar")
    ):
        steps.append(
            {
                "key": "list_study_docs",
                "action": "study.execute",
                "label": "Listar Documentos de Estudo",
                "params": {"tool_name": "study_list_documents", "arguments": {}},
            }
        )
    if any(k in text for k in ("missão", "missao", "missões", "missoes", "mission")) and any(
        k in text for k in ("lista", "listar", "ver", "mostrar", "estado", "consultar")
    ):
        steps.append(
            {
                "key": "list_missions",
                "action": "mission.query",
                "label": "Consultar Missões",
                "params": {"operation": "list"},
            }
        )
    if not steps:
        return None
    return steps
