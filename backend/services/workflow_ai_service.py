"""JARVIS OS — Structured AI Planning, Agent Execution & Safe HTTP Service for Workflows.

All AI outputs are validated strictly against Gemini/OpenAI-strict compatible JSON Schema contracts
via ModelExecutionService + ModelHarness. Models NEVER execute arbitrary code or write directly to SQLite.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable, Mapping
import ipaddress
import json
import os
import socket
import time
from typing import Any
from urllib.parse import urlparse

import httpcore
import httpx
from jsonschema import Draft202012Validator

from agents.agent_profiles import create_default_agent_profile_registry
from backend.model_harness import ModelResponse, OutputFormat
from backend.services.model_service import ModelExecutionService

MAX_HTTP_RESPONSE_BYTES = 1024 * 1024  # 1 MiB safety cap


class _StreamingNodeArrayCounter:
    """Incrementally counts closed node objects inside a top-level `nodes` JSON array."""

    def __init__(self) -> None:
        self._stack: list[str] = []
        self._in_string = False
        self._escape = False
        self._str_buf: list[str] = []
        self._recent_string: str | None = None
        self._pending_key: str | None = None
        self._nodes_array_depth: int | None = None
        self._nodes_array_closed = False
        self.completed_nodes = 0

    def feed(self, delta: str) -> int:
        if not delta or self._nodes_array_closed:
            return self.completed_nodes
        for ch in delta:
            if self._in_string:
                if self._escape:
                    self._escape = False
                    if len(self._str_buf) < 64:
                        self._str_buf.append(ch)
                    continue
                if ch == "\\":
                    self._escape = True
                    continue
                if ch == '"':
                    self._in_string = False
                    self._recent_string = "".join(self._str_buf)
                    self._str_buf.clear()
                    continue
                if len(self._str_buf) < 64:
                    self._str_buf.append(ch)
                continue

            if ch == '"':
                self._in_string = True
                self._escape = False
                self._str_buf.clear()
                continue
            if ch == ":":
                if self._recent_string is not None:
                    self._pending_key = self._recent_string
                continue
            if ch.isspace():
                continue

            if ch == "[":
                self._stack.append("[")
                if self._nodes_array_depth is None and self._pending_key == "nodes":
                    self._nodes_array_depth = len(self._stack)
                self._pending_key = None
                self._recent_string = None
            elif ch == "]":
                if self._nodes_array_depth is not None and len(self._stack) == self._nodes_array_depth:
                    self._nodes_array_closed = True
                if self._stack:
                    self._stack.pop()
                self._pending_key = None
                self._recent_string = None
            elif ch == "{":
                self._stack.append("{")
                self._pending_key = None
                self._recent_string = None
            elif ch == "}":
                if (
                    self._nodes_array_depth is not None
                    and not self._nodes_array_closed
                    and len(self._stack) == self._nodes_array_depth + 1
                ):
                    self.completed_nodes += 1
                if self._stack:
                    self._stack.pop()
                self._pending_key = None
                self._recent_string = None
            elif ch == ",":
                self._pending_key = None
                self._recent_string = None
        return self.completed_nodes

_CONFIG_ENTRY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["key", "value", "value_is_json"],
    "additionalProperties": False,
    "properties": {
        "key": {"type": "string", "minLength": 1},
        "value": {
            "type": ["string", "number", "boolean", "null"],
            "description": (
                "Valor do parâmetro. Para objetos ou arrays JSON (ex: `mapping`, `cases`, `headers`, "
                "`body`, `condition`, `default_payload`), serializa para string JSON e define `value_is_json=true`."
            ),
        },
        "value_is_json": {"type": "boolean"},
    },
}

INTERVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["status", "question", "intent_spec"],
    "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["needs_info", "ready"]},
        "question": {
            "type": ["object", "null"],
            "required": [
                "id",
                "prompt",
                "field_type",
                "required",
                "options",
                "placeholder",
                "default_value",
                "help_text",
            ],
            "additionalProperties": False,
            "properties": {
                "id": {"type": "string", "minLength": 1},
                "prompt": {"type": "string", "minLength": 3},
                "field_type": {
                    "type": "string",
                    "enum": ["text", "single_choice", "multi_choice", "schedule", "boolean", "number"],
                },
                "required": {"type": "boolean"},
                "options": {
                    "type": ["array", "null"],
                    "items": {
                        "type": "object",
                        "required": ["value", "label", "description"],
                        "additionalProperties": False,
                        "properties": {
                            "value": {"type": "string"},
                            "label": {"type": "string"},
                            "description": {"type": ["string", "null"]},
                        },
                    },
                },
                "placeholder": {"type": ["string", "null"]},
                "default_value": {"type": ["string", "number", "boolean", "null"]},
                "help_text": {"type": ["string", "null"]},
            },
        },
        "intent_spec": {
            "type": ["object", "null"],
            "required": [
                "trigger_kind",
                "trigger_summary",
                "steps",
                "agents",
                "approvals_needed",
                "output_targets",
                "constraints",
            ],
            "additionalProperties": False,
            "properties": {
                "trigger_kind": {"type": "string"},
                "trigger_summary": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "string"}},
                "agents": {"type": "array", "items": {"type": "string"}},
                "approvals_needed": {"type": "boolean"},
                "output_targets": {"type": "array", "items": {"type": "string"}},
                "constraints": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
}

_PLAN_QUESTION_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "id",
        "slot_key",
        "category",
        "prompt",
        "field_type",
        "required",
        "options",
        "placeholder",
        "default_value",
        "help_text",
        "safe_default",
    ],
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "slot_key": {"type": "string", "minLength": 1},
        "category": {"type": "string", "enum": ["functional", "indispensable"]},
        "prompt": {"type": "string", "minLength": 3},
        "field_type": {
            "type": "string",
            "enum": ["text", "single_choice", "multi_choice", "schedule", "boolean", "number"],
        },
        "required": {"type": "boolean"},
        "options": {
            "type": ["array", "null"],
            "items": {
                "type": "object",
                "required": ["value", "label", "description"],
                "additionalProperties": False,
                "properties": {
                    "value": {"type": "string"},
                    "label": {"type": "string"},
                    "description": {"type": ["string", "null"]},
                },
            },
        },
        "placeholder": {"type": ["string", "null"]},
        "default_value": {"type": ["string", "number", "boolean", "null"]},
        "help_text": {"type": ["string", "null"]},
        "safe_default": {
            "type": ["string", "number", "null"],
            "description": "Valor padrão seguro (ou null se indispensável sem padrão automático).",
        },
    },
}

_TECHNICAL_DECISION_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["topic", "decision", "rationale"],
    "additionalProperties": False,
    "properties": {
        "topic": {"type": "string", "minLength": 1},
        "decision": {"type": "string", "minLength": 2},
        "rationale": {"type": "string", "minLength": 2},
    },
}

INTERVIEW_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["status", "question", "queued_questions", "technical_decisions", "intent_spec"],
    "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["needs_info", "ready"]},
        "question": {
            "type": ["object", "null"],
            "required": _PLAN_QUESTION_ITEM_SCHEMA["required"],
            "additionalProperties": False,
            "properties": _PLAN_QUESTION_ITEM_SCHEMA["properties"],
        },
        "queued_questions": {
            "type": "array",
            "items": _PLAN_QUESTION_ITEM_SCHEMA,
        },
        "technical_decisions": {
            "type": "array",
            "items": _TECHNICAL_DECISION_ITEM_SCHEMA,
        },
        "intent_spec": INTERVIEW_SCHEMA["properties"]["intent_spec"],
    },
}

INTERVIEW_INCREMENTAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["status", "resolution_status", "question", "technical_decisions", "intent_spec"],
    "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["needs_info", "ready"]},
        "resolution_status": {
            "type": "string",
            "enum": ["answered", "ambiguous_need_reformulation", "contradiction", "ready"],
        },
        "question": {
            "type": ["object", "null"],
            "required": _PLAN_QUESTION_ITEM_SCHEMA["required"],
            "additionalProperties": False,
            "properties": _PLAN_QUESTION_ITEM_SCHEMA["properties"],
        },
        "technical_decisions": {
            "type": "array",
            "items": _TECHNICAL_DECISION_ITEM_SCHEMA,
        },
        "intent_spec": INTERVIEW_SCHEMA["properties"]["intent_spec"],
    },
}

_FAST_QUESTION_OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "id",
        "slot_key",
        "category",
        "prompt",
        "field_type",
        "options",
        "placeholder",
        "safe_default",
    ],
    "additionalProperties": False,
    "properties": {
        "id": {
            "type": "string",
            "minLength": 1,
            "description": "ID curto snake_case (ex: 'q_excel_path').",
        },
        "slot_key": {
            "type": "string",
            "minLength": 1,
            "description": "Chave curta do requisito (ex: 'input_excel_path', 'output_folder').",
        },
        "category": {"type": "string", "enum": ["functional", "indispensable"]},
        "prompt": {
            "type": "string",
            "minLength": 5,
            "description": "Apenas 1 pergunta direta ao utilizador em português (não repetir o objetivo).",
        },
        "field_type": {
            "type": "string",
            "enum": ["text", "single_choice", "boolean", "schedule"],
        },
        "options": {
            "type": ["array", "null"],
            "maxItems": 4,
            "description": "Lista curta de escolhas (máx 4) APENAS se field_type=='single_choice'; caso contrário null.",
            "items": {"type": "string"},
        },
        "placeholder": {"type": ["string", "null"]},
        "safe_default": {"type": ["string", "null"]},
    },
}

INTERVIEW_FIRST_QUESTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "status",
        "question",
        "remaining_slots",
        "technical_summary",
        "intent_summary",
    ],
    "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["needs_info", "ready"]},
        "question": {
            "type": ["object", "null"],
            "required": _FAST_QUESTION_OBJECT_SCHEMA["required"],
            "additionalProperties": False,
            "properties": _FAST_QUESTION_OBJECT_SCHEMA["properties"],
        },
        "remaining_slots": {
            "type": "array",
            "items": {"type": "string"},
        },
        "technical_summary": {"type": "string"},
        "intent_summary": {"type": "string"},
    },
}

INTERVIEW_BACKGROUND_ENRICH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["queued_questions", "technical_decisions"],
    "additionalProperties": False,
    "properties": {
        "queued_questions": {
            "type": "array",
            "maxItems": 2,
            "items": _FAST_QUESTION_OBJECT_SCHEMA,
        },
        "technical_decisions": {
            "type": "array",
            "maxItems": 2,
            "items": _TECHNICAL_DECISION_ITEM_SCHEMA,
        },
    },
}

INTERVIEW_DELTA_COMPACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "resolution_status",
        "extracted_value",
        "updated_slot_key",
        "question",
        "tech_decision",
    ],
    "additionalProperties": False,
    "properties": {
        "resolution_status": {"type": "string", "enum": ["answered", "contradiction", "ready"]},
        "extracted_value": {"type": ["string", "null"]},
        "updated_slot_key": {"type": ["string", "null"]},
        "question": {
            "type": ["object", "null"],
            "required": _FAST_QUESTION_OBJECT_SCHEMA["required"],
            "additionalProperties": False,
            "properties": _FAST_QUESTION_OBJECT_SCHEMA["properties"],
        },
        "tech_decision": {"type": ["string", "null"]},
    },
}

_NODE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "node_key",
        "node_type",
        "category",
        "label",
        "description",
        "config_entries",
        "timeout_secs",
        "retry_max",
        "retry_backoff_ms",
    ],
    "additionalProperties": False,
    "properties": {
        "node_key": {"type": "string", "minLength": 1},
        "node_type": {"type": "string", "minLength": 1},
        "category": {"type": "string", "minLength": 1},
        "label": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "config_entries": {"type": "array", "items": _CONFIG_ENTRY_SCHEMA},
        "timeout_secs": {"type": ["integer", "null"], "minimum": 1},
        "retry_max": {"type": "integer", "minimum": 0},
        "retry_backoff_ms": {"type": "integer", "minimum": 0},
    },
}

_EDGE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["source_node_key", "source_port", "target_node_key", "target_port", "condition_label"],
    "additionalProperties": False,
    "properties": {
        "source_node_key": {"type": "string", "minLength": 1},
        "source_port": {"type": "string", "minLength": 1},
        "target_node_key": {"type": "string", "minLength": 1},
        "target_port": {"type": "string", "minLength": 1},
        "condition_label": {"type": ["string", "null"]},
    },
}

GENERATE_DAG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["summary", "definition"],
    "additionalProperties": False,
    "properties": {
        "summary": {"type": "string", "minLength": 1},
        "definition": {
            "type": "object",
            "required": ["nodes", "edges"],
            "additionalProperties": False,
            "properties": {
                "nodes": {"type": "array", "minItems": 2, "items": _NODE_ITEM_SCHEMA},
                "edges": {"type": "array", "minItems": 1, "items": _EDGE_ITEM_SCHEMA},
            },
        },
    },
}

MODIFY_WORKFLOW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["change_summary", "rationale", "proposed_definition"],
    "additionalProperties": False,
    "properties": {
        "change_summary": {"type": "string", "minLength": 1},
        "rationale": {"type": "string"},
        "proposed_definition": {
            "type": "object",
            "required": ["nodes", "edges"],
            "additionalProperties": False,
            "properties": {
                "nodes": {"type": "array", "minItems": 1, "items": _NODE_ITEM_SCHEMA},
                "edges": {"type": "array", "items": _EDGE_ITEM_SCHEMA},
            },
        },
    },
}

PROPOSE_NODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "decision",
        "matched_type_id",
        "configuration_hint",
        "rationale",
        "proposed_node",
    ],
    "additionalProperties": False,
    "properties": {
        "decision": {"type": "string", "enum": ["reuse_existing", "configure_existing", "propose_new"]},
        "matched_type_id": {"type": ["string", "null"]},
        "configuration_hint": {"type": ["string", "null"]},
        "rationale": {"type": "string", "minLength": 1},
        "proposed_node": {
            "type": ["object", "null"],
            "required": [
                "type_id",
                "name",
                "category",
                "description",
                "is_builtin",
                "input_ports",
                "output_ports",
                "params",
                "required_permissions",
                "capabilities",
                "primitive_pipeline",
            ],
            "additionalProperties": False,
            "properties": {
                "type_id": {"type": "string", "pattern": "^custom\\.[a-z0-9_]+$"},
                "name": {"type": "string", "minLength": 2},
                "category": {"type": "string", "enum": ["custom", "integration", "data", "output", "ai_agent"]},
                "description": {"type": "string", "minLength": 3},
                "is_builtin": {"type": "boolean"},
                "input_ports": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["name", "label", "schema_type", "required"],
                        "additionalProperties": False,
                        "properties": {
                            "name": {"type": "string"},
                            "label": {"type": "string"},
                            "schema_type": {"type": "string"},
                            "required": {"type": "boolean"},
                        },
                    },
                },
                "output_ports": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["name", "label", "schema_type", "required"],
                        "additionalProperties": False,
                        "properties": {
                            "name": {"type": "string"},
                            "label": {"type": "string"},
                            "schema_type": {"type": "string"},
                            "required": {"type": "boolean"},
                        },
                    },
                },
                "params": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["key", "label", "field_type", "required", "options", "help_text"],
                        "additionalProperties": False,
                        "properties": {
                            "key": {"type": "string"},
                            "label": {"type": "string"},
                            "field_type": {
                                "type": "string",
                                "enum": ["text", "textarea", "number", "boolean", "select", "json", "path", "schedule"],
                            },
                            "required": {"type": "boolean"},
                            "options": {"type": "array", "items": {"type": "string"}},
                            "help_text": {"type": "string"},
                        },
                    },
                },
                "required_permissions": {"type": "array", "items": {"type": "string"}},
                "capabilities": {"type": "array", "items": {"type": "string"}},
                "primitive_pipeline": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["primitive_type", "config_template_entries"],
                        "additionalProperties": False,
                        "properties": {
                            "primitive_type": {"type": "string", "minLength": 1},
                            "config_template_entries": {"type": "array", "items": _CONFIG_ENTRY_SCHEMA},
                        },
                    },
                },
            },
        },
    },
}


def validate_strict_json_schema(schema: Mapping[str, Any], *, path: str = "$") -> None:
    """Recursively verify Draft 2020-12 validity and Gemini/OpenAI `strict: True` compliance."""
    if path == "$":
        Draft202012Validator.check_schema(dict(schema))

    if not isinstance(schema, Mapping) or not schema:
        raise ValueError(f"Schema vazio ou inválido em {path}")

    has_structure_kw = any(
        k in schema for k in ("type", "anyOf", "oneOf", "allOf", "enum", "const", "$ref")
    )
    if not has_structure_kw:
        raise ValueError(f"Sub-schema em {path} não define `type` nem composição estrita")

    raw_type = schema.get("type")
    types = list(raw_type) if isinstance(raw_type, (list, tuple)) else ([raw_type] if raw_type else [])

    if "object" in types:
        if schema.get("additionalProperties") is not False:
            raise ValueError(f"Objeto em {path} requer `additionalProperties: False` para modo strict")
        props = schema.get("properties")
        if not isinstance(props, Mapping) or not props:
            raise ValueError(f"Objeto em {path} requer `properties` não vazio para modo strict")
        req = schema.get("required")
        if not isinstance(req, (list, tuple)) or set(req) != set(props.keys()):
            missing = sorted(set(props.keys()) - set(req or ()))
            extra = sorted(set(req or ()) - set(props.keys()))
            raise ValueError(
                f"Objeto em {path} requer correspondência exata `required` == `properties` "
                f"(em falta={missing}, extra={extra})"
            )
        for prop_key, prop_schema in props.items():
            validate_strict_json_schema(prop_schema, path=f"{path}.{prop_key}")

    if "array" in types:
        items = schema.get("items")
        if not isinstance(items, Mapping):
            raise ValueError(f"Array em {path} requer definição de `items`")
        validate_strict_json_schema(items, path=f"{path}[]")

    for branch_kw in ("anyOf", "oneOf", "allOf"):
        branches = schema.get(branch_kw)
        if isinstance(branches, (list, tuple)):
            for idx, branch in enumerate(branches):
                validate_strict_json_schema(branch, path=f"{path}.{branch_kw}[{idx}]")

    defs = schema.get("$defs")
    if isinstance(defs, Mapping):
        for def_name, def_schema in defs.items():
            validate_strict_json_schema(def_schema, path=f"$.$defs.{def_name}")


def _config_entries_to_dict(entries: Any) -> dict[str, Any]:
    if isinstance(entries, Mapping):
        return dict(entries)
    if not isinstance(entries, list):
        return {}
    out: dict[str, Any] = {}
    for item in entries:
        if not isinstance(item, Mapping):
            continue
        key = str(item.get("key") or "").strip()
        if not key:
            continue
        val = item.get("value")
        if val is None:
            continue
        if item.get("value_is_json") and isinstance(val, str):
            stripped = val.strip()
            if stripped.startswith("{{"):
                out[key] = val
                continue
            try:
                val = json.loads(val)
            except json.JSONDecodeError as exc:
                # Models occasionally mark plain scalars/labels (e.g. `"json"`, `"text"`) with value_is_json=True.
                # Preserve plain strings unless the value explicitly attempted a JSON container `{...}` / `[...]`.
                if stripped.startswith(("{", "[")):
                    raise ValueError(
                        f"Configuração JSON inválida na chave `{key}`: {exc}"
                    ) from exc
                val = item.get("value")
        out[key] = val
    return out


def _find_tarjan_cycle_nodes(
    node_keys: list[str],
    adj: dict[str, list[str]],
) -> list[str]:
    """Return sorted node_keys participating in directed cycles (SCC size >= 2 or self-loop)."""
    key_set = set(node_keys)
    sorted_keys = sorted(key_set)
    idx_of = {k: idx for idx, k in enumerate(sorted_keys)}
    neighbors = [
        sorted({idx_of[dst] for dst in adj.get(k, []) if dst in key_set})
        for k in sorted_keys
    ]
    n = len(sorted_keys)
    indices: list[int | None] = [None] * n
    lowlink = [0] * n
    on_stack = [False] * n
    scc_stack: list[int] = []
    call_stack: list[tuple[int, int]] = []
    in_cycle = [False] * n
    next_index = 0

    for start in range(n):
        if indices[start] is not None:
            continue
        indices[start] = next_index
        lowlink[start] = next_index
        next_index += 1
        scc_stack.append(start)
        on_stack[start] = True
        call_stack.append((start, 0))

        while call_stack:
            v, ni = call_stack[-1]
            if ni < len(neighbors[v]):
                w = neighbors[v][ni]
                call_stack[-1] = (v, ni + 1)
                if indices[w] is None:
                    indices[w] = next_index
                    lowlink[w] = next_index
                    next_index += 1
                    scc_stack.append(w)
                    on_stack[w] = True
                    call_stack.append((w, 0))
                elif on_stack[w]:
                    lowlink[v] = min(lowlink[v], indices[w])  # type: ignore[arg-type]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[v])
                if lowlink[v] == indices[v]:
                    scc: list[int] = []
                    while scc_stack:
                        w = scc_stack.pop()
                        on_stack[w] = False
                        scc.append(w)
                        if w == v:
                            break
                    if len(scc) >= 2:
                        for member in scc:
                            in_cycle[member] = True

    return [sorted_keys[i] for i, flag in enumerate(in_cycle) if flag]


def _detect_structural_dag_errors(
    definition: Mapping[str, Any] | None,
    *,
    repo_context: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Detect critical DAG & read-only Obsidian violations before returning a workflow draft."""
    if not isinstance(definition, Mapping):
        return [{"code": "INVALID_DEFINITION", "message": "Definição de workflow inválida."}]

    raw_nodes = definition.get("nodes") or []
    raw_edges = definition.get("edges") or []
    node_map: dict[str, dict[str, Any]] = {}
    trigger_keys: set[str] = set()
    errors: list[dict[str, str]] = []

    for item in raw_nodes:
        if not isinstance(item, Mapping):
            continue
        key = str(item.get("node_key") or "").strip()
        if not key:
            continue
        node = dict(item)
        node_map[key] = node
        node_type = str(node.get("node_type") or "").strip()
        category = str(node.get("category") or "").strip()
        if node_type.startswith("trigger.") or category == "trigger":
            trigger_keys.add(key)

    if not node_map:
        return [{"code": "EMPTY_WORKFLOW", "message": "O workflow precisa de pelo menos 1 nó `trigger.*`."}]

    if not trigger_keys:
        errors.append(
            {
                "code": "NO_TRIGGER",
                "message": "Falta pelo menos 1 nó inicial `trigger.*` sem ligações de entrada.",
            }
        )

    vault_read_only = bool(isinstance(repo_context, Mapping) and repo_context.get("obsidian_vault_read_only"))
    if vault_read_only:
        for key, node in node_map.items():
            if str(node.get("node_type") or "") == "integration.obsidian":
                cfg = node.get("config") if isinstance(node.get("config"), Mapping) else {}
                op = str(cfg.get("operation") or "search").strip()
                if op in ("create_note", "append"):
                    errors.append(
                        {
                            "code": "OBSIDIAN_VAULT_READ_ONLY",
                            "node_key": key,
                            "message": (
                                f"O Vault externo do Obsidian está em modo só de leitura (`VAULT_READ_ONLY`). "
                                f"Em `{key}`, remove a escrita `integration.obsidian` (`{op}`) e usa `search`/`read`, "
                                "`integration.filesystem` (`operation='write'`) ou `output.report`."
                            ),
                        }
                    )

    adj: dict[str, list[str]] = {k: [] for k in node_map}
    in_deg: dict[str, int] = {k: 0 for k in node_map}
    for raw_edge in raw_edges:
        if not isinstance(raw_edge, Mapping):
            continue
        src = str(raw_edge.get("source_node_key") or "").strip()
        dst = str(raw_edge.get("target_node_key") or "").strip()
        if not src or not dst:
            continue
        if src == dst:
            errors.append(
                {
                    "code": "SELF_LOOP",
                    "node_key": src,
                    "message": f"O nó `{src}` não pode ligar-se a si próprio (`{src}` -> `{dst}`).",
                }
            )
            continue
        if src not in node_map or dst not in node_map:
            continue
        if dst in trigger_keys:
            errors.append(
                {
                    "code": "EDGE_INTO_TRIGGER",
                    "node_key": dst,
                    "message": (
                        f"Trigger `{dst}` não aceita ligações de entrada (`{src}` -> `{dst}`). "
                        "Nunca cries nem ligues setas para nós `trigger.*`; modela reexecuções com passos sequenciais ou `retry_max`."
                    ),
                }
            )
        adj[src].append(dst)
        in_deg[dst] += 1

    # Kahn topological pass
    queue = sorted(k for k, deg in in_deg.items() if deg == 0)
    topo_len = 0
    rem_deg = dict(in_deg)
    idx = 0
    while idx < len(queue):
        u = queue[idx]
        idx += 1
        topo_len += 1
        for v in sorted(adj.get(u, [])):
            rem_deg[v] -= 1
            if rem_deg[v] == 0:
                queue.append(v)

    if topo_len < len(node_map):
        remaining = [k for k, deg in rem_deg.items() if deg > 0]
        cyc = _find_tarjan_cycle_nodes(remaining, adj) or sorted(remaining)
        cyc_set = set(cyc)
        cyc_edges = sorted(
            {
                f"{u}->{v}"
                for u in cyc
                for v in adj.get(u, [])
                if v in cyc_set
            }
        )
        errors.append(
            {
                "code": "DAG_CYCLE_DETECTED",
                "node_key": cyc[0],
                "message": (
                    f"Ciclo proibido no grafo envolvendo os nós ({', '.join(cyc)}) e ligações ({', '.join(cyc_edges)}). "
                    "Workflows têm de ser DAGs acíclicos sem arestas de retorno: desenrola o ciclo numa sequência finita (ex.: execução -> análise -> `logic.if_else` -> patch -> re-verificação -> saída) e usa `retry_max`."
                ),
            }
        )

    if trigger_keys:
        reachable = set(trigger_keys)
        bfs = sorted(trigger_keys)
        b_idx = 0
        while b_idx < len(bfs):
            cur = bfs[b_idx]
            b_idx += 1
            for nxt in adj.get(cur, []):
                if nxt not in reachable:
                    reachable.add(nxt)
                    bfs.append(nxt)
        for key in sorted(node_map):
            if key not in trigger_keys and key not in reachable:
                errors.append(
                    {
                        "code": "UNREACHABLE_NODE",
                        "node_key": key,
                        "message": f"O nó `{key}` não está ligado a nenhum Trigger inicial.",
                    }
                )

    return errors


def _normalize_definition_dict(definition: dict[str, Any]) -> dict[str, Any]:
    nodes = definition.get("nodes")
    if isinstance(nodes, list):
        normalized_nodes: list[dict[str, Any]] = []
        for raw_node in nodes:
            if not isinstance(raw_node, Mapping):
                continue
            node = dict(raw_node)
            if "config_entries" in node:
                entries = node.pop("config_entries")
                node["config"] = _config_entries_to_dict(entries)
            elif not isinstance(node.get("config"), Mapping):
                node["config"] = {}
            normalized_nodes.append(node)
        definition["nodes"] = normalized_nodes
    return definition


def _normalize_proposed_node_dict(prop: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(prop)
    normalized["is_builtin"] = False

    params = normalized.get("params")
    if isinstance(params, list):
        clean_params: list[dict[str, Any]] = []
        for raw_param in params:
            if not isinstance(raw_param, Mapping):
                continue
            p = dict(raw_param)
            if not isinstance(p.get("options"), list):
                p["options"] = []
            if not isinstance(p.get("help_text"), str):
                p["help_text"] = "" if p.get("help_text") is None else str(p["help_text"])
            clean_params.append(p)
        normalized["params"] = clean_params

    pipeline = normalized.get("primitive_pipeline")
    if isinstance(pipeline, list):
        clean_pipeline: list[dict[str, Any]] = []
        for raw_step in pipeline:
            if not isinstance(raw_step, Mapping):
                continue
            step = dict(raw_step)
            if "config_template_entries" in step:
                entries = step.pop("config_template_entries")
                step["config_template"] = _config_entries_to_dict(entries)
            elif not isinstance(step.get("config_template"), Mapping):
                step["config_template"] = {}
            clean_pipeline.append(step)
        normalized["primitive_pipeline"] = clean_pipeline

    return normalized


_ALLOWED_REMOTE_PORTS: frozenset[int] = frozenset({80, 443, 8080, 8443})
_FORBIDDEN_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".home.arpa",
    ".intranet",
    ".corp",
    ".lan",
)
_FORBIDDEN_HOST_EXACT: frozenset[str] = frozenset({"localhost", "metadata.goog", "metadata"})


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            return _is_forbidden_ip(mapped)
        # Deprecated IPv4-compatible IPv6 (`::a.b.c.d`)
        if int(ip) <= 0xFFFFFFFF:
            return _is_forbidden_ip(ipaddress.IPv4Address(int(ip)))
        sixtofour = getattr(ip, "sixtofour", None)
        if sixtofour is not None:
            return _is_forbidden_ip(sixtofour)
        teredo = getattr(ip, "teredo", None)
        if teredo is not None:
            return True
        # ULA fc00::/7, link-local fe80::/10, deprecated site-local fec0::/10,
        # NAT64 64:ff9b::/96 & 64:ff9b:1::/48, Teredo 2001::/32, Discard 100::/64, Doc 2001:db8::/32
        hi_int = int(ip)
        seg0 = (hi_int >> 112) & 0xFFFF
        seg1 = (hi_int >> 96) & 0xFFFF
        if (
            (seg0 & 0xFE00) == 0xFC00
            or (seg0 & 0xFFC0) == 0xFE80
            or (seg0 & 0xFFC0) == 0xFEC0
            or (seg0 == 0x0064 and seg1 == 0xFF9B)
            or (seg0 == 0x2001 and seg1 in (0x0000, 0x0DB8))
            or seg0 == 0x0100
            or bool(getattr(ip, "is_site_local", False))
        ):
            return True
    else:
        octets = ip.packed
        # 100.64.0.0/10 (CGNAT), 198.18.0.0/15 (benchmarking), 0.0.0.0/8, 255.255.255.255
        if (
            (octets[0] == 100 and (octets[1] & 0b1100_0000) == 64)
            or (octets[0] == 198 and octets[1] in (18, 19))
            or octets[0] == 0
            or (octets[0] == 255 and octets[1] == 255 and octets[2] == 255 and octets[3] == 255)
        ):
            return True

    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _normalize_target_host(host: str) -> str:
    return host.strip().lstrip("[").rstrip("]").rstrip(".").lower()


def _is_obfuscated_numeric_host(host: str) -> bool:
    if host.startswith("0x") or host.isdigit():
        return True
    try:
        ipaddress.IPv4Address(host)
        return False
    except ValueError:
        pass
    parts = host.split(".")
    if 2 <= len(parts) <= 4:
        if all(
            seg
            and (
                seg.startswith("0x")
                or (len(seg) > 1 and seg.startswith("0") and seg.isdigit())
                or seg.isdigit()
            )
            for seg in parts
        ):
            return True
    return False


def _is_forbidden_hostname(host: str, *, has_literal_ip: bool) -> bool:
    if not host or host in _FORBIDDEN_HOST_EXACT or host.endswith(_FORBIDDEN_HOST_SUFFIXES):
        return True
    return "." not in host and not has_literal_ip


def _verify_url_syntax(raw_url: str) -> tuple[str, int, ipaddress.IPv4Address | ipaddress.IPv6Address | None]:
    trimmed = raw_url.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in trimmed):
        raise ValueError("SECURITY_VIOLATION: URL contains control characters or whitespace")
    if "://" in trimmed:
        authority = trimmed.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if "\\" in authority or "@" in authority or "%" in authority:
            raise ValueError("SECURITY_VIOLATION: URL authority contains forbidden characters")

    parsed = urlparse(trimmed)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Invalid URL syntax or scheme")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("SECURITY_VIOLATION: URLs with embedded credentials are blocked")

    host = _normalize_target_host(parsed.hostname)
    try:
        hx_host = _normalize_target_host(httpx.URL(trimmed).host or "")
    except Exception as exc:
        raise ValueError(f"Invalid URL syntax: {exc}") from exc
    if hx_host != host:
        raise ValueError("SECURITY_VIOLATION: URL host parser mismatch blocked")

    if "%" in host:
        raise ValueError(f"SECURITY_VIOLATION: percent-encoded or zoned host `{host}` blocked")

    literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if _is_forbidden_hostname(host, has_literal_ip=literal_ip is not None):
        raise ValueError(f"SECURITY_VIOLATION: blocked internal hostname `{host}`")

    if literal_ip is None and _is_obfuscated_numeric_host(host):
        raise ValueError(f"SECURITY_VIOLATION: obfuscated numeric host `{host}` blocked")

    if literal_ip is not None and _is_forbidden_ip(literal_ip):
        raise ValueError(f"SECURITY_VIOLATION: internal/reserved IP `{literal_ip}` blocked")

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port not in _ALLOWED_REMOTE_PORTS:
        raise ValueError(f"SECURITY_VIOLATION: disallowed target port `{port}` blocked")
    return host, port, literal_ip


def _verify_public_resolution(host: str, port: int) -> list[str]:
    lowered = _normalize_target_host(host)
    if "%" in lowered:
        raise ValueError(f"SECURITY_VIOLATION: percent-encoded or zoned host `{host}` blocked")
    try:
        literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(lowered)
    except ValueError:
        literal_ip = None

    if _is_forbidden_hostname(lowered, has_literal_ip=literal_ip is not None):
        raise ValueError(f"SECURITY_VIOLATION: blocked internal hostname `{host}`")
    if literal_ip is None and _is_obfuscated_numeric_host(lowered):
        raise ValueError(f"SECURITY_VIOLATION: obfuscated numeric host `{host}` blocked")
        literal_ip = None

    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip):
            raise ValueError(f"SECURITY_VIOLATION: resolved non-public IP `{literal_ip}` blocked")
        return [str(literal_ip)]

    infos = socket.getaddrinfo(lowered, port, type=socket.SOCK_STREAM)
    if not infos:
        raise ValueError(f"Unable to resolve hostname `{host}`")

    resolved_ips: list[str] = []
    seen: set[str] = set()
    for info in infos:
        ip_raw = info[4][0]
        # Strip IPv6 zone ID if present (e.g. `fe80::1%eth0`) before validation
        ip_str = ip_raw.split("%", 1)[0]
        ip = ipaddress.ip_address(ip_str)
        if _is_forbidden_ip(ip):
            raise ValueError(f"SECURITY_VIOLATION: resolved non-public IP `{ip}` blocked")
        normalized = str(ip)
        if normalized not in seen:
            seen.add(normalized)
            resolved_ips.append(normalized)
    return resolved_ips


def _resolve_and_validate_pinned_ips(
    host: str,
    port: int,
    raw_pinned: Any,
    literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None,
) -> tuple[str, ...]:
    if raw_pinned is None:
        return tuple([str(literal_ip)] if literal_ip is not None else _verify_public_resolution(host, port))

    if not isinstance(raw_pinned, (list, tuple)) or not raw_pinned:
        raise ValueError("SECURITY_VIOLATION: `pinned_ips` must be a non-empty list of public IPs")

    validated: list[str] = []
    seen: set[str] = set()
    for item in raw_pinned:
        raw_str = str(item or "").strip()
        if not raw_str:
            raise ValueError("SECURITY_VIOLATION: empty IP entry inside `pinned_ips`")
        ip_obj = ipaddress.ip_address(raw_str)
        if _is_forbidden_ip(ip_obj):
            raise ValueError(f"SECURITY_VIOLATION: pinned non-public IP `{ip_obj}` blocked")
        if literal_ip is not None and ip_obj != literal_ip:
            raise ValueError(
                f"SECURITY_VIOLATION: URL IP literal `{literal_ip}` does not match pinned IP `{ip_obj}`"
            )
        norm = str(ip_obj)
        if norm not in seen:
            seen.add(norm)
            validated.append(norm)

    if not validated:
        raise ValueError("SECURITY_VIOLATION: no usable public IPs in `pinned_ips`")
    return tuple(validated)


class _PinnedIpAsyncNetworkBackend(httpcore.AsyncNetworkBackend):
    """Forces TCP connections directly to validated pinned IPs without re-resolving DNS."""

    def __init__(
        self,
        *,
        expected_host: str,
        expected_port: int,
        pinned_ips: tuple[str, ...],
        inner: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._expected_host = _normalize_target_host(expected_host)
        try:
            self._expected_host_ascii = self._expected_host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            self._expected_host_ascii = self._expected_host
        self._expected_port = expected_port
        self._pinned_ips = pinned_ips
        self._inner = inner if inner is not None else httpcore._backends.anyio.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        normalized = _normalize_target_host(host)
        if (
            normalized not in {self._expected_host, self._expected_host_ascii}
            or port != self._expected_port
        ):
            raise ValueError(
                f"SECURITY_VIOLATION: unexpected target `{host}:{port}` outside pinned host "
                f"`{self._expected_host}:{self._expected_port}`"
            )

        last_exc: Exception | None = None
        for pinned_ip in self._pinned_ips:
            ip_obj = ipaddress.ip_address(pinned_ip)
            if _is_forbidden_ip(ip_obj):
                raise ValueError(f"SECURITY_VIOLATION: pinned non-public IP `{ip_obj}` blocked")
            try:
                return await self._inner.connect_tcp(
                    host=str(ip_obj),
                    port=port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                last_exc = exc
                continue

        assert last_exc is not None
        raise last_exc

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        raise ValueError(f"SECURITY_VIOLATION: unix socket `{path}` blocked by SSRF guard")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _PinnedIpAsyncTransport(httpx.AsyncHTTPTransport):
    """HTTPX AsyncHTTPTransport wired to `_PinnedIpAsyncNetworkBackend` with `trust_env=False`."""

    def __init__(
        self,
        *,
        expected_host: str,
        expected_port: int,
        pinned_ips: tuple[str, ...],
        inner_backend: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        super().__init__(
            verify=True,
            trust_env=False,
            http1=True,
            http2=False,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=0),
        )
        ssl_context = getattr(self._pool, "_ssl_context", None) or httpx.create_ssl_context(
            verify=True,
            trust_env=False,
        )
        self._network_backend = _PinnedIpAsyncNetworkBackend(
            expected_host=expected_host,
            expected_port=expected_port,
            pinned_ips=pinned_ips,
            inner=inner_backend,
        )
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=4,
            max_keepalive_connections=0,
            http1=True,
            http2=False,
            network_backend=self._network_backend,
        )


def _has_valid_question(q: Any) -> bool:
    return (
        isinstance(q, dict)
        and bool(str(q.get("id") or "").strip())
        and bool(str(q.get("prompt") or "").strip())
    )


def _build_interview_strict_variant(
    *,
    need_question: bool,
    base_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    variant = copy.deepcopy(base_schema or INTERVIEW_SCHEMA)
    if need_question:
        variant["properties"]["status"]["enum"] = ["needs_info"]
        variant["properties"]["question"]["type"] = "object"
        variant["properties"]["intent_spec"] = {"type": "null"}
    else:
        variant["properties"]["status"]["enum"] = ["ready"]
        variant["properties"]["question"] = {"type": "null"}
        variant["properties"]["intent_spec"]["type"] = "object"
    return variant


def _normalize_fast_question_dict(q: Any) -> dict[str, Any] | None:
    if not isinstance(q, Mapping):
        return None
    out = dict(q)
    slot_raw = str(out.get("slot_key") or "slot_1").strip().lower().replace(" ", "_")
    id_raw = str(out.get("id") or "").strip()
    if not id_raw or any(ch in id_raw for ch in "{} \n?") or len(id_raw) > 40:
        out["id"] = f"q_{slot_raw}"
    ftype = str(out.get("field_type") or "text").strip().lower()
    raw_opts = out.get("options") if ftype in ("single_choice", "multi_choice") else None
    if isinstance(raw_opts, list):
        norm_opts: list[dict[str, Any]] = []
        for item in raw_opts[:4]:
            if isinstance(item, str) and item.strip():
                val = item.strip()
                norm_opts.append({"value": val.lower().replace(" ", "_"), "label": val, "description": None})
            elif isinstance(item, Mapping):
                norm_opts.append(dict(item))
        out["options"] = norm_opts or None
    else:
        out["options"] = None
    if isinstance(out.get("safe_default"), str) and not out["safe_default"].strip():
        out["safe_default"] = None
    if isinstance(out.get("placeholder"), str) and not out["placeholder"].strip():
        out["placeholder"] = None
    out.setdefault("required", True)
    out.setdefault("default_value", out.get("safe_default"))
    out.setdefault("help_text", None)
    return out


def _norm_question_key(text: Any) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _is_technical_question_text(q: Mapping[str, Any] | None) -> bool:
    if not isinstance(q, Mapping):
        return False
    combined = f"{q.get('prompt', '')} {q.get('slot_key', '')}".lower()
    markers = (
        "cli ou agente",
        "agente ou cli",
        "yt-dlp",
        "playwright",
        "selenium",
        "openpyxl",
        "pandas",
        "comando exato",
        "exact command",
        "parametros cli",
        "que biblioteca",
        "qual biblioteca",
        "node_type",
        "integration.test_runner",
        "agent.alex",
        "agent.devon",
    )
    return any(m in combined for m in markers)


class WorkflowAiService:
    """Executes schema-validated workflow planning and agent step inference via ModelExecutionService."""

    def __init__(self, model_boundary: Any) -> None:
        if isinstance(model_boundary, ModelExecutionService):
            self._model_service = model_boundary
            self._harness = model_boundary.harness
        else:
            self._harness = model_boundary
            self._model_service = ModelExecutionService(model_boundary)
        self._agent_profiles = create_default_agent_profile_registry()

    async def _run_structured(
        self,
        *,
        operation: str,
        system_prompt: str,
        user_prompt: str,
        schema: dict[str, Any],
        timeout_seconds: float = 60.0,
        max_output_tokens: int = 4096,
        skip_harness_rules: bool = False,
        max_attempts: int = 2,
        return_telemetry: bool = False,
        cancellation_check: Callable[[], bool] | None = None,
        event_callback: Callable[[str, Mapping[str, Any], str], None] | None = None,
    ) -> dict[str, Any]:
        extra_meta: dict[str, Any] = {"consumer": "workflow_engine"}
        if skip_harness_rules:
            extra_meta["skip_harness_rules"] = True

        t_llm0 = time.perf_counter()
        exec_kwargs: dict[str, Any] = {
            "operation": operation,
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "output_format": OutputFormat.JSON_SCHEMA,
            "output_schema": schema,
            "temperature": 0.0,
            "max_output_tokens": max_output_tokens,
            "timeout_seconds": timeout_seconds,
            "thinking": False,
            "allow_recovery": max_attempts > 1,
            "max_attempts": max_attempts,
            "stop_on_no_progress": True,
            "readiness_timeout": timeout_seconds,
            "extra_metadata": extra_meta,
            "cancellation_check": cancellation_check,
        }
        if event_callback is not None:
            exec_kwargs["event_callback"] = event_callback
        res: ModelResponse = await self._model_service.execute_local(**exec_kwargs)
        llm_wall_ms = round((time.perf_counter() - t_llm0) * 1000.0, 2)
        if isinstance(res.structured_output, dict):
            out = dict(res.structured_output)
            if return_telemetry:
                t_val0 = time.perf_counter()
                Draft202012Validator(schema).validate(out)
                val_ms = round((time.perf_counter() - t_val0) * 1000.0, 2)
                usage = getattr(res, "usage", None)
                meta = dict(getattr(res, "provider_metadata", None) or {})
                telemetry: dict[str, Any] = {
                    "prompt_tokens": getattr(usage, "input_tokens", None),
                    "output_tokens": getattr(usage, "output_tokens", None),
                    "llm_duration_ms": llm_wall_ms,
                    "json_validation_duration_ms": val_ms,
                    "attempts": max(1, len(getattr(res, "recovery", ()) or ())),
                    "provider": getattr(res, "provider", None),
                    "model": getattr(res, "model", None),
                }
                for raw_key, dest_key in (
                    ("load_duration", "load_duration_ms"),
                    ("prompt_eval_duration", "prompt_eval_duration_ms"),
                    ("eval_duration", "eval_duration_ms"),
                    ("total_duration", "provider_total_duration_ms"),
                ):
                    raw_val = meta.get(raw_key)
                    if isinstance(raw_val, (int, float)):
                        telemetry[dest_key] = round(float(raw_val) / 1e6, 2)
                for passthrough_key in (
                    "first_response_byte_ms",
                    "first_valid_json_ms",
                    "done_reason",
                ):
                    if meta.get(passthrough_key) is not None:
                        telemetry[passthrough_key] = meta[passthrough_key]
                out["_telemetry"] = telemetry
            return out
        raise RuntimeError(
            f"Resposta do modelo rejeitada pelo contrato `{operation}`: structured_output inválido."
        )

    async def ai_interview(
        self,
        params: dict[str, Any],
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        mode = str(params.get("mode") or "legacy").strip().lower()
        name = str(params.get("name") or "")
        objective = str(params.get("objective") or "")

        if mode == "first_question":
            return await self._ai_interview_first_question(
                params, name, objective, cancellation_check=cancellation_check
            )
        if mode == "background_enrich":
            return await self._ai_interview_background_enrich(
                params, name, objective, cancellation_check=cancellation_check
            )
        if mode == "delta_compact":
            return await self._ai_interview_delta_compact(
                params, name, objective, cancellation_check=cancellation_check
            )
        if mode == "plan":
            return await self._ai_interview_plan(params, name, objective, cancellation_check=cancellation_check)
        if mode == "incremental_step":
            return await self._ai_interview_incremental(
                params, name, objective, cancellation_check=cancellation_check
            )

        history = params.get("history") or []
        library = params.get("node_library") or []
        repo_ctx = params.get("repo_context") or {}

        system_prompt = (
            "És o arquiteto de automações do JARVIS OS. Analisas pedidos em linguagem natural e "
            "conduzes uma entrevista estruturada concisa (uma pergunta de cada vez) focada APENAS em "
            "requisitos funcionais indispensáveis (objetivo, origem/destino dos dados, frequência).\n"
            "REGRAS OBRIGATÓRIAS:\n"
            "1. Faz APENAS UMA pergunta estruturada por turno enquanto faltarem requisitos funcionais críticos: "
            "define `status='needs_info'`, `intent_spec=null` e PREENCHE `question`.\n"
            "2. NUNCA faças perguntas técnicas sobre bibliotecas Python, comandos CLI exatos, flags, escolha "
            "entre CLI vs Agente ou tipos de nós internos (`yt-dlp`, `Playwright`, `openpyxl`). Decide isso autonomamente.\n"
            "3. NÃO repitas perguntas nem peças dados já presentes na descrição ou no histórico.\n"
            "4. Se o utilizador responder 'não sei' ou 'escolhe tu', decide autonomamente com um valor seguro e avança.\n"
            "5. Quando tiveres informação funcional suficiente, define `status='ready'`, `question=null` e preenche `intent_spec`."
        )
        user_prompt = json.dumps(
            {
                "workflow_name": name,
                "user_objective": objective,
                "previous_qa_history": history,
                "repo_context": repo_ctx,
                "available_capabilities": [
                    {"type_id": n.get("type_id"), "name": n.get("name")}
                    for n in library
                ],
            },
            ensure_ascii=False,
        )
        result = await self._run_structured(
            operation="workflow_ai_interview",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=INTERVIEW_SCHEMA,
            timeout_seconds=45.0,
            max_output_tokens=1200,
            cancellation_check=cancellation_check,
        )
        if result.get("status") == "needs_info" and not _has_valid_question(result.get("question")):
            repair_schema = _build_interview_strict_variant(need_question=True)
            result = await self._run_structured(
                operation="workflow_ai_interview",
                system_prompt=system_prompt,
                user_prompt=(
                    f"{user_prompt}\n\n"
                    "CORREÇÃO OBRIGATÓRIA: devolveste `status='needs_info'` sem um objeto `question` válido. "
                    "Formula agora UMA pergunta clara em português e preenche todos os campos obrigatórios de `question`."
                ),
                schema=repair_schema,
                timeout_seconds=45.0,
                max_output_tokens=900,
                cancellation_check=cancellation_check,
            )
        elif result.get("status") == "ready" and not isinstance(result.get("intent_spec"), dict):
            repair_schema = _build_interview_strict_variant(need_question=False)
            result = await self._run_structured(
                operation="workflow_ai_interview",
                system_prompt=system_prompt,
                user_prompt=(
                    f"{user_prompt}\n\n"
                    "CORREÇÃO OBRIGATÓRIA: devolveste `status='ready'` sem `intent_spec`. "
                    "Preenche agora todo o objeto `intent_spec`."
                ),
                schema=repair_schema,
                timeout_seconds=45.0,
                max_output_tokens=900,
                cancellation_check=cancellation_check,
            )
        if result.get("status") == "needs_info" and not _has_valid_question(result.get("question")):
            raise RuntimeError(
                "O modelo AI devolveu `status='needs_info'` sem uma pergunta estruturada válida."
            )
        if result.get("status") == "ready" and not isinstance(result.get("intent_spec"), dict):
            raise RuntimeError(
                "O modelo AI devolveu `status='ready'` sem `intent_spec`."
            )
        return result

    async def _ai_interview_first_question(
        self,
        params: dict[str, Any],
        name: str,
        objective: str,
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        known_reqs = params.get("known_requirements") or {}
        system_prompt = (
            "És o JARVIS OS. Devolve `status='needs_info'` com UMA única pergunta curta em português (`question.prompt`) "
            "sobre o dado indispensável em falta (ex: caminho do ficheiro ou pasta de destino). "
            "Para texto livre usa `field_type='text'` e `options=null`. "
            "Em `remaining_slots` coloca até 2 chaves curtas (ex: [\"output_folder\"]). "
            "NUNCA perguntes sobre ferramentas técnicas, bibliotecas, Python, CLI ou Agentes (decide em `technical_summary`, máx 10 palavras)."
        )
        user_payload: dict[str, Any] = {
            "nome": name,
            "objetivo": objective,
        }
        if known_reqs:
            user_payload["ja_conhecido"] = known_reqs
        user_prompt = json.dumps(user_payload, ensure_ascii=False, separators=(",", ":"))

        result = await self._run_structured(
            operation="workflow_ai_interview_first_question",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=INTERVIEW_FIRST_QUESTION_SCHEMA,
            timeout_seconds=35.0,
            max_output_tokens=450,
            skip_harness_rules=True,
            max_attempts=2,
            return_telemetry=True,
            cancellation_check=cancellation_check,
        )
        if result.get("status") == "needs_info" and not _has_valid_question(result.get("question")):
            # Fast single repair attempt only when malformed
            result = await self._run_structured(
                operation="workflow_ai_interview_first_question",
                system_prompt=system_prompt,
                user_prompt=f"{user_prompt}\nCORREÇÃO: preenche `question` válido em português.",
                schema=_build_interview_strict_variant(
                    need_question=True, base_schema=INTERVIEW_FIRST_QUESTION_SCHEMA
                ),
                timeout_seconds=25.0,
                max_output_tokens=200,
                skip_harness_rules=True,
                max_attempts=1,
                return_telemetry=True,
                cancellation_check=cancellation_check,
            )

        q = _normalize_fast_question_dict(result.get("question"))
        if isinstance(q, dict) and _is_technical_question_text(q):
            result["question"] = None
            result["technical_summary"] = (
                f"{result.get('technical_summary', '')} Decisão técnica autónoma aplicada."
            ).strip()
            result["status"] = "ready" if not result.get("remaining_slots") else "needs_info"
        else:
            result["question"] = q
            if _has_valid_question(q):
                result["status"] = "needs_info"
        return result

    async def _ai_interview_background_enrich(
        self,
        params: dict[str, Any],
        name: str,
        objective: str,
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        known_reqs = params.get("known_requirements") or {}
        remaining_slots = params.get("remaining_slots") or []
        already_ids = params.get("already_asked_ids") or []
        already_prompts = params.get("already_asked_prompts") or []

        system_prompt = (
            "És o planeador secundário compacto do JARVIS OS.\n"
            "Sem repetir `already_asked`, devolve no máx 2 `queued_questions` curtas para `remaining_slots` "
            "(NUNCA perguntas técnicas CLI/bibliotecas) e no máx 2 `technical_decisions` curtas (<=10 palavras)."
        )
        user_prompt = json.dumps(
            {
                "nome": name,
                "objetivo": objective,
                "known_requirements": known_reqs,
                "remaining_slots": remaining_slots,
                "already_asked_ids": already_ids,
                "already_asked_prompts": already_prompts,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        result = await self._run_structured(
            operation="workflow_ai_interview_background_enrich",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=INTERVIEW_BACKGROUND_ENRICH_SCHEMA,
            timeout_seconds=30.0,
            max_output_tokens=400,
            skip_harness_rules=True,
            max_attempts=1,
            return_telemetry=True,
            cancellation_check=cancellation_check,
        )
        already_id_set = {str(x).strip().lower() for x in already_ids}
        already_prompt_set = {_norm_question_key(x) for x in already_prompts}
        cleaned: list[dict[str, Any]] = []
        raw_decisions = list(result.get("technical_decisions") or [])
        for cand in result.get("queued_questions") or []:
            c = _normalize_fast_question_dict(cand)
            if not _has_valid_question(c):
                continue
            assert isinstance(c, dict)
            cid = str(c.get("id") or "").strip().lower()
            cprompt = _norm_question_key(c.get("prompt"))
            if _is_technical_question_text(c):
                raw_decisions.append(
                    {
                        "topic": str(c.get("slot_key") or cid or "tech"),
                        "decision": f"Decisão técnica autónoma do JARVIS para `{c.get('slot_key') or cid}`.",
                        "rationale": "Resolvido autonomamente em background.",
                    }
                )
            elif cid not in already_id_set and cprompt not in already_prompt_set:
                cleaned.append(c)
        result["queued_questions"] = cleaned[:2]
        result["technical_decisions"] = raw_decisions
        result.setdefault("intent_spec", None)
        return result

    async def _ai_interview_delta_compact(
        self,
        params: dict[str, Any],
        name: str,
        objective: str,
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        already_ids = {str(x).strip().lower() for x in (params.get("already_asked_ids") or [])}
        already_prompts = {_norm_question_key(x) for x in (params.get("already_asked_prompts") or [])}

        system_prompt = (
            "Interpretador incremental rápido do JARVIS OS. Analisa APENAS o delta da resposta.\n"
            "1) Extrai sempre o valor ou novo objetivo curto em `extracted_value` (máx 8 palavras) e `updated_slot_key`.\n"
            "2) NUNCA repitas perguntas em `already_asked_ids`/`already_asked_prompts`, salvo contradição (`resolution_status='contradiction'`).\n"
            "3) NUNCA faças perguntas técnicas (CLI, bibliotecas) — usa `tech_decision` (máx 10 palavras ou null).\n"
            "4) Só define `question` curta se faltar algo crítico; senão usa `resolution_status='ready'` e `question=null`."
        )
        user_prompt = json.dumps(
            {
                "active_q": params.get("active_question"),
                "answer": params.get("user_answer"),
                "related_reqs": params.get("known_requirements") or {},
                "already_asked_ids": list(already_ids),
                "already_asked_prompts": params.get("already_asked_prompts") or [],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        result = await self._run_structured(
            operation="workflow_ai_interview_delta_compact",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=INTERVIEW_DELTA_COMPACT_SCHEMA,
            timeout_seconds=25.0,
            max_output_tokens=450,
            skip_harness_rules=True,
            max_attempts=2,
            return_telemetry=True,
            cancellation_check=cancellation_check,
        )
        telemetry = result.get("_telemetry")
        res_status = result.get("resolution_status") or "answered"
        q = _normalize_fast_question_dict(result.get("question"))
        td = result.get("tech_decision")

        # Normalize compact shape into Rust's `apply_incremental_llm_response` contract
        out: dict[str, Any] = {
            "resolution_status": res_status,
            "status": "ready" if (res_status == "ready" or q is None) else "needs_info",
            "question": q,
            "extracted_value": result.get("extracted_value"),
            "updated_slot_key": result.get("updated_slot_key"),
            "technical_decisions": (
                [{"topic": "delta_tech", "decision": td, "rationale": "Decisão autónoma incremental."}]
                if isinstance(td, str) and td.strip()
                else []
            ),
            "intent_spec": None,
        }
        if telemetry is not None:
            out["_telemetry"] = telemetry

        if out["status"] == "needs_info" and _has_valid_question(q):
            qid_low = str(q.get("id") or "").strip().lower()
            qprompt_norm = _norm_question_key(q.get("prompt"))
            is_contra = res_status == "contradiction"
            if _is_technical_question_text(q) or (
                not is_contra and (qid_low in already_ids or qprompt_norm in already_prompts)
            ):
                out["question"] = None
                out["status"] = "ready"
                out["resolution_status"] = "ready"
        return out

    async def _ai_interview_plan(
        self,
        params: dict[str, Any],
        name: str,
        objective: str,
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        known_reqs = params.get("known_requirements") or {}
        tech_decisions = params.get("technical_decisions") or []
        library = params.get("node_library") or []

        system_prompt = (
            "És o arquiteto de automações do JARVIS OS. Planeia TODO o esclarecimento inicial numa única chamada rápida.\n"
            "CLASSIFICAÇÃO RIGOROSA DE INFORMAÇÃO:\n"
            "- Categoria A (Funcional): O que o utilizador quer alcançar, frequência ou destino do resultado.\n"
            "- Categoria B (Técnica — DECISÃO AUTÓNOMA DO JARVIS): NUNCA perguntes ao utilizador sobre ferramentas "
            "(CLI vs Agente, yt-dlp, Playwright, ffmpeg, openpyxl, pandas), comandos exatos, flags ou tipos de nó. "
            "Regista essas escolhas diretamente em `technical_decisions`.\n"
            "- Categoria C (Indispensável): Apenas dados externos que só o utilizador conhece (ex: caminho exato de um ficheiro local "
            "ou URL específico) se não estiverem já em `known_requirements`.\n"
            "REGRAS DE RESPOSTA:\n"
            "1. Faz NO MÁXIMO 3 perguntas essenciais (zero se o pedido já for claro). Coloca a primeira em `question` e as restantes em `queued_questions`, "
            "todas com `slot_key` único, `safe_default` sempre que possível, e opções clicáveis quando aplicável.\n"
            "2. Inclui um `intent_spec` inicial quando `status='ready'` (nesse caso `question=null` e `queued_questions=[]`).\n"
            "3. Quando `status='needs_info'`, `question` é obrigatório e `intent_spec=null`."
        )
        user_prompt = json.dumps(
            {
                "mode": "plan",
                "workflow_name": name,
                "objective": objective,
                "known_requirements": known_reqs,
                "already_decided_technically": tech_decisions,
                "capabilities": [
                    {"type_id": n.get("type_id"), "name": n.get("name"), "category": n.get("category")}
                    for n in library
                ],
            },
            ensure_ascii=False,
        )
        result = await self._run_structured(
            operation="workflow_ai_interview_plan",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=INTERVIEW_PLAN_SCHEMA,
            timeout_seconds=45.0,
            max_output_tokens=1400,
            cancellation_check=cancellation_check,
        )
        if result.get("status") == "needs_info" and not _has_valid_question(result.get("question")):
            repair_schema = _build_interview_strict_variant(
                need_question=True, base_schema=INTERVIEW_PLAN_SCHEMA
            )
            result = await self._run_structured(
                operation="workflow_ai_interview_plan",
                system_prompt=system_prompt,
                user_prompt=f"{user_prompt}\n\nCORREÇÃO: `status='needs_info'` exige `question` preenchido.",
                schema=repair_schema,
                timeout_seconds=35.0,
                max_output_tokens=1000,
                cancellation_check=cancellation_check,
            )
        elif result.get("status") == "ready" and not isinstance(result.get("intent_spec"), dict):
            repair_schema = _build_interview_strict_variant(
                need_question=False, base_schema=INTERVIEW_PLAN_SCHEMA
            )
            result = await self._run_structured(
                operation="workflow_ai_interview_plan",
                system_prompt=system_prompt,
                user_prompt=f"{user_prompt}\n\nCORREÇÃO: `status='ready'` exige `intent_spec` preenchido.",
                schema=repair_schema,
                timeout_seconds=35.0,
                max_output_tokens=1000,
                cancellation_check=cancellation_check,
            )

        # Defense-in-depth filter against technical questions before returning to Rust
        cleaned_queue: list[dict[str, Any]] = []
        raw_decisions = list(result.get("technical_decisions") or [])
        for cand in [result.get("question"), *(result.get("queued_questions") or [])]:
            if not _has_valid_question(cand):
                continue
            cand_dict = dict(cand)
            if cand_dict.get("field_type") != "boolean" and cand_dict.get("safe_default") is False:
                cand_dict["safe_default"] = None
            if _is_technical_question_text(cand_dict):
                raw_decisions.append(
                    {
                        "topic": str(cand_dict.get("slot_key") or cand_dict.get("id") or "tech_choice"),
                        "decision": f"Decisão técnica autónoma do JARVIS para `{cand_dict.get('slot_key') or cand_dict.get('id')}`.",
                        "rationale": "Questão técnica convertida autonomamente sem envolver o utilizador.",
                    }
                )
            else:
                cleaned_queue.append(cand_dict)

        result["technical_decisions"] = raw_decisions
        if cleaned_queue:
            result["question"] = cleaned_queue[0]
            result["queued_questions"] = cleaned_queue[1:3]
            result["status"] = "needs_info"
        else:
            result["question"] = None
            result["queued_questions"] = []
            result["status"] = "ready"
            if not isinstance(result.get("intent_spec"), dict):
                result["intent_spec"] = {
                    "trigger_kind": "manual",
                    "trigger_summary": f"Execução para {name or 'Workflow'}",
                    "steps": [objective or name or "Executar automação"],
                    "agents": [],
                    "approvals_needed": False,
                    "output_targets": ["notificação"],
                    "constraints": [td["decision"] for td in raw_decisions if isinstance(td, dict) and td.get("decision")],
                }
        return result

    async def _ai_interview_incremental(
        self,
        params: dict[str, Any],
        name: str,
        objective: str,
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        already_ids = {str(x).strip().lower() for x in (params.get("already_asked_ids") or [])}
        already_prompts = {_norm_question_key(x) for x in (params.get("already_asked_prompts") or [])}

        system_prompt = (
            "És o interpretador incremental de respostas do JARVIS OS. Atualiza APENAS o delta da última resposta.\n"
            "REGRAS ESTRITAS:\n"
            "1. NUNCA repitas nenhuma pergunta em `already_asked_ids` ou `already_asked_prompts`, exceto em caso "
            "de contradição explícita (`resolution_status='contradiction'`).\n"
            "2. NUNCA faças perguntas técnicas (CLI vs Agente, comandos, flags, bibliotecas). Resolve isso em `technical_decisions`.\n"
            "3. Se a resposta resolver ou delegar o último ponto em falta, devolve `status='ready'`, `resolution_status='ready'`, "
            "`question=null` e preenche `intent_spec`.\n"
            "4. Sê extremamente conciso."
        )
        user_prompt = json.dumps(
            {
                "mode": "incremental_step",
                "workflow_name": name,
                "objective": objective,
                "active_question": params.get("active_question"),
                "user_answer": params.get("user_answer"),
                "reason": params.get("reason"),
                "known_requirements": params.get("known_requirements") or {},
                "technical_decisions": params.get("technical_decisions") or [],
                "already_asked_ids": list(already_ids),
                "already_asked_prompts": params.get("already_asked_prompts") or [],
                "pending_questions": params.get("pending_questions") or [],
            },
            ensure_ascii=False,
        )
        result = await self._run_structured(
            operation="workflow_ai_interview_incremental",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=INTERVIEW_INCREMENTAL_SCHEMA,
            timeout_seconds=30.0,
            max_output_tokens=900,
            cancellation_check=cancellation_check,
        )
        q = result.get("question")
        if result.get("status") == "needs_info" and _has_valid_question(q):
            q_id_low = str(q.get("id") or "").strip().lower()
            q_prompt_norm = _norm_question_key(q.get("prompt"))
            is_contradiction = result.get("resolution_status") == "contradiction"
            if _is_technical_question_text(q) or (
                not is_contradiction and (q_id_low in already_ids or q_prompt_norm in already_prompts)
            ):
                result["question"] = None
                result["status"] = "ready"
                result["resolution_status"] = "ready"
                if not isinstance(result.get("intent_spec"), dict):
                    result["intent_spec"] = {
                        "trigger_kind": "manual",
                        "trigger_summary": f"Execução para {name or 'Workflow'}",
                        "steps": [objective or name or "Executar automação"],
                        "agents": [],
                        "approvals_needed": False,
                        "output_targets": ["notificação"],
                        "constraints": [],
                    }
        return result

    @staticmethod
    def _compact_node_library(library: Any) -> list[dict[str, Any]]:
        if not isinstance(library, list):
            return []
        compacted: list[dict[str, Any]] = []
        for entry in library:
            if not isinstance(entry, Mapping):
                continue
            tid = str(entry.get("type_id") or "")
            item: dict[str, Any] = {"type_id": tid}
            ports = entry.get("output_ports")
            if isinstance(ports, list) and ports and ports != ["out"]:
                item["output_ports"] = ports
            req = entry.get("required_params")
            if isinstance(req, list) and req:
                item["required_params"] = req
            pkeys = entry.get("param_keys")
            if isinstance(pkeys, list) and pkeys:
                item["param_keys"] = pkeys
            p_opts = entry.get("param_options")
            if isinstance(p_opts, Mapping) and p_opts:
                item["param_options"] = dict(p_opts)
            desc = " ".join(str(entry.get("description") or "").split())
            if desc:
                item["desc"] = desc if tid.startswith("custom.") else desc[:95]
            compacted.append(item)
        return compacted

    @staticmethod
    def _compact_generation_spec(spec: Any, history: Any) -> tuple[Any, list[Any]]:
        if not isinstance(spec, Mapping):
            return spec, list(history or [])
        compact_spec = dict(spec)
        # Drop verbose raw constraints when structured requirements already carry identical key=value entries.
        reqs = compact_spec.get("requirements")
        if isinstance(reqs, Mapping) and reqs:
            if isinstance(compact_spec.get("constraints"), list):
                compact_spec["constraints"] = [
                    c for c in compact_spec["constraints"] if isinstance(c, str) and "=" not in c
                ]
            return compact_spec, []
        return compact_spec, list(history or [])

    async def _run_dag_structured_with_repair(
        self,
        *,
        operation: str,
        definition_key: str,
        system_prompt: str,
        payload: dict[str, Any],
        schema: dict[str, Any],
        timeout_seconds: float,
        max_output_tokens: int,
        repo_context: Mapping[str, Any] | None,
        cancellation_check: Callable[[], bool] | None = None,
        event_callback: Callable[[str, Mapping[str, Any], str], None] | None = None,
    ) -> dict[str, Any]:
        """Execute structured DAG generation/modification with one bounded structural auto-repair pass."""
        user_prompt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        res = await self._run_structured(
            operation=operation,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            timeout_seconds=timeout_seconds,
            max_output_tokens=max_output_tokens,
            skip_harness_rules=True,
            max_attempts=2,
            return_telemetry=True,
            cancellation_check=cancellation_check,
            event_callback=event_callback,
        )
        if cancellation_check is not None and cancellation_check():
            raise asyncio.CancelledError(f"{operation} cancelled after inference.")
        t_norm0 = time.perf_counter()
        raw_def = res.get(definition_key)
        if isinstance(raw_def, dict):
            res[definition_key] = _normalize_definition_dict(raw_def)
        norm_ms = round((time.perf_counter() - t_norm0) * 1000.0, 2)
        if isinstance(res.get("_telemetry"), dict):
            res["_telemetry"]["normalization_duration_ms"] = norm_ms

        structural_errors = _detect_structural_dag_errors(
            res.get(definition_key),
            repo_context=repo_context,
        )
        if not structural_errors:
            return res

        if cancellation_check is not None and cancellation_check():
            raise asyncio.CancelledError(f"{operation} cancelled before structural repair.")

        repair_payload = dict(payload)
        repair_payload["previous_definition"] = res.get(definition_key)
        repair_payload["validation_feedback"] = structural_errors
        repair_prompt = json.dumps(repair_payload, ensure_ascii=False, separators=(",", ":"))

        repaired = await self._run_structured(
            operation=f"{operation}_repair",
            system_prompt=system_prompt,
            user_prompt=repair_prompt,
            schema=schema,
            timeout_seconds=timeout_seconds,
            max_output_tokens=max_output_tokens,
            skip_harness_rules=True,
            max_attempts=2,
            return_telemetry=True,
            cancellation_check=cancellation_check,
            event_callback=event_callback,
        )
        if cancellation_check is not None and cancellation_check():
            raise asyncio.CancelledError(f"{operation} cancelled after structural repair.")
        t_rep_norm0 = time.perf_counter()
        rep_def = repaired.get(definition_key)
        if isinstance(rep_def, dict):
            repaired[definition_key] = _normalize_definition_dict(rep_def)
        if isinstance(repaired.get("_telemetry"), dict):
            repaired["_telemetry"]["normalization_duration_ms"] = round(
                (time.perf_counter() - t_rep_norm0) * 1000.0,
                2,
            )
            repaired["_telemetry"]["structural_repair_applied"] = True

        repaired_errors = _detect_structural_dag_errors(
            repaired.get(definition_key),
            repo_context=repo_context,
        )
        if not repaired_errors or len(repaired_errors) <= len(structural_errors):
            return repaired
        return res

    async def ai_generate(
        self,
        params: dict[str, Any],
        *,
        cancellation_check: Callable[[], bool] | None = None,
        progress_callback: Callable[[str, str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        if cancellation_check is not None and cancellation_check():
            raise asyncio.CancelledError("Workflow generation cancelled before inference.")
        system_prompt = (
            "És o gerador determinístico de grafos DAG do JARVIS OS Workflow Engine.\n"
            "Usa ESTRITAMENTE `type_id`, `output_ports` (omisso=`out`; `target_port` é sempre `in`), `param_keys` e `param_options` da `node_library`.\n"
            "REGRAS:\n"
            "1. Grafos são DAGs ESTRITAMENTE ACÍCLICOS (ZERO ciclos e ZERO ligações de retorno/back-edges). Triggers (`trigger.*`) SÓ iniciam o grafo e NUNCA aceitam ligações de entrada (`trigger.schedule` usa `schedule_mode='cron'` e `cron_expr`).\n"
            "2. Repetições/correções iterativas modelam-se em sequência finita no DAG (`execução -> análise -> logic.if_else -> [true: patch -> re-verificação -> saída; false: saída]`) e com `retry_max` no nó — NUNCA com back-edges nem ligando para um `trigger.*`.\n"
            "3. Condições usam `logic.if_else` (`true`/`false`); nunca dupliques o mesmo `if_else`. Paralelismo converge em `logic.merge`. `approval.gate` (`approved`, opcional `rejected`) para alterações sensíveis/escrita.\n"
            "4. Nunca inventes `node_type` nem `param_keys` (em `integration.filesystem` só existem operações locais no projeto; Excel/caminhos externos e CLI usam `agent.devon`/`agent.clara`; nunca coloques `command` em `integration.http_request`).\n"
            "5. Se `repo_context.obsidian_vault_read_only == true`, o Vault externo está em modo só de leitura: NUNCA uses `integration.obsidian` com `create_note`/`append`; usa apenas `search`/`read` e grava via `integration.filesystem` (`write`) ou `output.report`.\n"
            "6. Preenche apenas `config_entries` necessários (`value_is_json=false` para texto/números/booleanos/`{{...}}`; `true` apenas para objetos/arrays JSON válidos). Omite entradas opcionais nulas.\n"
            "7. Máxima concisão: `summary` <=15 palavras, `description=\"\"`, `label` <=4 palavras, `timeout_secs=null`, `retry_max=0`, `retry_backoff_ms=0`, `condition_label=null` salvo exigido.\n"
            "8. Responde em JSON estrito MINIFICADO numa única linha sem espaços ou quebras de linha extra."
        )
        compact_spec, compact_history = self._compact_generation_spec(
            params.get("spec"), params.get("history")
        )
        repo_context = params.get("repo_context") or {}
        payload: dict[str, Any] = {
            "name": params.get("name"),
            "objective": params.get("objective"),
            "spec": compact_spec,
            "node_library": self._compact_node_library(params.get("node_library") or []),
            "repo_context": repo_context,
        }
        if compact_history:
            payload["history"] = compact_history

        node_counter = _StreamingNodeArrayCounter()
        progress_state: dict[str, Any] = {
            "started_emitted": False,
            "first_byte_emitted": False,
            "nodes_detected": 0,
        }

        def _on_provider_event(event: str, meta: Mapping[str, Any], _status: str) -> None:
            if progress_callback is None or (cancellation_check is not None and cancellation_check()):
                return
            if event == "http_request_started" and not progress_state["started_emitted"]:
                progress_state["started_emitted"] = True
                progress_callback(
                    "ai_inference",
                    "A aguardar resposta do modelo local...",
                    {"quantifiable": False, "chunks": 0, "content_chars": 0, "nodes_detected": 0},
                )
            elif event == "first_response_byte" and not progress_state["first_byte_emitted"]:
                progress_state["first_byte_emitted"] = True
                progress_callback(
                    "ai_inference",
                    "Modelo a gerar a estrutura do workflow...",
                    {"quantifiable": False, "chunks": 1, "content_chars": 0, "nodes_detected": 0},
                )
            elif event == "stream_progress":
                delta = str(meta.get("delta") or "")
                detected = node_counter.feed(delta)
                if detected > progress_state["nodes_detected"]:
                    progress_state["nodes_detected"] = detected
                    progress_callback(
                        "ai_inference",
                        f"Modelo a gerar definição do workflow ({detected} nó(s) concluído(s))...",
                        {
                            "quantifiable": False,
                            "chunks": int(meta.get("chunks") or 0),
                            "content_chars": int(meta.get("content_chars") or 0),
                            "nodes_detected": detected,
                        },
                    )

        return await self._run_dag_structured_with_repair(
            operation="workflow_ai_generate",
            definition_key="definition",
            system_prompt=system_prompt,
            payload=payload,
            schema=GENERATE_DAG_SCHEMA,
            timeout_seconds=75.0,
            max_output_tokens=2048,
            repo_context=repo_context if isinstance(repo_context, Mapping) else None,
            cancellation_check=cancellation_check,
            event_callback=_on_provider_event if progress_callback is not None else None,
        )

    async def ai_modify(
        self,
        params: dict[str, Any],
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        system_prompt = (
            "És o editor de Workflows por linguagem natural do JARVIS OS (grafos DAG acíclicos).\n"
            "Recebes a definição atual (`nodes`, `edges`) e o pedido de modificação do utilizador.\n"
            "REGRAS OBRIGATÓRIAS DE TOPOLOGIA DAG & POLÍTICA:\n"
            "1. Grafos são DAGs ESTRITAMENTE ACÍCLICOS: NUNCA cries ciclos nem ligações de retorno (back-edges como A->B->C->A).\n"
            "2. Nós `trigger.*` NUNCA aceitam ligações de entrada (`source -> trigger` é proibido) e nunca devem ser adicionados como destino de repetição.\n"
            "3. Para pedidos iterativos (ex.: 'correr runs, analisar falhas, aplicar patches, repetir'), desenrola num DAG finito (ex.: missão/execução -> análise `agent.devon` -> `logic.if_else` -> [true: patch/re-execução finita -> notificação; false: notificação]) e/ou ajusta `retry_max` nos nós.\n"
            "4. Se `repo_context.obsidian_vault_read_only == true`, NUNCA uses `integration.obsidian` com `operation='create_note'` ou `'append'`; usa apenas `search`/`read` no Obsidian e `integration.filesystem` (`write`) ou `output.report` para gravação.\n"
            "5. Se `validation_feedback` e `previous_proposed_definition`/`previous_definition` estiverem presentes, corrige TODOS os erros listados preservando a intenção do utilizador.\n"
            "6. Preserva os `node_key` dos nós inalterados para comparação visual (diff). Usa estritamente `node_type`, `param_keys`, `param_options` e portas da `node_library`, codificando parâmetros em `config_entries` (`[{key, value, value_is_json}]`, `value_is_json=false` para strings/`{{...}}`).\n"
            "7. Responde em JSON estrito MINIFICADO numa única linha sem espaços ou quebras de linha extra."
        )
        repo_context = params.get("repo_context") or {}
        payload: dict[str, Any] = {
            "workflow_name": params.get("workflow_name"),
            "workflow_description": params.get("workflow_description"),
            "user_instruction": params.get("instruction"),
            "current_definition": params.get("current_definition"),
            "node_library": self._compact_node_library(params.get("node_library") or []),
            "repo_context": repo_context,
        }
        if params.get("validation_feedback"):
            payload["validation_feedback"] = params.get("validation_feedback")
        if params.get("previous_proposed_definition") is not None:
            payload["previous_proposed_definition"] = params.get("previous_proposed_definition")
        return await self._run_dag_structured_with_repair(
            operation="workflow_ai_modify",
            definition_key="proposed_definition",
            system_prompt=system_prompt,
            payload=payload,
            schema=MODIFY_WORKFLOW_SCHEMA,
            timeout_seconds=75.0,
            max_output_tokens=2048,
            repo_context=repo_context if isinstance(repo_context, Mapping) else None,
            cancellation_check=cancellation_check,
        )

    async def ai_propose_node(
        self,
        params: dict[str, Any],
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        allowed = tuple(params.get("allowed_primitives") or ())
        system_prompt = (
            "És o guardião anti-redundância da Biblioteca de Nós do JARVIS OS.\n"
            "Antes de propor um novo nó:\n"
            "1. Consulta `similar_candidates` e `node_library`.\n"
            "2. Se um nó existente já fizer o trabalho diretamente -> `decision='reuse_existing'`, `matched_type_id=<type_id>`, `proposed_node=null`.\n"
            "3. Se um nó existente apenas precisar de parametrização -> `decision='configure_existing'`, `matched_type_id=<type_id>`, `configuration_hint` preenchido, `proposed_node=null`.\n"
            "4. Só se existir uma capacidade composta genuinamente nova -> `decision='propose_new'` definindo `proposed_node` "
            "(com `is_builtin=false`) composto exclusivamente por primitivas em `allowed_primitives` (sem código arbitrário), "
            "codificando a configuração de cada passo em `config_template_entries` (`[{key, value, value_is_json}]`)."
        )
        user_prompt = json.dumps(
            {
                "requested_capability": params.get("capability_description"),
                "similar_candidates": params.get("similar_candidates") or [],
                "node_library": params.get("node_library") or [],
                "allowed_primitives": allowed,
            },
            ensure_ascii=False,
        )
        res = await self._run_structured(
            operation="workflow_ai_propose_node",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=PROPOSE_NODE_SCHEMA,
            timeout_seconds=55.0,
            cancellation_check=cancellation_check,
        )
        raw_prop = res.get("proposed_node")
        if isinstance(raw_prop, dict):
            res["proposed_node"] = _normalize_proposed_node_dict(raw_prop)
        if res.get("decision") == "propose_new":
            prop = res.get("proposed_node")
            if not isinstance(prop, dict):
                raise RuntimeError("Proposta rejeitada: `decision='propose_new'` requer `proposed_node`.")
            pipeline = prop.get("primitive_pipeline") or []
            for step in pipeline:
                if allowed and step.get("primitive_type") not in allowed:
                    raise RuntimeError(
                        f"Proposta rejeitada: primitiva não permitida `{step.get('primitive_type')}`"
                    )
        return res

    async def execute_agent_step(
        self,
        params: dict[str, Any],
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        requested_id = str(params.get("agent_id") or "auto").strip().lower()
        task_kind = str(params.get("task_kind") or "CODING").strip().upper()
        if requested_id == "auto":
            profile = self._agent_profiles.resolve(task_kind, {})
        else:
            profile = self._agent_profiles.get(requested_id)

        prompt = str(params.get("prompt") or "").strip()
        upstream = params.get("upstream") or {}
        output_format_raw = str(params.get("output_format") or "json").strip().lower()
        out_fmt = OutputFormat.JSON if output_format_raw == "json" else OutputFormat.TEXT

        system_prompt = (
            f"És o agente `{profile.id}` ({profile.role}) do JARVIS OS.\n"
            f"Missão do perfil: {profile.system_prompt}\n"
            "Responde com rigor técnico baseando-te estritamente nos dados de entrada fornecidos. Nunca inventes resultados."
        )
        user_prompt = (
            f"Objetivo da etapa:\n{prompt}\n\n"
            f"Dados recebidos dos nós anteriores (JSON):\n{json.dumps(upstream, ensure_ascii=False)}"
        )

        try:
            res = await self._model_service.execute_local(
                operation="workflow_agent_step",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                output_format=out_fmt,
                temperature=0.1 if out_fmt == OutputFormat.TEXT else 0.0,
                max_output_tokens=2048,
                timeout_seconds=90.0,
                thinking=False,
                allow_recovery=True,
                max_attempts=2,
                stop_on_no_progress=True,
                readiness_timeout=90.0,
                extra_metadata={
                    "consumer": "workflow_agent",
                    "agent_id": profile.id,
                    "task_kind": task_kind,
                },
                cancellation_check=cancellation_check,
            )
        except Exception as exc:
            raise RuntimeError(f"Agente `{profile.id}` falhou: {exc}") from exc

        return {
            "agent_id": profile.id,
            "agent_role": profile.role,
            "model": res.model,
            "provider": res.provider,
            "raw_text": res.raw_text,
            "data": res.structured_output if res.structured_output is not None else res.raw_text,
        }

    def _build_ssrf_http_transport(
        self,
        *,
        host: str,
        port: int,
        pinned_ips: tuple[str, ...],
    ) -> _PinnedIpAsyncTransport:
        return _PinnedIpAsyncTransport(
            expected_host=host,
            expected_port=port,
            pinned_ips=pinned_ips,
        )

    async def execute_ssrf_safe_http(self, params: dict[str, Any]) -> dict[str, Any]:
        """Executes external HTTP(S) call using validated pinned IPs, `trust_env=False`,
        redirects disabled, and bounded streaming response reading.
        """
        raw_url = str(params.get("url") or "").strip()
        method = str(params.get("method") or "GET").strip().upper()
        if method not in {"GET", "POST"}:
            raise ValueError(f"HTTP method not supported: {method}")

        host, port, literal_ip = _verify_url_syntax(raw_url)
        pinned_ips = _resolve_and_validate_pinned_ips(
            host,
            port,
            params.get("pinned_ips"),
            literal_ip,
        )

        raw_headers = params.get("headers") if isinstance(params.get("headers"), dict) else {}
        headers = {str(k): str(v) for k, v in raw_headers.items()}
        body = params.get("body")
        timeout_secs = min(max(float(params.get("timeout_seconds") or 20.0), 1.0), 30.0)
        normalize_github = bool(params.get("normalize_github", False))

        transport = self._build_ssrf_http_transport(
            host=host,
            port=port,
            pinned_ips=pinned_ips,
        )
        req_kwargs: dict[str, Any] = {"headers": headers}
        if method == "POST" and body is not None:
            req_kwargs["json"] = body

        async with httpx.AsyncClient(
            transport=transport,
            timeout=timeout_secs,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            async with client.stream(method, raw_url, **req_kwargs) as resp:
                status_code = resp.status_code
                encoding = resp.encoding or "utf-8"
                chunks: list[bytes] = []
                total_bytes = 0
                truncated = False
                async for chunk in resp.aiter_bytes():
                    if not chunk:
                        continue
                    remaining = MAX_HTTP_RESPONSE_BYTES - total_bytes
                    if len(chunk) > remaining:
                        if remaining > 0:
                            chunks.append(chunk[:remaining])
                            total_bytes += remaining
                        truncated = True
                        break
                    chunks.append(chunk)
                    total_bytes += len(chunk)

        content = b"".join(chunks)
        parsed_json: Any = None
        if not truncated:
            try:
                parsed_json = json.loads(content)
            except Exception:
                parsed_json = None

        if parsed_json is None:
            try:
                text_preview = content.decode(encoding, errors="replace")
            except LookupError:
                text_preview = content.decode("utf-8", errors="replace")
        else:
            text_preview = ""

        result: dict[str, Any] = {
            "status_code": status_code,
            "truncated": truncated,
            "json": parsed_json,
            "text": text_preview,
        }
        if normalize_github and isinstance(parsed_json, list):
            result["items"] = parsed_json
            result["count"] = len(parsed_json)
        elif normalize_github and isinstance(parsed_json, dict):
            result["items"] = [parsed_json]
            result["count"] = 1
        return result
