export type WorkflowStatus = 'draft' | 'active' | 'paused' | 'disabled';

export type RunStatus =
  | 'pending'
  | 'running'
  | 'waiting_approval'
  | 'paused'
  | 'completed'
  | 'failed'
  | 'cancelled';

export type StepStatus =
  | 'pending'
  | 'running'
  | 'waiting_approval'
  | 'paused'
  | 'completed'
  | 'failed'
  | 'skipped'
  | 'cancelled';

export type NodeCategory =
  | 'trigger'
  | 'ai_agent'
  | 'mission'
  | 'logic'
  | 'integration'
  | 'data'
  | 'approval'
  | 'output'
  | 'custom';

export interface WorkflowNodeDef {
  node_key: string;
  node_type: string;
  category: string;
  label: string;
  description: string;
  config: Record<string, unknown>;
  pos_x: number;
  pos_y: number;
  timeout_secs?: number | null;
  retry_max: number;
  retry_backoff_ms: number;
}

export interface WorkflowEdgeDef {
  source_node_key: string;
  source_port: string;
  target_node_key: string;
  target_port: string;
  condition_label?: string | null;
}

export interface WorkflowDefinition {
  nodes: WorkflowNodeDef[];
  edges: WorkflowEdgeDef[];
  variables: Record<string, unknown>;
  interview_summary?: string | null;
}

export interface ValidationIssue {
  severity: 'error' | 'warning';
  code: string;
  node_key?: string | null;
  message: string;
}

export interface ValidationReport {
  valid: boolean;
  can_activate: boolean;
  errors: ValidationIssue[];
  warnings: ValidationIssue[];
  topological_order: string[];
}

export interface WorkflowSummary {
  id: string;
  name: string;
  description: string;
  status: WorkflowStatus;
  active_version_id?: string | null;
  current_draft_version_id?: string | null;
  latest_version_number: number;
  node_count: number;
  trigger_kinds: string[];
  concurrency_limit: number;
  last_run_status?: RunStatus | null;
  last_run_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowVersionRecord {
  id: string;
  workflow_id: string;
  version_number: number;
  definition: WorkflowDefinition;
  validation_status: string;
  validation_report?: ValidationReport | null;
  change_summary: string;
  created_by: string;
  created_at: string;
}

export interface WorkflowRunRecord {
  id: string;
  workflow_id: string;
  workflow_name: string;
  version_id: string;
  version_number: number;
  trigger_id?: string | null;
  trigger_kind: string;
  mode: string;
  idempotency_key?: string | null;
  status: RunStatus;
  context: Record<string, unknown>;
  started_at?: string | null;
  finished_at?: string | null;
  error_summary?: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowDetail {
  workflow: WorkflowSummary;
  current_version?: WorkflowVersionRecord | null;
  versions: WorkflowVersionRecord[];
  recent_runs: WorkflowRunRecord[];
}

export interface WorkflowStepRunRecord {
  id: string;
  run_id: string;
  node_key: string;
  node_type: string;
  status: StepStatus;
  attempt: number;
  input?: Record<string, unknown> | null;
  output?: Record<string, unknown> | null;
  error_message?: string | null;
  logs: string[];
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
}

export interface WorkflowApprovalRecord {
  id: string;
  run_id: string;
  step_run_id: string;
  node_key: string;
  permission_request_id: string;
  tool_name: string;
  operation: string;
  risk_level: string;
  reason: string;
  status: string;
  decided_by?: string | null;
  decision_note?: string | null;
  expires_at?: string | null;
  created_at: string;
  decided_at?: string | null;
}

export interface WorkflowArtifactRecord {
  id: string;
  run_id: string;
  node_key: string;
  artifact_kind: string;
  title: string;
  content?: string | null;
  file_path?: string | null;
  created_at: string;
}

export interface WorkflowRunDetail {
  run: WorkflowRunRecord;
  version_definition: WorkflowDefinition;
  steps: WorkflowStepRunRecord[];
  approvals: WorkflowApprovalRecord[];
  artifacts: WorkflowArtifactRecord[];
}

export interface WorkflowNotificationRecord {
  id: string;
  run_id?: string | null;
  title: string;
  body: string;
  severity: string;
  read: boolean;
  created_at: string;
}

export interface WorkflowMetricsSnapshot {
  total_workflows: number;
  active_workflows: number;
  running_runs: number;
  waiting_approval_runs: number;
  completed_runs_recent: number;
  failed_runs_recent: number;
  unread_notifications: number;
}

export interface NodePortSpec {
  name: string;
  label: string;
  schema_type: string;
  required: boolean;
}

export interface NodeParamField {
  key: string;
  label: string;
  field_type: 'text' | 'textarea' | 'number' | 'boolean' | 'select' | 'json' | 'path' | 'schedule' | string;
  required: boolean;
  default_value?: unknown;
  options: string[];
  help_text: string;
}

export interface PrimitivePipelineStep {
  primitive_type: string;
  config_template: Record<string, unknown>;
}

export interface NodeTypeContract {
  type_id: string;
  name: string;
  category: NodeCategory;
  description: string;
  version: number;
  input_ports: NodePortSpec[];
  output_ports: NodePortSpec[];
  params: NodeParamField[];
  required_permissions: string[];
  supports_test_mode: boolean;
  is_builtin: boolean;
  capabilities: string[];
  primitive_pipeline?: PrimitivePipelineStep[] | null;
}

export interface NodeModificationDiff {
  node_key: string;
  label: string;
  changed_fields: string[];
  before: WorkflowNodeDef;
  after: WorkflowNodeDef;
}

export interface WorkflowDiffPreview {
  change_summary: string;
  rationale: string;
  added_nodes: WorkflowNodeDef[];
  modified_nodes: NodeModificationDiff[];
  removed_nodes: WorkflowNodeDef[];
  added_edges: WorkflowEdgeDef[];
  removed_edges: WorkflowEdgeDef[];
  affected_dependencies: string[];
  condition_changes: string[];
  proposed_definition: WorkflowDefinition;
  validation: ValidationReport;
}

export interface InterviewOption {
  value: string;
  label: string;
  description?: string;
}

export interface InterviewQuestion {
  id: string;
  slot_key?: string;
  category?: 'functional' | 'technical' | 'indispensable';
  prompt: string;
  field_type: 'text' | 'single_choice' | 'multi_choice' | 'schedule' | 'boolean' | 'number';
  required: boolean;
  options?: InterviewOption[];
  placeholder?: string;
  default_value?: unknown;
  help_text?: string;
}

export interface TechnicalDecisionRecord {
  id: string;
  topic: string;
  decision: string;
  rationale: string;
  source: string;
  decided_at: string;
}

export interface InitialPlanMetrics {
  initial_plan_received_at: string;
  initial_context_build_duration_ms: number;
  initial_prompt_tokens?: number | null;
  initial_output_tokens?: number | null;
  initial_llm_duration_ms: number;
  initial_json_validation_duration_ms: number;
  initial_persistence_duration_ms: number;
  first_question_ready_duration_ms: number;
  initial_total_duration_ms: number;
}

export interface InterviewStepMetrics {
  correlation_id: string;
  interview_id: string;
  question_id?: string | null;
  answer_received_at: string;
  answer_persisted_at: string;
  context_update_duration_ms: number;
  answer_interpretation_duration_ms: number;
  llm_call_count: number;
  llm_total_duration_ms: number;
  planning_duration_ms: number;
  next_question_generation_duration_ms: number;
  ipc_roundtrip_duration_ms: number;
  total_response_cycle_ms: number;
  resolution_path: string;
  duplicate_ignored: boolean;
  interpretation_strategy?: string;
  deterministic_attempt_duration_ms?: number;
  contextual_attempt_duration_ms?: number;
  fallback_llm_duration_ms?: number;
  fallback_llm_call_count?: number;
  incremental_context_size?: number;
  prompt_tokens?: number | null;
  output_tokens?: number | null;
}

export interface ClarificationStateRecord {
  schema_version: number;
  technical_decisions: TechnicalDecisionRecord[];
  limitations_and_defaults: string[];
  answered_turn_count: number;
  background_enrichment_status?: string;
  initial_metrics?: InitialPlanMetrics | null;
  last_metrics?: InterviewStepMetrics | null;
}

export interface InterviewSessionRecord {
  id: string;
  workflow_id?: string | null;
  name: string;
  objective: string;
  history: Array<{ question: InterviewQuestion; answer: unknown }>;
  current_question?: InterviewQuestion | null;
  status: 'in_progress' | 'ready' | 'completed' | 'cancelled' | string;
  spec?: Record<string, unknown> | null;
  clarification_state?: ClarificationStateRecord | null;
  created_at: string;
  updated_at: string;
}

export interface CustomNodeProposal {
  decision: 'reuse_existing' | 'configure_existing' | 'propose_new';
  matched_type_id?: string | null;
  configuration_hint?: string | null;
  rationale: string;
  proposed_node?: NodeTypeContract | null;
}

export type WorkflowGenerationStage =
  | 'context_prep'
  | 'ai_inference'
  | 'layout_and_validation'
  | 'persistence';

export interface WorkflowGenerationProgressEvent {
  request_id: string;
  seq: number;
  stage: WorkflowGenerationStage;
  stage_index: number;
  total_stages: number;
  status: 'active' | 'completed' | 'cancelled' | 'failed';
  progress_kind: 'indeterminate' | 'quantifiable';
  completed_units?: number | null;
  total_units?: number | null;
  percent?: number | null;
  message: string;
  metrics?: {
    chunks?: number;
    content_chars?: number;
    nodes_detected?: number;
    node_library_count?: number;
    valid?: boolean;
    error_count?: number;
    warning_count?: number;
    error_code?: string;
  } | null;
}
