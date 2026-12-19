//! Fail-closed HITL Permission Gateway coordinating 300s TTL approvals and Worker Reverse RPC.

use std::collections::{HashMap, VecDeque};
use std::sync::Arc;
use std::time::{Duration, Instant};

use chrono::{SecondsFormat, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::sync::{oneshot, Mutex};
use uuid::Uuid;

use crate::permissions::policy::{
    authoritative_floor_risk, evaluate_action_policy, evaluate_permission_policy,
    policy_catalog_snapshot, PermissionRequestStatus, PermissionRiskLevel,
};
use crate::workers::rpc_client::{ReverseRequest, ReverseRpcHandler, RpcRemoteError};

pub const DEFAULT_PERMISSION_TTL: Duration = Duration::from_secs(300);

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PermissionRequestRecord {
    pub request_id: String,
    pub tool_name: String,
    pub requested_operation: String,
    pub reason: String,
    pub risk_level: String,
    pub affected_resources: Vec<String>,
    pub mission_id: Option<String>,
    pub project_id: Option<String>,
    pub agent_id: Option<String>,
    pub status: PermissionRequestStatus,
    pub policy_reason: String,
    pub decided_by: Option<String>,
    pub created_at: String,
    pub expires_in_ms: u64,
    #[serde(default)]
    pub caller_role: Option<String>,
    #[serde(default)]
    pub bound_action: Option<String>,
    #[serde(default)]
    pub operation_id: Option<String>,
    #[serde(default)]
    pub confirmation_id: Option<String>,
    #[serde(default)]
    pub consumed: bool,
    #[serde(default)]
    pub consumed_at: Option<String>,
    #[serde(default)]
    pub consumed_by_operation: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ActionAuthorizationGrant {
    pub request_id: Option<String>,
    pub effective_risk: PermissionRiskLevel,
    pub grant_source: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ActionAuthorizationError {
    pub code: &'static str,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AuditLogEntry {
    pub timestamp: String,
    pub request_id: String,
    pub event_type: String,
    pub tool_name: String,
    pub risk_level: String,
    pub decision: Option<String>,
    pub details: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct PermissionDecision {
    pub decision: String, // "approved" | "denied"
    pub grant_type: String,
    pub request_id: String,
    pub reason: String,
}

pub type PermissionPromptNotifier = Arc<dyn Fn(&PermissionRequestRecord) + Send + Sync>;

struct ActivePending {
    record: PermissionRequestRecord,
    deadline: Instant,
    waiter: Option<oneshot::Sender<PermissionDecision>>,
}

struct GatewayState {
    requests: HashMap<String, ActivePending>,
    audit_log: VecDeque<AuditLogEntry>,
    notifier: Option<PermissionPromptNotifier>,
}

/// Thread-safe, fail-closed Human-in-the-Loop permission gateway.
#[derive(Clone)]
pub struct PermissionGateway {
    default_ttl: Duration,
    state: Arc<Mutex<GatewayState>>,
}

impl PermissionGateway {
    pub fn new(default_ttl: Duration) -> Self {
        Self {
            default_ttl: default_ttl.max(Duration::from_millis(25)),
            state: Arc::new(Mutex::new(GatewayState {
                requests: HashMap::new(),
                audit_log: VecDeque::with_capacity(512),
                notifier: None,
            })),
        }
    }

    pub async fn set_notifier(&self, notifier: PermissionPromptNotifier) {
        self.state.lock().await.notifier = Some(notifier);
    }

    /// Creates a tracked permission request according to fail-closed policy evaluation.
    pub async fn create_request(
        &self,
        tool_name: impl Into<String>,
        requested_operation: impl Into<String>,
        reason: impl Into<String>,
        risk_level: impl Into<String>,
        affected_resources: Vec<String>,
        mission_id: Option<String>,
        project_id: Option<String>,
        agent_id: Option<String>,
        ttl_override: Option<Duration>,
    ) -> Result<
        (
            PermissionRequestRecord,
            Option<oneshot::Receiver<PermissionDecision>>,
        ),
        String,
    > {
        self.create_scoped_request(
            tool_name,
            requested_operation,
            reason,
            risk_level,
            affected_resources,
            mission_id,
            project_id,
            agent_id,
            None,
            None,
            None,
            None,
            None,
            ttl_override,
        )
        .await
    }

    /// Creates a tracked, caller-bound, scope-verified permission request.
    #[allow(clippy::too_many_arguments)]
    pub async fn create_scoped_request(
        &self,
        tool_name: impl Into<String>,
        requested_operation: impl Into<String>,
        reason: impl Into<String>,
        risk_level: impl Into<String>,
        affected_resources: Vec<String>,
        mission_id: Option<String>,
        project_id: Option<String>,
        agent_id: Option<String>,
        caller_role: Option<String>,
        bound_action: Option<String>,
        operation_id: Option<String>,
        confirmation_id: Option<String>,
        action_params: Option<&Value>,
        ttl_override: Option<Duration>,
    ) -> Result<
        (
            PermissionRequestRecord,
            Option<oneshot::Receiver<PermissionDecision>>,
        ),
        String,
    > {
        let tool_name = tool_name.into();
        let requested_operation = requested_operation.into();
        let reason = reason.into();
        let claimed_risk = risk_level.into();

        let (initial_status, policy_reason, is_blocked, is_auto_permitted, effective_risk_str) =
            if let (Some(act), Some(params_val)) = (bound_action.as_deref(), action_params) {
                let action_eval = evaluate_action_policy(act, params_val, Some(&claimed_risk));
                (
                    action_eval.initial_status,
                    action_eval.reason,
                    action_eval.is_blocked_by_policy,
                    action_eval.is_auto_permitted,
                    action_eval.effective_risk.as_str().to_string(),
                )
            } else {
                let eval = evaluate_permission_policy(&tool_name, &requested_operation, &claimed_risk);
                let floor = authoritative_floor_risk(
                    bound_action.as_deref().unwrap_or(&tool_name),
                    action_params,
                );
                let effective = PermissionRiskLevel::parse_lossy(&claimed_risk)
                    .map(|c| c.max(floor).as_str().to_string())
                    .unwrap_or_else(|| claimed_risk.clone());
                (
                    eval.initial_status,
                    eval.reason,
                    eval.is_blocked_by_policy,
                    eval.is_auto_permitted,
                    effective,
                )
            };

        let ttl = ttl_override
            .map(|d| d.min(self.default_ttl).max(Duration::from_millis(10)))
            .unwrap_or(self.default_ttl);
        let request_id = format!("perm-{}", Uuid::new_v4().simple());
        let now = Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true);

        let record = PermissionRequestRecord {
            request_id: request_id.clone(),
            tool_name: tool_name.clone(),
            requested_operation: requested_operation.clone(),
            reason,
            risk_level: effective_risk_str.clone(),
            affected_resources,
            mission_id,
            project_id,
            agent_id,
            status: initial_status,
            policy_reason: policy_reason.clone(),
            decided_by: None,
            created_at: now.clone(),
            expires_in_ms: ttl.as_millis() as u64,
            caller_role,
            bound_action,
            operation_id,
            confirmation_id,
            consumed: false,
            consumed_at: None,
            consumed_by_operation: None,
        };

        let mut guard = self.state.lock().await;
        push_audit(
            &mut guard.audit_log,
            AuditLogEntry {
                timestamp: now,
                request_id: request_id.clone(),
                event_type: if is_blocked {
                    "BLOCKED_BY_POLICY".into()
                } else if is_auto_permitted {
                    "AUTO_PERMITTED".into()
                } else {
                    "REQUEST_CREATED".into()
                },
                tool_name,
                risk_level: effective_risk_str,
                decision: None,
                details: policy_reason.clone(),
            },
        );

        if is_blocked {
            guard.requests.insert(
                request_id,
                ActivePending {
                    record: record.clone(),
                    deadline: Instant::now() + ttl,
                    waiter: None,
                },
            );
            return Err(format!("PERMISSION_BLOCKED_BY_POLICY: {policy_reason}"));
        }

        if is_auto_permitted {
            guard.requests.insert(
                request_id,
                ActivePending {
                    record: record.clone(),
                    deadline: Instant::now() + ttl,
                    waiter: None,
                },
            );
            return Ok((record, None));
        }

        let (tx, rx) = oneshot::channel();
        if let Some(cb) = &guard.notifier {
            cb(&record);
        }
        guard.requests.insert(
            request_id,
            ActivePending {
                record: record.clone(),
                deadline: Instant::now() + ttl,
                waiter: Some(tx),
            },
        );

        Ok((record, Some(rx)))
    }

    /// Resolves an explicit human approval, validating scope isolation and TTL expiry.
    pub async fn approve_request(
        &self,
        request_id: &str,
        decided_by: &str,
        grant_type: &str,
        expected_project_id: Option<&str>,
        expected_mission_id: Option<&str>,
    ) -> Result<PermissionRequestRecord, String> {
        self.resolve_decision(
            request_id,
            true,
            decided_by,
            grant_type,
            "Approved by operator",
            expected_project_id,
            expected_mission_id,
        )
        .await
    }

    /// Denies an active permission request.
    pub async fn deny_request(
        &self,
        request_id: &str,
        decided_by: &str,
        reason: &str,
        expected_project_id: Option<&str>,
        expected_mission_id: Option<&str>,
    ) -> Result<PermissionRequestRecord, String> {
        self.resolve_decision(
            request_id,
            false,
            decided_by,
            "denied",
            reason,
            expected_project_id,
            expected_mission_id,
        )
        .await
    }

    #[allow(clippy::too_many_arguments)]
    async fn resolve_decision(
        &self,
        request_id: &str,
        approved: bool,
        decided_by: &str,
        grant_type: &str,
        reason: &str,
        expected_project_id: Option<&str>,
        expected_mission_id: Option<&str>,
    ) -> Result<PermissionRequestRecord, String> {
        let mut guard = self.state.lock().await;
        let Some(entry) = guard.requests.get_mut(request_id) else {
            return Err(format!("PERMISSION_NOT_FOUND: {request_id}"));
        };

        if let Some(bound_proj) = entry.record.project_id.as_deref() {
            if expected_project_id != Some(bound_proj) {
                return Err(format!(
                    "CROSS_PROJECT_APPROVAL_DENIED: request belongs to project `{bound_proj}`"
                ));
            }
        }
        if let Some(bound_mission) = entry.record.mission_id.as_deref() {
            if expected_mission_id != Some(bound_mission) {
                return Err(format!(
                    "CROSS_MISSION_APPROVAL_DENIED: request belongs to mission `{bound_mission}`"
                ));
            }
        }

        if entry.record.status != PermissionRequestStatus::WaitingForUser {
            return Err(format!(
                "INVALID_APPROVAL_STATE: request `{request_id}` is already {:?}",
                entry.record.status
            ));
        }

        if Instant::now() > entry.deadline {
            entry.record.status = PermissionRequestStatus::Expired;
            let expired_waiter = entry.waiter.take();
            let snapshot = entry.record.clone();
            if let Some(tx) = expired_waiter {
                let _ = tx.send(PermissionDecision {
                    decision: "denied".to_string(),
                    grant_type: "expired".to_string(),
                    request_id: request_id.to_string(),
                    reason: "Permission approval TTL expired (fail-closed)".to_string(),
                });
            }
            push_audit(
                &mut guard.audit_log,
                AuditLogEntry {
                    timestamp: Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true),
                    request_id: request_id.to_string(),
                    event_type: "EXPIRED".to_string(),
                    tool_name: snapshot.tool_name.clone(),
                    risk_level: snapshot.risk_level.clone(),
                    decision: Some("denied".to_string()),
                    details: "TTL elapsed before human decision".to_string(),
                },
            );
            return Err(format!("PERMISSION_EXPIRED: {request_id}"));
        }

        entry.record.status = if approved {
            PermissionRequestStatus::Approved
        } else {
            PermissionRequestStatus::Denied
        };
        entry.record.decided_by = Some(decided_by.to_string());
        let waiter = entry.waiter.take();
        let snapshot = entry.record.clone();

        push_audit(
            &mut guard.audit_log,
            AuditLogEntry {
                timestamp: Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true),
                request_id: request_id.to_string(),
                event_type: if approved { "APPROVED" } else { "DENIED" }.to_string(),
                tool_name: snapshot.tool_name.clone(),
                risk_level: snapshot.risk_level.clone(),
                decision: Some(if approved { "approved" } else { "denied" }.to_string()),
                details: reason.to_string(),
            },
        );

        if let Some(tx) = waiter {
            let _ = tx.send(PermissionDecision {
                decision: if approved { "approved" } else { "denied" }.to_string(),
                grant_type: if approved {
                    grant_type.to_string()
                } else {
                    "denied".to_string()
                },
                request_id: request_id.to_string(),
                reason: reason.to_string(),
            });
        }

        Ok(snapshot)
    }

    /// Expires any stale pending requests fail-closed.
    pub async fn sweep_expired(&self) -> Vec<String> {
        let now = Instant::now();
        let mut expired_ids = Vec::new();
        let mut guard = self.state.lock().await;
        for (req_id, entry) in guard.requests.iter_mut() {
            if entry.record.status == PermissionRequestStatus::WaitingForUser
                && now > entry.deadline
            {
                entry.record.status = PermissionRequestStatus::Expired;
                if let Some(tx) = entry.waiter.take() {
                    let _ = tx.send(PermissionDecision {
                        decision: "denied".to_string(),
                        grant_type: "expired".to_string(),
                        request_id: req_id.clone(),
                        reason: "Permission approval TTL expired (fail-closed)".to_string(),
                    });
                }
                expired_ids.push(req_id.clone());
            }
        }
        expired_ids
    }

    pub async fn pending_requests(&self) -> Vec<PermissionRequestRecord> {
        let _ = self.sweep_expired().await;
        let guard = self.state.lock().await;
        guard
            .requests
            .values()
            .filter(|e| e.record.status == PermissionRequestStatus::WaitingForUser)
            .map(|e| e.record.clone())
            .collect()
    }

    pub async fn get_request(&self, request_id: &str) -> Option<PermissionRequestRecord> {
        let _ = self.sweep_expired().await;
        let guard = self.state.lock().await;
        guard.requests.get(request_id).map(|e| e.record.clone())
    }

    /// Cancels an active or unused permission grant fail-closed, unblocking any pending waiter.
    pub async fn cancel_request(
        &self,
        request_id: &str,
        actor: &str,
        reason: &str,
        expected_project_id: Option<&str>,
        expected_mission_id: Option<&str>,
    ) -> Result<PermissionRequestRecord, String> {
        let mut guard = self.state.lock().await;
        let Some(entry) = guard.requests.get_mut(request_id) else {
            return Err(format!("PERMISSION_NOT_FOUND: {request_id}"));
        };
        if let Some(bound_proj) = entry.record.project_id.as_deref() {
            if expected_project_id.is_some() && expected_project_id != Some(bound_proj) {
                return Err(format!(
                    "CROSS_PROJECT_CANCEL_DENIED: request belongs to project `{bound_proj}`"
                ));
            }
        }
        if let Some(bound_mission) = entry.record.mission_id.as_deref() {
            if expected_mission_id.is_some() && expected_mission_id != Some(bound_mission) {
                return Err(format!(
                    "CROSS_MISSION_CANCEL_DENIED: request belongs to mission `{bound_mission}`"
                ));
            }
        }
        if entry.record.consumed || entry.record.status == PermissionRequestStatus::Executed {
            return Err(format!(
                "PERMISSION_ALREADY_CONSUMED: request `{request_id}` was already executed"
            ));
        }
        if !matches!(
            entry.record.status,
            PermissionRequestStatus::WaitingForUser
                | PermissionRequestStatus::Approved
                | PermissionRequestStatus::Available
        ) {
            return Err(format!(
                "INVALID_CANCEL_STATE: request `{request_id}` is already {:?}",
                entry.record.status
            ));
        }

        entry.record.status = PermissionRequestStatus::Denied;
        entry.record.decided_by = Some(actor.to_string());
        entry.record.policy_reason = reason.to_string();
        let waiter = entry.waiter.take();
        let snapshot = entry.record.clone();

        push_audit(
            &mut guard.audit_log,
            AuditLogEntry {
                timestamp: Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true),
                request_id: request_id.to_string(),
                event_type: "CANCELLED".to_string(),
                tool_name: snapshot.tool_name.clone(),
                risk_level: snapshot.risk_level.clone(),
                decision: Some("cancelled".to_string()),
                details: reason.to_string(),
            },
        );

        if let Some(tx) = waiter {
            let _ = tx.send(PermissionDecision {
                decision: "denied".to_string(),
                grant_type: "cancelled".to_string(),
                request_id: request_id.to_string(),
                reason: reason.to_string(),
            });
        }

        Ok(snapshot)
    }

    pub async fn audit_entries(&self) -> Vec<AuditLogEntry> {
        self.state.lock().await.audit_log.iter().cloned().collect()
    }

    /// Authoritative gate invoked by `ActionBus` before dispatching ANY protected action.
    pub async fn authorize_action_dispatch(
        &self,
        caller_role: &str,
        action: &str,
        params: &Value,
        permission_request_id: Option<&str>,
        dispatch_operation_id: Option<&str>,
    ) -> Result<ActionAuthorizationGrant, ActionAuthorizationError> {
        let _ = self.sweep_expired().await;
        let eval = evaluate_action_policy(action, params, None);
        if eval.is_blocked_by_policy {
            let mut guard = self.state.lock().await;
            push_audit(
                &mut guard.audit_log,
                AuditLogEntry {
                    timestamp: Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true),
                    request_id: permission_request_id.unwrap_or("none").to_string(),
                    event_type: "ACTION_BLOCKED_BY_POLICY".to_string(),
                    tool_name: action.to_string(),
                    risk_level: eval.effective_risk.as_str().to_string(),
                    decision: Some("denied".to_string()),
                    details: format!("caller={caller_role}: {}", eval.reason),
                },
            );
            return Err(ActionAuthorizationError {
                code: "PERMISSION_BLOCKED_BY_POLICY",
                message: eval.reason,
            });
        }

        let mut guard = self.state.lock().await;

        if let Some(raw_req_id) = permission_request_id {
            let req_id = raw_req_id.trim();
            if req_id.is_empty() {
                return Err(ActionAuthorizationError {
                    code: "PERMISSION_REQUIRED",
                    message: "Identificador `permission_request_id` vazio não é permitido."
                        .to_string(),
                });
            }

            let Some(entry) = guard.requests.get_mut(req_id) else {
                push_audit(
                    &mut guard.audit_log,
                    AuditLogEntry {
                        timestamp: Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true),
                        request_id: req_id.to_string(),
                        event_type: "ACTION_PERMISSION_NOT_FOUND".to_string(),
                        tool_name: action.to_string(),
                        risk_level: eval.effective_risk.as_str().to_string(),
                        decision: Some("denied".to_string()),
                        details: format!("caller={caller_role}: unknown grant '{req_id}'"),
                    },
                );
                return Err(ActionAuthorizationError {
                    code: "PERMISSION_NOT_FOUND",
                    message: format!("Pedido de permissão '{req_id}' não existe no PermissionGateway."),
                });
            };

            if entry.record.consumed || entry.record.status == PermissionRequestStatus::Executed {
                let risk_copy = entry.record.risk_level.clone();
                push_audit(
                    &mut guard.audit_log,
                    AuditLogEntry {
                        timestamp: Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true),
                        request_id: req_id.to_string(),
                        event_type: "ACTION_PERMISSION_REUSED".to_string(),
                        tool_name: action.to_string(),
                        risk_level: risk_copy,
                        decision: Some("denied".to_string()),
                        details: format!("caller={caller_role}: replay blocked for '{req_id}'"),
                    },
                );
                return Err(ActionAuthorizationError {
                    code: "PERMISSION_REUSED",
                    message: format!(
                        "Autorização '{req_id}' já foi consumida (single-use) e não pode ser reutilizada."
                    ),
                });
            }

            if Instant::now() > entry.deadline
                || entry.record.status == PermissionRequestStatus::Expired
            {
                entry.record.status = PermissionRequestStatus::Expired;
                let risk_copy = entry.record.risk_level.clone();
                if let Some(tx) = entry.waiter.take() {
                    let _ = tx.send(PermissionDecision {
                        decision: "denied".to_string(),
                        grant_type: "expired".to_string(),
                        request_id: req_id.to_string(),
                        reason: "Permission grant TTL expired before dispatch".to_string(),
                    });
                }
                push_audit(
                    &mut guard.audit_log,
                    AuditLogEntry {
                        timestamp: Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true),
                        request_id: req_id.to_string(),
                        event_type: "ACTION_PERMISSION_EXPIRED".to_string(),
                        tool_name: action.to_string(),
                        risk_level: risk_copy,
                        decision: Some("denied".to_string()),
                        details: format!("caller={caller_role}: grant '{req_id}' expired"),
                    },
                );
                return Err(ActionAuthorizationError {
                    code: "PERMISSION_EXPIRED",
                    message: format!("Autorização '{req_id}' expirou e já não é válida."),
                });
            }

            match entry.record.status {
                PermissionRequestStatus::Denied | PermissionRequestStatus::Failed => {
                    return Err(ActionAuthorizationError {
                        code: "PERMISSION_DENIED",
                        message: format!("Autorização '{req_id}' foi recusada ou cancelada."),
                    });
                }
                PermissionRequestStatus::BlockedByPolicy => {
                    return Err(ActionAuthorizationError {
                        code: "PERMISSION_BLOCKED_BY_POLICY",
                        message: entry.record.policy_reason.clone(),
                    });
                }
                PermissionRequestStatus::WaitingForUser => {
                    return Err(ActionAuthorizationError {
                        code: "PERMISSION_NOT_APPROVED",
                        message: format!(
                            "Autorização '{req_id}' ainda aguarda aprovação explícita do utilizador."
                        ),
                    });
                }
                PermissionRequestStatus::Available => {
                    let is_ro_record = PermissionRiskLevel::parse_lossy(&entry.record.risk_level)
                        == Some(PermissionRiskLevel::ReadOnly);
                    let permitted_ro = eval.is_auto_permitted
                        || (eval.allow_read_only_prompt_grant
                            && is_ro_record
                            && is_strict_read_only_prompt(params));
                    if !permitted_ro {
                        return Err(ActionAuthorizationError {
                            code: "PERMISSION_NOT_APPROVED",
                            message: format!(
                                "Grant READ_ONLY '{req_id}' não é suficiente para a ação protegida '{action}'."
                            ),
                        });
                    }
                }
                PermissionRequestStatus::Approved => {}
                PermissionRequestStatus::Expired | PermissionRequestStatus::Executed => {
                    return Err(ActionAuthorizationError {
                        code: "PERMISSION_DENIED",
                        message: format!("Estado inválido da autorização '{req_id}'."),
                    });
                }
            }

            if let Some(bound_caller) = entry.record.caller_role.as_deref() {
                if bound_caller != caller_role {
                    return Err(ActionAuthorizationError {
                        code: "PERMISSION_CALLER_MISMATCH",
                        message: format!(
                            "Autorização '{req_id}' pertence ao worker '{bound_caller}', não a '{caller_role}'."
                        ),
                    });
                }
            }

            if let Some(bound_act) = entry.record.bound_action.as_deref() {
                if bound_act != action {
                    return Err(ActionAuthorizationError {
                        code: "PERMISSION_ACTION_MISMATCH",
                        message: format!(
                            "Autorização '{req_id}' está vinculada à ação '{bound_act}', não a '{action}'."
                        ),
                    });
                }
            } else if !entry.record.tool_name.eq_ignore_ascii_case(action) {
                return Err(ActionAuthorizationError {
                    code: "PERMISSION_ACTION_MISMATCH",
                    message: format!(
                        "Autorização '{req_id}' para '{}' não corresponde à ação '{action}'.",
                        entry.record.tool_name
                    ),
                });
            }

            if let Some(bound_proj) = entry.record.project_id.as_deref() {
                let param_proj = params
                    .get("project_id")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty());
                if param_proj != Some(bound_proj) {
                    return Err(ActionAuthorizationError {
                        code: "PERMISSION_SCOPE_MISMATCH",
                        message: format!(
                            "Autorização '{req_id}' está limitada ao projeto '{bound_proj}'."
                        ),
                    });
                }
            }

            if let Some(bound_mission) = entry.record.mission_id.as_deref() {
                let param_mission = params
                    .get("mission_id")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty());
                if param_mission != Some(bound_mission) {
                    return Err(ActionAuthorizationError {
                        code: "PERMISSION_SCOPE_MISMATCH",
                        message: format!(
                            "Autorização '{req_id}' está limitada à missão '{bound_mission}'."
                        ),
                    });
                }
            }

            if action == "app.open_local" && !entry.record.affected_resources.is_empty() {
                if let Some(target_hint) = extract_local_app_target_hint(params) {
                    let target_low = target_hint.to_ascii_lowercase();
                    let matches_resource = entry.record.affected_resources.iter().any(|r| {
                        let r_low = r.trim().to_ascii_lowercase();
                        !r_low.is_empty()
                            && (r_low == target_low
                                || target_low.contains(&r_low)
                                || r_low.contains(&target_low))
                    });
                    if !matches_resource {
                        return Err(ActionAuthorizationError {
                            code: "PERMISSION_SCOPE_MISMATCH",
                            message: format!(
                                "Autorização '{req_id}' para {:?} não cobre o recurso '{target_hint}'.",
                                entry.record.affected_resources
                            ),
                        });
                    }
                }
            }

            let now_ts = Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true);
            entry.record.consumed = true;
            entry.record.status = PermissionRequestStatus::Executed;
            entry.record.consumed_at = Some(now_ts.clone());
            entry.record.consumed_by_operation = dispatch_operation_id.map(ToOwned::to_owned);
            let grant_risk = PermissionRiskLevel::parse_lossy(&entry.record.risk_level)
                .unwrap_or(eval.effective_risk);
            let tool_copy = entry.record.tool_name.clone();
            let risk_copy = entry.record.risk_level.clone();

            push_audit(
                &mut guard.audit_log,
                AuditLogEntry {
                    timestamp: now_ts,
                    request_id: req_id.to_string(),
                    event_type: "GRANT_CONSUMED".to_string(),
                    tool_name: tool_copy,
                    risk_level: risk_copy,
                    decision: Some("executed".to_string()),
                    details: format!(
                        "caller={caller_role}, action={action}, op={}",
                        dispatch_operation_id.unwrap_or("none")
                    ),
                },
            );

            return Ok(ActionAuthorizationGrant {
                request_id: Some(req_id.to_string()),
                effective_risk: grant_risk,
                grant_source: "explicit_gateway_grant".to_string(),
            });
        }

        if eval.is_auto_permitted {
            push_audit(
                &mut guard.audit_log,
                AuditLogEntry {
                    timestamp: Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true),
                    request_id: dispatch_operation_id.unwrap_or("readonly").to_string(),
                    event_type: "AUTO_PERMITTED_READ_ONLY".to_string(),
                    tool_name: action.to_string(),
                    risk_level: eval.effective_risk.as_str().to_string(),
                    decision: Some("approved".to_string()),
                    details: format!("caller={caller_role}: {}", eval.reason),
                },
            );
            return Ok(ActionAuthorizationGrant {
                request_id: None,
                effective_risk: eval.effective_risk,
                grant_source: "read_only_policy".to_string(),
            });
        }

        push_audit(
            &mut guard.audit_log,
            AuditLogEntry {
                timestamp: Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true),
                request_id: "missing".to_string(),
                event_type: "REJECTED_MISSING_PERMISSION".to_string(),
                tool_name: action.to_string(),
                risk_level: eval.effective_risk.as_str().to_string(),
                decision: Some("denied".to_string()),
                details: format!("caller={caller_role}: missing permission_request_id for {action}"),
            },
        );
        Err(ActionAuthorizationError {
            code: "PERMISSION_REQUIRED",
            message: format!(
                "Ação protegida '{action}' exige autorização prévia verificável (`permission_request_id`) no PermissionGateway."
            ),
        })
    }

    /// Produces a Reverse RPC handler that enforces policy + unified authorization fail-closed
    /// for Python worker requests (`permission.*`).
    pub fn as_reverse_rpc_handler(&self) -> ReverseRpcHandler {
        let gw = self.clone();
        Arc::new(move |req| {
            let gw = gw.clone();
            Box::pin(async move { gw.handle_reverse_request(req).await })
        })
    }

    /// Handles Reverse-RPC `permission.*` methods authoritatively using server-bound `req.caller_role`.
    pub async fn handle_reverse_request(
        &self,
        req: ReverseRequest,
    ) -> Result<Value, RpcRemoteError> {
        let server_caller = req.caller_role.trim().to_string();
        match req.method.as_str() {
            "permission.evaluate" => self.handle_rpc_evaluate(&req.params),
            "permission.create_request" => {
                self.handle_rpc_create_request(&server_caller, &req.params).await
            }
            "permission.request_approval" => {
                self.handle_rpc_request_approval(&server_caller, &req.params).await
            }
            "permission.approve" => self.handle_rpc_approve(&server_caller, &req.params).await,
            "permission.deny" | "permission.cancel" => {
                self.handle_rpc_deny(&server_caller, &req.params).await
            }
            "permission.get_pending" => {
                let pending = self.pending_requests().await;
                Ok(json!({ "requests": pending }))
            }
            "permission.get_status" => {
                let Some(request_id) = req
                    .params
                    .get("request_id")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                else {
                    return Err(RpcRemoteError {
                        code: -32602,
                        message: "Missing or invalid 'request_id'".to_string(),
                        data: None,
                    });
                };
                match self.get_request(request_id).await {
                    Some(rec) => serde_json::to_value(rec).map_err(|e| RpcRemoteError {
                        code: -32603,
                        message: e.to_string(),
                        data: None,
                    }),
                    None => Err(RpcRemoteError {
                        code: -32003,
                        message: format!("PERMISSION_NOT_FOUND: {request_id}"),
                        data: None,
                    }),
                }
            }
            "permission.audit_log" => {
                let entries = self.audit_entries().await;
                Ok(json!({ "entries": entries, "policy": policy_catalog_snapshot() }))
            }
            other => Err(RpcRemoteError {
                code: -32601,
                message: format!("Unsupported reverse RPC method: {other}"),
                data: None,
            }),
        }
    }

    fn handle_rpc_evaluate(&self, params: &Value) -> Result<Value, RpcRemoteError> {
        let tool_name = params
            .get("tool_name")
            .and_then(Value::as_str)
            .or_else(|| params.get("action").and_then(Value::as_str))
            .unwrap_or("unknown");
        let requested_operation = params
            .get("requested_operation")
            .and_then(Value::as_str)
            .unwrap_or("");
        let claimed_risk = params
            .get("risk_level")
            .or_else(|| params.get("security_level"))
            .and_then(Value::as_str)
            .unwrap_or("LOW_RISK_MUTATION");

        if let Some(action) = params
            .get("action")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            let empty_obj = json!({});
            let action_params = params.get("params").unwrap_or(&empty_obj);
            let eval = evaluate_action_policy(action, action_params, Some(claimed_risk));
            return Ok(json!({
                "tool_name": tool_name,
                "action": action,
                "effective_risk": eval.effective_risk.as_str(),
                "is_auto_permitted": eval.is_auto_permitted,
                "requires_explicit_grant": eval.requires_explicit_grant,
                "requires_human_approval": eval.requires_human_approval,
                "is_blocked_by_policy": eval.is_blocked_by_policy,
                "allow_read_only_prompt_grant": eval.allow_read_only_prompt_grant,
                "initial_status": eval.initial_status,
                "reason": eval.reason,
                "authoritative_owner": "rust_permission_gateway",
            }));
        }

        let eval = evaluate_permission_policy(tool_name, requested_operation, claimed_risk);
        let floor = authoritative_floor_risk(tool_name, params.get("params"));
        let effective = PermissionRiskLevel::parse_lossy(claimed_risk)
            .map(|c| c.max(floor).as_str().to_string())
            .unwrap_or_else(|| claimed_risk.to_string());
        Ok(json!({
            "tool_name": tool_name,
            "effective_risk": effective,
            "is_auto_permitted": eval.is_auto_permitted,
            "is_eligible_for_human_approval": eval.is_eligible_for_human_approval,
            "is_blocked_by_policy": eval.is_blocked_by_policy,
            "initial_status": eval.initial_status,
            "reason": eval.reason,
            "authoritative_owner": "rust_permission_gateway",
        }))
    }

    async fn handle_rpc_create_request(
        &self,
        server_caller: &str,
        params: &Value,
    ) -> Result<Value, RpcRemoteError> {
        let action = params
            .get("action")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let tool_name = params
            .get("tool_name")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .or(action)
            .ok_or_else(|| RpcRemoteError {
                code: -32602,
                message: "Missing 'tool_name' or 'action' in permission.create_request"
                    .to_string(),
                data: None,
            })?;
        let resource = params.get("resource").and_then(Value::as_str).unwrap_or("");
        let reason = params
            .get("reason")
            .and_then(Value::as_str)
            .unwrap_or("Worker Reverse RPC authorization request");
        let security_level = params
            .get("risk_level")
            .or_else(|| params.get("security_level"))
            .and_then(Value::as_str)
            .unwrap_or("LOW_RISK_MUTATION");
        let project_id = params
            .get("project_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let mission_id = params
            .get("mission_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let operation_id = params
            .get("operation_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let confirmation_id = params
            .get("confirmation_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let ttl_override = params
            .get("ttl_seconds")
            .and_then(Value::as_f64)
            .filter(|v| v.is_finite() && *v > 0.0)
            .map(Duration::from_secs_f64);

        let mut affected_resources: Vec<String> = params
            .get("affected_resources")
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .map(ToOwned::to_owned)
                    .collect()
            })
            .unwrap_or_default();
        if affected_resources.is_empty() && !resource.is_empty() {
            affected_resources.push(resource.to_string());
        }

        let action_params = params.get("params");
        let normalized_risk = if action == Some("ai.orchestrate")
            && security_level.eq_ignore_ascii_case("READ_ONLY")
        {
            if let Some(p) = action_params {
                if is_strict_read_only_prompt(p) {
                    "READ_ONLY"
                } else {
                    "LOW_RISK_MUTATION"
                }
            } else {
                "LOW_RISK_MUTATION"
            }
        } else {
            security_level
        };

        let requested_op = if resource.is_empty() {
            tool_name.to_string()
        } else {
            format!("{tool_name} {resource}")
        };

        if action == Some("ai.orchestrate") && normalized_risk == "READ_ONLY" {
            return self
                .create_validated_readonly_ai_grant(
                    tool_name,
                    requested_op,
                    reason,
                    affected_resources,
                    mission_id,
                    project_id,
                    server_caller.to_string(),
                    operation_id,
                    ttl_override,
                )
                .await;
        }

        let effective_params_for_eval = action_params.filter(|_| action.is_some());
        let (record, _rx_opt) = self
            .create_scoped_request(
                tool_name,
                requested_op,
                reason,
                normalized_risk,
                affected_resources,
                mission_id,
                project_id,
                Some(server_caller.to_string()),
                Some(server_caller.to_string()),
                action.map(ToOwned::to_owned),
                operation_id,
                confirmation_id,
                effective_params_for_eval,
                ttl_override,
            )
            .await
            .map_err(|msg| RpcRemoteError {
                code: -32003,
                message: msg,
                data: None,
            })?;

        serde_json::to_value(record).map_err(|e| RpcRemoteError {
            code: -32603,
            message: e.to_string(),
            data: None,
        })
    }

    #[allow(clippy::too_many_arguments)]
    async fn create_validated_readonly_ai_grant(
        &self,
        tool_name: &str,
        requested_op: String,
        reason: &str,
        affected_resources: Vec<String>,
        mission_id: Option<String>,
        project_id: Option<String>,
        server_caller: String,
        operation_id: Option<String>,
        ttl_override: Option<Duration>,
    ) -> Result<Value, RpcRemoteError> {
        let eval = evaluate_permission_policy("cat", &requested_op, "READ_ONLY");
        if eval.is_blocked_by_policy {
            return Err(RpcRemoteError {
                code: -32003,
                message: format!("PERMISSION_BLOCKED_BY_POLICY: {}", eval.reason),
                data: None,
            });
        }
        let ttl = ttl_override
            .map(|d| d.min(self.default_ttl).max(Duration::from_millis(10)))
            .unwrap_or(self.default_ttl);
        let request_id = format!("perm-{}", Uuid::new_v4().simple());
        let now = Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true);
        let record = PermissionRequestRecord {
            request_id: request_id.clone(),
            tool_name: tool_name.to_string(),
            requested_operation: requested_op,
            reason: reason.to_string(),
            risk_level: "READ_ONLY".to_string(),
            affected_resources,
            mission_id,
            project_id,
            agent_id: Some(server_caller.clone()),
            status: PermissionRequestStatus::Available,
            policy_reason: "Read-only AI query validated and auto-permitted by Rust PermissionGateway.".to_string(),
            decided_by: Some("policy_readonly".to_string()),
            created_at: now.clone(),
            expires_in_ms: ttl.as_millis() as u64,
            caller_role: Some(server_caller),
            bound_action: Some("ai.orchestrate".to_string()),
            operation_id,
            confirmation_id: None,
            consumed: false,
            consumed_at: None,
            consumed_by_operation: None,
        };
        let mut guard = self.state.lock().await;
        push_audit(
            &mut guard.audit_log,
            AuditLogEntry {
                timestamp: now,
                request_id: request_id.clone(),
                event_type: "AUTO_PERMITTED_AI_READONLY".to_string(),
                tool_name: tool_name.to_string(),
                risk_level: "READ_ONLY".to_string(),
                decision: Some("approved".to_string()),
                details: record.policy_reason.clone(),
            },
        );
        guard.requests.insert(
            request_id,
            ActivePending {
                record: record.clone(),
                deadline: Instant::now() + ttl,
                waiter: None,
            },
        );
        serde_json::to_value(record).map_err(|e| RpcRemoteError {
            code: -32603,
            message: e.to_string(),
            data: None,
        })
    }

    async fn handle_rpc_request_approval(
        &self,
        server_caller: &str,
        params: &Value,
    ) -> Result<Value, RpcRemoteError> {
        let action_opt = params
            .get("action")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let tool_name = params
            .get("tool_name")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .or(action_opt)
            .unwrap_or("unknown");
        let action_label = action_opt.unwrap_or(tool_name);
        let resource = params.get("resource").and_then(Value::as_str).unwrap_or("");
        let reason = params
            .get("reason")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("Worker Reverse RPC authorization request");
        let security_level = params
            .get("security_level")
            .or_else(|| params.get("risk_level"))
            .and_then(Value::as_str)
            .unwrap_or("LOW_RISK_MUTATION");
        let project_id = params
            .get("project_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let mission_id = params
            .get("mission_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let operation_id = params
            .get("operation_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let confirmation_id = params
            .get("confirmation_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let timeout_ms = params
            .get("timeout_ms")
            .and_then(Value::as_u64)
            .unwrap_or(DEFAULT_PERMISSION_TTL.as_millis() as u64)
            .min(DEFAULT_PERMISSION_TTL.as_millis() as u64);

        let mut affected_resources: Vec<String> = params
            .get("affected_resources")
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .map(ToOwned::to_owned)
                    .collect()
            })
            .unwrap_or_default();
        if affected_resources.is_empty() && !resource.is_empty() {
            affected_resources.push(resource.to_string());
        }

        let requested_op = if resource.is_empty() {
            action_label.to_string()
        } else {
            format!("{action_label} {resource}")
        };
        let bound_action = action_opt
            .filter(|a| *a != "unknown")
            .map(ToOwned::to_owned);
        let action_params = params.get("params").filter(|_| bound_action.is_some());

        let (record, rx_opt) = self
            .create_scoped_request(
                tool_name,
                requested_op,
                reason,
                security_level,
                affected_resources,
                mission_id,
                project_id,
                Some(server_caller.to_string()),
                Some(server_caller.to_string()),
                bound_action,
                operation_id,
                confirmation_id,
                action_params,
                Some(Duration::from_millis(timeout_ms)),
            )
            .await
            .map_err(|msg| RpcRemoteError {
                code: -32003,
                message: msg,
                data: None,
            })?;

        let Some(rx) = rx_opt else {
            return Ok(json!({
                "decision": "approved",
                "grant_type": "read_only_auto",
                "request_id": record.request_id,
                "caller_role": server_caller,
            }));
        };

        let wait_dur = Duration::from_millis(timeout_ms);
        match tokio::time::timeout(wait_dur, rx).await {
            Ok(Ok(decision)) => serde_json::to_value(decision).map_err(|e| RpcRemoteError {
                code: -32603,
                message: e.to_string(),
                data: None,
            }),
            _ => {
                let _ = self.sweep_expired().await;
                Ok(json!({
                    "decision": "denied",
                    "grant_type": "timeout_fail_closed",
                    "request_id": record.request_id,
                    "reason": "HITL approval timed out (fail-closed)",
                }))
            }
        }
    }

    async fn handle_rpc_approve(
        &self,
        server_caller: &str,
        params: &Value,
    ) -> Result<Value, RpcRemoteError> {
        let Some(request_id) = params
            .get("request_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
        else {
            return Err(RpcRemoteError {
                code: -32602,
                message: "Missing or invalid 'request_id' in permission.approve".to_string(),
                data: None,
            });
        };

        let expected_proj = params
            .get("project_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let expected_mission = params
            .get("mission_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let expected_action = params
            .get("expected_action")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let expected_op_id = params
            .get("expected_operation_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let via_ui_gateway = params
            .get("via_ui_gateway")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let user_confirmation = params
            .get("user_confirmation")
            .and_then(Value::as_str)
            .map(str::trim)
            .unwrap_or("");
        let user = params
            .get("user")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("human_operator");
        let decision = params
            .get("decision")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("allow_once");

        let existing = self.get_request(request_id).await.ok_or_else(|| RpcRemoteError {
            code: -32003,
            message: format!("PERMISSION_NOT_FOUND: {request_id}"),
            data: None,
        })?;

        if let Some(exp_act) = expected_action {
            let rec_act = existing
                .bound_action
                .as_deref()
                .unwrap_or(&existing.tool_name);
            if rec_act != exp_act {
                return Err(RpcRemoteError {
                    code: -32003,
                    message: format!(
                        "OPERATION_MISMATCH: request '{request_id}' bound to '{rec_act}', not '{exp_act}'"
                    ),
                    data: None,
                });
            }
        }
        if let Some(exp_op) = expected_op_id {
            if existing.operation_id.as_deref() != Some(exp_op) {
                return Err(RpcRemoteError {
                    code: -32003,
                    message: format!(
                        "OPERATION_MISMATCH: request '{request_id}' operation_id does not match '{exp_op}'"
                    ),
                    data: None,
                });
            }
        }

        let is_ui_mission_relay = server_caller == "mission" && via_ui_gateway;
        if let Some(rec_caller) = existing.caller_role.as_deref() {
            if rec_caller != server_caller && !is_ui_mission_relay {
                return Err(RpcRemoteError {
                    code: -32003,
                    message: format!(
                        "PERMISSION_CALLER_MISMATCH: worker '{server_caller}' cannot approve request owned by '{rec_caller}'"
                    ),
                    data: None,
                });
            }
        }

        let risk = PermissionRiskLevel::parse_lossy(&existing.risk_level)
            .unwrap_or(PermissionRiskLevel::HighRiskMutation);
        if matches!(
            risk,
            PermissionRiskLevel::HighRiskMutation | PermissionRiskLevel::CriticalMutation
        ) && !is_ui_mission_relay
        {
            return Err(RpcRemoteError {
                code: -32003,
                message: format!(
                    "HITL_UI_REQUIRED: worker '{server_caller}' cannot self-approve high-risk permission '{request_id}' over Reverse-RPC."
                ),
                data: None,
            });
        }

        if existing.bound_action.as_deref() == Some("app.open_local") && !is_ui_mission_relay {
            if existing.confirmation_id.is_none() || user_confirmation.is_empty() {
                return Err(RpcRemoteError {
                    code: -32003,
                    message: "EXPLICIT_CONFIRMATION_REQUIRED: 'app.open_local' requires an active confirmation_id and explicit confirmation.".to_string(),
                    data: None,
                });
            }
        }

        let rec = self
            .approve_request(
                request_id,
                user,
                decision,
                expected_proj.or(existing.project_id.as_deref()),
                expected_mission.or(existing.mission_id.as_deref()),
            )
            .await
            .map_err(|msg| RpcRemoteError {
                code: -32003,
                message: msg,
                data: None,
            })?;

        serde_json::to_value(rec).map_err(|e| RpcRemoteError {
            code: -32603,
            message: e.to_string(),
            data: None,
        })
    }

    async fn handle_rpc_deny(
        &self,
        server_caller: &str,
        params: &Value,
    ) -> Result<Value, RpcRemoteError> {
        let Some(request_id) = params
            .get("request_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
        else {
            return Err(RpcRemoteError {
                code: -32602,
                message: "Missing or invalid 'request_id' in permission.deny".to_string(),
                data: None,
            });
        };
        let existing = self.get_request(request_id).await.ok_or_else(|| RpcRemoteError {
            code: -32003,
            message: format!("PERMISSION_NOT_FOUND: {request_id}"),
            data: None,
        })?;
        let is_ui_mission_relay = server_caller == "mission";
        if let Some(rec_caller) = existing.caller_role.as_deref() {
            if rec_caller != server_caller && !is_ui_mission_relay {
                return Err(RpcRemoteError {
                    code: -32003,
                    message: format!(
                        "PERMISSION_CALLER_MISMATCH: worker '{server_caller}' cannot cancel/deny request owned by '{rec_caller}'"
                    ),
                    data: None,
                });
            }
        }

        let user = params
            .get("user")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("human_operator");
        let reason = params
            .get("reason")
            .and_then(Value::as_str)
            .unwrap_or("Denied by operator");
        let expected_proj = params
            .get("project_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .or(existing.project_id.as_deref());
        let expected_mission = params
            .get("mission_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .or(existing.mission_id.as_deref());

        let rec = self
            .cancel_request(request_id, user, reason, expected_proj, expected_mission)
            .await
            .map_err(|msg| RpcRemoteError {
                code: -32003,
                message: msg,
                data: None,
            })?;

        serde_json::to_value(rec).map_err(|e| RpcRemoteError {
            code: -32603,
            message: e.to_string(),
            data: None,
        })
    }
}

fn is_strict_read_only_prompt(params: &Value) -> bool {
    let Some(prompt) = params.get("prompt").and_then(Value::as_str).map(str::trim) else {
        return false;
    };
    if prompt.is_empty() {
        return false;
    }
    let lower = prompt.to_ascii_lowercase();
    if crate::permissions::policy::is_destructive_operation(&lower).is_some() {
        return false;
    }
    const FORBIDDEN_MUTATION_TOKENS: &[&str] = &[
        "abre",
        "abrir",
        "abram",
        "executa",
        "executar",
        "corre",
        "correr",
        "cria",
        "criar",
        "escreve",
        "escrever",
        "apaga",
        "apagar",
        "elimina",
        "eliminar",
        "remove",
        "remover",
        "delete",
        "modifica",
        "modificar",
        "altera",
        "alterar",
        "instala",
        "instalar",
        "edita",
        "editar",
        "write",
        "create",
        "install",
        "modify",
        "launch",
        "powershell",
        "cmd",
        "terminal",
    ];
    let tokens: Vec<&str> = lower
        .split(|c: char| !c.is_alphanumeric() && c != '_' && c != '-')
        .filter(|s| !s.is_empty())
        .collect();
    !tokens
        .iter()
        .any(|tok| FORBIDDEN_MUTATION_TOKENS.contains(tok))
}

fn extract_local_app_target_hint(params: &Value) -> Option<String> {
    if let Some(app_req) = params.get("app_request").and_then(Value::as_object) {
        for key in ["id", "label", "path", "target"] {
            if let Some(s) = app_req
                .get(key)
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
            {
                return Some(s.to_string());
            }
        }
    }
    for key in ["target", "prompt"] {
        if let Some(s) = params
            .get(key)
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            return Some(s.to_string());
        }
    }
    None
}

fn push_audit(log: &mut VecDeque<AuditLogEntry>, entry: AuditLogEntry) {
    if log.len() >= 512 {
        log.pop_front();
    }
    log.push_back(entry);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn permission_gateway_enforces_fail_closed_policy_scoping_and_ttl() {
        let gw = PermissionGateway::new(Duration::from_millis(80));

        // 1. Critical mutation and uncatalogued high-risk tool must block by policy
        assert!(gw
            .create_request(
                "rm",
                "rm -rf /",
                "cleanup",
                "CRITICAL_MUTATION",
                vec![],
                None,
                None,
                None,
                None,
            )
            .await
            .is_err());

        assert!(gw
            .create_request(
                "uncatalogued-tool",
                "uncatalogued-tool --danger",
                "test",
                "HIGH_RISK_MUTATION",
                vec![],
                None,
                None,
                None,
                None,
            )
            .await
            .is_err());

        // 2. ReadOnly is auto-permitted without human wait
        let (ro, rx) = gw
            .create_request(
                "read_file",
                "read src/main.rs",
                "inspect",
                "READ_ONLY",
                vec![],
                None,
                None,
                None,
                None,
            )
            .await
            .expect("read_only auto-permitted");
        assert!(rx.is_none());
        assert_eq!(ro.status, PermissionRequestStatus::Available);

        // 3. Project/mission scope isolation + explicit approval
        let (req, rx_opt) = gw
            .create_request(
                "ffmpeg",
                "ffmpeg -i video.mp4 frame.png",
                "extract frame",
                "HIGH_RISK_MUTATION",
                vec!["video.mp4".into()],
                Some("mission-A".into()),
                Some("proj-A".into()),
                None,
                Some(Duration::from_secs(2)),
            )
            .await
            .expect("create scoped pending request");

        assert!(gw
            .approve_request(
                &req.request_id,
                "user",
                "allow_once",
                Some("proj-OTHER"),
                Some("mission-A"),
            )
            .await
            .is_err());

        gw.approve_request(
            &req.request_id,
            "user",
            "allow_once",
            Some("proj-A"),
            Some("mission-A"),
        )
        .await
        .expect("matching project+mission approves");

        let decision = rx_opt.unwrap().await.expect("receive decision");
        assert_eq!(decision.decision, "approved");

        // 4. Reverse RPC handler expires fail-closed on timeout
        let handler = gw.as_reverse_rpc_handler();
        let timeout_res = handler(ReverseRequest {
            id: "rev-timeout".into(),
            method: "permission.request_approval".into(),
            params: json!({
                "action": "fs.write",
                "resource": "workspace/out.txt",
                "security_level": "LOW_RISK_MUTATION",
                "timeout_ms": 40
            }),
            caller_role: "ai".into(),
        })
        .await
        .expect("reverse handler resolves fail-closed decision");
        assert_eq!(timeout_res["decision"], "denied");
    }

    #[tokio::test]
    async fn unified_reverse_rpc_prevents_spoofing_downgrade_escalation_and_cancel_mid_auth() {
        let gw = PermissionGateway::new(Duration::from_secs(30));
        let handler = gw.as_reverse_rpc_handler();

        // 1. Risk downgrade blocked: `app.open_local` claiming `READ_ONLY` is forced up to `LOW_RISK_MUTATION` (WAITING_FOR_USER).
        let created = handler(ReverseRequest {
            id: "rev-1".into(),
            method: "permission.create_request".into(),
            params: json!({
                "action": "app.open_local",
                "resource": "excel",
                "agent_name": "mission", // spoof attempt must be ignored!
                "risk_level": "READ_ONLY",
                "confirmation_id": "conf-1",
                "operation_id": "op-voice-1",
                "params": {"target": "excel"}
            }),
            caller_role: "voice".into(),
        })
        .await
        .expect("create app request");
        assert_eq!(created["risk_level"], "LOW_RISK_MUTATION");
        assert_eq!(created["status"], "WAITING_FOR_USER");
        assert_eq!(created["caller_role"], "voice");
        let req_id = created["request_id"].as_str().unwrap().to_string();

        // 2. Another worker (`ai`) cannot approve `voice`'s request over Reverse-RPC.
        let cross_approve = handler(ReverseRequest {
            id: "rev-2".into(),
            method: "permission.approve".into(),
            params: json!({
                "request_id": req_id,
                "user_confirmation": "sim"
            }),
            caller_role: "ai".into(),
        })
        .await
        .expect_err("cross worker approve blocked");
        assert_eq!(cross_approve.code, -32003);

        // 3. Mismatched expected_operation_id fails closed (`OPERATION_MISMATCH`).
        let wrong_op = handler(ReverseRequest {
            id: "rev-3".into(),
            method: "permission.approve".into(),
            params: json!({
                "request_id": req_id,
                "expected_operation_id": "op-OTHER",
                "user_confirmation": "confirma"
            }),
            caller_role: "voice".into(),
        })
        .await
        .expect_err("wrong operation id blocked");
        assert!(wrong_op.message.contains("OPERATION_MISMATCH"));

        // 4. Owning worker with explicit confirmation + matching op approves cleanly, and single-use consumption blocks replay.
        let approved = handler(ReverseRequest {
            id: "rev-4".into(),
            method: "permission.approve".into(),
            params: json!({
                "request_id": req_id,
                "expected_action": "app.open_local",
                "expected_operation_id": "op-voice-1",
                "user_confirmation": "confirma"
            }),
            caller_role: "voice".into(),
        })
        .await
        .expect("matching voice approve");
        assert_eq!(approved["status"], "APPROVED");

        gw.authorize_action_dispatch(
            "voice",
            "app.open_local",
            &json!({"target": "excel"}),
            Some(&req_id),
            Some("op-disp-1"),
        )
        .await
        .expect("first consume succeeds");

        let replay_err = gw
            .authorize_action_dispatch(
                "voice",
                "app.open_local",
                &json!({"target": "excel"}),
                Some(&req_id),
                Some("op-disp-2"),
            )
            .await
            .expect_err("replay must fail");
        assert_eq!(replay_err.code, "PERMISSION_REUSED");

        // 5. High-risk tool cannot be self-approved by `voice` or `ai` over Reverse-RPC.
        let hr = handler(ReverseRequest {
            id: "rev-5".into(),
            method: "permission.create_request".into(),
            params: json!({
                "tool_name": "fs.delete",
                "resource": "important.txt",
                "risk_level": "HIGH_RISK_MUTATION"
            }),
            caller_role: "ai".into(),
        })
        .await
        .expect("create high risk");
        let hr_id = hr["request_id"].as_str().unwrap().to_string();
        let hr_self = handler(ReverseRequest {
            id: "rev-6".into(),
            method: "permission.approve".into(),
            params: json!({"request_id": hr_id, "user_confirmation": "confirma"}),
            caller_role: "ai".into(),
        })
        .await
        .expect_err("ai cannot self-approve high risk");
        assert!(hr_self.message.contains("HITL_UI_REQUIRED"));

        // 6. Cancel during active waiting authorization unblocks waiter fail-closed as cancelled.
        let (wait_rec, wait_rx_opt) = gw
            .create_scoped_request(
                "fs.write",
                "fs.write src/a.py",
                "cancel test",
                "LOW_RISK_MUTATION",
                vec!["src/a.py".into()],
                None,
                None,
                Some("ai".into()),
                Some("ai".into()),
                None,
                None,
                None,
                None,
                Some(Duration::from_secs(10)),
            )
            .await
            .unwrap();
        let wait_rx = wait_rx_opt.unwrap();
        handler(ReverseRequest {
            id: "rev-7".into(),
            method: "permission.cancel".into(),
            params: json!({"request_id": wait_rec.request_id, "reason": "Utilizador cancelou"}),
            caller_role: "ai".into(),
        })
        .await
        .expect("cancel request");
        let decision = wait_rx.await.expect("receive cancel decision");
        assert_eq!(decision.decision, "denied");
        assert_eq!(decision.grant_type, "cancelled");

        // 7. Strict read-only AI query validated and cannot be smuggled into write operation.
        let eval_smuggle = handler(ReverseRequest {
            id: "rev-8".into(),
            method: "permission.evaluate".into(),
            params: json!({
                "action": "ai.orchestrate",
                "risk_level": "READ_ONLY",
                "params": {"prompt": "pesquisa e rm -rf /"}
            }),
            caller_role: "voice".into(),
        })
        .await
        .unwrap();
        assert_eq!(eval_smuggle["is_blocked_by_policy"], true);
    }

    #[tokio::test]
    async fn reverse_rpc_request_approval_propagates_reason_bound_action_and_unblocks_on_ui_approve() {
        let gw = PermissionGateway::new(Duration::from_secs(30));
        let seen_records = Arc::new(std::sync::Mutex::new(Vec::<PermissionRequestRecord>::new()));
        let seen_clone = Arc::clone(&seen_records);
        gw.set_notifier(Arc::new(move |rec| {
            seen_clone.lock().unwrap().push(rec.clone());
        }))
        .await;

        let handler = gw.as_reverse_rpc_handler();
        let req_task = tokio::spawn({
            let handler = Arc::clone(&handler);
            async move {
                handler(ReverseRequest {
                    id: "rev-wait-1".into(),
                    method: "permission.request_approval".into(),
                    params: json!({
                        "action": "computer.interact",
                        "tool_name": "computer.interact",
                        "resource": "Discord",
                        "reason": "Passo 1/5 (focus_window em 'Discord'): Trazer Discord para primeiro plano.",
                        "risk_level": "HIGH_RISK_MUTATION",
                        "affected_resources": ["computer", "focus_window", "Discord"],
                        "operation_id": "op-comp-step-1",
                        "params": {"operation": "focus_window", "window_title": "Discord"},
                        "timeout_ms": 5000
                    }),
                    caller_role: "ai".into(),
                })
                .await
            }
        });

        let mut created_rec: Option<PermissionRequestRecord> = None;
        for _ in 0..40 {
            if let Some(rec) = seen_records.lock().unwrap().first().cloned() {
                created_rec = Some(rec);
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        let rec = created_rec.expect("notifier should receive created permission record");
        assert_eq!(rec.tool_name, "computer.interact");
        assert_eq!(rec.bound_action.as_deref(), Some("computer.interact"));
        assert!(rec.reason.contains("Trazer Discord para primeiro plano"));
        assert_eq!(rec.operation_id.as_deref(), Some("op-comp-step-1"));

        gw.approve_request(&rec.request_id, "human_operator", "allow_once", None, None)
            .await
            .expect("UI approve must succeed");

        let decision = req_task
            .await
            .expect("join wait task")
            .expect("request_approval should resolve");
        assert_eq!(decision["decision"], "approved");
        assert_eq!(decision["request_id"], rec.request_id);
    }
}
