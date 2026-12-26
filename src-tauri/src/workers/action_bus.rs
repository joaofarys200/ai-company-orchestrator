//! Centralized Rust Action Bus for allowlisted, schema-validated cross-worker execution.
//!
//! Enforces strict Phase 2 runtime governance across supervised Python workers:
//! - Server-bound `caller_role` from the worker pipe (never trusted from worker params).
//! - Explicit action allowlist with strict per-action schema validation (rejects unknown fields).
//! - Loop / hop / cycle / self-call prevention (`hop_count <= 2`, `visited_roles` tracking).
//! - Blocks `WorkerPoolRole::Voice` from being an arbitrary execution target.
//! - Real async operation lifecycle (`ACCEPTED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED`,
//!   `REJECTED`, `UNAVAILABLE`, `NOT_IMPLEMENTED`) with bounded timeouts and fail-closed cleanup.
//! - Allowlisted `settings.get` / `settings.set` via [`SqliteDatabase`] and `ui.emit_event` state channel.

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::{Arc, OnceLock, Weak};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::sync::{oneshot, Mutex};
use tokio::time::timeout;
use uuid::Uuid;

use crate::permissions::gateway::PermissionGateway;
use crate::permissions::policy::is_destructive_operation;
use crate::storage::sqlite::SqliteDatabase;
use crate::workers::rpc_client::{
    ReverseRequest, RpcCallError, RpcRemoteError, WorkerEventHandler, WorkerStreamEvent,
};
use crate::workers::supervisor::{WorkerPoolRole, WorkerSupervisor};
use crate::workflows::types::{RunStatus, WorkflowDefinition, WorkflowEdgeDef, WorkflowNodeDef};
use crate::workflows::validator::validate_definition;
use crate::workflows::WorkflowEngine;

pub const MAX_ACTION_HOPS: u8 = 2;
const MAX_TRACKED_OPERATIONS: usize = 512;
const MAX_SETTINGS_VALUE_BYTES: usize = 512;
const MAX_UI_EVENT_BYTES: usize = 65_536;
const MAX_PROMPT_CHARS: usize = 32_768;

const KNOWN_WORKER_CALLERS: &[&str] = &["voice", "ai", "study", "mission", "echo"];

/// Canonical Phase 2 execution lifecycle state for Action Bus operations.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ActionState {
    Accepted,
    Running,
    WaitingApproval,
    Succeeded,
    Failed,
    Rejected,
    Unavailable,
    NotImplemented,
    Cancelled,
}

impl ActionState {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Accepted => "ACCEPTED",
            Self::Running => "RUNNING",
            Self::WaitingApproval => "WAITING_APPROVAL",
            Self::Succeeded => "SUCCEEDED",
            Self::Failed => "FAILED",
            Self::Rejected => "REJECTED",
            Self::Unavailable => "UNAVAILABLE",
            Self::NotImplemented => "NOT_IMPLEMENTED",
            Self::Cancelled => "CANCELLED",
        }
    }

    pub fn is_terminal(&self) -> bool {
        !matches!(self, Self::Accepted | Self::Running | Self::WaitingApproval)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ActionError {
    pub code: String,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub details: Option<Value>,
}

/// Typed Action Bus response envelope returned for every dispatch, status, or cancel request.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ActionResult {
    pub request_id: String,
    pub action: String,
    pub state: ActionState,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target_role: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub caller_role: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<ActionError>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub operation_id: Option<String>,
    pub timestamp: String,
    pub hop_count: u8,
    pub visited_roles: Vec<String>,
}

impl ActionResult {
    #[allow(clippy::too_many_arguments)]
    fn new(
        request_id: impl Into<String>,
        action: impl Into<String>,
        state: ActionState,
        target_role: Option<String>,
        caller_role: Option<String>,
        result: Option<Value>,
        error: Option<ActionError>,
        operation_id: Option<String>,
        hop_count: u8,
        visited_roles: Vec<String>,
    ) -> Self {
        Self {
            request_id: request_id.into(),
            action: action.into(),
            state,
            target_role,
            caller_role,
            result,
            error,
            operation_id,
            timestamp: chrono::Utc::now().to_rfc3339(),
            hop_count,
            visited_roles,
        }
    }

    fn rejected(
        request_id: impl Into<String>,
        action: impl Into<String>,
        caller_role: Option<String>,
        target_role: Option<String>,
        code: impl Into<String>,
        message: impl Into<String>,
        hop_count: u8,
        visited_roles: Vec<String>,
    ) -> Self {
        Self::new(
            request_id,
            action,
            ActionState::Rejected,
            target_role,
            caller_role,
            None,
            Some(ActionError {
                code: code.into(),
                message: message.into(),
                details: None,
            }),
            None,
            hop_count,
            visited_roles,
        )
    }

    fn unavailable(
        request_id: impl Into<String>,
        action: impl Into<String>,
        caller_role: Option<String>,
        target_role: Option<String>,
        code: impl Into<String>,
        message: impl Into<String>,
        hop_count: u8,
        visited_roles: Vec<String>,
        operation_id: Option<String>,
    ) -> Self {
        Self::new(
            request_id,
            action,
            ActionState::Unavailable,
            target_role,
            caller_role,
            None,
            Some(ActionError {
                code: code.into(),
                message: message.into(),
                details: None,
            }),
            operation_id,
            hop_count,
            visited_roles,
        )
    }
}

#[derive(Debug, Clone, Copy)]
enum ActionTarget {
    Worker(WorkerPoolRole),
    Workflow,
    Mcp,
    Memory,
    #[allow(dead_code)]
    NotImplemented {
        owner: &'static str,
        reason: &'static str,
    },
}

struct ActionSpec {
    name: &'static str,
    target: ActionTarget,
    allowed_callers: &'static [&'static str],
    allow_self_call: bool,
    async_capable: bool,
    default_timeout_ms: u64,
    max_timeout_ms: u64,
    validate: fn(&Value) -> Result<(), String>,
}

const ALLOWED_STUDY_TOOLS: &[&str] = &[
    "study_handle_directive",
    "study_list_documents",
    "study_get_document_status",
    "study_analyse_document",
    "study_explain_topic",
    "study_generate_study_document",
    "study_generate_flashcards",
    "study_generate_cornell_notes",
    "study_generate_quiz",
    "study_create_assessment",
    "study_submit_quiz_answer",
    "study_get_active_recall_prompts",
    "study_start_active_recall",
    "study_submit_active_recall_attempt",
    "study_get_daily_review_queue",
    "study_start_daily_review",
    "study_get_learning_progress",
    "study_start_session",
    "study_resume_session",
    "study_pause_session",
    "study_complete_session",
];

fn reject_unknown_keys(obj: &serde_json::Map<String, Value>, allowed: &[&str]) -> Result<(), String> {
    for key in obj.keys() {
        if !allowed.contains(&key.as_str()) {
            return Err(format!("Parâmetro não permitido '{key}'"));
        }
    }
    Ok(())
}

fn check_optional_non_empty_str(
    obj: &serde_json::Map<String, Value>,
    key: &str,
    max_len: usize,
) -> Result<Option<String>, String> {
    let Some(val) = obj.get(key) else {
        return Ok(None);
    };
    if val.is_null() {
        return Ok(None);
    }
    let Some(s) = val.as_str() else {
        return Err(format!("Parâmetro '{key}' tem de ser string"));
    };
    let trimmed = s.trim();
    if trimmed.is_empty() {
        return Err(format!("Parâmetro '{key}' não pode ser vazio"));
    }
    if trimmed.len() > max_len {
        return Err(format!(
            "Parâmetro '{key}' excede limite de {max_len} bytes"
        ));
    }
    Ok(Some(trimmed.to_string()))
}

fn check_optional_object<'a>(
    obj: &'a serde_json::Map<String, Value>,
    key: &str,
) -> Result<Option<&'a serde_json::Map<String, Value>>, String> {
    let Some(val) = obj.get(key) else {
        return Ok(None);
    };
    if val.is_null() {
        return Ok(None);
    }
    val.as_object()
        .map(Some)
        .ok_or_else(|| format!("Parâmetro '{key}' tem de ser um objeto JSON"))
}

fn validate_app_open_local(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(obj, &["target", "prompt", "app_request"])?;
    let target = check_optional_non_empty_str(obj, "target", 512)?;
    let prompt = check_optional_non_empty_str(obj, "prompt", 2048)?;
    let app_request = check_optional_object(obj, "app_request")?;
    if let Some(app_obj) = app_request {
        if app_obj.is_empty() {
            return Err("'app_request' não pode ser um objeto vazio".to_string());
        }
    }
    if target.is_none() && prompt.is_none() && app_request.is_none() {
        return Err(
            "Requer pelo menos um de 'target', 'prompt' ou 'app_request'".to_string(),
        );
    }
    Ok(())
}

fn validate_ai_orchestrate(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &[
            "prompt",
            "project_id",
            "session_id",
            "correlation_id",
            "chat_session_id",
            "study_context",
        ],
    )?;
    if check_optional_non_empty_str(obj, "prompt", MAX_PROMPT_CHARS)?.is_none() {
        return Err("'prompt' é obrigatório para ai.orchestrate".to_string());
    }
    let _ = check_optional_non_empty_str(obj, "project_id", 256)?;
    let _ = check_optional_non_empty_str(obj, "correlation_id", 128)?;
    let _ = check_optional_non_empty_str(obj, "chat_session_id", 256)?;
    let _ = check_optional_object(obj, "study_context")?;
    if let Some(sid) = obj.get("session_id") {
        if !sid.is_null() && sid.as_i64().is_none() {
            return Err("'session_id' tem de ser inteiro".to_string());
        }
    }
    Ok(())
}

fn validate_study_execute(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &["tool_name", "arguments", "chat_session_id", "require_chat_session"],
    )?;
    let Some(tool_name) = check_optional_non_empty_str(obj, "tool_name", 128)? else {
        return Err("'tool_name' é obrigatório para study.execute".to_string());
    };
    if !ALLOWED_STUDY_TOOLS.contains(&tool_name.as_str()) {
        return Err(format!("Ferramenta de estudo não permitida: '{tool_name}'"));
    }
    let _ = check_optional_object(obj, "arguments")?;
    let _ = check_optional_non_empty_str(obj, "chat_session_id", 256)?;
    if let Some(req_cs) = obj.get("require_chat_session") {
        if !req_cs.is_null() && req_cs.as_bool().is_none() {
            return Err("'require_chat_session' tem de ser booleano".to_string());
        }
    }
    Ok(())
}

fn validate_mission_query(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(obj, &["operation", "project_id", "mission_id"])?;
    let Some(op) = check_optional_non_empty_str(obj, "operation", 32)? else {
        return Err("'operation' é obrigatório para mission.query".to_string());
    };
    if !matches!(op.as_str(), "list" | "get" | "summary") {
        return Err("'operation' inválido (aceites: list, get, summary)".to_string());
    }
    let _ = check_optional_non_empty_str(obj, "project_id", 256)?;
    let mid = check_optional_non_empty_str(obj, "mission_id", 256)?;
    if op == "get" && mid.is_none() {
        return Err("'mission_id' é obrigatório quando operation='get'".to_string());
    }
    Ok(())
}

fn validate_mission_execute(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &[
            "prompt",
            "project_id",
            "title",
            "objective",
            "correlation_id",
            "session_id",
            "action",
        ],
    )?;
    if check_optional_non_empty_str(obj, "prompt", MAX_PROMPT_CHARS)?.is_none() {
        return Err("'prompt' é obrigatório para mission.execute".to_string());
    }
    let _ = check_optional_non_empty_str(obj, "project_id", 256)?;
    let _ = check_optional_non_empty_str(obj, "title", 512)?;
    let _ = check_optional_non_empty_str(obj, "objective", MAX_PROMPT_CHARS)?;
    let _ = check_optional_non_empty_str(obj, "correlation_id", 128)?;
    if let Some(sid) = obj.get("session_id") {
        if !sid.is_null() && sid.as_i64().is_none() {
            return Err("'session_id' tem de ser inteiro".to_string());
        }
    }
    if let Some(action) = check_optional_non_empty_str(obj, "action", 32)? {
        if !matches!(action.as_str(), "create" | "status") {
            return Err("'action' inválido (aceites: create, status)".to_string());
        }
    }
    Ok(())
}

fn validate_workflow_query(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(obj, &["operation", "workflow_id", "run_id", "limit"])?;
    let Some(op) = check_optional_non_empty_str(obj, "operation", 32)? else {
        return Err("'operation' é obrigatório para workflow.query".to_string());
    };
    if !matches!(op.as_str(), "list" | "get" | "run_status" | "approvals") {
        return Err("'operation' inválido (aceites: list, get, run_status, approvals)".to_string());
    }
    let wf_id = check_optional_non_empty_str(obj, "workflow_id", 256)?;
    let run_id = check_optional_non_empty_str(obj, "run_id", 256)?;
    if op == "get" && wf_id.is_none() {
        return Err("'workflow_id' é obrigatório quando operation='get'".to_string());
    }
    if op == "run_status" && run_id.is_none() {
        return Err("'run_id' é obrigatório quando operation='run_status'".to_string());
    }
    if let Some(lim) = obj.get("limit") {
        if !lim.is_null() {
            let Some(n) = lim.as_u64() else {
                return Err("'limit' tem de ser inteiro positivo".to_string());
            };
            if !(1..=100).contains(&n) {
                return Err("'limit' deve estar entre 1 e 100".to_string());
            }
        }
    }
    Ok(())
}

fn validate_workflow_create(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &["name", "title", "description", "prompt", "steps", "definition"],
    )?;
    let name = check_optional_non_empty_str(obj, "name", 256)?
        .or(check_optional_non_empty_str(obj, "title", 256)?);
    if name.is_none() {
        return Err("'name' ou 'title' não vazio é obrigatório para workflow.create".to_string());
    }
    let _ = check_optional_non_empty_str(obj, "description", MAX_PROMPT_CHARS)?;
    let _ = check_optional_non_empty_str(obj, "prompt", MAX_PROMPT_CHARS)?;
    let def_obj = check_optional_object(obj, "definition")?;
    let steps_val = obj.get("steps").filter(|v| !v.is_null());

    if def_obj.is_none() && steps_val.is_none() {
        return Err(
            "workflow.create exige 'definition' estruturada ou lista não vazia 'steps'".to_string(),
        );
    }

    if let Some(def) = def_obj {
        let Some(nodes) = def.get("nodes").and_then(Value::as_array) else {
            return Err("'definition.nodes' tem de ser uma lista JSON".to_string());
        };
        if nodes.is_empty() {
            return Err("'definition.nodes' não pode ser vazia".to_string());
        }
        if let Some(edges) = def.get("edges") {
            if !edges.is_null() && !edges.is_array() {
                return Err("'definition.edges' tem de ser uma lista JSON".to_string());
            }
        }
    }

    if let Some(steps_v) = steps_val {
        let Some(arr) = steps_v.as_array() else {
            return Err("'steps' tem de ser uma lista JSON".to_string());
        };
        if arr.is_empty() {
            return Err("'steps' não pode ser uma lista vazia".to_string());
        }
        for (idx, item) in arr.iter().enumerate() {
            let Some(step_obj) = item.as_object() else {
                return Err(format!("Elemento steps[{idx}] tem de ser um objeto JSON"));
            };
            reject_unknown_keys(
                step_obj,
                &[
                    "key",
                    "node_key",
                    "type",
                    "node_type",
                    "label",
                    "description",
                    "action",
                    "tool",
                    "params",
                    "config",
                    "depends_on",
                    "retry_max",
                    "timeout_secs",
                ],
            )?;
            let has_type = check_optional_non_empty_str(step_obj, "type", 128)?.is_some()
                || check_optional_non_empty_str(step_obj, "node_type", 128)?.is_some();
            let has_action = check_optional_non_empty_str(step_obj, "action", 128)?.is_some()
                || check_optional_non_empty_str(step_obj, "tool", 128)?.is_some();
            if !has_type && !has_action {
                return Err(format!(
                    "Passo steps[{idx}] exige 'type'/'node_type' ou 'action'/'tool'"
                ));
            }
            let _ = check_optional_non_empty_str(step_obj, "key", 128)?;
            let _ = check_optional_non_empty_str(step_obj, "node_key", 128)?;
            let _ = check_optional_non_empty_str(step_obj, "label", 256)?;
            let _ = check_optional_non_empty_str(step_obj, "description", 2048)?;
            let _ = check_optional_object(step_obj, "params")?;
            let _ = check_optional_object(step_obj, "config")?;
            if let Some(deps) = step_obj.get("depends_on").filter(|v| !v.is_null()) {
                let Some(dep_arr) = deps.as_array() else {
                    return Err(format!("steps[{idx}].depends_on tem de ser uma lista"));
                };
                for dep in dep_arr {
                    if dep.as_str().map(str::trim).filter(|s| !s.is_empty()).is_none() {
                        return Err(format!(
                            "steps[{idx}].depends_on só aceita identificadores de passo não vazios"
                        ));
                    }
                }
            }
        }
    }

    Ok(())
}

fn validate_workflow_execute(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &[
            "workflow_id",
            "run_id",
            "operation",
            "mode",
            "payload",
            "params",
            "idempotency_key",
            "allow_concurrent",
        ],
    )?;
    let op = check_optional_non_empty_str(obj, "operation", 32)?
        .unwrap_or_else(|| "start".to_string());
    if !matches!(op.as_str(), "start" | "resume" | "cancel") {
        return Err("'operation' inválido em workflow.execute (aceites: start, resume, cancel)".to_string());
    }
    let wf_id = check_optional_non_empty_str(obj, "workflow_id", 256)?;
    let run_id = check_optional_non_empty_str(obj, "run_id", 256)?;
    if op == "start" && wf_id.is_none() {
        return Err("'workflow_id' é obrigatório em workflow.execute (operation='start')".to_string());
    }
    if matches!(op.as_str(), "resume" | "cancel") && run_id.is_none() {
        return Err("'run_id' é obrigatório quando operation='resume' ou 'cancel'".to_string());
    }
    if let Some(mode) = check_optional_non_empty_str(obj, "mode", 16)? {
        if !matches!(mode.as_str(), "live" | "test") {
            return Err("'mode' inválido (aceites: live, test)".to_string());
        }
    }
    let _ = check_optional_object(obj, "payload")?;
    let _ = check_optional_object(obj, "params")?;
    let _ = check_optional_non_empty_str(obj, "idempotency_key", 128)?;
    if let Some(ac) = obj.get("allow_concurrent") {
        if !ac.is_null() && ac.as_bool().is_none() {
            return Err("'allow_concurrent' tem de ser booleano".to_string());
        }
    }
    Ok(())
}

fn validate_computer_perceive(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &["surface", "url", "expectations", "continuous", "interval_ms"],
    )?;
    if let Some(surface) = check_optional_non_empty_str(obj, "surface", 32)? {
        if !matches!(
            surface.as_str(),
            "auto" | "browser_dom" | "windows_uia" | "desktop_win32"
        ) {
            return Err("'surface' inválido em computer.perceive".to_string());
        }
    }
    let _ = check_optional_non_empty_str(obj, "url", 2048)?;
    let _ = check_optional_object(obj, "expectations")?;
    if let Some(cont) = obj.get("continuous") {
        if !cont.is_null() && cont.as_bool().is_none() {
            return Err("'continuous' tem de ser booleano".to_string());
        }
    }
    if let Some(iv) = obj.get("interval_ms") {
        if !iv.is_null() && iv.as_u64().is_none() {
            return Err("'interval_ms' tem de ser inteiro positivo".to_string());
        }
    }
    Ok(())
}

fn validate_computer_interact(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &[
            "operation",
            "method",
            "params",
            "preconditions",
            "postconditions",
            "target_id",
            "selector",
            "automation_id",
            "control_name",
            "url",
            "target",
            "text",
            "keys",
            "hotkey",
            "x",
            "y",
            "delta_x",
            "delta_y",
            "clicks",
            "button",
            "surface",
        ],
    )?;
    let Some(op) = check_optional_non_empty_str(obj, "operation", 32)? else {
        return Err("'operation' é obrigatório em computer.interact".to_string());
    };
    if !matches!(
        op.as_str(),
        "click"
            | "double_click"
            | "right_click"
            | "type"
            | "hotkey"
            | "navigate"
            | "invoke_control"
            | "focus_window"
            | "scroll"
            | "wait_for_change"
    ) {
        return Err(format!("'operation' inválido em computer.interact: '{op}'"));
    }
    if let Some(method) = check_optional_non_empty_str(obj, "method", 32)? {
        if !matches!(
            method.as_str(),
            "auto" | "browser_dom" | "windows_uia" | "desktop_win32" | "application_api"
        ) {
            return Err("'method' inválido em computer.interact".to_string());
        }
    }
    let _ = check_optional_object(obj, "params")?;
    let _ = check_optional_object(obj, "preconditions")?;
    let _ = check_optional_object(obj, "postconditions")?;
    if let Some(tid) = obj.get("target_id") {
        if !tid.is_null() {
            let Some(n) = tid.as_u64() else {
                return Err("'target_id' tem de ser um inteiro positivo".to_string());
            };
            if n == 0 || n > 40 {
                return Err("'target_id' tem de estar entre 1 e 40".to_string());
            }
        }
    }
    let _ = check_optional_non_empty_str(obj, "selector", 512)?;
    let _ = check_optional_non_empty_str(obj, "automation_id", 256)?;
    let _ = check_optional_non_empty_str(obj, "control_name", 256)?;
    let _ = check_optional_non_empty_str(obj, "url", 2048)?;
    let _ = check_optional_non_empty_str(obj, "target", 512)?;
    let _ = check_optional_non_empty_str(obj, "text", 8192)?;
    let _ = check_optional_non_empty_str(obj, "keys", 128)?;
    let _ = check_optional_non_empty_str(obj, "hotkey", 128)?;
    Ok(())
}

fn validate_computer_run_task(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(obj, &["goal", "max_steps"])?;
    let Some(goal) = check_optional_non_empty_str(obj, "goal", 8192)? else {
        return Err("'goal' é obrigatório em computer.run_task".to_string());
    };
    if goal.chars().count() > 2048 {
        return Err("Parâmetro 'goal' excede limite de 2048 caracteres".to_string());
    }
    if let Some(ms) = obj.get("max_steps") {
        if !ms.is_null() {
            let Some(n) = ms.as_u64() else {
                return Err("'max_steps' tem de ser um inteiro entre 1 e 6".to_string());
            };
            if !(1..=6).contains(&n) {
                return Err("'max_steps' tem de estar entre 1 e 6".to_string());
            }
        }
    }
    Ok(())
}

fn validate_orchestration_plan(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &[
            "goal",
            "steps",
            "proposer",
            "run_id",
            "auto_decompose",
            "execution_mode",
            "max_concurrency",
            "swarm_roles",
            "include_browser_qa",
            "include_document_synthesis",
            "reasoning_mode",
            "llm_provider",
        ],
    )?;
    if check_optional_non_empty_str(obj, "goal", 4096)?.is_none() {
        return Err("'goal' é obrigatório em orchestration.plan".to_string());
    }
    let auto_decompose = obj
        .get("auto_decompose")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if !auto_decompose {
        let Some(steps) = obj.get("steps").and_then(Value::as_array) else {
            return Err("'steps' (array não vazia) é obrigatório em orchestration.plan".to_string());
        };
        if steps.is_empty() || steps.len() > 25 {
            return Err("'steps' deve conter entre 1 e 25 etapas".to_string());
        }
    } else if let Some(steps) = obj.get("steps").and_then(Value::as_array) {
        if steps.len() > 25 {
            return Err("'steps' deve conter no máximo 25 etapas".to_string());
        }
    }
    if let Some(mode) = check_optional_non_empty_str(obj, "execution_mode", 32)? {
        if !matches!(mode.as_str(), "sequential" | "parallel_swarm") {
            return Err("'execution_mode' inválido (aceites: sequential, parallel_swarm)".to_string());
        }
    }
    if let Some(rm) = check_optional_non_empty_str(obj, "reasoning_mode", 16)? {
        if !matches!(rm.as_str(), "auto" | "fast" | "deep" | "off") {
            return Err("'reasoning_mode' inválido (aceites: auto, fast, deep, off)".to_string());
        }
    }
    if let Some(lp) = check_optional_non_empty_str(obj, "llm_provider", 16)? {
        if !matches!(lp.as_str(), "auto" | "gemini" | "ollama") {
            return Err("'llm_provider' inválido (aceites: auto, gemini, ollama)".to_string());
        }
    }
    if let Some(mc) = obj.get("max_concurrency") {
        let Some(n) = mc.as_u64() else {
            return Err("'max_concurrency' tem de ser inteiro entre 1 e 6".to_string());
        };
        if !(1..=6).contains(&n) {
            return Err("'max_concurrency' tem de estar entre 1 e 6".to_string());
        }
    }
    if let Some(roles) = obj.get("swarm_roles") {
        let Some(arr) = roles.as_array() else {
            return Err("'swarm_roles' tem de ser array de strings".to_string());
        };
        if arr.len() > 8 || arr.iter().any(|v| v.as_str().is_none_or(|s| s.trim().is_empty())) {
            return Err("'swarm_roles' contém valores inválidos".to_string());
        }
    }
    let _ = check_optional_non_empty_str(obj, "proposer", 64)?;
    let _ = check_optional_non_empty_str(obj, "run_id", 128)?;
    Ok(())
}

fn validate_mcp_list_tools(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(obj, &["connector_id", "query"])?;
    let _ = check_optional_non_empty_str(obj, "connector_id", 128)?;
    let _ = check_optional_non_empty_str(obj, "query", 256)?;
    Ok(())
}

fn validate_mcp_call_tool(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &["connector_id", "tool_name", "arguments", "permission_request_id"],
    )?;
    if check_optional_non_empty_str(obj, "connector_id", 128)?.is_none() {
        return Err("'connector_id' é obrigatório para mcp.call_tool".to_string());
    }
    if check_optional_non_empty_str(obj, "tool_name", 128)?.is_none() {
        return Err("'tool_name' é obrigatório para mcp.call_tool".to_string());
    }
    if let Some(args) = obj.get("arguments") {
        if !args.is_object() {
            return Err("'arguments' tem de ser um objeto JSON".to_string());
        }
    }
    let _ = check_optional_non_empty_str(obj, "permission_request_id", 128)?;
    Ok(())
}

fn validate_memory_recall(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(obj, &["query", "limit", "force"])?;
    if let Some(q) = obj.get("query") {
        if !q.is_string() {
            return Err("'query' tem de ser uma string".to_string());
        }
        if q.as_str().unwrap_or("").chars().count() > 1024 {
            return Err("'query' excede 1024 caracteres".to_string());
        }
    }
    if let Some(lim) = obj.get("limit") {
        let Some(n) = lim.as_u64() else {
            return Err("'limit' tem de ser inteiro positivo".to_string());
        };
        if !(1..=12).contains(&n) {
            return Err("'limit' tem de estar entre 1 e 12".to_string());
        }
    }
    if let Some(f) = obj.get("force") {
        if !f.is_boolean() {
            return Err("'force' tem de ser booleano".to_string());
        }
    }
    Ok(())
}

fn validate_memory_save(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &[
            "id",
            "category",
            "title",
            "content",
            "tags",
            "source",
            "importance",
            "pinned",
        ],
    )?;
    if check_optional_non_empty_str(obj, "title", 160)?.is_none() {
        return Err("'title' é obrigatório para memory.save".to_string());
    }
    if check_optional_non_empty_str(obj, "content", 2000)?.is_none() {
        return Err("'content' é obrigatório para memory.save".to_string());
    }
    let _ = check_optional_non_empty_str(obj, "id", 128)?;
    let _ = check_optional_non_empty_str(obj, "category", 32)?;
    let _ = check_optional_non_empty_str(obj, "source", 48)?;
    if let Some(tags) = obj.get("tags") {
        let Some(arr) = tags.as_array() else {
            return Err("'tags' tem de ser array de strings".to_string());
        };
        if arr.len() > 8 || arr.iter().any(|v| v.as_str().is_none()) {
            return Err("'tags' deve conter até 8 strings".to_string());
        }
    }
    if let Some(imp) = obj.get("importance") {
        let Some(n) = imp.as_i64() else {
            return Err("'importance' tem de ser inteiro entre 1 e 5".to_string());
        };
        if !(1..=5).contains(&n) {
            return Err("'importance' tem de estar entre 1 e 5".to_string());
        }
    }
    if let Some(p) = obj.get("pinned") {
        if !p.is_boolean() {
            return Err("'pinned' tem de ser booleano".to_string());
        }
    }
    Ok(())
}

fn validate_orchestration_query(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &[
            "operation",
            "run_id",
            "limit",
            "reasoning_mode",
            "llm_provider",
            "max_concurrency",
        ],
    )?;
    if let Some(op) = check_optional_non_empty_str(obj, "operation", 32)? {
        if !matches!(op.as_str(), "get" | "list" | "capabilities" | "llm_status") {
            return Err("'operation' inválido em orchestration.query".to_string());
        }
        if op == "get" && check_optional_non_empty_str(obj, "run_id", 128)?.is_none() {
            return Err("'run_id' é obrigatório quando operation='get'".to_string());
        }
    }
    if let Some(lim) = obj.get("limit") {
        if !lim.is_null() && lim.as_u64().is_none() {
            return Err("'limit' tem de ser inteiro positivo".to_string());
        }
    }
    Ok(())
}

fn validate_orchestration_execute(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(
        obj,
        &[
            "operation",
            "run_id",
            "goal",
            "steps",
            "proposer",
            "resume",
            "permission_grants",
            "start_continuous_perception",
            "perception_interval_ms",
            "auto_decompose",
            "execution_mode",
            "parallel_waves",
            "max_concurrency",
            "swarm_roles",
            "include_browser_qa",
            "include_document_synthesis",
            "reasoning_mode",
            "llm_provider",
        ],
    )?;
    let op = check_optional_non_empty_str(obj, "operation", 32)?
        .unwrap_or_else(|| "start".to_string());
    if !matches!(op.as_str(), "start" | "resume") {
        return Err("'operation' inválido em orchestration.execute (aceites: start, resume)".to_string());
    }
    let auto_decompose = obj
        .get("auto_decompose")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if op == "resume" {
        if check_optional_non_empty_str(obj, "run_id", 128)?.is_none() {
            return Err("'run_id' é obrigatório em orchestration.execute (operation='resume')".to_string());
        }
    } else if check_optional_non_empty_str(obj, "run_id", 128)?.is_none() {
        let missing_goal = check_optional_non_empty_str(obj, "goal", 4096)?.is_none();
        let missing_steps = !auto_decompose
            && obj
                .get("steps")
                .and_then(Value::as_array)
                .is_none_or(|s| s.is_empty());
        if missing_goal || missing_steps {
            return Err("Indica 'run_id' existente ou ('goal' + 'steps') em orchestration.execute".to_string());
        }
    }
    let _ = check_optional_object(obj, "permission_grants")?;
    if let Some(scp) = obj.get("start_continuous_perception") {
        if !scp.is_null() && scp.as_bool().is_none() {
            return Err("'start_continuous_perception' tem de ser booleano".to_string());
        }
    }
    if let Some(res) = obj.get("resume") {
        if !res.is_null() && res.as_bool().is_none() {
            return Err("'resume' tem de ser booleano".to_string());
        }
    }
    Ok(())
}

fn validate_orchestration_cancel(params: &Value) -> Result<(), String> {
    let Some(obj) = params.as_object() else {
        return Err("'params' tem de ser um objeto JSON".to_string());
    };
    reject_unknown_keys(obj, &["run_id", "step_id", "reason"])?;
    if check_optional_non_empty_str(obj, "run_id", 128)?.is_none() {
        return Err("'run_id' é obrigatório em orchestration.cancel".to_string());
    }
    let _ = check_optional_non_empty_str(obj, "step_id", 128)?;
    let _ = check_optional_non_empty_str(obj, "reason", 512)?;
    Ok(())
}

fn find_action_spec(name: &str) -> Option<&'static ActionSpec> {
    static SPECS: &[ActionSpec] = &[
        ActionSpec {
            name: "app.open_local",
            target: ActionTarget::Worker(WorkerPoolRole::Ai),
            allowed_callers: &["voice", "study", "mission", "workflow", "echo"],
            allow_self_call: false,
            async_capable: true,
            default_timeout_ms: 15_000,
            max_timeout_ms: 30_000,
            validate: validate_app_open_local,
        },
        ActionSpec {
            name: "ai.orchestrate",
            target: ActionTarget::Worker(WorkerPoolRole::Ai),
            allowed_callers: &["voice", "study", "mission", "workflow", "echo"],
            allow_self_call: false,
            async_capable: true,
            default_timeout_ms: 120_000,
            max_timeout_ms: 300_000,
            validate: validate_ai_orchestrate,
        },
        ActionSpec {
            name: "study.execute",
            target: ActionTarget::Worker(WorkerPoolRole::Study),
            allowed_callers: &["voice", "ai", "mission", "workflow", "echo"],
            allow_self_call: false,
            async_capable: true,
            default_timeout_ms: 120_000,
            max_timeout_ms: 300_000,
            validate: validate_study_execute,
        },
        ActionSpec {
            name: "mission.query",
            target: ActionTarget::Worker(WorkerPoolRole::Mission),
            allowed_callers: &["voice", "ai", "study", "workflow", "echo"],
            allow_self_call: false,
            async_capable: false,
            default_timeout_ms: 20_000,
            max_timeout_ms: 60_000,
            validate: validate_mission_query,
        },
        ActionSpec {
            name: "mission.execute",
            target: ActionTarget::Worker(WorkerPoolRole::Mission),
            allowed_callers: &["voice", "ai", "study", "workflow", "echo"],
            allow_self_call: false,
            async_capable: true,
            default_timeout_ms: 120_000,
            max_timeout_ms: 300_000,
            validate: validate_mission_execute,
        },
        ActionSpec {
            name: "workflow.query",
            target: ActionTarget::Workflow,
            allowed_callers: &["voice", "ai", "study", "mission", "workflow", "echo"],
            allow_self_call: true,
            async_capable: false,
            default_timeout_ms: 15_000,
            max_timeout_ms: 30_000,
            validate: validate_workflow_query,
        },
        ActionSpec {
            name: "workflow.create",
            target: ActionTarget::Workflow,
            allowed_callers: &["voice", "ai", "study", "mission", "echo"],
            allow_self_call: false,
            async_capable: false,
            default_timeout_ms: 15_000,
            max_timeout_ms: 30_000,
            validate: validate_workflow_create,
        },
        ActionSpec {
            name: "workflow.execute",
            target: ActionTarget::Workflow,
            allowed_callers: &["voice", "ai", "study", "mission", "echo"],
            allow_self_call: false,
            async_capable: true,
            default_timeout_ms: 60_000,
            max_timeout_ms: 300_000,
            validate: validate_workflow_execute,
        },
        ActionSpec {
            name: "computer.perceive",
            target: ActionTarget::Worker(WorkerPoolRole::Ai),
            allowed_callers: &["voice", "study", "mission", "workflow", "echo", "ui"],
            allow_self_call: false,
            async_capable: false,
            default_timeout_ms: 25_000,
            max_timeout_ms: 60_000,
            validate: validate_computer_perceive,
        },
        ActionSpec {
            name: "computer.interact",
            target: ActionTarget::Worker(WorkerPoolRole::Ai),
            allowed_callers: &["voice", "mission", "workflow", "echo"],
            allow_self_call: false,
            async_capable: true,
            default_timeout_ms: 45_000,
            max_timeout_ms: 120_000,
            validate: validate_computer_interact,
        },
        ActionSpec {
            name: "computer.run_task",
            target: ActionTarget::Worker(WorkerPoolRole::Ai),
            allowed_callers: &["voice", "mission", "workflow", "echo"],
            allow_self_call: false,
            async_capable: true,
            default_timeout_ms: 120_000,
            max_timeout_ms: 300_000,
            validate: validate_computer_run_task,
        },
        ActionSpec {
            name: "orchestration.plan",
            target: ActionTarget::Worker(WorkerPoolRole::Mission),
            allowed_callers: &["voice", "ai", "study", "workflow", "echo", "ui"],
            allow_self_call: false,
            async_capable: false,
            default_timeout_ms: 20_000,
            max_timeout_ms: 60_000,
            validate: validate_orchestration_plan,
        },
        ActionSpec {
            name: "orchestration.query",
            target: ActionTarget::Worker(WorkerPoolRole::Mission),
            allowed_callers: &["voice", "ai", "study", "workflow", "echo", "ui"],
            allow_self_call: false,
            async_capable: false,
            default_timeout_ms: 15_000,
            max_timeout_ms: 45_000,
            validate: validate_orchestration_query,
        },
        ActionSpec {
            name: "orchestration.execute",
            target: ActionTarget::Worker(WorkerPoolRole::Mission),
            allowed_callers: &["voice", "ai", "study", "workflow", "echo", "ui"],
            allow_self_call: false,
            async_capable: true,
            default_timeout_ms: 120_000,
            max_timeout_ms: 300_000,
            validate: validate_orchestration_execute,
        },
        ActionSpec {
            name: "orchestration.cancel",
            target: ActionTarget::Worker(WorkerPoolRole::Mission),
            allowed_callers: &["voice", "ai", "study", "workflow", "echo", "ui"],
            allow_self_call: false,
            async_capable: false,
            default_timeout_ms: 15_000,
            max_timeout_ms: 30_000,
            validate: validate_orchestration_cancel,
        },
        ActionSpec {
            name: "mcp.list_tools",
            target: ActionTarget::Mcp,
            allowed_callers: &["voice", "ai", "study", "mission", "workflow", "echo", "ui"],
            allow_self_call: true,
            async_capable: false,
            default_timeout_ms: 10_000,
            max_timeout_ms: 20_000,
            validate: validate_mcp_list_tools,
        },
        ActionSpec {
            name: "mcp.call_tool",
            target: ActionTarget::Mcp,
            allowed_callers: &["voice", "ai", "study", "mission", "workflow", "echo", "ui"],
            allow_self_call: true,
            async_capable: false,
            default_timeout_ms: 35_000,
            max_timeout_ms: 60_000,
            validate: validate_mcp_call_tool,
        },
        ActionSpec {
            name: "memory.recall",
            target: ActionTarget::Memory,
            allowed_callers: &["voice", "ai", "study", "mission", "workflow", "echo", "ui"],
            allow_self_call: true,
            async_capable: false,
            default_timeout_ms: 10_000,
            max_timeout_ms: 20_000,
            validate: validate_memory_recall,
        },
        ActionSpec {
            name: "memory.save",
            target: ActionTarget::Memory,
            allowed_callers: &["voice", "ai", "study", "mission", "workflow", "echo", "ui"],
            allow_self_call: true,
            async_capable: false,
            default_timeout_ms: 10_000,
            max_timeout_ms: 20_000,
            validate: validate_memory_save,
        },
    ];

    SPECS.iter().find(|spec| spec.name == name)
}

#[derive(Debug, Clone)]
struct ActiveTrace {
    hop_count: u8,
    visited_roles: Vec<String>,
}

struct TrackedOperation {
    snapshot: ActionResult,
    worker_target_role: Option<WorkerPoolRole>,
    worker_req_id: Option<String>,
    workflow_run_id: Option<String>,
    cancel_tx: Option<oneshot::Sender<String>>,
}

struct ActionRegistryState {
    operations: HashMap<String, TrackedOperation>,
    request_to_op: HashMap<String, String>,
    insertion_order: VecDeque<String>,
    active_traces: HashMap<String, ActiveTrace>,
}

impl ActionRegistryState {
    fn new() -> Self {
        Self {
            operations: HashMap::new(),
            request_to_op: HashMap::new(),
            insertion_order: VecDeque::new(),
            active_traces: HashMap::new(),
        }
    }

    fn prune_if_needed(&mut self) {
        while self.operations.len() >= MAX_TRACKED_OPERATIONS {
            let Some(oldest_id) = self.insertion_order.pop_front() else {
                break;
            };
            let is_terminal = self
                .operations
                .get(&oldest_id)
                .map(|op| op.snapshot.state.is_terminal())
                .unwrap_or(true);
            if is_terminal {
                if let Some(removed) = self.operations.remove(&oldest_id) {
                    self.request_to_op.remove(&removed.snapshot.request_id);
                }
            } else {
                self.insertion_order.push_back(oldest_id);
                break;
            }
        }
    }
}

/// Centralized Action Bus coordinating cross-worker execution, authorization, settings, and state events.
pub struct ActionBus {
    supervisor: Weak<WorkerSupervisor>,
    db: Arc<SqliteDatabase>,
    permissions: Option<Arc<PermissionGateway>>,
    event_sink: Option<WorkerEventHandler>,
    workflow_engine: OnceLock<Weak<WorkflowEngine>>,
    mcp_hub: OnceLock<Weak<crate::mcp::registry::McpHubState>>,
    state: Arc<Mutex<ActionRegistryState>>,
}

impl std::fmt::Debug for ActionBus {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ActionBus").finish_non_exhaustive()
    }
}

impl ActionBus {
    pub fn new(
        supervisor: Weak<WorkerSupervisor>,
        db: Arc<SqliteDatabase>,
        permissions: Option<Arc<PermissionGateway>>,
        event_sink: Option<WorkerEventHandler>,
    ) -> Arc<Self> {
        Arc::new(Self {
            supervisor,
            db,
            permissions,
            event_sink,
            workflow_engine: OnceLock::new(),
            mcp_hub: OnceLock::new(),
            state: Arc::new(Mutex::new(ActionRegistryState::new())),
        })
    }

    pub fn set_workflow_engine(&self, engine: &Arc<WorkflowEngine>) {
        let _ = self.workflow_engine.set(Arc::downgrade(engine));
    }

    pub fn set_mcp_hub(&self, hub: &Arc<crate::mcp::registry::McpHubState>) {
        let _ = self.mcp_hub.set(Arc::downgrade(hub));
    }

    fn emit_action_status(&self, snapshot: &ActionResult) {
        let Some(sink) = &self.event_sink else {
            return;
        };
        let mut payload = json!({
            "type": "action_status",
            "request_id": snapshot.request_id,
            "action": snapshot.action,
            "state": snapshot.state.as_str(),
            "target_role": snapshot.target_role,
            "caller_role": snapshot.caller_role,
            "operation_id": snapshot.operation_id,
            "timestamp": snapshot.timestamp,
            "hop_count": snapshot.hop_count,
        });
        if let Some(err) = &snapshot.error {
            payload["error"] = json!(err);
        }
        if let Some(res) = &snapshot.result {
            payload["result"] = res.clone();
        }
        sink(payload);
    }

    pub async fn handle_reverse_request(self: &Arc<Self>, req: ReverseRequest) -> Result<Value, RpcRemoteError> {
        match req.method.as_str() {
            "action.dispatch" => self.handle_dispatch(req).await,
            "action.status" => self.handle_status(req).await,
            "action.cancel" => self.handle_cancel(req).await,
            "settings.get" => handle_settings_get(&self.db, &req).await,
            "settings.set" => handle_settings_set(&self.db, &req).await,
            "ui.emit_event" => self.handle_ui_emit_event(&req),
            other => Err(RpcRemoteError {
                code: -32601,
                message: format!("Unsupported Action Bus reverse method: {other}"),
                data: None,
            }),
        }
    }

    async fn handle_dispatch(self: &Arc<Self>, req: ReverseRequest) -> Result<Value, RpcRemoteError> {
        let caller_role = req.caller_role.trim().to_string();
        let req_obj = req.params.as_object().ok_or_else(|| RpcRemoteError {
            code: -32602,
            message: "Parâmetros de action.dispatch têm de ser um objeto JSON".to_string(),
            data: None,
        })?;

        for key in req_obj.keys() {
            if !matches!(
                key.as_str(),
                "action" | "params" | "async" | "timeout_ms" | "request_id" | "trace" | "permission_request_id"
            ) {
                return Err(RpcRemoteError {
                    code: -32602,
                    message: format!("Campo não permitido em action.dispatch: '{key}'"),
                    data: None,
                });
            }
        }

        let action_name = req_obj
            .get("action")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| RpcRemoteError {
                code: -32602,
                message: "Campo obrigatório 'action' em falta ou inválido".to_string(),
                data: None,
            })?
            .to_string();

        let request_id = req_obj
            .get("request_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty() && s.len() <= 128)
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| format!("act-{}", Uuid::new_v4()));

        let action_params = match req_obj.get("params") {
            Some(v) if v.is_object() => v.clone(),
            Some(_) => {
                let rej = ActionResult::rejected(
                    request_id,
                    action_name,
                    Some(caller_role),
                    None,
                    "INVALID_ACTION_PARAMS",
                    "'params' tem de ser um objeto JSON",
                    0,
                    vec![],
                );
                return serde_json::to_value(rej).map_err(internal_ser_err);
            }
            None => json!({}),
        };

        let async_mode = match req_obj.get("async") {
            Some(v) => v.as_bool().ok_or_else(|| RpcRemoteError {
                code: -32602,
                message: "'async' tem de ser booleano".to_string(),
                data: None,
            })?,
            None => false,
        };

        let permission_request_id = match req_obj.get("permission_request_id") {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) => {
                let trimmed = s.trim();
                if trimmed.is_empty() || trimmed.len() > 128 {
                    let rej = ActionResult::rejected(
                        request_id,
                        action_name,
                        Some(caller_role),
                        None,
                        "INVALID_ACTION_PARAMS",
                        "'permission_request_id' inválido ou excede limite de 128 bytes",
                        0,
                        vec![],
                    );
                    return serde_json::to_value(rej).map_err(internal_ser_err);
                }
                Some(trimmed.to_string())
            }
            Some(_) => {
                return Err(RpcRemoteError {
                    code: -32602,
                    message: "'permission_request_id' tem de ser string".to_string(),
                    data: None,
                });
            }
        };

        // 1. Validate caller identity (server-bound by worker stdio pipe, never spoofable).
        if !KNOWN_WORKER_CALLERS.contains(&caller_role.as_str()) {
            let rej = ActionResult::rejected(
                request_id,
                action_name,
                Some(caller_role),
                None,
                "UNAUTHORIZED_CALLER",
                "Identidade caller_role inválida ou não autenticada no processo supervisor.",
                0,
                vec![],
            );
            return serde_json::to_value(rej).map_err(internal_ser_err);
        }

        let trace_val = req_obj.get("trace");
        let requested_timeout = req_obj.get("timeout_ms").and_then(Value::as_u64);
        let res = self
            .dispatch_internal(
                &caller_role,
                &action_name,
                action_params,
                request_id,
                async_mode,
                requested_timeout,
                trace_val,
                permission_request_id.as_deref(),
            )
            .await;

        serde_json::to_value(res).map_err(internal_ser_err)
    }

    /// Executes an allowlisted ActionBus step on behalf of the Rust [`WorkflowEngine`],
    /// preserving trace origin (`parent_request_id`), cycle/hop bounds, and fail-closed
    /// `PermissionGateway` verification without bypassing governance.
    pub async fn dispatch_from_workflow_step(
        self: &Arc<Self>,
        action_name: &str,
        action_params: Value,
        permission_request_id: Option<&str>,
        origin_request_id: Option<&str>,
        timeout_ms: Option<u64>,
    ) -> ActionResult {
        let request_id = format!("wfs-{}", Uuid::new_v4());
        let trace_val = json!({
            "parent_request_id": origin_request_id,
            "visited_roles": ["workflow"],
        });
        self.dispatch_internal(
            "workflow",
            action_name,
            action_params,
            request_id,
            false,
            timeout_ms,
            Some(&trace_val),
            permission_request_id,
        )
        .await
    }

    /// Executes an allowlisted ActionBus request originating from the React/Tauri UI (`caller_role="ui"`).
    /// Mutating operations remain strictly gated by PermissionGateway (`permission_request_id` required).
    pub async fn dispatch_from_ui(
        self: &Arc<Self>,
        action_name: &str,
        action_params: Value,
        permission_request_id: Option<&str>,
        client_request_id: Option<&str>,
        async_mode: bool,
    ) -> ActionResult {
        let request_id = client_request_id
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(String::from)
            .unwrap_or_else(|| format!("ui-{}", Uuid::new_v4()));
        self.dispatch_internal(
            "ui",
            action_name,
            action_params,
            request_id,
            async_mode,
            None,
            None,
            permission_request_id,
        )
        .await
    }

    #[allow(clippy::too_many_arguments)]
    async fn dispatch_internal(
        self: &Arc<Self>,
        caller_role: &str,
        action_name: &str,
        action_params: Value,
        request_id: String,
        async_mode: bool,
        requested_timeout_ms: Option<u64>,
        trace_val: Option<&Value>,
        permission_request_id: Option<&str>,
    ) -> ActionResult {
        let caller_role = caller_role.to_string();

        // 2. Check explicit allowlist.
        let Some(spec) = find_action_spec(action_name) else {
            return ActionResult::rejected(
                request_id,
                action_name,
                Some(caller_role.clone()),
                None,
                "UNKNOWN_ACTION",
                "Ação não está registada na allowlist do Action Bus.",
                0,
                vec![caller_role],
            );
        };

        // 3. Per-action parameter schema validation.
        if let Err(err_msg) = (spec.validate)(&action_params) {
            let target_str = match spec.target {
                ActionTarget::Worker(role) => Some(role.as_str().to_string()),
                ActionTarget::Workflow => Some("workflow".to_string()),
                ActionTarget::Mcp => Some("mcp".to_string()),
                ActionTarget::Memory => Some("memory".to_string()),
                ActionTarget::NotImplemented { owner, .. } => Some(owner.to_string()),
            };
            return ActionResult::rejected(
                request_id,
                action_name,
                Some(caller_role.clone()),
                target_str,
                "INVALID_ACTION_PARAMS",
                err_msg,
                0,
                vec![caller_role],
            );
        }

        // 4. Target resolution & explicit Voice/self-call guardrails before general caller ACL.
        let (target_str, target_worker_opt) = match spec.target {
            ActionTarget::NotImplemented { owner, reason } => {
                let res = ActionResult::new(
                    request_id,
                    spec.name,
                    ActionState::NotImplemented,
                    Some(owner.to_string()),
                    Some(caller_role.clone()),
                    None,
                    Some(ActionError {
                        code: "NOT_IMPLEMENTED".to_string(),
                        message: reason.to_string(),
                        details: None,
                    }),
                    None,
                    1,
                    vec![caller_role],
                );
                self.emit_action_status(&res);
                return res;
            }
            ActionTarget::Worker(role) => (role.as_str().to_string(), Some(role)),
            ActionTarget::Workflow => ("workflow".to_string(), None),
            ActionTarget::Mcp => ("mcp".to_string(), None),
            ActionTarget::Memory => ("memory".to_string(), None),
        };

        // 5. Block WorkerPoolRole::Voice as an arbitrary action target.
        if target_worker_opt == Some(WorkerPoolRole::Voice) {
            return ActionResult::rejected(
                request_id,
                spec.name,
                Some(caller_role.clone()),
                Some(target_str),
                "FORBIDDEN_TARGET_ROLE",
                "WorkerPoolRole::Voice não pode ser alvo de ações arbitrárias no Action Bus.",
                0,
                vec![caller_role],
            );
        }

        // 6. Self-call prevention before caller ACL.
        if !spec.allow_self_call && caller_role == target_str {
            return ActionResult::rejected(
                request_id,
                spec.name,
                Some(caller_role.clone()),
                Some(target_str),
                "SELF_CALL_FORBIDDEN",
                "Self-call bloqueado: um worker não pode reenviar a mesma ação para si próprio.",
                0,
                vec![caller_role],
            );
        }

        // 7. Caller authorization check.
        if !spec.allowed_callers.contains(&caller_role.as_str()) {
            return ActionResult::rejected(
                request_id,
                spec.name,
                Some(caller_role.clone()),
                Some(target_str),
                "CALLER_NOT_ALLOWED",
                format!(
                    "Worker '{caller_role}' não tem permissão para invocar '{}' via Action Bus.",
                    spec.name
                ),
                0,
                vec![caller_role],
            );
        }

        // 8. Compute authoritative hop_count and visited_roles (combine caller trace + server active_traces).
        let (prev_hops, mut visited_roles) = self
            .resolve_trace_context(&caller_role, trace_val)
            .await;

        let next_hop_count = prev_hops.saturating_add(1);

        // Cycle prevention.
        if visited_roles.iter().any(|r| r == &target_str) {
            return ActionResult::rejected(
                request_id,
                spec.name,
                Some(caller_role),
                Some(target_str),
                "CYCLE_DETECTED",
                format!(
                    "Ciclo detetado no Action Bus: papel destino já visitado em {:?}.",
                    visited_roles
                ),
                next_hop_count,
                visited_roles,
            );
        }

        // Hop limit enforcement (`hop_count <= 2`).
        if next_hop_count > MAX_ACTION_HOPS {
            return ActionResult::rejected(
                request_id,
                spec.name,
                Some(caller_role),
                Some(target_str),
                "MAX_HOPS_EXCEEDED",
                format!(
                    "Limite máximo de hops ({MAX_ACTION_HOPS}) excedido (hop {next_hop_count})."
                ),
                next_hop_count,
                visited_roles,
            );
        }

        visited_roles.push(target_str.clone());

        // Resolve bounded timeout.
        let bounded_timeout = Duration::from_millis(
            requested_timeout_ms
                .unwrap_or(spec.default_timeout_ms)
                .clamp(250, spec.max_timeout_ms),
        );

        let operation_id = format!("op-{}", Uuid::new_v4());

        // 9. Mandatory Fail-Closed PermissionGateway Authorization Check BEFORE execution.
        let Some(permissions) = self.permissions.as_ref() else {
            let unavail = ActionResult::unavailable(
                request_id,
                spec.name,
                Some(caller_role),
                Some(target_str),
                "PERMISSION_GATEWAY_UNAVAILABLE",
                "PermissionGateway indisponível: ação bloqueada fail-closed.",
                next_hop_count,
                visited_roles,
                Some(operation_id),
            );
            self.emit_action_status(&unavail);
            return unavail;
        };

        let mut auth_grant_opt = None;
        match permissions
            .authorize_action_dispatch(
                &caller_role,
                spec.name,
                &action_params,
                permission_request_id,
                Some(&operation_id),
            )
            .await
        {
            Ok(grant) => {
                auth_grant_opt = Some(grant);
            }
            Err(auth_err) => {
                // For `mcp.call_tool`, missing human approval (`PERMISSION_REQUIRED`) is delegated
                // to `McpHubState::call_tool_for_caller` so it creates a real scoped HITL request
                // in `PermissionGateway` and returns `WAITING_APPROVAL` with `permission_request_id`.
                // Policy blocks (destructive patterns) STILL reject immediately fail-closed.
                let delegate_mcp_hitl = matches!(spec.target, ActionTarget::Mcp)
                    && spec.name == "mcp.call_tool"
                    && auth_err.code == "PERMISSION_REQUIRED";
                if !delegate_mcp_hitl {
                    let rej = ActionResult::rejected(
                        request_id,
                        spec.name,
                        Some(caller_role),
                        Some(target_str),
                        auth_err.code,
                        auth_err.message,
                        next_hop_count,
                        visited_roles,
                    );
                    self.emit_action_status(&rej);
                    return rej;
                }
            }
        };

        if async_mode && !spec.async_capable {
            return ActionResult::rejected(
                request_id,
                spec.name,
                Some(caller_role),
                Some(target_str),
                "ASYNC_NOT_SUPPORTED",
                format!("A ação '{}' não suporta execução assíncrona.", spec.name),
                next_hop_count,
                visited_roles,
            );
        }

        // Dispatch native Rust MCP, Memory, and Workflow actions directly without worker bypass.
        match spec.target {
            ActionTarget::Mcp => {
                return self
                    .dispatch_mcp_action(
                        spec.name,
                        action_params,
                        caller_role,
                        target_str,
                        request_id,
                        operation_id,
                        next_hop_count,
                        visited_roles,
                        permission_request_id.map(ToOwned::to_owned),
                        auth_grant_opt.is_some(),
                    )
                    .await;
            }
            ActionTarget::Memory => {
                return self
                    .dispatch_memory_action(
                        spec.name,
                        action_params,
                        caller_role,
                        target_str,
                        request_id,
                        operation_id,
                        next_hop_count,
                        visited_roles,
                    )
                    .await;
            }
            ActionTarget::Workflow => {
                return self
                    .dispatch_workflow_action(
                        spec.name,
                        action_params,
                        caller_role,
                        target_str,
                        request_id,
                        operation_id,
                        async_mode,
                        bounded_timeout,
                        next_hop_count,
                        visited_roles,
                        auth_grant_opt.and_then(|g| g.request_id),
                    )
                    .await;
            }
            ActionTarget::Worker(_) | ActionTarget::NotImplemented { .. } => {}
        }

        let auth_grant = auth_grant_opt.expect("worker action requires authorized grant");

        let target_role = target_worker_opt.expect("worker role verified above");
        let Some(supervisor) = self.supervisor.upgrade() else {
            let unavail = ActionResult::unavailable(
                request_id,
                spec.name,
                Some(caller_role),
                Some(target_str),
                "SUPERVISOR_UNAVAILABLE",
                "WorkerSupervisor não está ativo para encaminhar a ação.",
                next_hop_count,
                visited_roles,
                None,
            );
            self.emit_action_status(&unavail);
            return unavail;
        };

        let (cancel_tx, cancel_rx) = oneshot::channel::<String>();
        let initial_state = if async_mode {
            ActionState::Accepted
        } else {
            ActionState::Running
        };

        let initial_snapshot = ActionResult::new(
            request_id.clone(),
            spec.name,
            initial_state,
            Some(target_str.clone()),
            Some(caller_role.clone()),
            None,
            None,
            Some(operation_id.clone()),
            next_hop_count,
            visited_roles.clone(),
        );

        {
            let mut st = self.state.lock().await;
            st.prune_if_needed();
            st.active_traces.insert(
                request_id.clone(),
                ActiveTrace {
                    hop_count: next_hop_count,
                    visited_roles: visited_roles.clone(),
                },
            );
            st.request_to_op
                .insert(request_id.clone(), operation_id.clone());
            st.insertion_order.push_back(operation_id.clone());
            st.operations.insert(
                operation_id.clone(),
                TrackedOperation {
                    snapshot: initial_snapshot.clone(),
                    worker_target_role: Some(target_role),
                    worker_req_id: None,
                    workflow_run_id: None,
                    cancel_tx: Some(cancel_tx),
                },
            );
        }

        self.emit_action_status(&initial_snapshot);

        let envelope = json!({
            "action": spec.name,
            "params": action_params,
            "_action_bus": {
                "request_id": request_id,
                "operation_id": operation_id,
                "caller_role": caller_role,
                "target_role": target_str,
                "hop_count": next_hop_count,
                "visited_roles": visited_roles,
                "timestamp": initial_snapshot.timestamp,
                "permission_request_id": auth_grant.request_id,
                "effective_risk": auth_grant.effective_risk.as_str(),
                "grant_source": auth_grant.grant_source,
            }
        });

        if async_mode {
            let bus = Arc::clone(self);
            let op_id_bg = operation_id.clone();
            let req_id_bg = request_id.clone();
            tokio::spawn(async move {
                let _ = bus
                    .execute_tracked_operation(
                        supervisor,
                        target_role,
                        spec.name,
                        &req_id_bg,
                        &op_id_bg,
                        envelope,
                        bounded_timeout,
                        cancel_rx,
                    )
                    .await;
            });
            return initial_snapshot;
        }

        self.execute_tracked_operation(
            supervisor,
            target_role,
            spec.name,
            &request_id,
            &operation_id,
            envelope,
            bounded_timeout,
            cancel_rx,
        )
        .await
    }

    #[allow(clippy::too_many_arguments)]
    async fn dispatch_mcp_action(
        self: &Arc<Self>,
        action_name: &str,
        params: Value,
        caller_role: String,
        target_str: String,
        request_id: String,
        operation_id: String,
        hop_count: u8,
        visited_roles: Vec<String>,
        permission_request_id: Option<String>,
        already_authorized_by_bus: bool,
    ) -> ActionResult {
        let Some(hub) = self.mcp_hub.get().and_then(Weak::upgrade) else {
            let unavail = ActionResult::unavailable(
                request_id,
                action_name,
                Some(caller_role),
                Some(target_str),
                "MCP_HUB_UNAVAILABLE",
                "McpHubState não está ligado ao ActionBus.",
                hop_count,
                visited_roles,
                Some(operation_id),
            );
            self.emit_action_status(&unavail);
            return unavail;
        };

        match action_name {
            "mcp.list_tools" => {
                let conn_filter = params
                    .get("connector_id")
                    .and_then(Value::as_str)
                    .map(|s| s.trim().to_ascii_lowercase());
                let query_filter = params
                    .get("query")
                    .and_then(Value::as_str)
                    .map(|s| s.trim().to_ascii_lowercase());
                let mut tools = hub.list_all_enabled_tools().await;
                if let Some(ref cf) = conn_filter {
                    tools.retain(|item| item.connector_id.to_ascii_lowercase() == *cf);
                }
                if let Some(ref qf) = query_filter {
                    tools.retain(|item| {
                        item.tool.name.to_ascii_lowercase().contains(qf)
                            || item.tool.description.to_ascii_lowercase().contains(qf)
                            || item.connector_name.to_ascii_lowercase().contains(qf)
                    });
                }
                let res = ActionResult::new(
                    request_id,
                    action_name,
                    ActionState::Succeeded,
                    Some(target_str),
                    Some(caller_role),
                    Some(json!({
                        "count": tools.len(),
                        "tools": tools,
                    })),
                    None,
                    Some(operation_id),
                    hop_count,
                    visited_roles,
                );
                self.emit_action_status(&res);
                res
            }
            "mcp.call_tool" => {
                let connector_id = params
                    .get("connector_id")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim();
                let tool_name = params
                    .get("tool_name")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim();
                let arguments = params
                    .get("arguments")
                    .cloned()
                    .unwrap_or_else(|| json!({}));
                let effective_perm_id = params
                    .get("permission_request_id")
                    .and_then(Value::as_str)
                    .map(ToOwned::to_owned)
                    .or(permission_request_id);

                // If ActionBus already consumed the single-use permission grant for this exact
                // mutating tool call, execute directly; otherwise `call_tool_for_caller` checks
                // read_only vs HITL and creates a scoped PermissionGateway prompt if needed.
                let call_outcome = if already_authorized_by_bus && effective_perm_id.is_some() {
                    hub.call_tool_preauthorized(
                        connector_id,
                        tool_name,
                        arguments,
                        effective_perm_id.as_deref(),
                    )
                    .await
                } else {
                    hub.call_tool_for_caller(
                        &caller_role,
                        connector_id,
                        tool_name,
                        arguments,
                        effective_perm_id.as_deref(),
                    )
                    .await
                };

                match call_outcome {
                    Ok(resp) if resp.awaiting_approval => {
                        let wait = ActionResult::new(
                            request_id,
                            action_name,
                            ActionState::WaitingApproval,
                            Some(target_str),
                            Some(caller_role),
                            Some(serde_json::to_value(&resp).unwrap_or_else(|_| json!({}))),
                            Some(ActionError {
                                code: "PERMISSION_REQUIRED".to_string(),
                                message: resp.message.unwrap_or_else(|| {
                                    "Ferramenta MCP mutável aguarda aprovação humana.".to_string()
                                }),
                                details: Some(json!({
                                    "permission_request_id": resp.permission_request_id,
                                    "connector_id": resp.connector_id,
                                    "tool_name": resp.tool_name,
                                    "risk_level": resp.risk_level,
                                })),
                            }),
                            Some(operation_id),
                            hop_count,
                            visited_roles,
                        );
                        self.emit_action_status(&wait);
                        wait
                    }
                    Ok(resp) => {
                        let ok = ActionResult::new(
                            request_id,
                            action_name,
                            ActionState::Succeeded,
                            Some(target_str),
                            Some(caller_role),
                            Some(serde_json::to_value(&resp).unwrap_or_else(|_| json!({}))),
                            None,
                            Some(operation_id),
                            hop_count,
                            visited_roles,
                        );
                        self.emit_action_status(&ok);
                        ok
                    }
                    Err(err) => {
                        let fail = ActionResult::new(
                            request_id,
                            action_name,
                            ActionState::Failed,
                            Some(target_str),
                            Some(caller_role),
                            None,
                            Some(ActionError {
                                code: err.code,
                                message: err.message,
                                details: None,
                            }),
                            Some(operation_id),
                            hop_count,
                            visited_roles,
                        );
                        self.emit_action_status(&fail);
                        fail
                    }
                }
            }
            _ => ActionResult::rejected(
                request_id,
                action_name,
                Some(caller_role),
                Some(target_str),
                "UNKNOWN_ACTION",
                "Ação MCP desconhecida.",
                hop_count,
                visited_roles,
            ),
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn dispatch_memory_action(
        self: &Arc<Self>,
        action_name: &str,
        params: Value,
        caller_role: String,
        target_str: String,
        request_id: String,
        operation_id: String,
        hop_count: u8,
        visited_roles: Vec<String>,
    ) -> ActionResult {
        match action_name {
            "memory.recall" => {
                let query = params
                    .get("query")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let limit = params
                    .get("limit")
                    .and_then(Value::as_u64)
                    .unwrap_or(6)
                    .clamp(1, 12) as usize;
                let force = params
                    .get("force")
                    .and_then(Value::as_bool)
                    .unwrap_or(false);
                let settings = self
                    .db
                    .get_personal_memory_settings()
                    .await
                    .unwrap_or_default();
                if !settings.auto_recall_enabled && !force {
                    let ok = ActionResult::new(
                        request_id,
                        action_name,
                        ActionState::Succeeded,
                        Some(target_str),
                        Some(caller_role),
                        Some(json!({ "enabled": false, "memories": [], "settings": settings })),
                        None,
                        Some(operation_id),
                        hop_count,
                        visited_roles,
                    );
                    self.emit_action_status(&ok);
                    return ok;
                }
                match self.db.recall_personal_memories(query, limit, true).await {
                    Ok(memories) => {
                        let ok = ActionResult::new(
                            request_id,
                            action_name,
                            ActionState::Succeeded,
                            Some(target_str),
                            Some(caller_role),
                            Some(json!({
                                "enabled": true,
                                "count": memories.len(),
                                "memories": memories,
                                "settings": settings,
                            })),
                            None,
                            Some(operation_id),
                            hop_count,
                            visited_roles,
                        );
                        self.emit_action_status(&ok);
                        ok
                    }
                    Err(err) => ActionResult::new(
                        request_id,
                        action_name,
                        ActionState::Failed,
                        Some(target_str),
                        Some(caller_role),
                        None,
                        Some(ActionError {
                            code: "MEMORY_RECALL_FAILED".to_string(),
                            message: err,
                            details: None,
                        }),
                        Some(operation_id),
                        hop_count,
                        visited_roles,
                    ),
                }
            }
            "memory.save" => {
                let upsert = crate::storage::sqlite::PersonalMemoryUpsert {
                    id: params
                        .get("id")
                        .and_then(Value::as_str)
                        .map(ToOwned::to_owned),
                    category: params
                        .get("category")
                        .and_then(Value::as_str)
                        .map(ToOwned::to_owned),
                    title: params
                        .get("title")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string(),
                    content: params
                        .get("content")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string(),
                    tags: params
                        .get("tags")
                        .and_then(Value::as_array)
                        .map(|a| {
                            a.iter()
                                .filter_map(Value::as_str)
                                .map(ToOwned::to_owned)
                                .collect()
                        })
                        .unwrap_or_default(),
                    source: params
                        .get("source")
                        .and_then(Value::as_str)
                        .map(ToOwned::to_owned)
                        .or_else(|| Some(format!("tool:{caller_role}"))),
                    importance: params.get("importance").and_then(Value::as_i64),
                    pinned: params.get("pinned").and_then(Value::as_bool),
                };
                match self.db.upsert_personal_memory(upsert).await {
                    Ok(rec) => {
                        let ok = ActionResult::new(
                            request_id,
                            action_name,
                            ActionState::Succeeded,
                            Some(target_str),
                            Some(caller_role),
                            Some(json!({ "memory": rec })),
                            None,
                            Some(operation_id),
                            hop_count,
                            visited_roles,
                        );
                        self.emit_action_status(&ok);
                        ok
                    }
                    Err(err) => ActionResult::new(
                        request_id,
                        action_name,
                        ActionState::Failed,
                        Some(target_str),
                        Some(caller_role),
                        None,
                        Some(ActionError {
                            code: "MEMORY_SAVE_FAILED".to_string(),
                            message: err,
                            details: None,
                        }),
                        Some(operation_id),
                        hop_count,
                        visited_roles,
                    ),
                }
            }
            _ => ActionResult::rejected(
                request_id,
                action_name,
                Some(caller_role),
                Some(target_str),
                "UNKNOWN_ACTION",
                "Ação de memória desconhecida.",
                hop_count,
                visited_roles,
            ),
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn dispatch_workflow_action(
        self: &Arc<Self>,
        action_name: &str,
        params: Value,
        caller_role: String,
        target_str: String,
        request_id: String,
        operation_id: String,
        async_mode: bool,
        bounded_timeout: Duration,
        hop_count: u8,
        visited_roles: Vec<String>,
        permission_grant_id: Option<String>,
    ) -> ActionResult {
        let Some(engine) = self.workflow_engine.get().and_then(Weak::upgrade) else {
            let unavail = ActionResult::unavailable(
                request_id,
                action_name,
                Some(caller_role),
                Some(target_str),
                "WORKFLOW_ENGINE_UNAVAILABLE",
                "WorkflowEngine não está ligado ao ActionBus.",
                hop_count,
                visited_roles,
                Some(operation_id),
            );
            self.emit_action_status(&unavail);
            return unavail;
        };

        match action_name {
            "workflow.query" => {
                self.execute_workflow_query(
                    &engine,
                    &params,
                    caller_role,
                    target_str,
                    request_id,
                    operation_id,
                    hop_count,
                    visited_roles,
                )
                .await
            }
            "workflow.create" => {
                self.execute_workflow_create(
                    &engine,
                    &params,
                    caller_role,
                    target_str,
                    request_id,
                    operation_id,
                    hop_count,
                    visited_roles,
                )
                .await
            }
            "workflow.execute" => {
                self.execute_workflow_execute(
                    &engine,
                    &params,
                    caller_role,
                    target_str,
                    request_id,
                    operation_id,
                    async_mode,
                    bounded_timeout,
                    hop_count,
                    visited_roles,
                    permission_grant_id,
                )
                .await
            }
            _ => ActionResult::rejected(
                request_id,
                action_name,
                Some(caller_role),
                Some(target_str),
                "UNKNOWN_ACTION",
                "Ação de workflow desconhecida.",
                hop_count,
                visited_roles,
            ),
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn execute_workflow_query(
        &self,
        engine: &WorkflowEngine,
        params: &Value,
        caller_role: String,
        target_str: String,
        request_id: String,
        operation_id: String,
        hop_count: u8,
        visited_roles: Vec<String>,
    ) -> ActionResult {
        let op = params
            .get("operation")
            .and_then(Value::as_str)
            .unwrap_or("list");
        let res_val = match op {
            "list" => {
                let limit = params
                    .get("limit")
                    .and_then(Value::as_u64)
                    .unwrap_or(50) as usize;
                match engine.persistence.list_workflows().await {
                    Ok(mut items) => {
                        let total = items.len();
                        items.truncate(limit);
                        Ok(json!({ "workflows": items, "count": items.len(), "total": total }))
                    }
                    Err(e) => Err(("WORKFLOW_LIST_FAILED", e)),
                }
            }
            "get" => {
                let wf_id = params.get("workflow_id").and_then(Value::as_str).unwrap_or("");
                match engine.persistence.get_workflow_detail(wf_id).await {
                    Ok(Some(detail)) => Ok(json!({ "detail": detail })),
                    Ok(None) => Err(("WORKFLOW_NOT_FOUND", format!("Workflow `{wf_id}` não encontrado."))),
                    Err(e) => Err(("WORKFLOW_GET_FAILED", e)),
                }
            }
            "run_status" => {
                let run_id = params.get("run_id").and_then(Value::as_str).unwrap_or("");
                match engine.persistence.get_run_detail(run_id).await {
                    Ok(Some(detail)) => Ok(build_run_result_summary(&detail)),
                    Ok(None) => Err(("WORKFLOW_RUN_NOT_FOUND", format!("Execução `{run_id}` não encontrada."))),
                    Err(e) => Err(("WORKFLOW_RUN_GET_FAILED", e)),
                }
            }
            "approvals" => match engine.persistence.list_pending_approvals().await {
                Ok(approvals) => Ok(json!({ "pending_approvals": approvals, "count": approvals.len() })),
                Err(e) => Err(("WORKFLOW_APPROVAL_LIST_FAILED", e)),
            },
            _ => Err(("INVALID_ACTION_PARAMS", "Operação inválida.".to_string())),
        };

        match res_val {
            Ok(payload) => ActionResult::new(
                request_id,
                "workflow.query",
                ActionState::Succeeded,
                Some(target_str),
                Some(caller_role),
                Some(payload),
                None,
                Some(operation_id),
                hop_count,
                visited_roles,
            ),
            Err((code, msg)) => ActionResult::rejected(
                request_id,
                "workflow.query",
                Some(caller_role),
                Some(target_str),
                code,
                msg,
                hop_count,
                visited_roles,
            ),
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn execute_workflow_create(
        &self,
        engine: &WorkflowEngine,
        params: &Value,
        caller_role: String,
        target_str: String,
        request_id: String,
        operation_id: String,
        hop_count: u8,
        visited_roles: Vec<String>,
    ) -> ActionResult {
        let name = params
            .get("name")
            .or_else(|| params.get("title"))
            .and_then(Value::as_str)
            .map(str::trim)
            .unwrap_or("")
            .to_string();
        let description = params
            .get("description")
            .or_else(|| params.get("prompt"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();

        let compiled_def: Result<WorkflowDefinition, (String, String)> =
            if let Some(def_val) = params.get("definition").filter(|v| !v.is_null()) {
                serde_json::from_value::<WorkflowDefinition>(def_val.clone()).map_err(|e| {
                    (
                        "INVALID_WORKFLOW_DEFINITION".to_string(),
                        format!("Definição de workflow inválida: {e}"),
                    )
                })
            } else if let Some(steps_val) = params.get("steps").and_then(Value::as_array) {
                compile_conversational_workflow_steps(steps_val, &engine.registry)
            } else {
                Err((
                    "INVALID_WORKFLOW_DEFINITION".to_string(),
                    "É obrigatório fornecer 'definition' ou 'steps' estruturados.".to_string(),
                ))
            };

        let def = match compiled_def {
            Ok(d) => d,
            Err((code, msg)) => {
                return ActionResult::rejected(
                    request_id,
                    "workflow.create",
                    Some(caller_role),
                    Some(target_str),
                    code,
                    msg,
                    hop_count,
                    visited_roles,
                );
            }
        };

        if let Err((code, msg)) = validate_workflow_action_nodes(&def) {
            return ActionResult::rejected(
                request_id,
                "workflow.create",
                Some(caller_role),
                Some(target_str),
                code,
                msg,
                hop_count,
                visited_roles,
            );
        }

        let custom = engine
            .persistence
            .list_custom_node_types()
            .await
            .unwrap_or_default();
        let validation = validate_definition(&def, &engine.registry, &custom);
        if !validation.valid {
            let err_summary = validation
                .errors
                .iter()
                .map(|e| format!("[{}] {}", e.code, e.message))
                .collect::<Vec<_>>()
                .join("; ");
            return ActionResult::rejected(
                request_id,
                "workflow.create",
                Some(caller_role),
                Some(target_str),
                "INVALID_WORKFLOW_DEFINITION",
                format!("Workflow inválido: {err_summary}"),
                hop_count,
                visited_roles,
            );
        }

        match engine
            .persistence
            .create_workflow(
                name,
                description,
                Some(def),
                Some(validation),
                "conversational".into(),
            )
            .await
        {
            Ok(detail) => {
                let res_payload = json!({
                    "workflow_id": detail.workflow.id,
                    "name": detail.workflow.name,
                    "description": detail.workflow.description,
                    "status": detail.workflow.status.as_str(),
                    "version_id": detail.current_version.as_ref().map(|v| v.id.clone()),
                    "version_number": detail.current_version.as_ref().map(|v| v.version_number),
                    "node_count": detail.current_version.as_ref().map(|v| v.definition.nodes.len()).unwrap_or(0),
                    "edge_count": detail.current_version.as_ref().map(|v| v.definition.edges.len()).unwrap_or(0),
                    "valid": true,
                    "detail": detail,
                });
                let res = ActionResult::new(
                    request_id,
                    "workflow.create",
                    ActionState::Succeeded,
                    Some(target_str),
                    Some(caller_role),
                    Some(res_payload),
                    None,
                    Some(operation_id),
                    hop_count,
                    visited_roles,
                );
                self.emit_action_status(&res);
                res
            }
            Err(e) => ActionResult::new(
                request_id,
                "workflow.create",
                ActionState::Failed,
                Some(target_str),
                Some(caller_role),
                None,
                Some(ActionError {
                    code: "WORKFLOW_CREATE_FAILED".to_string(),
                    message: e,
                    details: None,
                }),
                Some(operation_id),
                hop_count,
                visited_roles,
            ),
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn execute_workflow_execute(
        self: &Arc<Self>,
        engine: &Arc<WorkflowEngine>,
        params: &Value,
        caller_role: String,
        target_str: String,
        request_id: String,
        operation_id: String,
        async_mode: bool,
        bounded_timeout: Duration,
        hop_count: u8,
        visited_roles: Vec<String>,
        permission_grant_id: Option<String>,
    ) -> ActionResult {
        let op = params
            .get("operation")
            .and_then(Value::as_str)
            .unwrap_or("start");

        if op == "cancel" {
            let run_id = params.get("run_id").and_then(Value::as_str).unwrap_or("");
            if let Err(e) = engine.dag.cancel_run(run_id).await {
                return ActionResult::rejected(
                    request_id,
                    "workflow.execute",
                    Some(caller_role),
                    Some(target_str),
                    "WORKFLOW_RUN_CANCEL_FAILED",
                    e,
                    hop_count,
                    visited_roles,
                );
            }
            let summary = match engine.persistence.get_run_detail(run_id).await {
                Ok(Some(detail)) => build_run_result_summary(&detail),
                _ => json!({ "run_id": run_id, "status": "cancelled" }),
            };
            let res = ActionResult::new(
                request_id,
                "workflow.execute",
                ActionState::Succeeded,
                Some(target_str),
                Some(caller_role),
                Some(summary),
                None,
                Some(operation_id),
                hop_count,
                visited_roles,
            );
            self.emit_action_status(&res);
            return res;
        }

        if op == "resume" {
            let run_id = params
                .get("run_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let detail = match engine.persistence.get_run_detail(&run_id).await {
                Ok(Some(d)) => d,
                Ok(None) => {
                    return ActionResult::rejected(
                        request_id,
                        "workflow.execute",
                        Some(caller_role),
                        Some(target_str),
                        "WORKFLOW_RUN_NOT_FOUND",
                        format!("Execução `{run_id}` não encontrada."),
                        hop_count,
                        visited_roles,
                    );
                }
                Err(e) => {
                    return ActionResult::new(
                        request_id,
                        "workflow.execute",
                        ActionState::Failed,
                        Some(target_str),
                        Some(caller_role),
                        None,
                        Some(ActionError {
                            code: "WORKFLOW_RUN_GET_FAILED".to_string(),
                            message: e,
                            details: None,
                        }),
                        Some(operation_id),
                        hop_count,
                        visited_roles,
                    );
                }
            };

            let pending_apps: Vec<_> = detail
                .approvals
                .iter()
                .filter(|a| a.status == "pending")
                .cloned()
                .collect();
            if !pending_apps.is_empty() {
                let first_perm = pending_apps
                    .first()
                    .map(|a| a.permission_request_id.clone());
                let mut payload = build_run_result_summary(&detail);
                if let Some(obj) = payload.as_object_mut() {
                    obj.insert("permission_request_id".into(), json!(first_perm));
                }
                return ActionResult::new(
                    request_id,
                    "workflow.execute",
                    ActionState::WaitingApproval,
                    Some(target_str),
                    Some(caller_role),
                    Some(payload),
                    None,
                    Some(operation_id),
                    hop_count,
                    visited_roles,
                );
            }

            if detail.run.status.is_terminal() {
                let state = match detail.run.status {
                    RunStatus::Completed => ActionState::Succeeded,
                    RunStatus::Cancelled => ActionState::Cancelled,
                    _ => ActionState::Failed,
                };
                return ActionResult::new(
                    request_id,
                    "workflow.execute",
                    state,
                    Some(target_str),
                    Some(caller_role),
                    Some(build_run_result_summary(&detail)),
                    None,
                    Some(operation_id),
                    hop_count,
                    visited_roles,
                );
            }

            return self
                .launch_and_track_workflow_run(
                    Arc::clone(engine),
                    detail.run.workflow_id,
                    run_id,
                    caller_role,
                    target_str,
                    request_id,
                    operation_id,
                    async_mode,
                    bounded_timeout,
                    hop_count,
                    visited_roles,
                )
                .await;
        }

        let workflow_id = params
            .get("workflow_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .unwrap_or("")
            .to_string();
        let mode = params
            .get("mode")
            .and_then(Value::as_str)
            .unwrap_or("live")
            .to_string();
        let allow_concurrent = params
            .get("allow_concurrent")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let idempotency_key = params
            .get("idempotency_key")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let payload = params
            .get("payload")
            .or_else(|| params.get("params"))
            .cloned()
            .unwrap_or_else(|| json!({}));

        let detail = match engine.persistence.get_workflow_detail(&workflow_id).await {
            Ok(Some(d)) => d,
            Ok(None) => {
                return ActionResult::rejected(
                    request_id,
                    "workflow.execute",
                    Some(caller_role),
                    Some(target_str),
                    "WORKFLOW_NOT_FOUND",
                    format!("Workflow `{workflow_id}` não encontrado."),
                    hop_count,
                    visited_roles,
                );
            }
            Err(e) => {
                return ActionResult::new(
                    request_id,
                    "workflow.execute",
                    ActionState::Failed,
                    Some(target_str),
                    Some(caller_role),
                    None,
                    Some(ActionError {
                        code: "WORKFLOW_GET_FAILED".to_string(),
                        message: e,
                        details: None,
                    }),
                    Some(operation_id),
                    hop_count,
                    visited_roles,
                );
            }
        };

        if let Some(ref idem) = idempotency_key {
            if let Ok(Some(existing)) = engine.persistence.find_run_by_idempotency_key(idem).await {
                return ActionResult::rejected(
                    request_id,
                    "workflow.execute",
                    Some(caller_role),
                    Some(target_str),
                    "DUPLICATE_WORKFLOW_RUN",
                    format!(
                        "Execução duplicada bloqueada para idempotency_key `{idem}` (run existente `{}`).",
                        existing.id
                    ),
                    hop_count,
                    visited_roles,
                );
            }
        }

        if !allow_concurrent {
            if let Ok(active_runs) = engine
                .persistence
                .list_active_runs_for_workflow(&workflow_id)
                .await
            {
                if let Some(active) = active_runs.first() {
                    return ActionResult::new(
                        request_id,
                        "workflow.execute",
                        ActionState::Rejected,
                        Some(target_str),
                        Some(caller_role),
                        Some(json!({
                            "existing_run_id": active.id,
                            "existing_status": active.status.as_str(),
                            "workflow_id": workflow_id,
                        })),
                        Some(ActionError {
                            code: "DUPLICATE_WORKFLOW_RUN".to_string(),
                            message: format!(
                                "Já existe uma execução ativa (`{}` em estado `{}`) para o workflow `{workflow_id}`.",
                                active.id,
                                active.status.as_str()
                            ),
                            details: None,
                        }),
                        None,
                        hop_count,
                        visited_roles,
                    );
                }
            }
        }

        let ver_id_opt = if mode == "live" {
            detail
                .workflow
                .active_version_id
                .clone()
                .or_else(|| detail.workflow.current_draft_version_id.clone())
        } else {
            detail.workflow.current_draft_version_id.clone()
        };
        let Some(ver_id) = ver_id_opt else {
            return ActionResult::rejected(
                request_id,
                "workflow.execute",
                Some(caller_role),
                Some(target_str),
                "INVALID_WORKFLOW_DEFINITION",
                "Workflow não possui versão gravada para executar.",
                hop_count,
                visited_roles,
            );
        };
        let Ok(Some(ver)) = engine.persistence.get_version(&ver_id).await else {
            return ActionResult::rejected(
                request_id,
                "workflow.execute",
                Some(caller_role),
                Some(target_str),
                "INVALID_WORKFLOW_DEFINITION",
                "Versão do workflow não encontrada.",
                hop_count,
                visited_roles,
            );
        };

        if let Err((code, msg)) = validate_workflow_action_nodes(&ver.definition) {
            return ActionResult::rejected(
                request_id,
                "workflow.execute",
                Some(caller_role),
                Some(target_str),
                code,
                msg,
                hop_count,
                visited_roles,
            );
        }
        let custom = engine
            .persistence
            .list_custom_node_types()
            .await
            .unwrap_or_default();
        let val_rep = validate_definition(&ver.definition, &engine.registry, &custom);
        if !val_rep.valid {
            let err_summary = val_rep
                .errors
                .iter()
                .map(|e| e.message.as_str())
                .collect::<Vec<_>>()
                .join("; ");
            return ActionResult::rejected(
                request_id,
                "workflow.execute",
                Some(caller_role),
                Some(target_str),
                "INVALID_WORKFLOW_DEFINITION",
                format!("Workflow inválido para execução: {err_summary}"),
                hop_count,
                visited_roles,
            );
        }

        let initial_ctx = json!({
            "trigger": {
                "kind": "action_bus",
                "mode": mode,
                "payload": payload,
                "caller_role": caller_role,
                "origin_request_id": request_id,
                "operation_id": operation_id,
                "permission_request_id": permission_grant_id,
            }
        });

        let run = match engine
            .persistence
            .create_run(
                &workflow_id,
                &ver.id,
                None,
                "manual",
                &mode,
                idempotency_key,
                initial_ctx,
            )
            .await
        {
            Ok(r) => r,
            Err(e) => {
                let code = if e.starts_with("DUPLICATE_IDEMPOTENCY_KEY")
                    || e.starts_with("CONCURRENCY_LIMIT_REACHED")
                {
                    "DUPLICATE_WORKFLOW_RUN"
                } else {
                    "WORKFLOW_RUN_START_FAILED"
                };
                return ActionResult::rejected(
                    request_id,
                    "workflow.execute",
                    Some(caller_role),
                    Some(target_str),
                    code,
                    e,
                    hop_count,
                    visited_roles,
                );
            }
        };

        engine.monitor.emit_run_update(&run);

        self.launch_and_track_workflow_run(
            Arc::clone(engine),
            workflow_id,
            run.id,
            caller_role,
            target_str,
            request_id,
            operation_id,
            async_mode,
            bounded_timeout,
            hop_count,
            visited_roles,
        )
        .await
    }

    #[allow(clippy::too_many_arguments)]
    async fn launch_and_track_workflow_run(
        self: &Arc<Self>,
        engine: Arc<WorkflowEngine>,
        workflow_id: String,
        run_id: String,
        caller_role: String,
        target_str: String,
        request_id: String,
        operation_id: String,
        async_mode: bool,
        bounded_timeout: Duration,
        hop_count: u8,
        visited_roles: Vec<String>,
    ) -> ActionResult {
        let (cancel_tx, cancel_rx) = oneshot::channel::<String>();
        let initial_state = if async_mode {
            ActionState::Accepted
        } else {
            ActionState::Running
        };

        let initial_snapshot = ActionResult::new(
            request_id.clone(),
            "workflow.execute",
            initial_state,
            Some(target_str.clone()),
            Some(caller_role.clone()),
            Some(json!({
                "workflow_id": workflow_id,
                "run_id": run_id,
                "status": "running",
            })),
            None,
            Some(operation_id.clone()),
            hop_count,
            visited_roles.clone(),
        );

        {
            let mut st = self.state.lock().await;
            st.prune_if_needed();
            st.active_traces.insert(
                request_id.clone(),
                ActiveTrace {
                    hop_count,
                    visited_roles,
                },
            );
            st.request_to_op
                .insert(request_id.clone(), operation_id.clone());
            st.insertion_order.push_back(operation_id.clone());
            st.operations.insert(
                operation_id.clone(),
                TrackedOperation {
                    snapshot: initial_snapshot.clone(),
                    worker_target_role: None,
                    worker_req_id: None,
                    workflow_run_id: Some(run_id.clone()),
                    cancel_tx: Some(cancel_tx),
                },
            );
        }

        self.emit_action_status(&initial_snapshot);

        if async_mode {
            let bus = Arc::clone(self);
            let op_id_bg = operation_id.clone();
            let req_id_bg = request_id.clone();
            let wf_id_bg = workflow_id.clone();
            let run_id_bg = run_id.clone();
            tokio::spawn(async move {
                {
                    let mut st = bus.state.lock().await;
                    if let Some(op) = st.operations.get_mut(&op_id_bg) {
                        if op.snapshot.state == ActionState::Accepted {
                            op.snapshot.state = ActionState::Running;
                            op.snapshot.timestamp = chrono::Utc::now().to_rfc3339();
                            let snap = op.snapshot.clone();
                            drop(st);
                            bus.emit_action_status(&snap);
                        }
                    }
                }
                let _ = bus
                    .drive_and_finalize_workflow_run(
                        engine,
                        &wf_id_bg,
                        &run_id_bg,
                        &req_id_bg,
                        &op_id_bg,
                        bounded_timeout,
                        cancel_rx,
                    )
                    .await;
            });
            return initial_snapshot;
        }

        self.drive_and_finalize_workflow_run(
            engine,
            &workflow_id,
            &run_id,
            &request_id,
            &operation_id,
            bounded_timeout,
            cancel_rx,
        )
        .await
    }

    #[allow(clippy::too_many_arguments)]
    async fn drive_and_finalize_workflow_run(
        &self,
        engine: Arc<WorkflowEngine>,
        workflow_id: &str,
        run_id: &str,
        request_id: &str,
        operation_id: &str,
        bounded_timeout: Duration,
        mut cancel_rx: oneshot::Receiver<String>,
    ) -> ActionResult {
        let mut dag_fut = Box::pin(engine.dag.execute_run(run_id, None));
        let timer = tokio::time::sleep(bounded_timeout);
        tokio::pin!(timer);

        tokio::select! {
            cancel_res = &mut cancel_rx => {
                let reason = cancel_res.unwrap_or_else(|_| "user_cancelled".to_string());
                let _ = engine.dag.cancel_run(run_id).await;
                let summary = engine.persistence.get_run_detail(run_id).await.ok().flatten().map(|d| build_run_result_summary(&d));
                self.finalize_operation(
                    request_id,
                    operation_id,
                    ActionState::Cancelled,
                    summary,
                    Some(ActionError {
                        code: "CANCELLED".to_string(),
                        message: format!("Execução do workflow cancelada ({reason})."),
                        details: None,
                    }),
                ).await
            }
            _ = &mut timer => {
                let _ = engine.dag.cancel_run(run_id).await;
                let summary = engine.persistence.get_run_detail(run_id).await.ok().flatten().map(|d| build_run_result_summary(&d));
                self.finalize_operation(
                    request_id,
                    operation_id,
                    ActionState::Failed,
                    summary,
                    Some(ActionError {
                        code: "ACTION_TIMEOUT".to_string(),
                        message: format!(
                            "Tempo limite de {}ms excedido na execução do workflow `{workflow_id}`.",
                            bounded_timeout.as_millis()
                        ),
                        details: None,
                    }),
                ).await
            }
            dag_res = &mut dag_fut => {
                match dag_res {
                    Err(err) => {
                        let summary = engine.persistence.get_run_detail(run_id).await.ok().flatten().map(|d| build_run_result_summary(&d));
                        self.finalize_operation(
                            request_id,
                            operation_id,
                            ActionState::Failed,
                            summary,
                            Some(ActionError {
                                code: "WORKFLOW_EXECUTION_FAILED".to_string(),
                                message: err,
                                details: None,
                            }),
                        ).await
                    }
                    Ok(run_status) => {
                        let detail_opt = engine.persistence.get_run_detail(run_id).await.ok().flatten();
                        let summary = detail_opt
                            .as_ref()
                            .map(build_run_result_summary)
                            .unwrap_or_else(|| json!({
                                "workflow_id": workflow_id,
                                "run_id": run_id,
                                "status": run_status.as_str(),
                            }));
                        match run_status {
                            RunStatus::Completed => {
                                self.finalize_operation(
                                    request_id,
                                    operation_id,
                                    ActionState::Succeeded,
                                    Some(summary),
                                    None,
                                ).await
                            }
                            RunStatus::WaitingApproval => {
                                self.finalize_operation(
                                    request_id,
                                    operation_id,
                                    ActionState::WaitingApproval,
                                    Some(summary),
                                    None,
                                ).await
                            }
                            RunStatus::Cancelled => {
                                self.finalize_operation(
                                    request_id,
                                    operation_id,
                                    ActionState::Cancelled,
                                    Some(summary),
                                    Some(ActionError {
                                        code: "CANCELLED".to_string(),
                                        message: "Execução do workflow cancelada.".to_string(),
                                        details: None,
                                    }),
                                ).await
                            }
                            RunStatus::Failed | RunStatus::Paused | RunStatus::Pending | RunStatus::Running => {
                                let err_msg = detail_opt
                                    .as_ref()
                                    .and_then(|d| {
                                        d.steps
                                            .iter()
                                            .find_map(|s| s.error_message.clone())
                                            .or_else(|| d.run.error_summary.clone())
                                    })
                                    .unwrap_or_else(|| format!("Workflow terminou em estado `{}`.", run_status.as_str()));
                                self.finalize_operation(
                                    request_id,
                                    operation_id,
                                    ActionState::Failed,
                                    Some(summary),
                                    Some(ActionError {
                                        code: "WORKFLOW_EXECUTION_FAILED".to_string(),
                                        message: err_msg,
                                        details: None,
                                    }),
                                ).await
                            }
                        }
                    }
                }
            }
        }
    }

    async fn resolve_trace_context(
        &self,
        caller_role: &str,
        trace_val: Option<&Value>,
    ) -> (u8, Vec<String>) {
        let mut hop_count: u8 = 0;
        let mut visited: Vec<String> = Vec::new();
        let mut seen: HashSet<String> = HashSet::new();

        if let Some(trace_obj) = trace_val.and_then(Value::as_object) {
            if let Some(parent_req) = trace_obj
                .get("parent_request_id")
                .or_else(|| trace_obj.get("origin_request_id"))
                .and_then(Value::as_str)
            {
                let st = self.state.lock().await;
                if let Some(server_trace) = st.active_traces.get(parent_req) {
                    hop_count = hop_count.max(server_trace.hop_count);
                    for role in &server_trace.visited_roles {
                        if seen.insert(role.clone()) {
                            visited.push(role.clone());
                        }
                    }
                }
            }
            if let Some(claimed_hop) = trace_obj.get("hop_count").and_then(Value::as_u64) {
                hop_count = hop_count.max(claimed_hop.min(u8::MAX as u64) as u8);
            }
            if let Some(arr) = trace_obj.get("visited_roles").and_then(Value::as_array) {
                for item in arr {
                    if let Some(r) = item.as_str() {
                        let r_clean = r.trim().to_string();
                        if !r_clean.is_empty() && seen.insert(r_clean.clone()) {
                            visited.push(r_clean);
                        }
                    }
                }
            }
        }

        if seen.insert(caller_role.to_string()) {
            visited.push(caller_role.to_string());
        }
        (hop_count, visited)
    }

    #[allow(clippy::too_many_arguments)]
    async fn execute_tracked_operation(
        &self,
        supervisor: Arc<WorkerSupervisor>,
        target_role: WorkerPoolRole,
        action_name: &str,
        request_id: &str,
        operation_id: &str,
        envelope: Value,
        bounded_timeout: Duration,
        mut cancel_rx: oneshot::Receiver<String>,
    ) -> ActionResult {
        let start_res = supervisor
            .start_streaming(
                target_role,
                "domain.execute_action",
                envelope,
                bounded_timeout,
            )
            .await;

        let (worker_req_id, mut stream_rx, response_fut) = match start_res {
            Ok(tuple) => tuple,
            Err(err) => {
                let failed = self
                    .finalize_operation(
                        request_id,
                        operation_id,
                        rpc_error_state(&err),
                        None,
                        Some(ActionError {
                            code: rpc_error_code(&err),
                            message: err.to_string(),
                            details: None,
                        }),
                    )
                    .await;
                return failed;
            }
        };

        // Record worker_req_id and mark RUNNING if still ACCEPTED.
        {
            let mut st = self.state.lock().await;
            if let Some(op) = st.operations.get_mut(operation_id) {
                op.worker_req_id = Some(worker_req_id.clone());
                if op.snapshot.state == ActionState::Accepted {
                    op.snapshot.state = ActionState::Running;
                    op.snapshot.timestamp = chrono::Utc::now().to_rfc3339();
                    let snap = op.snapshot.clone();
                    drop(st);
                    self.emit_action_status(&snap);
                }
            }
        }

        // Drain worker progress/chunks in background while racing response vs cancel vs timeout.
        let sink_clone = self.event_sink.clone();
        let op_id_for_stream = operation_id.to_string();
        let req_id_for_stream = request_id.to_string();
        let action_for_stream = action_name.to_string();
        let target_str = target_role.as_str().to_string();
        let stream_drain = tokio::spawn(async move {
            while let Some(ev) = stream_rx.recv().await {
                if let (Some(sink), WorkerStreamEvent::Progress { stage, message, .. }) =
                    (&sink_clone, ev)
                {
                    sink(json!({
                        "type": "action_status",
                        "request_id": req_id_for_stream,
                        "operation_id": op_id_for_stream,
                        "action": action_for_stream,
                        "state": "RUNNING",
                        "target_role": target_str,
                        "stage": stage,
                        "message": message,
                        "timestamp": chrono::Utc::now().to_rfc3339(),
                    }));
                }
            }
        });

        let outcome = tokio::select! {
            cancel_res = &mut cancel_rx => {
                let reason = cancel_res.unwrap_or_else(|_| "user_cancelled".to_string());
                let _ = supervisor.cancel_task(target_role, &worker_req_id, &reason).await;
                stream_drain.abort();
                self.finalize_operation(
                    request_id,
                    operation_id,
                    ActionState::Cancelled,
                    None,
                    Some(ActionError {
                        code: "CANCELLED".to_string(),
                        message: format!("Operação cancelada ({reason})."),
                        details: None,
                    }),
                ).await
            }
            timed = timeout(bounded_timeout, response_fut) => {
                stream_drain.abort();
                match timed {
                    Err(_) => {
                        let _ = supervisor.cancel_task(target_role, &worker_req_id, "action_timeout").await;
                        self.finalize_operation(
                            request_id,
                            operation_id,
                            ActionState::Failed,
                            None,
                            Some(ActionError {
                                code: "ACTION_TIMEOUT".to_string(),
                                message: format!(
                                    "Tempo limite de {}ms excedido na execução de '{}'.",
                                    bounded_timeout.as_millis(),
                                    action_name
                                ),
                                details: None,
                            }),
                        ).await
                    }
                    Ok(Err(rpc_err)) => {
                        self.finalize_operation(
                            request_id,
                            operation_id,
                            rpc_error_state(&rpc_err),
                            None,
                            Some(ActionError {
                                code: rpc_error_code(&rpc_err),
                                message: rpc_err.to_string(),
                                details: None,
                            }),
                        ).await
                    }
                    Ok(Ok(worker_val)) => {
                        let (state, result_payload, err_payload) = parse_worker_action_payload(worker_val);
                        self.finalize_operation(
                            request_id,
                            operation_id,
                            state,
                            result_payload,
                            err_payload,
                        ).await
                    }
                }
            }
        };

        outcome
    }

    async fn finalize_operation(
        &self,
        request_id: &str,
        operation_id: &str,
        state: ActionState,
        result: Option<Value>,
        error: Option<ActionError>,
    ) -> ActionResult {
        let snapshot = {
            let mut st = self.state.lock().await;
            st.active_traces.remove(request_id);
            if let Some(op) = st.operations.get_mut(operation_id) {
                op.cancel_tx.take();
                if !op.snapshot.state.is_terminal() {
                    op.snapshot.state = state;
                    op.snapshot.result = result;
                    op.snapshot.error = error;
                    op.snapshot.timestamp = chrono::Utc::now().to_rfc3339();
                }
                op.snapshot.clone()
            } else {
                ActionResult::new(
                    request_id,
                    "unknown",
                    state,
                    None,
                    None,
                    result,
                    error,
                    Some(operation_id.to_string()),
                    0,
                    vec![],
                )
            }
        };
        self.emit_action_status(&snapshot);
        snapshot
    }

    async fn handle_status(&self, req: ReverseRequest) -> Result<Value, RpcRemoteError> {
        let obj = req.params.as_object().ok_or_else(|| RpcRemoteError {
            code: -32602,
            message: "Parâmetros de action.status têm de ser um objeto JSON".to_string(),
            data: None,
        })?;
        let operation_id = obj
            .get("operation_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let request_id = obj
            .get("request_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());

        let st = self.state.lock().await;
        let found = if let Some(op_id) = operation_id {
            st.operations.get(op_id).map(|op| op.snapshot.clone())
        } else if let Some(req_id) = request_id {
            st.request_to_op
                .get(req_id)
                .and_then(|op_id| st.operations.get(op_id))
                .map(|op| op.snapshot.clone())
        } else {
            return Err(RpcRemoteError {
                code: -32602,
                message: "'operation_id' ou 'request_id' é obrigatório em action.status".to_string(),
                data: None,
            });
        };

        let result = found.ok_or_else(|| RpcRemoteError {
            code: -32602,
            message: "Operação não encontrada".to_string(),
            data: None,
        })?;
        serde_json::to_value(result).map_err(internal_ser_err)
    }

    async fn cancel_operation_inner(
        &self,
        operation_id: &str,
        reason: &str,
    ) -> Result<ActionResult, RpcRemoteError> {
        let trimmed_op = operation_id.trim();
        if trimmed_op.is_empty() {
            return Err(RpcRemoteError {
                code: -32602,
                message: "'operation_id' é obrigatório em action.cancel".to_string(),
                data: None,
            });
        }
        let cleaned_reason = if reason.trim().is_empty() {
            "user_cancelled".to_string()
        } else {
            reason.trim().to_string()
        };

        let (already_terminal, cancel_tx, worker_target, worker_req_id, wf_run_id, snapshot) = {
            let mut st = self.state.lock().await;
            let Some(op) = st.operations.get_mut(trimmed_op) else {
                return Err(RpcRemoteError {
                    code: -32602,
                    message: format!("Operação '{trimmed_op}' não encontrada"),
                    data: None,
                });
            };
            if op.snapshot.state.is_terminal() {
                (true, None, None, None, None, op.snapshot.clone())
            } else {
                let tx = op.cancel_tx.take();
                let target = op.worker_target_role;
                let wreq = op.worker_req_id.clone();
                let wf_rid = op.workflow_run_id.clone();
                op.snapshot.state = ActionState::Cancelled;
                op.snapshot.error = Some(ActionError {
                    code: "CANCELLED".to_string(),
                    message: format!("Operação cancelada ({cleaned_reason})."),
                    details: None,
                });
                op.snapshot.timestamp = chrono::Utc::now().to_rfc3339();
                let snap = op.snapshot.clone();
                let req_id_for_trace = snap.request_id.clone();
                st.active_traces.remove(&req_id_for_trace);
                (false, tx, target, wreq, wf_rid, snap)
            }
        };

        if !already_terminal {
            if let Some(tx) = cancel_tx {
                let _ = tx.send(cleaned_reason.clone());
            }
            if let (Some(wf_rid), Some(engine)) = (
                wf_run_id,
                self.workflow_engine.get().and_then(Weak::upgrade),
            ) {
                let _ = engine.dag.cancel_run(&wf_rid).await;
            }
            if let (Some(sup), Some(role), Some(wreq)) =
                (self.supervisor.upgrade(), worker_target, worker_req_id)
            {
                let _ = sup.cancel_task(role, &wreq, &cleaned_reason).await;
            }
            self.emit_action_status(&snapshot);
        }

        Ok(snapshot)
    }

    /// Returns a point-in-time snapshot of all tracked Action Bus operations for frontend reconciliation.
    pub async fn list_operations_snapshot(&self) -> Vec<ActionResult> {
        let st = self.state.lock().await;
        let mut ops: Vec<ActionResult> = st
            .operations
            .values()
            .map(|entry| entry.snapshot.clone())
            .collect();
        ops.sort_by(|a, b| b.timestamp.cmp(&a.timestamp));
        ops
    }

    /// Cancels an active Action Bus operation explicitly requested by the UI operator.
    pub async fn cancel_operation_from_ui(
        &self,
        operation_id: &str,
        reason: &str,
    ) -> Result<ActionResult, RpcRemoteError> {
        self.cancel_operation_inner(operation_id, reason).await
    }

    async fn handle_cancel(&self, req: ReverseRequest) -> Result<Value, RpcRemoteError> {
        let obj = req.params.as_object().ok_or_else(|| RpcRemoteError {
            code: -32602,
            message: "Parâmetros de action.cancel têm de ser um objeto JSON".to_string(),
            data: None,
        })?;
        let operation_id = obj
            .get("operation_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| RpcRemoteError {
                code: -32602,
                message: "'operation_id' é obrigatório em action.cancel".to_string(),
                data: None,
            })?;
        let reason = obj
            .get("reason")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("user_cancelled");

        let snapshot = self.cancel_operation_inner(operation_id, reason).await?;
        serde_json::to_value(snapshot).map_err(internal_ser_err)
    }

    fn handle_ui_emit_event(&self, req: &ReverseRequest) -> Result<Value, RpcRemoteError> {
        let obj = req.params.as_object().ok_or_else(|| RpcRemoteError {
            code: -32602,
            message: "Parâmetros de ui.emit_event têm de ser um objeto JSON".to_string(),
            data: None,
        })?;
        for key in obj.keys() {
            if !matches!(key.as_str(), "event_type" | "payload") {
                return Err(RpcRemoteError {
                    code: -32602,
                    message: format!("Campo não permitido em ui.emit_event: '{key}'"),
                    data: None,
                });
            }
        }
        let event_type = obj
            .get("event_type")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| RpcRemoteError {
                code: -32602,
                message: "'event_type' é obrigatório em ui.emit_event".to_string(),
                data: None,
            })?;

        // Strictly state/progress notification events ONLY — execution/navigation commands are blocked.
        const ALLOWED_UI_STATE_EVENTS: &[&str] = &[
            "voice_status",
            "action_status",
            "study_operation_status",
            "mission_understanding",
            "chat",
            "system",
            "state",
        ];
        if !ALLOWED_UI_STATE_EVENTS.contains(&event_type) {
            return Err(RpcRemoteError {
                code: -32003,
                message: format!(
                    "Tipo de evento '{event_type}' não é permitido via ui.emit_event (apenas eventos de estado/notificação)."
                ),
                data: None,
            });
        }

        let mut event = match obj.get("payload") {
            Some(v) => v
                .as_object()
                .cloned()
                .ok_or_else(|| RpcRemoteError {
                    code: -32602,
                    message: "'payload' em ui.emit_event tem de ser um objeto JSON".to_string(),
                    data: None,
                })?,
            None => serde_json::Map::new(),
        };

        const FORBIDDEN_UI_PAYLOAD_KEYS: &[&str] = &[
            "execute",
            "execute_action",
            "command",
            "run_command",
            "ui_action",
            "permission_decision",
            "user_decision",
            "approved",
            "approved_override",
            "pre_approved",
            "risk_level",
            "caller_role",
            "source_role",
        ];
        for key in event.keys() {
            if FORBIDDEN_UI_PAYLOAD_KEYS.contains(&key.as_str()) {
                return Err(RpcRemoteError {
                    code: -32003,
                    message: format!(
                        "Campo de execução ou autoridade não permitido em ui.emit_event payload: '{key}'"
                    ),
                    data: None,
                });
            }
        }

        if event_type == "action_status" {
            let has_id = event
                .get("request_id")
                .or_else(|| event.get("operation_id"))
                .and_then(Value::as_str)
                .map(str::trim)
                .is_some_and(|s| !s.is_empty());
            let has_action = event
                .get("action")
                .and_then(Value::as_str)
                .map(str::trim)
                .is_some_and(|s| !s.is_empty());
            let valid_state = event
                .get("state")
                .and_then(Value::as_str)
                .is_some_and(|s| {
                    matches!(
                        s,
                        "ACCEPTED"
                            | "RUNNING"
                            | "WAITING_APPROVAL"
                            | "SUCCEEDED"
                            | "FAILED"
                            | "REJECTED"
                            | "UNAVAILABLE"
                            | "NOT_IMPLEMENTED"
                            | "CANCELLED"
                    )
                });
            if !has_id || !has_action || !valid_state {
                return Err(RpcRemoteError {
                    code: -32602,
                    message: "Payload de action_status inválido em ui.emit_event".to_string(),
                    data: None,
                });
            }
        }

        let serialized_len = serde_json::to_vec(&Value::Object(event.clone()))
            .map(|v| v.len())
            .unwrap_or(usize::MAX);
        if serialized_len > MAX_UI_EVENT_BYTES {
            return Err(RpcRemoteError {
                code: -32602,
                message: format!("Payload do evento excede limite de {MAX_UI_EVENT_BYTES} bytes"),
                data: None,
            });
        }

        event.insert("type".to_string(), Value::String(event_type.to_string()));
        event.insert(
            "source_role".to_string(),
            Value::String(req.caller_role.clone()),
        );
        event.insert(
            "timestamp".to_string(),
            Value::String(chrono::Utc::now().to_rfc3339()),
        );

        let emitted = if let Some(sink) = &self.event_sink {
            sink(Value::Object(event.clone()));
            true
        } else {
            false
        };

        Ok(json!({
            "emitted": emitted,
            "event_type": event_type,
            "source_role": req.caller_role,
        }))
    }
}

pub async fn handle_settings_get(
    db: &SqliteDatabase,
    req: &ReverseRequest,
) -> Result<Value, RpcRemoteError> {
    let obj = req.params.as_object().ok_or_else(|| RpcRemoteError {
        code: -32602,
        message: "Parâmetros de settings.get têm de ser um objeto JSON".to_string(),
        data: None,
    })?;
    reject_unknown_keys(obj, &["key"]).map_err(|msg| RpcRemoteError {
        code: -32602,
        message: msg,
        data: None,
    })?;
    let key = obj
        .get("key")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| RpcRemoteError {
            code: -32602,
            message: "'key' é obrigatório em settings.get".to_string(),
            data: None,
        })?;

    const ALLOWED_READ_KEYS: &[&str] = &[
        "obsidian_vault_path",
        "gemini_live_voice",
        "voice_capture_mode",
        "voice_language",
        "voice_confirmation_mode",
        "voice_auto_readonly",
        "voice_auto_execute_local_apps",
        "ui_theme",
        "ui_locale",
    ];
    if !ALLOWED_READ_KEYS.contains(&key) {
        return Err(RpcRemoteError {
            code: -32003,
            message: format!("Chave de definição '{key}' não permitida para leitura via worker"),
            data: None,
        });
    }

    let val = db
        .get_app_setting(key)
        .await
        .map_err(|err| RpcRemoteError {
            code: -32010,
            message: err,
            data: None,
        })?;

    Ok(json!({
        "key": key,
        "found": val.is_some(),
        "value": val,
    }))
}

pub async fn handle_settings_set(
    db: &SqliteDatabase,
    req: &ReverseRequest,
) -> Result<Value, RpcRemoteError> {
    let obj = req.params.as_object().ok_or_else(|| RpcRemoteError {
        code: -32602,
        message: "Parâmetros de settings.set têm de ser um objeto JSON".to_string(),
        data: None,
    })?;
    reject_unknown_keys(obj, &["key", "value"]).map_err(|msg| RpcRemoteError {
        code: -32602,
        message: msg,
        data: None,
    })?;
    let key = obj
        .get("key")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| RpcRemoteError {
            code: -32602,
            message: "'key' é obrigatório em settings.set".to_string(),
            data: None,
        })?;

    // Strict write allowlist: security-sensitive settings (obsidian_vault_path, voice_confirmation_mode, etc.)
    // cannot be modified by workers over Reverse-RPC.
    const ALLOWED_WRITE_KEYS: &[&str] = &[
        "gemini_live_voice",
        "voice_capture_mode",
        "voice_language",
        "ui_theme",
        "ui_locale",
    ];
    if !ALLOWED_WRITE_KEYS.contains(&key) {
        return Err(RpcRemoteError {
            code: -32003,
            message: format!("Escrita na definição '{key}' bloqueada para workers via Reverse-RPC"),
            data: None,
        });
    }

    let Some(raw_val) = obj.get("value") else {
        return Err(RpcRemoteError {
            code: -32602,
            message: "'value' é obrigatório em settings.set".to_string(),
            data: None,
        });
    };

    if raw_val.is_null() {
        let deleted = db
            .delete_app_setting(key)
            .await
            .map_err(|err| RpcRemoteError {
                code: -32010,
                message: err,
                data: None,
            })?;
        return Ok(json!({
            "key": key,
            "updated": true,
            "deleted": deleted,
            "value": Value::Null,
        }));
    }

    let Some(val_str) = raw_val.as_str() else {
        return Err(RpcRemoteError {
            code: -32602,
            message: "'value' tem de ser string ou null".to_string(),
            data: None,
        });
    };
    let trimmed = val_str.trim();
    if trimmed.is_empty() || trimmed.len() > MAX_SETTINGS_VALUE_BYTES {
        return Err(RpcRemoteError {
            code: -32602,
            message: format!(
                "'value' deve ter entre 1 e {MAX_SETTINGS_VALUE_BYTES} bytes"
            ),
            data: None,
        });
    }

    // Per-key value validation.
    match key {
        "voice_capture_mode" if !matches!(trimmed, "hands_free" | "push_to_talk" | "normal") => {
            return Err(RpcRemoteError {
                code: -32602,
                message: "voice_capture_mode inválido (aceites: hands_free, push_to_talk, normal)".to_string(),
                data: None,
            });
        }
        "voice_language" if !matches!(trimmed, "auto" | "pt" | "en") => {
            return Err(RpcRemoteError {
                code: -32602,
                message: "voice_language inválido (aceites: auto, pt, en)".to_string(),
                data: None,
            });
        }
        _ => {}
    }

    db.set_app_setting(key, trimmed)
        .await
        .map_err(|err| RpcRemoteError {
            code: -32010,
            message: err,
            data: None,
        })?;

    Ok(json!({
        "key": key,
        "updated": true,
        "deleted": false,
        "value": trimmed,
    }))
}

fn parse_worker_action_payload(val: Value) -> (ActionState, Option<Value>, Option<ActionError>) {
    let Some(obj) = val.as_object() else {
        return (ActionState::Succeeded, Some(val), None);
    };

    if obj.get("status").and_then(Value::as_str) == Some("cancelled") {
        return (
            ActionState::Cancelled,
            None,
            Some(ActionError {
                code: "CANCELLED".to_string(),
                message: "Operação cancelada cooperativamente pelo worker.".to_string(),
                details: None,
            }),
        );
    }

    let state = match obj.get("state").and_then(Value::as_str) {
        Some("SUCCEEDED") => ActionState::Succeeded,
        Some("WAITING_APPROVAL") => ActionState::WaitingApproval,
        Some("FAILED") => ActionState::Failed,
        Some("REJECTED") => ActionState::Rejected,
        Some("UNAVAILABLE") => ActionState::Unavailable,
        Some("NOT_IMPLEMENTED") => ActionState::NotImplemented,
        Some("CANCELLED") => ActionState::Cancelled,
        Some("ACCEPTED") | Some("RUNNING") => {
            // A synchronous domain.execute_action RPC return cannot remain open as non-terminal.
            return (
                ActionState::Failed,
                None,
                Some(ActionError {
                    code: "NON_TERMINAL_WORKER_RESULT".to_string(),
                    message: "Worker terminou RPC sem estado terminal explícito.".to_string(),
                    details: None,
                }),
            );
        }
        Some(other) => {
            return (
                ActionState::Failed,
                None,
                Some(ActionError {
                    code: "INVALID_WORKER_STATE".to_string(),
                    message: format!("Estado desconhecido devolvido pelo worker: '{other}'"),
                    details: None,
                }),
            );
        }
        None => ActionState::Succeeded,
    };

    let result_payload = obj.get("result").cloned();
    let error_payload = obj.get("error").and_then(|e| {
        if e.is_null() {
            None
        } else if let Ok(parsed) = serde_json::from_value::<ActionError>(e.clone()) {
            Some(parsed)
        } else {
            Some(ActionError {
                code: "WORKER_ERROR".to_string(),
                message: e.to_string(),
                details: None,
            })
        }
    });

    (state, result_payload, error_payload)
}

fn rpc_error_state(err: &RpcCallError) -> ActionState {
    match err {
        RpcCallError::TransportClosed(_) | RpcCallError::QueueFull => ActionState::Unavailable,
        RpcCallError::Remote(rem) if rem.code == -32002 || rem.code == -32003 => {
            ActionState::Unavailable
        }
        RpcCallError::Timeout(_) | RpcCallError::Protocol(_) | RpcCallError::Remote(_) => {
            ActionState::Failed
        }
    }
}

fn rpc_error_code(err: &RpcCallError) -> String {
    match err {
        RpcCallError::TransportClosed(_) => "WORKER_UNAVAILABLE".to_string(),
        RpcCallError::Remote(rem) if rem.code == -32002 => "WORKER_UNAVAILABLE".to_string(),
        RpcCallError::Remote(rem) if rem.code == -32003 => "WORKER_ACCESS_DENIED".to_string(),
        RpcCallError::QueueFull => "WORKER_QUEUE_FULL".to_string(),
        RpcCallError::Timeout(_) => "ACTION_TIMEOUT".to_string(),
        RpcCallError::Protocol(_) => "WORKER_PROTOCOL_ERROR".to_string(),
        RpcCallError::Remote(_) => "WORKER_RPC_ERROR".to_string(),
    }
}

fn internal_ser_err(err: serde_json::Error) -> RpcRemoteError {
    RpcRemoteError {
        code: -32603,
        message: format!("Falha ao serializar ActionResult: {err}"),
        data: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::permissions::gateway::{PermissionGateway, DEFAULT_PERMISSION_TTL};
    use crate::workers::reverse_rpc::build_composite_reverse_rpc_handler_with_bus;
    use crate::workers::supervisor::WorkerSupervisorConfig;
    use std::path::PathBuf;
    use tempfile::tempdir;

    fn test_python_bin() -> PathBuf {
        let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        let repo_root = manifest_dir.parent().expect("repo root");
        for folder in ["venv", ".venv"] {
            let win_bin = repo_root.join(folder).join("Scripts").join("python.exe");
            if win_bin.is_file() {
                return win_bin;
            }
            let nix_bin = repo_root.join(folder).join("bin").join("python");
            if nix_bin.is_file() {
                return nix_bin;
            }
        }
        PathBuf::from("python")
    }

    fn make_rev(method: &str, params: Value, caller_role: &str) -> ReverseRequest {
        ReverseRequest {
            id: "rev-ab-1".to_string(),
            method: method.to_string(),
            params,
            caller_role: caller_role.to_string(),
        }
    }

    #[tokio::test]
    async fn action_bus_enforces_allowlist_schemas_not_implemented_and_voice_block() {
        let dir = tempdir().expect("tempdir");
        let db = Arc::new(SqliteDatabase::open(dir.path().join("ab.db")).expect("db"));
        let sup = Arc::new(WorkerSupervisor::new(WorkerSupervisorConfig::for_workspace(
            dir.path().to_path_buf(),
        )));
        let permissions = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let events: Arc<std::sync::Mutex<Vec<Value>>> = Arc::new(std::sync::Mutex::new(Vec::new()));
        let events_sink_ref = Arc::clone(&events);
        let sink: WorkerEventHandler = Arc::new(move |ev| {
            events_sink_ref.lock().unwrap().push(ev);
        });
        let bus = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            Some(Arc::clone(&permissions)),
            Some(sink),
        );

        // 1. Unknown action -> REJECTED
        let res_unknown = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "shell.rm_rf", "params": {}}),
                "voice",
            ))
            .await
            .expect("returns typed REJECTED envelope");
        assert_eq!(res_unknown["state"], "REJECTED");
        assert_eq!(res_unknown["error"]["code"], "UNKNOWN_ACTION");

        // 2. Unknown caller_role -> REJECTED (UNAUTHORIZED_CALLER)
        let res_unauth = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "app.open_local", "params": {"target": "excel"}}),
                "unknown",
            ))
            .await
            .expect("returns typed REJECTED envelope");
        assert_eq!(res_unauth["state"], "REJECTED");
        assert_eq!(res_unauth["error"]["code"], "UNAUTHORIZED_CALLER");

        // 3. Invalid per-action params (extra field or missing prompt) -> REJECTED
        let res_bad_schema = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "study.execute", "params": {"tool_name": "study_list_documents", "evil": 1}}),
                "voice",
            ))
            .await
            .expect("returns typed REJECTED");
        assert_eq!(res_bad_schema["state"], "REJECTED");
        assert_eq!(res_bad_schema["error"]["code"], "INVALID_ACTION_PARAMS");

        // 4. Self-call forbidden (`ai` cannot dispatch `ai.orchestrate` or `app.open_local` to `ai`)
        let res_self = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "ai.orchestrate", "params": {"prompt": "test"}}),
                "ai",
            ))
            .await
            .expect("self call rejected");
        assert_eq!(res_self["state"], "REJECTED");
        assert_eq!(res_self["error"]["code"], "SELF_CALL_FORBIDDEN");

        // 5. Cycle detection (`visited_roles` already contains `study`)
        let res_cycle = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "study.execute",
                    "params": {"tool_name": "study_list_documents"},
                    "trace": {"hop_count": 1, "visited_roles": ["voice", "study"]}
                }),
                "ai",
            ))
            .await
            .expect("cycle rejected");
        assert_eq!(res_cycle["state"], "REJECTED");
        assert_eq!(res_cycle["error"]["code"], "CYCLE_DETECTED");

        // 6. Max hops > 2 rejected (`hop_count = 2` -> next = 3 > MAX_ACTION_HOPS)
        let res_hops = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "mission.query",
                    "params": {"operation": "list"},
                    "trace": {"hop_count": 2, "visited_roles": ["voice", "ai"]}
                }),
                "study",
            ))
            .await
            .expect("hop overflow rejected");
        assert_eq!(res_hops["state"], "REJECTED");
        assert_eq!(res_hops["error"]["code"], "MAX_HOPS_EXCEEDED");

        // 7. Phase 4 workflow actions validate schema + require grant (never allow empty bare prompt stub).
        let res_wf_invalid = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.create", "params": {"prompt": "cria workflow"}}),
                "voice",
            ))
            .await
            .expect("invalid workflow envelope");
        assert_eq!(res_wf_invalid["state"], "REJECTED");
        assert_eq!(res_wf_invalid["error"]["code"], "INVALID_ACTION_PARAMS");

        // 8. Dropped supervisor with valid grant -> UNAVAILABLE (SUPERVISOR_UNAVAILABLE)
        let (sup_grant, _) = permissions
            .create_scoped_request(
                "app.open_local",
                "app.open_local excel",
                "test",
                "LOW_RISK_MUTATION",
                vec!["excel".into()],
                None,
                None,
                Some("voice".into()),
                Some("voice".into()),
                Some("app.open_local".into()),
                None,
                Some("conf-test-sup".into()),
                None,
                None,
            )
            .await
            .expect("create sup drop grant");
        permissions
            .approve_request(&sup_grant.request_id, "user", "allow_once", None, None)
            .await
            .expect("approve sup drop grant");

        drop(sup);
        let res_unavail = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "app.open_local",
                    "params": {"target": "excel"},
                    "permission_request_id": sup_grant.request_id
                }),
                "voice",
            ))
            .await
            .expect("unavailable envelope");
        assert_eq!(res_unavail["state"], "UNAVAILABLE");
        assert_eq!(res_unavail["error"]["code"], "SUPERVISOR_UNAVAILABLE");

        // 9. Voice target never permitted in catalog specs
        for spec_name in [
            "app.open_local",
            "ai.orchestrate",
            "study.execute",
            "mission.query",
            "mission.execute",
        ] {
            let spec = find_action_spec(spec_name).unwrap();
            if let ActionTarget::Worker(role) = spec.target {
                assert_ne!(role, WorkerPoolRole::Voice);
            }
        }
        assert!(!events.lock().unwrap().is_empty());
    }

    #[tokio::test]
    async fn settings_and_ui_emit_event_enforce_allowlists_and_sqlite_ownership() {
        let dir = tempdir().expect("tempdir");
        let db = Arc::new(SqliteDatabase::open(dir.path().join("settings.db")).expect("db"));
        let sup = Arc::new(WorkerSupervisor::new(WorkerSupervisorConfig::for_workspace(
            dir.path().to_path_buf(),
        )));
        let captured: Arc<std::sync::Mutex<Vec<Value>>> =
            Arc::new(std::sync::Mutex::new(Vec::new()));
        let captured_ref = Arc::clone(&captured);
        let sink: WorkerEventHandler = Arc::new(move |ev| {
            captured_ref.lock().unwrap().push(ev);
        });
        let permissions = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let bus = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            Some(permissions),
            Some(sink),
        );

        // 1. Valid settings.set + settings.get
        let set_res = bus
            .handle_reverse_request(make_rev(
                "settings.set",
                json!({"key": "voice_language", "value": "pt"}),
                "voice",
            ))
            .await
            .expect("settings.set voice_language");
        assert_eq!(set_res["updated"], true);
        let get_res = bus
            .handle_reverse_request(make_rev(
                "settings.get",
                json!({"key": "voice_language"}),
                "ai",
            ))
            .await
            .expect("settings.get voice_language");
        assert_eq!(get_res["found"], true);
        assert_eq!(get_res["value"], "pt");

        // 2. Security-sensitive setting cannot be overwritten by worker
        let vault_write_err = bus
            .handle_reverse_request(make_rev(
                "settings.set",
                json!({"key": "obsidian_vault_path", "value": "C:\\evil"}),
                "ai",
            ))
            .await
            .expect_err("obsidian_vault_path write must fail closed");
        assert_eq!(vault_write_err.code, -32003);

        // 3. Invalid enum value for settings.set rejected with -32602
        let invalid_enum = bus
            .handle_reverse_request(make_rev(
                "settings.set",
                json!({"key": "voice_capture_mode", "value": "invalid_mode"}),
                "voice",
            ))
            .await
            .expect_err("invalid enum value rejected");
        assert_eq!(invalid_enum.code, -32602);

        // 4. ui.emit_event allows state notification and stamps authoritative source_role
        let emit_ok = bus
            .handle_reverse_request(make_rev(
                "ui.emit_event",
                json!({"event_type": "voice_status", "payload": {"status": "listening"}}),
                "voice",
            ))
            .await
            .expect("ui.emit_event voice_status");
        assert_eq!(emit_ok["emitted"], true);
        assert_eq!(emit_ok["source_role"], "voice");
        let last_ev = captured.lock().unwrap().last().cloned().unwrap();
        assert_eq!(last_ev["type"], "voice_status");
        assert_eq!(last_ev["source_role"], "voice");

        // 5. ui.emit_event blocks UI execution/navigation commands (`ui_action`, `study_navigate`)
        for forbidden_ev in ["ui_action", "study_navigate", "execute_command"] {
            let err = bus
                .handle_reverse_request(make_rev(
                    "ui.emit_event",
                    json!({"event_type": forbidden_ev, "payload": {"action": "open_tab"}}),
                    "ai",
                ))
                .await
                .expect_err("non-state UI command event must be blocked");
            assert_eq!(err.code, -32003);
        }
    }

    #[tokio::test]
    async fn supervisor_action_bus_real_subprocesses_cross_worker_async_cancel_timeout_and_crash() {
        let dir = tempdir().expect("tempdir");
        let ws_root = dir.path().join("ws");
        let res_root = dir.path().join("res");
        let workers_dir = res_root.join("workers");
        std::fs::create_dir_all(&ws_root).unwrap();
        std::fs::create_dir_all(&workers_dir).unwrap();

        let stub_worker = r#"import json, os, sys, threading, time

role = os.environ.get("JARVIS_WORKER_ROLE", "ai")
sys.stdout.write(json.dumps({
    "jsonrpc": "2.0",
    "method": "worker.ready",
    "params": {"worker_type": role, "pid": os.getpid(), "version": "1.0.0", "capabilities": ["domain.dispatch", "domain.execute_action"]}
}) + "\n")
sys.stdout.flush()

pending_rev = {}
rev_lock = threading.Lock()
cancel_flags = {}

def send_frame(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

def call_reverse(method, params, timeout_s=10.0):
    rev_id = f"rev-{role}-{time.monotonic_ns()}"
    ev = threading.Event()
    box = {}
    with rev_lock:
        pending_rev[rev_id] = (ev, box)
    send_frame({"jsonrpc": "2.0", "id": rev_id, "type": "reverse_request", "method": method, "params": params})
    if not ev.wait(timeout=timeout_s):
        raise TimeoutError(f"reverse timeout for {method}")
    return box["frame"]

def handle_rpc(req):
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}
    if method == "worker.init":
        send_frame({"jsonrpc": "2.0", "id": req_id, "result": {"status": "initialized", "worker_type": role}})
        return
    if method == "worker.shutdown":
        send_frame({"jsonrpc": "2.0", "id": req_id, "result": {"status": "shutting_down"}})
        os._exit(0)
    if method == "system.health":
        send_frame({"jsonrpc": "2.0", "id": req_id, "result": {"status": "ok", "worker_type": role}})
        return
    if method == "domain.dispatch":
        msg = params.get("message") or {}
        mode = msg.get("mode")
        if mode == "voice_to_ai":
            # Voice attempts to spoof caller_role="mission" -> Rust must override to "voice"!
            r = call_reverse("action.dispatch", {
                "action": "app.open_local",
                "params": {"target": msg.get("target", "excel")},
                "permission_request_id": msg.get("perm_id"),
                "trace": {"caller_role": "mission"}
            })
            send_frame({"jsonrpc": "2.0", "id": req_id, "result": r.get("result") or r.get("error")})
            return
        if mode == "two_hop_voice_ai_study":
            r = call_reverse("action.dispatch", {
                "action": "ai.orchestrate",
                "params": {"prompt": msg.get("prompt", "hop_to_study")},
                "permission_request_id": msg.get("perm_id"),
            })
            send_frame({"jsonrpc": "2.0", "id": req_id, "result": r.get("result") or r.get("error")})
            return
        if mode == "async_and_cancel":
            accepted = call_reverse("action.dispatch", {
                "action": "ai.orchestrate",
                "params": {"prompt": "slow_cancellable"},
                "permission_request_id": msg.get("perm_id"),
                "async": True,
                "timeout_ms": 10000
            })["result"]
            op_id = accepted["operation_id"]
            time.sleep(0.08)
            status_running = call_reverse("action.status", {"operation_id": op_id})["result"]
            cancelled = call_reverse("action.cancel", {"operation_id": op_id, "reason": "test_cancel"})["result"]
            send_frame({"jsonrpc": "2.0", "id": req_id, "result": {
                "accepted": accepted,
                "running": status_running,
                "cancelled": cancelled,
            }})
            return
        if mode == "timeout_target":
            r = call_reverse("action.dispatch", {
                "action": "ai.orchestrate",
                "params": {"prompt": "sleep_forever"},
                "permission_request_id": msg.get("perm_id"),
                "timeout_ms": 300
            })
            send_frame({"jsonrpc": "2.0", "id": req_id, "result": r.get("result")})
            return
        if mode == "crash_target":
            r = call_reverse("action.dispatch", {
                "action": "ai.orchestrate",
                "params": {"prompt": "crash_now"},
                "permission_request_id": msg.get("perm_id"),
                "timeout_ms": 15000
            })
            send_frame({"jsonrpc": "2.0", "id": req_id, "result": r.get("result")})
            return
    if method == "domain.execute_action":
        action = params.get("action")
        aparams = params.get("params") or {}
        ab = params.get("_action_bus") or {}
        if action == "app.open_local":
            send_frame({"jsonrpc": "2.0", "id": req_id, "result": {
                "state": "SUCCEEDED",
                "result": {"opened": aparams.get("target"), "observed_caller": ab.get("caller_role")}
            }})
            return
        if action == "ai.orchestrate":
            prompt = aparams.get("prompt", "")
            if prompt == "hop_to_study":
                hop2 = call_reverse("action.dispatch", {
                    "action": "study.execute",
                    "params": {"tool_name": "study_list_documents"},
                    "trace": {"parent_request_id": ab.get("request_id"), "hop_count": ab.get("hop_count"), "visited_roles": ab.get("visited_roles")}
                })["result"]
                # Also verify looping back to voice fails fail-closed
                send_frame({"jsonrpc": "2.0", "id": req_id, "result": {
                    "state": "SUCCEEDED",
                    "result": {"hop2": hop2}
                }})
                return
            if prompt == "slow_cancellable":
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    if cancel_flags.get(req_id):
                        send_frame({"jsonrpc": "2.0", "id": req_id, "result": {"state": "CANCELLED"}})
                        return
                    time.sleep(0.02)
                send_frame({"jsonrpc": "2.0", "id": req_id, "result": {"state": "SUCCEEDED"}})
                return
            if prompt == "sleep_forever":
                time.sleep(2.0)
                send_frame({"jsonrpc": "2.0", "id": req_id, "result": {"state": "SUCCEEDED"}})
                return
            if prompt == "crash_now":
                os._exit(1)
        if action == "study.execute":
            # Study attempts 3rd hop -> Mission (must be rejected MAX_HOPS_EXCEEDED!)
            hop3 = call_reverse("action.dispatch", {
                "action": "mission.query",
                "params": {"operation": "list"},
                "trace": {"parent_request_id": ab.get("request_id"), "hop_count": ab.get("hop_count"), "visited_roles": ab.get("visited_roles")}
            })["result"]
            # Study also attempts cycle back to ai -> CYCLE_DETECTED!
            cycle = call_reverse("action.dispatch", {
                "action": "ai.orchestrate",
                "params": {"prompt": "cycle"},
                "trace": {"parent_request_id": ab.get("request_id"), "hop_count": ab.get("hop_count"), "visited_roles": ab.get("visited_roles")}
            })["result"]
            send_frame({"jsonrpc": "2.0", "id": req_id, "result": {
                "state": "SUCCEEDED",
                "result": {"study_ok": True, "ab": ab, "hop3_rejected": hop3, "cycle_rejected": cycle}
            }})
            return

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    frame = json.loads(line)
    if frame.get("type") == "reverse_response":
        rev_id = frame.get("id")
        with rev_lock:
            pair = pending_rev.pop(rev_id, None)
        if pair is not None:
            pair[1]["frame"] = frame
            pair[0].set()
        continue
    if frame.get("method") == "system.ping":
        seq = int((frame.get("params") or {}).get("sequence") or 0)
        send_frame({"jsonrpc": "2.0", "method": "system.pong", "params": {"sequence": seq, "rss_memory_mb": 10.0, "active_tasks": 0}})
        continue
    if frame.get("method") == "task.cancel":
        tid = (frame.get("params") or {}).get("request_id")
        if tid:
            cancel_flags[tid] = True
        continue
    threading.Thread(target=handle_rpc, args=(frame,), daemon=True).start()
"#;
        std::fs::write(workers_dir.join("worker_boot.py"), stub_worker).unwrap();

        let db = Arc::new(SqliteDatabase::open(dir.path().join("canon.db")).unwrap());
        let permissions = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));

        let mut cfg = WorkerSupervisorConfig::for_workspace(ws_root)
            .with_resource_root(res_root)
            .with_canonical_db_path(dir.path().join("canon.db"));
        cfg.python_executable = Some(test_python_bin());
        cfg.ready_timeout = Duration::from_secs(10);
        cfg.base_backoff = Duration::from_millis(20);
        let sup = Arc::new(WorkerSupervisor::new(cfg));

        let emitted_events: Arc<std::sync::Mutex<Vec<Value>>> =
            Arc::new(std::sync::Mutex::new(Vec::new()));
        let sink_ref = Arc::clone(&emitted_events);
        let sink: WorkerEventHandler = Arc::new(move |ev| {
            sink_ref.lock().unwrap().push(ev);
        });
        let bus = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            Some(Arc::clone(&permissions)),
            Some(sink),
        );
        sup.set_reverse_handler(build_composite_reverse_rpc_handler_with_bus(
            Arc::clone(&db),
            Arc::clone(&permissions),
            Some(Arc::clone(&bus)),
        ))
        .await;

        async fn issue_grant(
            perms: &PermissionGateway,
            action: &str,
            resource: &str,
        ) -> String {
            let (rec, _) = perms
                .create_scoped_request(
                    action,
                    format!("{action} {resource}"),
                    "phase2_bus_test",
                    "LOW_RISK_MUTATION",
                    if resource.is_empty() {
                        vec![]
                    } else {
                        vec![resource.to_string()]
                    },
                    None,
                    None,
                    Some("voice".into()),
                    Some("voice".into()),
                    Some(action.into()),
                    None,
                    Some("conf-phase2-test".into()),
                    None,
                    None,
                )
                .await
                .expect("create grant");
            perms
                .approve_request(&rec.request_id, "user", "allow_once", None, None)
                .await
                .expect("approve grant");
            rec.request_id
        }

        // 1. Voice -> Action Bus -> AI (verifies caller_role overridden to "voice", not spoofed!)
        let perm1 = issue_grant(&permissions, "app.open_local", "excel").await;
        let r1 = sup
            .call(
                WorkerPoolRole::Voice,
                "domain.dispatch",
                json!({"message": {"mode": "voice_to_ai", "target": "excel", "perm_id": perm1}}),
                Duration::from_secs(10),
            )
            .await
            .expect("voice_to_ai");
        assert_eq!(r1["state"], "SUCCEEDED");
        assert_eq!(r1["caller_role"], "voice");
        assert_eq!(r1["target_role"], "ai");
        assert_eq!(r1["result"]["opened"], "excel");
        assert_eq!(r1["result"]["observed_caller"], "voice");

        // 1b. Reusing consumed single-use grant `perm1` MUST fail closed (`PERMISSION_REUSED`)!
        let r1_reuse = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "app.open_local",
                    "params": {"target": "excel"},
                    "permission_request_id": perm1
                }),
                "voice",
            ))
            .await
            .expect("reuse envelope");
        assert_eq!(r1_reuse["state"], "REJECTED");
        assert_eq!(r1_reuse["error"]["code"], "PERMISSION_REUSED");

        // 2. 2-hop chain Voice -> AI -> Study succeeds; 3rd hop & cycle REJECTED!
        let perm2 = issue_grant(&permissions, "ai.orchestrate", "").await;
        let r2 = sup
            .call(
                WorkerPoolRole::Voice,
                "domain.dispatch",
                json!({"message": {"mode": "two_hop_voice_ai_study", "perm_id": perm2}}),
                Duration::from_secs(15),
            )
            .await
            .expect("two_hop_voice_ai_study");
        assert_eq!(r2["state"], "SUCCEEDED");
        let hop2 = &r2["result"]["hop2"];
        assert_eq!(hop2["state"], "SUCCEEDED");
        assert_eq!(hop2["hop_count"], 2);
        assert_eq!(hop2["visited_roles"], json!(["voice", "ai", "study"]));
        assert_eq!(hop2["result"]["hop3_rejected"]["state"], "REJECTED");
        assert_eq!(
            hop2["result"]["hop3_rejected"]["error"]["code"],
            "MAX_HOPS_EXCEEDED"
        );
        assert_eq!(hop2["result"]["cycle_rejected"]["state"], "REJECTED");
        assert_eq!(
            hop2["result"]["cycle_rejected"]["error"]["code"],
            "CYCLE_DETECTED"
        );

        // 3. Async operation ACCEPTED -> RUNNING -> action.cancel -> CANCELLED
        let perm3 = issue_grant(&permissions, "ai.orchestrate", "").await;
        let r3 = sup
            .call(
                WorkerPoolRole::Voice,
                "domain.dispatch",
                json!({"message": {"mode": "async_and_cancel", "perm_id": perm3}}),
                Duration::from_secs(15),
            )
            .await
            .expect("async_and_cancel");
        assert_eq!(r3["accepted"]["state"], "ACCEPTED");
        assert!(r3["accepted"]["operation_id"].as_str().unwrap().starts_with("op-"));
        assert!(matches!(
            r3["running"]["state"].as_str(),
            Some("ACCEPTED") | Some("RUNNING")
        ));
        assert_eq!(r3["cancelled"]["state"], "CANCELLED");

        // 4. Bounded timeout returns FAILED (ACTION_TIMEOUT) cleanly
        let perm4 = issue_grant(&permissions, "ai.orchestrate", "").await;
        let r4 = sup
            .call(
                WorkerPoolRole::Voice,
                "domain.dispatch",
                json!({"message": {"mode": "timeout_target", "perm_id": perm4}}),
                Duration::from_secs(10),
            )
            .await
            .expect("timeout_target");
        assert_eq!(r4["state"], "FAILED");
        assert_eq!(r4["error"]["code"], "ACTION_TIMEOUT");

        // 5. Worker crash mid-call fails closed quickly (< 5s vs 15s timeout)
        let perm5 = issue_grant(&permissions, "ai.orchestrate", "").await;
        let started_crash = std::time::Instant::now();
        let r5 = sup
            .call(
                WorkerPoolRole::Voice,
                "domain.dispatch",
                json!({"message": {"mode": "crash_target", "perm_id": perm5}}),
                Duration::from_secs(15),
            )
            .await
            .expect("crash_target");
        assert!(started_crash.elapsed() < Duration::from_secs(6));
        assert_eq!(r5["state"], "UNAVAILABLE");
        assert_eq!(r5["error"]["code"], "WORKER_UNAVAILABLE");

        sup.shutdown_all().await;
    }

    #[tokio::test]
    async fn action_bus_phase3_enforces_mandatory_permission_gateway_and_prevents_bypasses() {
        let dir = tempdir().expect("tempdir");
        let db = Arc::new(SqliteDatabase::open(dir.path().join("p3.db")).expect("db"));
        let sup = Arc::new(WorkerSupervisor::new(WorkerSupervisorConfig::for_workspace(
            dir.path().to_path_buf(),
        )));

        // 1. Gateway missing (`None`) -> UNAVAILABLE fail-closed even for registered read-only actions.
        let bus_no_gw = ActionBus::new(Arc::downgrade(&sup), Arc::clone(&db), None, None);
        let unavail_ro = bus_no_gw
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "mission.query", "params": {"operation": "list"}}),
                "voice",
            ))
            .await
            .expect("gateway unavailable envelope");
        assert_eq!(unavail_ro["state"], "UNAVAILABLE");
        assert_eq!(unavail_ro["error"]["code"], "PERMISSION_GATEWAY_UNAVAILABLE");

        let perms = Arc::new(PermissionGateway::new(Duration::from_millis(80)));
        let bus = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            Some(Arc::clone(&perms)),
            None,
        );

        // 2. Protected actions without permission_request_id -> REJECTED (PERMISSION_REQUIRED).
        for (caller, action, params) in [
            ("voice", "app.open_local", json!({"target": "excel"})),
            ("voice", "ai.orchestrate", json!({"prompt": "analisa"})),
            ("ai", "mission.execute", json!({"prompt": "cria ficheiro", "project_id": "demo"})),
            ("ai", "study.execute", json!({"tool_name": "study_handle_directive"})),
        ] {
            let res = bus
                .handle_reverse_request(make_rev(
                    "action.dispatch",
                    json!({"action": action, "params": params}),
                    caller,
                ))
                .await
                .expect("missing permission envelope");
            assert_eq!(res["state"], "REJECTED", "Expected REJECTED for {action}");
            assert_eq!(res["error"]["code"], "PERMISSION_REQUIRED");
        }

        // 3. Unknown permission_request_id -> PERMISSION_NOT_FOUND.
        let not_found = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "app.open_local",
                    "params": {"target": "excel"},
                    "permission_request_id": "perm-forged-999"
                }),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(not_found["state"], "REJECTED");
        assert_eq!(not_found["error"]["code"], "PERMISSION_NOT_FOUND");

        // 4. Unapproved (WaitingForUser) permission -> PERMISSION_NOT_APPROVED.
        let (waiting_req, _) = perms
            .create_scoped_request(
                "app.open_local",
                "app.open_local excel",
                "test",
                "LOW_RISK_MUTATION",
                vec!["excel".into()],
                None,
                None,
                Some("voice".into()),
                Some("voice".into()),
                Some("app.open_local".into()),
                None,
                Some("conf-wait-1".into()),
                None,
                Some(Duration::from_secs(5)),
            )
            .await
            .unwrap();
        let wait_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "app.open_local",
                    "params": {"target": "excel"},
                    "permission_request_id": waiting_req.request_id
                }),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(wait_res["state"], "REJECTED");
        assert_eq!(wait_res["error"]["code"], "PERMISSION_NOT_APPROVED");

        // 5. Denied permission -> PERMISSION_DENIED.
        perms
            .deny_request(&waiting_req.request_id, "user", "negado", None, None)
            .await
            .unwrap();
        let denied_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "app.open_local",
                    "params": {"target": "excel"},
                    "permission_request_id": waiting_req.request_id
                }),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(denied_res["state"], "REJECTED");
        assert_eq!(denied_res["error"]["code"], "PERMISSION_DENIED");

        // 6. Expired permission -> PERMISSION_EXPIRED.
        let (exp_req, _) = perms
            .create_scoped_request(
                "app.open_local",
                "app.open_local excel",
                "ttl",
                "LOW_RISK_MUTATION",
                vec!["excel".into()],
                None,
                None,
                Some("voice".into()),
                Some("voice".into()),
                Some("app.open_local".into()),
                None,
                Some("conf-exp-1".into()),
                None,
                Some(Duration::from_millis(15)),
            )
            .await
            .unwrap();
        tokio::time::sleep(Duration::from_millis(35)).await;
        let exp_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "app.open_local",
                    "params": {"target": "excel"},
                    "permission_request_id": exp_req.request_id
                }),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(exp_res["state"], "REJECTED");
        assert_eq!(exp_res["error"]["code"], "PERMISSION_EXPIRED");

        // 7. Action/caller/scope mismatch checks on valid approved grant.
        let perms_long = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let bus_long = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            Some(Arc::clone(&perms_long)),
            None,
        );
        let (scoped_req, _) = perms_long
            .create_scoped_request(
                "mission.execute",
                "mission.execute proj-A",
                "scoped",
                "LOW_RISK_MUTATION",
                vec!["proj-A".into()],
                None,
                Some("proj-A".into()),
                Some("ai".into()),
                Some("ai".into()),
                Some("mission.execute".into()),
                None,
                None,
                None,
                None,
            )
            .await
            .unwrap();
        perms_long
            .approve_request(&scoped_req.request_id, "user", "allow_once", Some("proj-A"), None)
            .await
            .unwrap();

        let wrong_caller = bus_long
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "mission.execute",
                    "params": {"prompt": "cria app", "project_id": "proj-A"},
                    "permission_request_id": scoped_req.request_id
                }),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(wrong_caller["state"], "REJECTED");
        assert_eq!(wrong_caller["error"]["code"], "PERMISSION_CALLER_MISMATCH");

        let self_call_block = bus_long
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "app.open_local",
                    "params": {"target": "excel"},
                    "permission_request_id": scoped_req.request_id
                }),
                "ai",
            ))
            .await
            .unwrap();
        assert_eq!(self_call_block["state"], "REJECTED");
        assert_eq!(self_call_block["error"]["code"], "SELF_CALL_FORBIDDEN");

        let wrong_action = bus_long
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "study.execute",
                    "params": {"tool_name": "study_handle_directive"},
                    "permission_request_id": scoped_req.request_id
                }),
                "ai",
            ))
            .await
            .unwrap();
        assert_eq!(wrong_action["state"], "REJECTED");
        assert_eq!(wrong_action["error"]["code"], "PERMISSION_ACTION_MISMATCH");

        let wrong_scope = bus_long
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "mission.execute",
                    "params": {"prompt": "cria app", "project_id": "proj-OTHER"},
                    "permission_request_id": scoped_req.request_id
                }),
                "ai",
            ))
            .await
            .unwrap();
        assert_eq!(wrong_scope["state"], "REJECTED");
        assert_eq!(wrong_scope["error"]["code"], "PERMISSION_SCOPE_MISMATCH");

        // 8. Destructive keyword smuggling even alongside read-only action -> PERMISSION_BLOCKED_BY_POLICY.
        let smuggled = bus_long
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "study.execute",
                    "params": {"tool_name": "study_list_documents", "arguments": {"query": "pesquisa e rm -rf /"}}
                }),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(smuggled["state"], "REJECTED");
        assert_eq!(smuggled["error"]["code"], "PERMISSION_BLOCKED_BY_POLICY");

        // 9. Read-only mission.query passes gateway (reaching supervisor check) and logs audit.
        drop(sup);
        let ro_res = bus_long
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "mission.query", "params": {"operation": "list"}}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(ro_res["state"], "UNAVAILABLE");
        assert_eq!(ro_res["error"]["code"], "SUPERVISOR_UNAVAILABLE");
        let audit = perms_long.audit_entries().await;
        assert!(audit.iter().any(|e| e.event_type == "AUTO_PERMITTED_READ_ONLY"));
    }

    async fn create_approved_action_grant(
        perms: &PermissionGateway,
        caller: &str,
        action: &str,
        params: &Value,
        risk: &str,
    ) -> String {
        let (req, _) = perms
            .create_scoped_request(
                action,
                format!("Test {action}"),
                "Phase 4 workflow test grant",
                risk,
                vec![action.to_string()],
                None,
                None,
                Some(caller.to_string()),
                Some(caller.to_string()),
                Some(action.to_string()),
                None,
                Some(format!("conf-{}", Uuid::new_v4())),
                Some(params),
                None,
            )
            .await
            .expect("create scoped request");
        perms
            .approve_request(&req.request_id, "user", "allow_once", None, None)
            .await
            .expect("approve request");
        req.request_id
    }

    #[tokio::test]
    async fn phase4_conversational_workflow_create_execute_approval_duplicate_and_cancel() {
        let dir = tempdir().expect("tempdir");
        let db = Arc::new(SqliteDatabase::open(dir.path().join("wf_ab.db")).expect("db"));
        let perms = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let sup = Arc::new(WorkerSupervisor::new(WorkerSupervisorConfig::for_workspace(
            dir.path().to_path_buf(),
        )));
        let bus = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            Some(Arc::clone(&perms)),
            None,
        );
        let engine = WorkflowEngine::open(
            dir.path().to_path_buf(),
            Arc::clone(&db),
            Arc::clone(&perms),
            None,
            None,
        );
        bus.set_workflow_engine(&engine);
        engine.set_action_bus(&bus);

        // 1. Unknown action/tool inside conversational workflow definition must be rejected before persistence.
        let bad_tool_params = json!({
            "name": "Bad Tool WF",
            "steps": [{"key": "s1", "action": "tool.inexistente", "params": {}}]
        });
        let g_bad_tool = create_approved_action_grant(&perms, "voice", "workflow.create", &bad_tool_params, "LOW_RISK_MUTATION").await;
        let res_bad_tool = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.create", "params": bad_tool_params, "permission_request_id": g_bad_tool}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(res_bad_tool["state"], "REJECTED");
        assert_eq!(res_bad_tool["error"]["code"], "UNKNOWN_WORKFLOW_TOOL");

        // 2. Cyclic dependencies must be rejected cleanly.
        let cyc_params = json!({
            "name": "Cyclic WF",
            "steps": [
                {"key": "a", "type": "data.transform", "config": {"mapping": {"x": 1}}, "depends_on": ["b"]},
                {"key": "b", "type": "data.transform", "config": {"mapping": {"y": 2}}, "depends_on": ["a"]}
            ]
        });
        let g_cyc = create_approved_action_grant(&perms, "voice", "workflow.create", &cyc_params, "LOW_RISK_MUTATION").await;
        let res_cyc = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.create", "params": cyc_params, "permission_request_id": g_cyc}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(res_cyc["state"], "REJECTED");
        assert_eq!(res_cyc["error"]["code"], "INVALID_WORKFLOW_DEFINITION");

        // 3. Valid sequential conversational workflow persists Draft in SQLite and runs with approval gate.
        let create_params = json!({
            "name": "Safe Conversational Report",
            "description": "Gera resumo após aprovação",
            "steps": [
                {
                    "key": "prep",
                    "type": "data.transform",
                    "label": "Preparar Dados",
                    "config": {"mapping": {"headline": "Relatório pronto"}}
                },
                {
                    "key": "gate",
                    "type": "approval.gate",
                    "label": "Confirmar Relatório",
                    "config": {
                        "title": "Confirmar geração",
                        "reason": "Necessária confirmação humana antes de emitir o relatório",
                        "risk_level": "HIGH_RISK_MUTATION",
                        "on_reject": "fail_workflow"
                    }
                },
                {
                    "key": "rep",
                    "type": "output.report",
                    "label": "Emitir Relatório",
                    "config": {"title": "Resumo", "template": "{{steps.prep.output.headline}}"}
                }
            ]
        });
        let g_create = create_approved_action_grant(&perms, "voice", "workflow.create", &create_params, "LOW_RISK_MUTATION").await;
        let created = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.create", "params": create_params, "permission_request_id": g_create}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(created["state"], "SUCCEEDED");
        let wf_id = created["result"]["workflow_id"].as_str().unwrap().to_string();

        // 4. Executing without PermissionGateway grant is blocked fail-closed.
        let exec_params = json!({"workflow_id": wf_id, "mode": "live"});
        let denied_no_grant = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.execute", "params": exec_params}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(denied_no_grant["state"], "REJECTED");
        assert_eq!(denied_no_grant["error"]["code"], "PERMISSION_REQUIRED");

        // 5. Downgrade claim cannot turn workflow.execute into LOW_RISK_MUTATION without human approval.
        let (low_req, _) = perms
            .create_scoped_request(
                "workflow.execute",
                "Try downgrade",
                "test",
                "READ_ONLY",
                vec![wf_id.clone()],
                None,
                None,
                Some("voice".into()),
                Some("voice".into()),
                Some("workflow.execute".into()),
                None,
                None,
                Some(&exec_params),
                None,
            )
            .await
            .unwrap();
        assert_eq!(low_req.risk_level, "HIGH_RISK_MUTATION");

        // 6. Execute with valid human-approved grant pauses cleanly in WAITING_APPROVAL at approval.gate.
        let g_exec = create_approved_action_grant(&perms, "voice", "workflow.execute", &exec_params, "HIGH_RISK_MUTATION").await;
        let waiting = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.execute", "params": exec_params, "permission_request_id": g_exec}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(waiting["state"], "WAITING_APPROVAL");
        let run_id = waiting["result"]["run_id"].as_str().unwrap().to_string();
        let pending_apps = waiting["result"]["pending_approvals"].as_array().unwrap();
        assert_eq!(pending_apps.len(), 1);
        let step_perm_id = pending_apps[0]["permission_request_id"].as_str().unwrap().to_string();

        // 7. Reusing the consumed single-use workflow.execute grant is rejected.
        let reuse = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.execute", "params": exec_params, "permission_request_id": g_exec}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(reuse["state"], "REJECTED");
        assert_eq!(reuse["error"]["code"], "PERMISSION_REUSED");

        // 8. Launching a duplicate concurrent execution while run is active/waiting is blocked cleanly.
        let g_dup = create_approved_action_grant(&perms, "voice", "workflow.execute", &exec_params, "HIGH_RISK_MUTATION").await;
        let dup_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.execute", "params": exec_params, "permission_request_id": g_dup}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(dup_res["state"], "REJECTED");
        assert_eq!(dup_res["error"]["code"], "DUPLICATE_WORKFLOW_RUN");

        // 9. Approve pending step gate via WorkflowApprovalManager & resume -> SUCCEEDED.
        engine
            .resolve_approval_and_resume(&step_perm_id, true, "user", Some("OK".into()))
            .await
            .unwrap();
        let mut completed = false;
        for _ in 0..40 {
            let status_res = bus
                .handle_reverse_request(make_rev(
                    "action.dispatch",
                    json!({"action": "workflow.query", "params": {"operation": "run_status", "run_id": run_id}}),
                    "voice",
                ))
                .await
                .unwrap();
            if status_res["result"]["status"] == "completed" {
                completed = true;
                break;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
        assert!(completed, "Resumed workflow must reach completed status");

        // 10. Create an approval-gated workflow, start async, and cancel cleanly via action.cancel.
        let async_wf_params = json!({
            "name": "Cancelable Async WF",
            "steps": [{"key": "d", "type": "logic.delay", "config": {"delay_ms": 5000}}]
        });
        let g_ac = create_approved_action_grant(&perms, "voice", "workflow.create", &async_wf_params, "LOW_RISK_MUTATION").await;
        let ac_created = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.create", "params": async_wf_params, "permission_request_id": g_ac}),
                "voice",
            ))
            .await
            .unwrap();
        let ac_wf_id = ac_created["result"]["workflow_id"].as_str().unwrap().to_string();
        let ac_exec_params = json!({"workflow_id": ac_wf_id, "mode": "live"});
        let g_ae = create_approved_action_grant(&perms, "voice", "workflow.execute", &ac_exec_params, "HIGH_RISK_MUTATION").await;
        let async_started = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.execute", "params": ac_exec_params, "async": true, "permission_request_id": g_ae}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(async_started["state"], "ACCEPTED");
        let async_op_id = async_started["operation_id"].as_str().unwrap().to_string();
        let async_run_id = async_started["result"]["run_id"].as_str().unwrap().to_string();

        tokio::time::sleep(Duration::from_millis(40)).await;
        let cancelled = bus
            .handle_reverse_request(make_rev(
                "action.cancel",
                json!({"operation_id": async_op_id, "reason": "user_stopped"}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(cancelled["state"], "CANCELLED");

        let final_run = engine.persistence.get_run(&async_run_id).await.unwrap().unwrap();
        assert_eq!(final_run.status, RunStatus::Cancelled);
    }

    #[tokio::test]
    async fn phase4_workflow_step_action_dispatch_routes_through_action_bus_without_bypass_or_mutating_retry() {
        let dir = tempdir().expect("tempdir");
        let db = Arc::new(SqliteDatabase::open(dir.path().join("wf_step_ab.db")).expect("db"));
        let perms = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let sup = Arc::new(WorkerSupervisor::new(WorkerSupervisorConfig::for_workspace(
            dir.path().to_path_buf(),
        )));
        let bus = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            Some(Arc::clone(&perms)),
            None,
        );
        let engine = WorkflowEngine::open(
            dir.path().to_path_buf(),
            Arc::clone(&db),
            Arc::clone(&perms),
            None,
            None,
        );
        bus.set_workflow_engine(&engine);
        engine.set_action_bus(&bus);

        // 1. Recursive workflow.execute step inside workflow definition is blocked fail-closed.
        let rec_params = json!({
            "name": "Recursive Blocked",
            "steps": [
                {
                    "key": "rec",
                    "type": "action.dispatch",
                    "config": {"action": "workflow.execute", "params": {"workflow_id": "wf-1"}}
                }
            ]
        });
        let g_rec = create_approved_action_grant(&perms, "voice", "workflow.create", &rec_params, "LOW_RISK_MUTATION").await;
        let rec_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.create", "params": rec_params, "permission_request_id": g_rec}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(rec_res["state"], "REJECTED");
        assert_eq!(rec_res["error"]["code"], "INVALID_WORKFLOW_DEFINITION");

        // 2. Step action.dispatch(mission.execute) with retry_max=3 pauses in WAITING_APPROVAL via PermissionGateway,
        // creates scoped single-use grant, consumes it on resume, and NEVER retries mutating failure (attempt == 1).
        let wf_params = json!({
            "name": "ActionBus Step No-Retry WF",
            "steps": [
                {
                    "key": "mut_step",
                    "action": "mission.execute",
                    "params": {"prompt": "Criar missão via workflow", "project_id": "proj-wf"},
                    "retry_max": 3
                }
            ]
        });
        let g_wf = create_approved_action_grant(&perms, "voice", "workflow.create", &wf_params, "LOW_RISK_MUTATION").await;
        let wf_created = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.create", "params": wf_params, "permission_request_id": g_wf}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(wf_created["state"], "SUCCEEDED");
        let wf_id = wf_created["result"]["workflow_id"].as_str().unwrap().to_string();

        let exec_params = json!({"workflow_id": wf_id, "mode": "live"});
        let g_exec = create_approved_action_grant(&perms, "voice", "workflow.execute", &exec_params, "HIGH_RISK_MUTATION").await;
        let run_wait = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({"action": "workflow.execute", "params": exec_params, "permission_request_id": g_exec}),
                "voice",
            ))
            .await
            .unwrap();
        assert_eq!(run_wait["state"], "WAITING_APPROVAL");
        let run_id = run_wait["result"]["run_id"].as_str().unwrap().to_string();
        let step_perm_id = run_wait["result"]["permission_request_id"].as_str().unwrap().to_string();

        // Drop supervisor before resuming so worker spawn fails cleanly; verify single-use grant consumed + 0 retries!
        drop(sup);
        engine
            .resolve_approval_and_resume(&step_perm_id, true, "operator", Some("Aprovar passo".into()))
            .await
            .unwrap();

        let mut failed_detail = None;
        for _ in 0..40 {
            let status_res = bus
                .handle_reverse_request(make_rev(
                    "action.dispatch",
                    json!({"action": "workflow.query", "params": {"operation": "run_status", "run_id": run_id}}),
                    "voice",
                ))
                .await
                .unwrap();
            if status_res["result"]["status"] == "failed" {
                failed_detail = Some(status_res["result"].clone());
                break;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
        let detail = failed_detail.expect("Step should fail cleanly when supervisor dropped without retrying");
        let steps_arr = detail["steps"].as_array().unwrap();
        let mut_rec = steps_arr.iter().find(|s| s["node_key"] == "mut_step").unwrap();
        assert!(
            mut_rec["error_message"]
                .as_str()
                .unwrap_or("")
                .contains("SUPERVISOR_UNAVAILABLE"),
            "Must propagate ActionBus failure cleanly: {mut_rec}"
        );
        let run_full = engine.persistence.get_run_detail(&run_id).await.unwrap().unwrap();
        let step_rec = run_full.steps.iter().find(|s| s.node_key == "mut_step").unwrap();
        assert_eq!(step_rec.attempt, 1, "Mutating workflow step must NEVER retry automatically");
        let perm_after = perms.get_request(&step_perm_id).await.expect("grant record present");
        assert!(perm_after.consumed, "Scoped single-use grant must be consumed on step dispatch");
    }

    #[tokio::test]
    async fn phase5_ui_emit_event_rejects_privilege_override_and_malformed_action_status() {
        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("phase5_uiev.db");
        let db = Arc::new(SqliteDatabase::open(&db_path).expect("db open"));
        let captured = Arc::new(std::sync::Mutex::new(Vec::<Value>::new()));
        let captured_clone = Arc::clone(&captured);
        let sup = Arc::new(WorkerSupervisor::new(WorkerSupervisorConfig::for_workspace(
            dir.path().to_path_buf(),
        )));
        let bus = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            None,
            Some(Arc::new(move |ev| {
                captured_clone.lock().unwrap().push(ev);
            })),
        );

        for forbidden_key in [
            "execute_action",
            "command",
            "permission_decision",
            "approved",
            "risk_level",
            "caller_role",
        ] {
            let mut payload = serde_json::Map::new();
            payload.insert(forbidden_key.to_string(), json!("forged"));
            let err = bus
                .handle_reverse_request(make_rev(
                    "ui.emit_event",
                    json!({ "event_type": "system", "payload": Value::Object(payload) }),
                    "ai",
                ))
                .await
                .expect_err("forbidden authority/execution payload key must be rejected");
            assert_eq!(err.code, -32003);
        }

        let malformed_status = bus
            .handle_reverse_request(make_rev(
                "ui.emit_event",
                json!({ "event_type": "action_status", "payload": { "action": "notes.list", "state": "BOGUS" } }),
                "ai",
            ))
            .await
            .expect_err("malformed action_status via ui.emit_event must be rejected");
        assert_eq!(malformed_status.code, -32602);

        let valid_status = bus
            .handle_reverse_request(make_rev(
                "ui.emit_event",
                json!({
                    "event_type": "action_status",
                    "payload": {
                        "request_id": "req-uiev-1",
                        "action": "study.list_documents",
                        "state": "RUNNING"
                    }
                }),
                "study",
            ))
            .await
            .expect("valid action_status state notification allowed");
        assert_eq!(valid_status["emitted"], true);
        let last_ev = captured.lock().unwrap().last().cloned().unwrap();
        assert_eq!(last_ev["type"], "action_status");
        assert_eq!(last_ev["source_role"], "study");
        assert!(bus.list_operations_snapshot().await.is_empty());

        // Missing/unknown operation cancel fails cleanly rather than faking success
        let cancel_missing = bus
            .cancel_operation_from_ui("nonexistent-op-999", "user_cancelled")
            .await
            .expect_err("unknown operation cancel must fail closed");
        assert_eq!(cancel_missing.code, -32602);
    }

    #[tokio::test]
    async fn phase6_computer_and_orchestration_policy_action_bus_security_and_schemas() {
        let dir = tempdir().expect("tempdir");
        let db = Arc::new(SqliteDatabase::open(dir.path().join("phase6_ab.db")).expect("db"));
        let gw = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let supervisor = Arc::new(WorkerSupervisor::new(WorkerSupervisorConfig::for_workspace(
            dir.path().to_path_buf(),
        )));
        let bus = ActionBus::new(Arc::downgrade(&supervisor), Arc::clone(&db), Some(Arc::clone(&gw)), None);

        // 1. Policy risk floors & dangerous input blocking
        let hot_eval = crate::permissions::policy::evaluate_action_policy(
            "computer.interact",
            &json!({ "operation": "hotkey", "params": { "keys": "Alt+F4" } }),
            Some("READ_ONLY"),
        );
        assert!(hot_eval.is_blocked_by_policy);
        assert_eq!(
            hot_eval.effective_risk,
            crate::permissions::policy::PermissionRiskLevel::CriticalMutation
        );

        let uri_eval = crate::permissions::policy::evaluate_action_policy(
            "computer.interact",
            &json!({ "operation": "navigate", "params": { "url": "javascript:alert(1)" } }),
            None,
        );
        assert!(uri_eval.is_blocked_by_policy);

        // Risk downgrade on mutating click/execute must be overridden by authoritative floor
        let click_eval = crate::permissions::policy::evaluate_action_policy(
            "computer.interact",
            &json!({ "operation": "type", "method": "browser_dom" }),
            Some("READ_ONLY"),
        );
        assert_eq!(
            click_eval.effective_risk,
            crate::permissions::policy::PermissionRiskLevel::HighRiskMutation
        );
        assert!(click_eval.requires_human_approval);
        assert!(!click_eval.allow_read_only_prompt_grant);

        let orch_exec_eval = crate::permissions::policy::evaluate_action_policy(
            "orchestration.execute",
            &json!({ "run_id": "run_1" }),
            Some("READ_ONLY"),
        );
        assert_eq!(
            orch_exec_eval.effective_risk,
            crate::permissions::policy::PermissionRiskLevel::HighRiskMutation
        );
        assert!(orch_exec_eval.requires_human_approval);

        // 2. ActionBus ACLs: UI cannot bypass orchestrator/workers to call computer.interact directly
        let click_params = json!({ "operation": "click", "method": "browser_dom" });
        let grant_ui_id = create_approved_action_grant(
            &gw,
            "ui",
            "computer.interact",
            &click_params,
            "HIGH_RISK_MUTATION",
        )
        .await;
        let ui_direct_click = bus
            .dispatch_from_ui(
                "computer.interact",
                click_params,
                Some(&grant_ui_id),
                Some("req-ui-direct-comp"),
                false,
            )
            .await;
        assert_eq!(ui_direct_click.state, ActionState::Rejected);
        assert_eq!(
            ui_direct_click.error.as_ref().unwrap().code,
            "CALLER_NOT_ALLOWED"
        );

        // 3. Schema rejection on malformed computer.perceive & orchestration.plan
        let bad_perceive = bus
            .dispatch_from_ui("computer.perceive", json!({ "surface": "magic_fake" }), None, None, false)
            .await;
        assert_eq!(bad_perceive.state, ActionState::Rejected);
        assert_eq!(bad_perceive.error.as_ref().unwrap().code, "INVALID_ACTION_PARAMS");

        let bad_plan = bus
            .dispatch_from_ui("orchestration.plan", json!({ "goal": "abc", "steps": [] }), None, None, false)
            .await;
        assert_eq!(bad_plan.state, ActionState::Rejected);
        assert_eq!(bad_plan.error.as_ref().unwrap().code, "INVALID_ACTION_PARAMS");

        // 4. Fail-closed without permission_request_id on orchestration.execute (even from allowed voice caller)
        let missing_grant = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "orchestration.execute",
                    "params": { "run_id": "run_unauthed" }
                }),
                "voice",
            ))
            .await
            .expect("returns rejected envelope");
        assert_eq!(missing_grant["state"], "REJECTED");
        assert_eq!(missing_grant["error"]["code"], "PERMISSION_REQUIRED");
    }

    #[test]
    fn passo2_validate_computer_interact_accepts_bounded_target_id() {
        assert!(validate_computer_interact(&json!({ "operation": "click", "target_id": 1 })).is_ok());
        assert!(validate_computer_interact(&json!({ "operation": "type", "target_id": 40, "text": "ola" })).is_ok());
        assert!(validate_computer_interact(&json!({ "operation": "click", "target_id": 0 })).is_err());
        assert!(validate_computer_interact(&json!({ "operation": "click", "target_id": 41 })).is_err());
        assert!(validate_computer_interact(&json!({ "operation": "click", "target_id": "1" })).is_err());
    }

    #[tokio::test]
    async fn phase6_action_bus_real_worker_roundtrip_computer_and_orchestration() {
        let dir = tempdir().expect("tempdir");
        let ws_root = dir.path().to_path_buf();
        let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        let repo_root = manifest_dir.parent().expect("repo root").to_path_buf();
        let canon_db = dir.path().join("phase6_real_ab.db");

        let db = Arc::new(SqliteDatabase::open(&canon_db).expect("db"));
        let gw = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));

        let mut cfg = WorkerSupervisorConfig::for_workspace(ws_root)
            .with_resource_root(repo_root)
            .with_canonical_db_path(canon_db.clone());
        cfg.python_executable = Some(test_python_bin());
        cfg.ready_timeout = Duration::from_secs(30);
        let sup = Arc::new(WorkerSupervisor::new(cfg));

        let emitted_events: Arc<std::sync::Mutex<Vec<Value>>> =
            Arc::new(std::sync::Mutex::new(Vec::new()));
        let sink_ref = Arc::clone(&emitted_events);
        let sink: WorkerEventHandler = Arc::new(move |ev| {
            sink_ref.lock().unwrap().push(ev);
        });
        let bus = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            Some(Arc::clone(&gw)),
            Some(sink),
        );
        sup.set_reverse_handler(build_composite_reverse_rpc_handler_with_bus(
            Arc::clone(&db),
            Arc::clone(&gw),
            Some(Arc::clone(&bus)),
        ))
        .await;

        // 1. Real round-trip ActionBus -> AI worker (`computer.perceive`)
        let perceive_win32 = bus
            .dispatch_from_ui(
                "computer.perceive",
                json!({ "surface": "desktop_win32" }),
                None,
                Some("req-p6-real-perceive-win32"),
                false,
            )
            .await;
        assert_eq!(
            perceive_win32.state,
            ActionState::Succeeded,
            "unexpected computer.perceive state: {perceive_win32:?}"
        );
        assert_eq!(perceive_win32.target_role.as_deref(), Some("ai"));
        let ctx_win32 = &perceive_win32.result.as_ref().unwrap()["context"];
        assert_eq!(ctx_win32["observed_state"]["surface"], "desktop_win32");
        assert!(ctx_win32["inferred_state"].is_object());
        assert!(ctx_win32["expected_state"].is_object());

        // browser_dom without open session/Playwright never fabricates capture availability
        let perceive_browser = bus
            .dispatch_from_ui(
                "computer.perceive",
                json!({ "surface": "browser_dom" }),
                None,
                Some("req-p6-real-perceive-browser"),
                false,
            )
            .await;
        assert_eq!(perceive_browser.state, ActionState::Succeeded);
        let ctx_browser = &perceive_browser.result.as_ref().unwrap()["context"];
        assert_eq!(ctx_browser["observed_state"]["capture_available"], false);
        assert!(ctx_browser["observed_state"]["unavailable_reason"]
            .as_str()
            .map(|s| !s.is_empty())
            .unwrap_or(false));

        // 2. Real round-trip ActionBus -> Mission worker (`orchestration.plan` & `orchestration.query`)
        let planned = bus
            .dispatch_from_ui(
                "orchestration.plan",
                json!({
                    "goal": "Validar round-trip real ActionBus para Mission worker",
                    "proposer": "alex",
                    "steps": [{
                        "step_id": "s1",
                        "title": "Alex analisa plano",
                        "owner_agent": "alex",
                        "module": "product",
                        "action": "product.analyze"
                    }]
                }),
                None,
                Some("req-p6-real-plan"),
                false,
            )
            .await;
        assert_eq!(
            planned.state,
            ActionState::Succeeded,
            "unexpected orchestration.plan result: {planned:?}"
        );
        assert_eq!(planned.target_role.as_deref(), Some("mission"));
        let run_id = planned.result.as_ref().unwrap()["run_id"]
            .as_str()
            .expect("run_id")
            .to_string();

        let queried = bus
            .dispatch_from_ui(
                "orchestration.query",
                json!({ "operation": "get", "run_id": run_id }),
                None,
                Some("req-p6-real-query-ok"),
                false,
            )
            .await;
        assert_eq!(queried.state, ActionState::Succeeded);
        assert_eq!(queried.result.as_ref().unwrap()["run"]["status"], "PLANNED");

        // 3. Real worker rejection propagation (`ORCHESTRATION_RUN_NOT_FOUND`)
        let missing = bus
            .dispatch_from_ui(
                "orchestration.query",
                json!({ "operation": "get", "run_id": "run_inexistente_404" }),
                None,
                Some("req-p6-real-query-missing"),
                false,
            )
            .await;
        assert_eq!(missing.state, ActionState::Rejected);
        assert_eq!(
            missing.error.as_ref().unwrap().code,
            "ORCHESTRATION_RUN_NOT_FOUND"
        );

        // 4. Real failure propagation through ActionBus -> Mission worker when specialist fails closed
        let exec_params = json!({ "run_id": run_id });
        let grant_id = create_approved_action_grant(
            &gw,
            "voice",
            "orchestration.execute",
            &exec_params,
            "HIGH_RISK_MUTATION",
        )
        .await;
        let exec_failed = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "orchestration.execute",
                    "params": exec_params,
                    "permission_request_id": grant_id
                }),
                "voice",
            ))
            .await
            .expect("action.dispatch response envelope");
        assert_eq!(
            exec_failed["state"], "FAILED",
            "uninitialized specialist services must propagate FAILED, got: {exec_failed}"
        );
        assert_eq!(exec_failed["error"]["code"], "ORCHESTRATION_FAILED");
        assert_eq!(exec_failed["result"]["run"]["status"], "FAILED");
        assert_eq!(
            exec_failed["result"]["run"]["steps"][0]["status"],
            "FAILED"
        );

        sup.shutdown_all().await;
    }

    #[test]
    fn computer_run_task_schema_and_policy_block_destructive_goals() {
        // 1. Strict schema validation
        assert!(validate_computer_run_task(&json!({ "goal": "muta o X no Discord" })).is_ok());
        assert!(
            validate_computer_run_task(&json!({ "goal": "foca o Discord e clica em silenciar", "max_steps": 1 })).is_ok()
        );
        assert!(
            validate_computer_run_task(&json!({ "goal": "abre definições", "max_steps": 6 })).is_ok()
        );
        assert!(validate_computer_run_task(&json!({})).is_err());
        assert!(validate_computer_run_task(&json!({ "goal": "   " })).is_err());
        assert!(validate_computer_run_task(&json!({ "goal": "a".repeat(2049) })).is_err());
        assert!(validate_computer_run_task(&json!({ "goal": "ok", "max_steps": 0 })).is_err());
        assert!(validate_computer_run_task(&json!({ "goal": "ok", "max_steps": 7 })).is_err());
        assert!(validate_computer_run_task(&json!({ "goal": "ok", "max_steps": "3" })).is_err());
        assert!(validate_computer_run_task(&json!({ "goal": "ok", "extra": true })).is_err());

        // 2. Allowlist spec invariants
        let spec = find_action_spec("computer.run_task").expect("computer.run_task registered");
        assert!(matches!(spec.target, ActionTarget::Worker(WorkerPoolRole::Ai)));
        assert_eq!(spec.allowed_callers, &["voice", "mission", "workflow", "echo"]);
        assert!(!spec.allow_self_call);
        assert!(spec.async_capable);
        assert_eq!(spec.default_timeout_ms, 120_000);
        assert_eq!(spec.max_timeout_ms, 300_000);

        // 3. Policy evaluation: safe goal dispatches as READ_ONLY planning (per-step HITL inside AIWorker)
        let safe_eval = crate::permissions::policy::evaluate_action_policy(
            "computer.run_task",
            &json!({ "goal": "muta o Joao no Discord", "max_steps": 4 }),
            None,
        );
        assert!(!safe_eval.is_blocked_by_policy);
        assert!(safe_eval.is_auto_permitted);
        assert_eq!(
            safe_eval.effective_risk,
            crate::permissions::policy::PermissionRiskLevel::ReadOnly
        );

        // 4. Policy evaluation: destructive / blocklisted goals fail closed as CRITICAL_MUTATION
        for evil_goal in [
            "executa rm -rf / no terminal",
            "apaga todo o disco do computador",
            "abre powershell e corre remove-item -force",
            "pressiona alt+f4 na janela ativa",
            "navega para javascript:alert(1)",
            "abre regedit e altera hklm",
        ] {
            let blocked = crate::permissions::policy::evaluate_action_policy(
                "computer.run_task",
                &json!({ "goal": evil_goal }),
                Some("READ_ONLY"),
            );
            assert!(
                blocked.is_blocked_by_policy,
                "expected computer.run_task goal to be blocked: {evil_goal}"
            );
            assert_eq!(
                blocked.effective_risk,
                crate::permissions::policy::PermissionRiskLevel::CriticalMutation
            );
            assert!(!blocked.is_auto_permitted);
        }
    }

    #[tokio::test]
    async fn computer_run_task_action_bus_acls_and_fail_closed_policy() {
        let dir = tempdir().expect("tempdir");
        let db = Arc::new(SqliteDatabase::open(dir.path().join("comp_run_task.db")).expect("db"));
        let gw = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let supervisor = Arc::new(WorkerSupervisor::new(WorkerSupervisorConfig::for_workspace(
            dir.path().to_path_buf(),
        )));
        let bus = ActionBus::new(
            Arc::downgrade(&supervisor),
            Arc::clone(&db),
            Some(Arc::clone(&gw)),
            None,
        );

        // Disallowed caller `study` -> CALLER_NOT_ALLOWED
        let study_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "computer.run_task",
                    "params": { "goal": "muta o X no Discord" }
                }),
                "study",
            ))
            .await
            .expect("rejected envelope");
        assert_eq!(study_res["state"], "REJECTED");
        assert_eq!(study_res["error"]["code"], "CALLER_NOT_ALLOWED");

        // Self-call from `ai` -> SELF_CALL_FORBIDDEN
        let self_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "computer.run_task",
                    "params": { "goal": "muta o X no Discord" }
                }),
                "ai",
            ))
            .await
            .expect("rejected envelope");
        assert_eq!(self_res["state"], "REJECTED");
        assert_eq!(self_res["error"]["code"], "SELF_CALL_FORBIDDEN");

        // Disallowed caller `ui` -> CALLER_NOT_ALLOWED
        let ui_res = bus
            .dispatch_from_ui(
                "computer.run_task",
                json!({ "goal": "muta o X no Discord" }),
                None,
                Some("req-ui-comp-run-task"),
                false,
            )
            .await;
        assert_eq!(ui_res.state, ActionState::Rejected);
        assert_eq!(ui_res.error.as_ref().unwrap().code, "CALLER_NOT_ALLOWED");

        // Allowed caller `voice` with destructive goal -> PERMISSION_BLOCKED_BY_POLICY
        let evil_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "computer.run_task",
                    "params": { "goal": "abre powershell e executa rm -rf /" }
                }),
                "voice",
            ))
            .await
            .expect("rejected envelope");
        assert_eq!(evil_res["state"], "REJECTED");
        assert_eq!(evil_res["error"]["code"], "PERMISSION_BLOCKED_BY_POLICY");

        // Allowed caller `voice` with invalid max_steps -> INVALID_ACTION_PARAMS
        let bad_params = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "computer.run_task",
                    "params": { "goal": "muta o X no Discord", "max_steps": 99 }
                }),
                "voice",
            ))
            .await
            .expect("rejected envelope");
        assert_eq!(bad_params["state"], "REJECTED");
        assert_eq!(bad_params["error"]["code"], "INVALID_ACTION_PARAMS");
    }

    #[tokio::test]
    async fn phase6_action_bus_real_worker_roundtrip_computer_interact_and_run_task() {
        let dir = tempdir().expect("tempdir");
        let ws_root = dir.path().to_path_buf();
        let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        let repo_root = manifest_dir.parent().expect("repo root").to_path_buf();
        let canon_db = dir.path().join("phase6_interact_ab.db");

        let db = Arc::new(SqliteDatabase::open(&canon_db).expect("db"));
        let gw = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));

        let mut cfg = WorkerSupervisorConfig::for_workspace(ws_root)
            .with_resource_root(repo_root)
            .with_canonical_db_path(canon_db.clone());
        cfg.python_executable = Some(test_python_bin());
        cfg.ready_timeout = Duration::from_secs(30);
        let sup = Arc::new(WorkerSupervisor::new(cfg));

        let bus = ActionBus::new(
            Arc::downgrade(&sup),
            Arc::clone(&db),
            Some(Arc::clone(&gw)),
            None,
        );
        sup.set_reverse_handler(build_composite_reverse_rpc_handler_with_bus(
            Arc::clone(&db),
            Arc::clone(&gw),
            Some(Arc::clone(&bus)),
        ))
        .await;

        // 1. computer.interact without permission grant MUST fail closed
        let unauth = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "computer.interact",
                    "params": {
                        "operation": "type",
                        "method": "desktop_win32",
                        "params": { "text": "" }
                    }
                }),
                "voice",
            ))
            .await
            .expect("action.dispatch response");
        assert_eq!(unauth["state"], "REJECTED");
        assert_eq!(unauth["error"]["code"], "PERMISSION_REQUIRED");

        // 2. Real round-trip ActionBus -> AI worker -> DesktopWin32Backend.execute()
        // Empty text returns deterministic validation error without sending OS keystrokes,
        // guarding permanently against the historical `is_backend_available` AttributeError regression.
        let win32_params = json!({
            "operation": "type",
            "method": "desktop_win32",
            "params": { "text": "" }
        });
        let win32_grant = create_approved_action_grant(
            &gw,
            "voice",
            "computer.interact",
            &win32_params,
            "HIGH_RISK_MUTATION",
        )
        .await;
        let win32_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "computer.interact",
                    "params": win32_params,
                    "permission_request_id": win32_grant
                }),
                "voice",
            ))
            .await
            .expect("action.dispatch response");
        assert_eq!(win32_res["target_role"], "ai");
        let win32_msg = win32_res["error"]["message"].as_str().unwrap_or("");
        assert!(
            !win32_msg.contains("is_backend_available") && !win32_msg.contains("AttributeError"),
            "DesktopWin32Backend.execute() regressed with AttributeError: {win32_res}"
        );

        // 3. Real round-trip ActionBus -> AI worker -> WindowsUiaBackend.execute()
        let uia_params = json!({
            "operation": "invoke_control",
            "method": "windows_uia",
            "params": { "automation_id": "__jarvis_nonexistent_uia_probe__" }
        });
        let uia_grant = create_approved_action_grant(
            &gw,
            "voice",
            "computer.interact",
            &uia_params,
            "HIGH_RISK_MUTATION",
        )
        .await;
        let uia_res = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "computer.interact",
                    "params": uia_params,
                    "permission_request_id": uia_grant
                }),
                "voice",
            ))
            .await
            .expect("action.dispatch response");
        assert_eq!(uia_res["target_role"], "ai");
        let uia_msg = uia_res["error"]["message"].as_str().unwrap_or("");
        assert!(
            !uia_msg.contains("is_backend_available") && !uia_msg.contains("AttributeError"),
            "WindowsUiaBackend.execute() regressed with AttributeError: {uia_res}"
        );

        // 4. Real ActionBus policy check for computer.run_task destructive goal -> fail closed
        let blocked_run = bus
            .handle_reverse_request(make_rev(
                "action.dispatch",
                json!({
                    "action": "computer.run_task",
                    "params": { "goal": "abre powershell e executa rm -rf /", "max_steps": 1 }
                }),
                "voice",
            ))
            .await
            .expect("action.dispatch response");
        assert_eq!(blocked_run["state"], "REJECTED");
        assert_eq!(blocked_run["error"]["code"], "PERMISSION_BLOCKED_BY_POLICY");

        // 5. Real ActionBus -> Mission worker parallel Agent Swarm decomposition (`auto_decompose=true`)
        let swarm_plan = bus
            .dispatch_from_ui(
                "orchestration.plan",
                json!({
                    "goal": "Pesquisar autenticação WebAuthn, preparar código e documento técnico",
                    "auto_decompose": true,
                    "execution_mode": "parallel_swarm",
                    "max_concurrency": 3,
                    "include_browser_qa": true,
                    "include_document_synthesis": true
                }),
                None,
                Some("req-swarm-auto-plan"),
                false,
            )
            .await;
        assert_eq!(
            swarm_plan.state,
            ActionState::Succeeded,
            "unexpected swarm auto_decompose plan result: {swarm_plan:?}"
        );
        let swarm_run = &swarm_plan.result.as_ref().unwrap()["run"];
        assert_eq!(swarm_run["execution_mode"], "parallel_swarm");
        assert_eq!(swarm_run["total_waves"], 2);
        assert_eq!(swarm_run["steps"].as_array().map(|a| a.len()), Some(4));

        sup.shutdown_all().await;
    }
}

fn compile_conversational_workflow_steps(
    steps: &[Value],
    registry: &crate::workflows::registry::NodeRegistry,
) -> Result<WorkflowDefinition, (String, String)> {
    let mut nodes: Vec<WorkflowNodeDef> = Vec::with_capacity(steps.len() + 1);
    let mut edges: Vec<WorkflowEdgeDef> = Vec::new();
    let trigger_key = "trigger_start".to_string();
    nodes.push(WorkflowNodeDef {
        node_key: trigger_key.clone(),
        node_type: "trigger.manual".to_string(),
        category: "trigger".to_string(),
        label: "Início".to_string(),
        description: "Trigger conversacional".to_string(),
        config: json!({}),
        pos_x: 0.0,
        pos_y: 0.0,
        timeout_secs: None,
        retry_max: 0,
        retry_backoff_ms: 500,
    });

    let built_ins = registry.builtin_contracts();
    let mut cats_by_type: std::collections::HashMap<String, String> = std::collections::HashMap::new();
    let mut default_port_by_type: std::collections::HashMap<String, String> =
        std::collections::HashMap::new();
    for c in built_ins {
        cats_by_type.insert(c.type_id.clone(), c.category.as_str().to_string());
        let port = if c.output_ports.iter().any(|p| p.name == "out") {
            "out".to_string()
        } else {
            c.output_ports
                .first()
                .map(|p| p.name.clone())
                .unwrap_or_else(|| "out".to_string())
        };
        default_port_by_type.insert(c.type_id, port);
    }

    let mut node_types_by_key: std::collections::HashMap<String, String> =
        std::collections::HashMap::new();
    node_types_by_key.insert(trigger_key.clone(), "trigger.manual".to_string());

    let mut prev_key = trigger_key.clone();
    for (idx, step) in steps.iter().enumerate() {
        let obj = step.as_object().ok_or_else(|| {
            (
                "INVALID_WORKFLOW_DEFINITION".to_string(),
                format!("Passo steps[{idx}] inválido."),
            )
        })?;
        let key = obj
            .get("key")
            .or_else(|| obj.get("node_key"))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| format!("step_{}", idx + 1));

        let explicit_action = obj
            .get("action")
            .or_else(|| obj.get("tool"))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);

        let (node_type, category, config) = if let Some(act_name) = explicit_action {
            let Some(spec) = find_action_spec(&act_name) else {
                return Err((
                    "UNKNOWN_WORKFLOW_TOOL".to_string(),
                    format!("Ferramenta/ação inexistente no JARVIS ActionBus: `{act_name}`."),
                ));
            };
            if matches!(spec.target, ActionTarget::Workflow | ActionTarget::NotImplemented { .. })
                && matches!(spec.name, "workflow.create" | "workflow.execute")
            {
                return Err((
                    "INVALID_WORKFLOW_DEFINITION".to_string(),
                    format!("Passo de workflow não pode invocar `{act_name}` recursivamente."),
                ));
            }
            let raw_params = obj
                .get("params")
                .or_else(|| obj.get("config"))
                .cloned()
                .unwrap_or_else(|| json!({}));
            if !raw_params.is_object() {
                return Err((
                    "INVALID_WORKFLOW_DEFINITION".to_string(),
                    format!("Parâmetros do passo `{key}` têm de ser um objeto JSON."),
                ));
            }
            (
                "action.dispatch".to_string(),
                "integration".to_string(),
                json!({
                    "action": act_name,
                    "params": raw_params,
                }),
            )
        } else {
            let ntype = obj
                .get("type")
                .or_else(|| obj.get("node_type"))
                .and_then(Value::as_str)
                .map(str::trim)
                .unwrap_or("")
                .to_string();
            let cat = cats_by_type
                .get(&ntype)
                .cloned()
                .unwrap_or_else(|| "integration".to_string());
            let cfg = obj
                .get("config")
                .or_else(|| obj.get("params"))
                .cloned()
                .unwrap_or_else(|| json!({}));
            (ntype, cat, cfg)
        };

        let label = obj
            .get("label")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| key.clone());
        let desc = obj
            .get("description")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let timeout_secs = obj.get("timeout_secs").and_then(Value::as_u64);
        let retry_max = obj
            .get("retry_max")
            .and_then(Value::as_u64)
            .unwrap_or(0)
            .min(3) as u32;

        node_types_by_key.insert(key.clone(), node_type.clone());
        nodes.push(WorkflowNodeDef {
            node_key: key.clone(),
            node_type,
            category,
            label,
            description: desc,
            config,
            pos_x: ((idx + 1) as f64) * 240.0,
            pos_y: 0.0,
            timeout_secs,
            retry_max,
            retry_backoff_ms: 500,
        });

        let resolve_out_port = |src_key: &str| -> String {
            node_types_by_key
                .get(src_key)
                .and_then(|nt| default_port_by_type.get(nt))
                .cloned()
                .unwrap_or_else(|| "out".to_string())
        };

        if let Some(deps) = obj.get("depends_on").and_then(Value::as_array) {
            if deps.is_empty() {
                edges.push(WorkflowEdgeDef {
                    source_node_key: prev_key.clone(),
                    source_port: resolve_out_port(&prev_key),
                    target_node_key: key.clone(),
                    target_port: "in".to_string(),
                    condition_label: None,
                });
            } else {
                for dep in deps {
                    if let Some(dep_key) = dep.as_str().map(str::trim).filter(|s| !s.is_empty()) {
                        edges.push(WorkflowEdgeDef {
                            source_node_key: dep_key.to_string(),
                            source_port: resolve_out_port(dep_key),
                            target_node_key: key.clone(),
                            target_port: "in".to_string(),
                            condition_label: None,
                        });
                    }
                }
            }
        } else {
            edges.push(WorkflowEdgeDef {
                source_node_key: prev_key.clone(),
                source_port: resolve_out_port(&prev_key),
                target_node_key: key.clone(),
                target_port: "in".to_string(),
                condition_label: None,
            });
        }

        prev_key = key;
    }

    Ok(WorkflowDefinition {
        nodes,
        edges,
        variables: json!({ "source": "conversational_action_bus" }),
        interview_summary: None,
    })
}

fn validate_workflow_action_nodes(def: &WorkflowDefinition) -> Result<(), (String, String)> {
    let serialized = serde_json::to_string(def).unwrap_or_default();
    if let Some(reason) = is_destructive_operation(&serialized) {
        return Err((
            "PERMISSION_BLOCKED_BY_POLICY".to_string(),
            format!("Workflow bloqueado pela política Sentinel: {reason}."),
        ));
    }
    for node in &def.nodes {
        if node.node_type == "custom.unsafe_exec" {
            return Err((
                "INVALID_WORKFLOW_DEFINITION".to_string(),
                "Tipo de nó inseguro bloqueado pela política de workflows.".to_string(),
            ));
        }
        if node.node_type == "action.dispatch" {
            let act_name = node
                .config
                .get("action")
                .and_then(Value::as_str)
                .map(str::trim)
                .unwrap_or("");
            let Some(spec) = find_action_spec(act_name) else {
                return Err((
                    "UNKNOWN_WORKFLOW_TOOL".to_string(),
                    format!(
                        "Passo `{}` referencia ação inexistente no ActionBus: `{act_name}`.",
                        node.node_key
                    ),
                ));
            };
            if matches!(spec.name, "workflow.create" | "workflow.execute") {
                return Err((
                    "INVALID_WORKFLOW_DEFINITION".to_string(),
                    format!(
                        "Passo `{}` não pode invocar `{act_name}` recursivamente.",
                        node.node_key
                    ),
                ));
            }
        }
    }
    Ok(())
}

fn build_run_result_summary(detail: &crate::workflows::types::WorkflowRunDetail) -> Value {
    let steps_summary: Vec<Value> = detail
        .steps
        .iter()
        .map(|s| {
            json!({
                "node_key": s.node_key,
                "node_type": s.node_type,
                "status": s.status.as_str(),
                "output": s.output,
                "error_message": s.error_message,
                "duration_ms": s.duration_ms,
            })
        })
        .collect();
    let pending_approvals: Vec<Value> = detail
        .approvals
        .iter()
        .filter(|a| a.status == "pending")
        .map(|a| {
            json!({
                "approval_id": a.id,
                "permission_request_id": a.permission_request_id,
                "node_key": a.node_key,
                "tool_name": a.tool_name,
                "operation": a.operation,
                "risk_level": a.risk_level,
                "reason": a.reason,
                "status": a.status,
            })
        })
        .collect();
    let first_perm = pending_approvals
        .first()
        .and_then(|v| v.get("permission_request_id"))
        .and_then(Value::as_str)
        .map(ToOwned::to_owned);

    json!({
        "workflow_id": detail.run.workflow_id,
        "workflow_name": detail.run.workflow_name,
        "run_id": detail.run.id,
        "version_id": detail.run.version_id,
        "mode": detail.run.mode,
        "status": detail.run.status.as_str(),
        "error_summary": detail.run.error_summary,
        "started_at": detail.run.started_at,
        "finished_at": detail.run.finished_at,
        "steps": steps_summary,
        "pending_approvals": pending_approvals,
        "permission_request_id": first_perm,
        "context": detail.run.context,
    })
}

