//! Canonical domain types for JARVIS OS Workflow Engine & Workflow Studio.

use serde::{Deserialize, Serialize};
use serde_json::Value;

pub const MAX_WORKFLOW_NODES: usize = 100;
pub const MAX_RUN_STEPS: usize = 250;
pub const MAX_WORKFLOW_EDGES: usize = 400;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkflowStatus {
    Draft,
    Active,
    Paused,
    Disabled,
}

impl WorkflowStatus {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Draft => "draft",
            Self::Active => "active",
            Self::Paused => "paused",
            Self::Disabled => "disabled",
        }
    }

    pub fn parse(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "draft" => Some(Self::Draft),
            "active" => Some(Self::Active),
            "paused" => Some(Self::Paused),
            "disabled" => Some(Self::Disabled),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RunStatus {
    Pending,
    Running,
    WaitingApproval,
    Paused,
    Completed,
    Failed,
    Cancelled,
}

impl RunStatus {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Pending => "pending",
            Self::Running => "running",
            Self::WaitingApproval => "waiting_approval",
            Self::Paused => "paused",
            Self::Completed => "completed",
            Self::Failed => "failed",
            Self::Cancelled => "cancelled",
        }
    }

    pub fn parse(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "pending" => Some(Self::Pending),
            "running" => Some(Self::Running),
            "waiting_approval" => Some(Self::WaitingApproval),
            "paused" => Some(Self::Paused),
            "completed" => Some(Self::Completed),
            "failed" => Some(Self::Failed),
            "cancelled" => Some(Self::Cancelled),
            _ => None,
        }
    }

    pub fn is_terminal(&self) -> bool {
        matches!(self, Self::Completed | Self::Failed | Self::Cancelled)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StepStatus {
    Pending,
    Running,
    WaitingApproval,
    Paused,
    Completed,
    Failed,
    Skipped,
    Cancelled,
}

impl StepStatus {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Pending => "pending",
            Self::Running => "running",
            Self::WaitingApproval => "waiting_approval",
            Self::Paused => "paused",
            Self::Completed => "completed",
            Self::Failed => "failed",
            Self::Skipped => "skipped",
            Self::Cancelled => "cancelled",
        }
    }

    pub fn parse(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "pending" => Some(Self::Pending),
            "running" => Some(Self::Running),
            "waiting_approval" => Some(Self::WaitingApproval),
            "paused" => Some(Self::Paused),
            "completed" => Some(Self::Completed),
            "failed" => Some(Self::Failed),
            "skipped" => Some(Self::Skipped),
            "cancelled" => Some(Self::Cancelled),
            _ => None,
        }
    }

    pub fn is_terminal(&self) -> bool {
        matches!(
            self,
            Self::Completed | Self::Failed | Self::Skipped | Self::Cancelled
        )
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TriggerKind {
    Manual,
    Schedule,
    InternalEvent,
    FileWatch,
    GithubPoll,
    Webhook,
}

impl TriggerKind {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Manual => "manual",
            Self::Schedule => "schedule",
            Self::InternalEvent => "internal_event",
            Self::FileWatch => "file_watch",
            Self::GithubPoll => "github_poll",
            Self::Webhook => "webhook",
        }
    }

    pub fn parse(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "manual" => Some(Self::Manual),
            "schedule" => Some(Self::Schedule),
            "internal_event" => Some(Self::InternalEvent),
            "file_watch" => Some(Self::FileWatch),
            "github_poll" => Some(Self::GithubPoll),
            "webhook" => Some(Self::Webhook),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum NodeCategory {
    Trigger,
    AiAgent,
    Mission,
    Logic,
    Integration,
    Data,
    Approval,
    Output,
    Custom,
}

impl NodeCategory {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Trigger => "trigger",
            Self::AiAgent => "ai_agent",
            Self::Mission => "mission",
            Self::Logic => "logic",
            Self::Integration => "integration",
            Self::Data => "data",
            Self::Approval => "approval",
            Self::Output => "output",
            Self::Custom => "custom",
        }
    }

    pub fn parse(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "trigger" => Some(Self::Trigger),
            "ai_agent" | "ai" => Some(Self::AiAgent),
            "mission" => Some(Self::Mission),
            "logic" => Some(Self::Logic),
            "integration" => Some(Self::Integration),
            "data" => Some(Self::Data),
            "approval" | "human_approval" => Some(Self::Approval),
            "output" => Some(Self::Output),
            "custom" => Some(Self::Custom),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorkflowNodeDef {
    pub node_key: String,
    pub node_type: String,
    pub category: String,
    pub label: String,
    #[serde(default)]
    pub description: String,
    #[serde(default = "default_json_object")]
    pub config: Value,
    #[serde(default)]
    pub pos_x: f64,
    #[serde(default)]
    pub pos_y: f64,
    #[serde(default)]
    pub timeout_secs: Option<u64>,
    #[serde(default)]
    pub retry_max: u32,
    #[serde(default = "default_backoff_ms")]
    pub retry_backoff_ms: u64,
}

fn default_json_object() -> Value {
    Value::Object(serde_json::Map::new())
}

fn default_backoff_ms() -> u64 {
    1000
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WorkflowEdgeDef {
    pub source_node_key: String,
    #[serde(default = "default_out_port")]
    pub source_port: String,
    pub target_node_key: String,
    #[serde(default = "default_in_port")]
    pub target_port: String,
    #[serde(default)]
    pub condition_label: Option<String>,
}

fn default_out_port() -> String {
    "out".to_string()
}

fn default_in_port() -> String {
    "in".to_string()
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct WorkflowDefinition {
    #[serde(default)]
    pub nodes: Vec<WorkflowNodeDef>,
    #[serde(default)]
    pub edges: Vec<WorkflowEdgeDef>,
    #[serde(default = "default_json_object")]
    pub variables: Value,
    #[serde(default)]
    pub interview_summary: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowSummary {
    pub id: String,
    pub name: String,
    pub description: String,
    pub status: WorkflowStatus,
    pub active_version_id: Option<String>,
    pub current_draft_version_id: Option<String>,
    pub latest_version_number: i64,
    pub node_count: usize,
    pub trigger_kinds: Vec<String>,
    pub concurrency_limit: i64,
    pub last_run_status: Option<RunStatus>,
    pub last_run_at: Option<String>,
    pub created_at: String,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowVersionRecord {
    pub id: String,
    pub workflow_id: String,
    pub version_number: i64,
    pub definition: WorkflowDefinition,
    pub validation_status: String,
    pub validation_report: Option<ValidationReport>,
    pub change_summary: String,
    pub created_by: String,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowDetail {
    pub workflow: WorkflowSummary,
    pub current_version: Option<WorkflowVersionRecord>,
    pub versions: Vec<WorkflowVersionRecord>,
    pub recent_runs: Vec<WorkflowRunRecord>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowTriggerRecord {
    pub id: String,
    pub workflow_id: String,
    pub version_id: String,
    pub node_key: String,
    pub trigger_kind: TriggerKind,
    pub config: Value,
    pub enabled: bool,
    pub next_fire_at: Option<String>,
    pub last_fired_at: Option<String>,
    pub cursor: Option<Value>,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowRunRecord {
    pub id: String,
    pub workflow_id: String,
    pub workflow_name: String,
    pub version_id: String,
    pub version_number: i64,
    pub trigger_id: Option<String>,
    pub trigger_kind: String,
    pub mode: String,
    pub idempotency_key: Option<String>,
    pub status: RunStatus,
    pub context: Value,
    pub started_at: Option<String>,
    pub finished_at: Option<String>,
    pub error_summary: Option<String>,
    pub created_at: String,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowStepRunRecord {
    pub id: String,
    pub run_id: String,
    pub node_key: String,
    pub node_type: String,
    pub status: StepStatus,
    pub attempt: u32,
    pub input: Option<Value>,
    pub output: Option<Value>,
    pub error_message: Option<String>,
    pub logs: Vec<String>,
    pub started_at: Option<String>,
    pub finished_at: Option<String>,
    pub duration_ms: Option<i64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowApprovalRecord {
    pub id: String,
    pub run_id: String,
    pub step_run_id: String,
    pub node_key: String,
    pub permission_request_id: String,
    pub tool_name: String,
    pub operation: String,
    pub risk_level: String,
    pub reason: String,
    pub status: String,
    pub decided_by: Option<String>,
    pub decision_note: Option<String>,
    pub expires_at: Option<String>,
    pub created_at: String,
    pub decided_at: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowCheckpointRecord {
    pub run_id: String,
    pub seq: i64,
    pub state: Value,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowArtifactRecord {
    pub id: String,
    pub run_id: String,
    pub node_key: String,
    pub artifact_kind: String,
    pub title: String,
    pub content: Option<String>,
    pub file_path: Option<String>,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowNotificationRecord {
    pub id: String,
    pub run_id: Option<String>,
    pub title: String,
    pub body: String,
    pub severity: String,
    pub read: bool,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowEventRecord {
    pub id: String,
    pub event_type: String,
    pub source: String,
    pub dedup_key: Option<String>,
    pub payload: Value,
    pub processed: bool,
    pub created_at: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NodePortSpec {
    pub name: String,
    pub label: String,
    pub schema_type: String,
    #[serde(default)]
    pub required: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NodeParamField {
    pub key: String,
    pub label: String,
    pub field_type: String, // text | textarea | number | boolean | select | json | path | schedule
    #[serde(default)]
    pub required: bool,
    #[serde(default)]
    pub default_value: Option<Value>,
    #[serde(default)]
    pub options: Vec<String>,
    #[serde(default)]
    pub help_text: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PrimitivePipelineStep {
    pub primitive_type: String,
    #[serde(default = "default_json_object")]
    pub config_template: Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NodeTypeContract {
    pub type_id: String,
    pub name: String,
    pub category: NodeCategory,
    pub description: String,
    #[serde(default = "default_one")]
    pub version: i64,
    #[serde(default)]
    pub input_ports: Vec<NodePortSpec>,
    #[serde(default)]
    pub output_ports: Vec<NodePortSpec>,
    #[serde(default)]
    pub params: Vec<NodeParamField>,
    #[serde(default)]
    pub required_permissions: Vec<String>,
    #[serde(default = "default_true")]
    pub supports_test_mode: bool,
    #[serde(default = "default_true")]
    pub is_builtin: bool,
    #[serde(default)]
    pub capabilities: Vec<String>,
    #[serde(default)]
    pub primitive_pipeline: Option<Vec<PrimitivePipelineStep>>,
}

fn default_one() -> i64 {
    1
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ValidationSeverity {
    Error,
    Warning,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ValidationIssue {
    pub severity: ValidationSeverity,
    pub code: String,
    #[serde(default)]
    pub node_key: Option<String>,
    pub message: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ValidationReport {
    pub valid: bool,
    pub can_activate: bool,
    pub errors: Vec<ValidationIssue>,
    pub warnings: Vec<ValidationIssue>,
    pub topological_order: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NodeModificationDiff {
    pub node_key: String,
    pub label: String,
    pub changed_fields: Vec<String>,
    pub before: WorkflowNodeDef,
    pub after: WorkflowNodeDef,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowDiffPreview {
    pub change_summary: String,
    pub rationale: String,
    pub added_nodes: Vec<WorkflowNodeDef>,
    pub modified_nodes: Vec<NodeModificationDiff>,
    pub removed_nodes: Vec<WorkflowNodeDef>,
    pub added_edges: Vec<WorkflowEdgeDef>,
    pub removed_edges: Vec<WorkflowEdgeDef>,
    pub affected_dependencies: Vec<String>,
    pub condition_changes: Vec<String>,
    pub proposed_definition: WorkflowDefinition,
    pub validation: ValidationReport,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowRunDetail {
    pub run: WorkflowRunRecord,
    pub version_definition: WorkflowDefinition,
    pub steps: Vec<WorkflowStepRunRecord>,
    pub approvals: Vec<WorkflowApprovalRecord>,
    pub artifacts: Vec<WorkflowArtifactRecord>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InterviewSessionRecord {
    pub id: String,
    pub workflow_id: Option<String>,
    pub name: String,
    pub objective: String,
    pub history: Vec<Value>,
    pub current_question: Option<Value>,
    pub status: String,
    pub spec: Option<Value>,
    #[serde(default)]
    pub clarification_state: Option<crate::workflows::clarification::ClarificationState>,
    pub created_at: String,
    pub updated_at: String,
}
