export type SystemStatus = 'ONLINE' | 'PROCESSING' | 'OFFLINE';
export type RuntimeState = 'idle' | 'processing' | string;
export type KanbanColumn = 'backlog' | 'progress' | 'review' | 'done';
export type UiAction =
  | 'open_chat'
  | 'close_chat'
  | 'toggle_chat'
  | 'open_dev'
  | 'close_dev'
  | 'toggle_dev'
  | 'show_dashboard'
  | 'show_arena_tab'
  | 'show_main_screen'
  | string;

export interface Agent {
  id: string;
  name: string;
  role: string;
  icon: string;
}

export interface Task {
  id: string;
  title: string;
  agent: string;
}

export interface TemplateSuggestion {
  label: string;
  prompt: string;
}

export interface ActiveTemplate {
  template_name: string;
  name: string;
  description: string;
  suggestions: TemplateSuggestion[];
  agents: Agent[];
}

export interface ChatAttachment {
  id: string;
  name: string;
  type: 'image' | 'document' | 'code';
  size: number;
  mimeType: string;
  dataUrl?: string;
  textContent?: string;
  tokenEstimate?: number;
}

export interface StudyChatCardAction {
  target?: string;
  document_id?: string;
  tab: string;
  chapter_id?: string;
  section_id?: string;
  assessment_id?: string;
  session_id?: string;
  topic?: string;
  label?: string;
}

export interface StudyChatCard {
  operation_id: string;
  capability: string;
  status: string;
  document_id?: string | null;
  document_title?: string | null;
  study_session_id?: string | null;
  summary?: string;
  result_ref?: Record<string, unknown>;
  citations?: string[];
  epistemic_breakdown?: {
    primary_status?: string;
    claims?: Array<{
      statement: string;
      epistemic_status: string;
      citations?: string[];
    }>;
  };
  progress?: {
    stage?: string;
    percent?: number | null;
    message?: string;
  };
  error_code?: string;
  error_message?: string;
  actions?: StudyChatCardAction[];
}

export interface StudyOperationStatusPayload {
  operation_id: string;
  correlation_id?: string;
  chat_session_id?: string;
  capability?: string;
  document_id?: string | null;
  status: string;
  stage?: string;
  progress_percent?: number | null;
  message?: string;
  result_summary?: Record<string, unknown>;
  error?: string | null;
  updated_at?: string;
}

export interface StudyNavigatePayload {
  target?: string;
  document_id?: string;
  tab: string;
  chapter_id?: string;
  section_id?: string;
  assessment_id?: string;
  session_id?: string;
  topic?: string;
  label?: string;
}

export interface StudyUiContextPayload {
  chat_session_id?: string;
  document_id?: string | null;
  tab?: string;
  chapter_id?: string | null;
  section_id?: string | null;
  session_id?: string | null;
}

export interface VaultRagSource {
  note_title: string;
  rel_path: string;
  section_heading?: string;
  excerpt: string;
  score: number;
  match_kind: string;
  source_origin: string;
  tags?: string[];
  line_start?: number;
  line_end?: number;
}

export interface WebSourceCitation {
  title: string;
  url: string;
  domain: string;
  excerpt: string;
  published_at?: string | null;
  provider: string;
  fetched: boolean;
}

export interface WebPageConsultedItem {
  url: string;
  domain: string;
  title: string;
  status: 'fetching' | 'fetched' | 'failed' | 'cancelled' | string;
  published_at?: string | null;
  error?: string | null;
}

export interface WebResearchStatusPayload {
  operation_id: string;
  status: 'SEARCHING' | 'FETCHING_PAGES' | 'SYNTHESIZING' | 'COMPLETED' | 'CANCELLED' | 'FAILED' | 'IDLE' | string;
  stage: string;
  query?: string;
  message?: string;
  pages_consulted: WebPageConsultedItem[];
  sources_count: number;
  error?: string | null;
  correlation_id?: string;
  updated_at?: string;
}

export interface VaultRagStatusData {
  vault_state: ObsidianVaultConnectionState;
  vault_name: string | null;
  display_location: string | null;
  vault_key: string | null;
  index_status: 'unconfigured' | 'not_indexed' | 'indexed' | 'stale' | 'error' | 'cancelled';
  indexed_notes: number;
  total_vault_notes: number;
  indexed_chunks: number;
  embedding_mode: string;
  embedding_model?: string | null;
  last_sync_ts?: number | null;
  last_duration_ms?: number | null;
  needs_reindex: boolean;
  read_only: boolean;
  error_message?: string | null;
}

export interface VaultRagSyncSummary {
  ok: boolean;
  cancelled: boolean;
  added: number;
  updated: number;
  unchanged: number;
  deleted: number;
  skipped_invalid: number;
  duration_ms: number;
}

export interface ChatMessage {
  id: string;
  sender: string;
  role: string;
  content: string;
  audio?: string;
  timestamp: string;
  attachments?: ChatAttachment[];
  study_card?: StudyChatCard;
  rag_sources?: VaultRagSource[];
  web_sources?: WebSourceCitation[];
}

export interface KanbanCard {
  id: string;
  title: string;
  agent: string;
}

export interface KanbanState {
  backlog: KanbanCard[];
  progress: KanbanCard[];
  review: KanbanCard[];
  done: KanbanCard[];
}

export interface ArenaModelData {
  status: string;
  content: string;
  time: number | string;
  tokens: number | string;
}

export interface ArenaState {
  gemini: ArenaModelData;
  groq: ArenaModelData;
  qwen: ArenaModelData;
  claude: ArenaModelData;
}

export interface RuleMemory {
  rule_key: string;
  description: string;
  correction: string;
}

export interface ArchitectureMemory {
  module: string;
  purpose?: string;
  dependencies?: string;
  constraints?: string;
}

export interface EngineeringDecision {
  decision: string;
  reason: string;
  impact?: string;
}

export interface PlannerStep {
  id: number | string;
  action: string;
  status: string;
}

export interface PlannerState {
  goal: string;
  steps?: PlannerStep[];
  status?: string;
}

export interface MissionData {
  mission_id: string;
  project_id: string;
  title: string;
  objective: string;
  description: string;
  status: string;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  completed_at: string | null;
  current_phase: string;
  progress: number;
  metadata: Record<string, unknown>;
  version: number;
  project_name?: string;
  project_path?: string;
  execution_id?: string;
  current_stage?: string;
  last_event_at?: number;
  last_event_sequence?: number;
}

export interface MissionWorkPackage {
  work_package_id: string;
  mission_id: string;
  title: string;
  description: string;
  type: string;
  status: string;
  stored_status?: string;
  priority: number;
  dependencies: string[];
  acceptance_criteria: string[];
  required_deliverables: string[];
  executor_kind: string;
  executor_ref: string;
  blocked_reason: string;
  required: boolean;
  version: number;
  created_at: string;
  updated_at: string;
  parent_task_id?: string;
  subdag_id?: string;
  expansion_depth?: number;
}

export interface DynamicSubDagProposal {
  proposal_id: string;
  mission_id: string;
  parent_task_id: string;
  base_graph_version: number;
  reason: string;
  trigger: string;
  tasks: Array<Record<string, unknown>>;
  dependencies: Array<[string, string]>;
  acceptance_criteria: Array<Record<string, unknown>>;
  requested_scope: Record<string, unknown>;
  created_at: string;
  status: string;
  rejection_reason?: string;
  metadata?: Record<string, unknown>;
}

export interface ExpansionRecord {
  proposal_id: string;
  mission_id: string;
  parent_task_id: string;
  subdag_id: string;
  graph_version_before: number;
  graph_version_after: number;
  trigger: string;
  reason: string;
  tasks_added: string[];
  edges_added: Array<[string, string]>;
  validation_result: Record<string, unknown>;
  timestamp: string;
}

export interface RequirementItem {
  req_id: string;
  description: string;
  source: 'USER' | 'SYSTEM';
  status: 'VERIFIED' | 'INFERRED' | 'UNKNOWN';
  confidence: number;
  category: string;
  verifiable_via: string;
}

export interface AssumptionItem {
  assumption_id: string;
  description: string;
  rationale: string;
  source: 'USER' | 'SYSTEM';
  status: 'VERIFIED' | 'INFERRED' | 'UNKNOWN';
  confidence: number;
  impact_area: string;
}

export interface PreExecutionTaskItem {
  task_id: string;
  title: string;
  agent_type: string;
  dependencies: string[];
  priority: number;
  estimated_duration_sec: number;
  target_paths: string[];
}

export interface PreExecutionUnderstanding {
  mission_id: string;
  prompt: string;
  prompt_hash: string;
  interpreted_goal: string;
  mission_class: string;
  novelty_class: string;
  status: 'READY' | 'REQUEST_INFORMATION' | 'BLOCKED_REQUIRED_INFORMATION' | 'BLOCKED_POLICY' | 'BLOCKED_TECHNICAL_CONSTRAINT';
  requirements: RequirementItem[];
  assumptions: AssumptionItem[];
  unknowns: string[];
  entrypoints: string[];
  affected_files: string[];
  architecture_layers: string[];
  task_plan: PreExecutionTaskItem[];
  validation_strategy: string[];
  risks: string[];
  rejection_reason?: string;
  created_at: number;
}

export interface MissionTimelineEvent {
  id: string;
  sequence: number;
  type: string;
  title: string;
  agent_role: string;
  timestamp: number;
  details?: Record<string, unknown>;
}

export interface MissionTimelinePayload {
  mission_id: string;
  title: string;
  status: string;
  complexity_level: string;
  total_transitions: number;
  success_rate: number;
  drift_score: number;
  requirement_retention: number;
  checkpoints_count: number;
  active_agents_count: number;
  events: MissionTimelineEvent[];
}

export interface MissionDeliverable {
  deliverable_id: string;
  mission_id: string;
  work_package_id: string;
  name: string;
  description: string;
  kind: string;
  status: string;
  artifact_refs: string[];
  acceptance_criteria: string[];
  evidence_refs: string[];
  version: number;
  created_at: string;
  updated_at: string;
}

export interface MissionEvidence {
  evidence_id: string;
  mission_id: string;
  work_package_id: string;
  deliverable_id: string | null;
  kind: string;
  source_ref: string;
  description: string;
  content_hash: string | null;
  version: number;
  created_at: string;
}

export interface MissionCriterion {
  criterion_id: string;
  mission_id: string;
  owner_type: string;
  owner_id: string;
  description: string;
  status: string;
  required_evidence_kinds: string[];
  evidence_refs: string[];
  validated_at: string | null;
  validation_note: string;
  required: boolean;
  version: number;
}

export interface MissionExecution {
  execution_id: string;
  mission_id: string;
  work_package_id: string;
  executor_kind: string;
  executor_ref: string;
  status: string;
  started_at: string | null;
  updated_at: string;
  completed_at: string | null;
  attempt: number;
  input_snapshot: Record<string, unknown>;
  output_summary: Record<string, unknown>;
  artifact_refs: string[];
  evidence_refs: string[];
  validation_refs: string[];
  primary_error: Record<string, string> | null;
  rollback_error: Record<string, string> | null;
  lock_owner: string | null;
  lock_acquired_at: string | null;
  heartbeat_at: string | null;
  version: number;
  review_note: string;
  previous_execution_id: string | null;
}

export interface MissionEvent {
  event_id: string;
  mission_id: string;
  entity_type: string;
  entity_id: string;
  event_type: string;
  timestamp: string;
  previous_version: number;
  new_version: number;
  payload: Record<string, unknown>;
}

export interface MissionSnapshot {
  mission: MissionData;
  work_packages: MissionWorkPackage[];
  deliverables: MissionDeliverable[];
  evidence: MissionEvidence[];
  acceptance_criteria: MissionCriterion[];
  executions: MissionExecution[];
  eligible_work_packages: string[];
  recent_events: MissionEvent[];
  resumed_at: string;
  read_only_execution: boolean;
  controlled_execution?: boolean;
  autonomous_execution?: boolean;
  executor_registry?: Record<string, { supported: boolean; executor: string | null; requires_apply_approval?: boolean }>;
}

export type MissionClientOperation =
  | { type: 'mission_list'; project_id: string }
  | { type: 'mission_create'; project_id: string; title: string; objective: string; description?: string; current_phase?: string; metadata?: Record<string, unknown> }
  | { type: 'mission_delete'; project_id: string; mission_id: string; execution_id?: string; confirmation?: boolean }
  | { type: 'mission_get' | 'mission_resume_snapshot'; project_id: string; mission_id: string }
  | { type: 'mission_update'; project_id: string; mission_id: string; expected_version: number; changes: Record<string, unknown> }
  | { type: 'mission_set_status'; project_id: string; mission_id: string; expected_version: number; status: string }
  | { type: 'work_package_create'; project_id: string; mission_id: string; title: string; description?: string; work_package_type?: string; priority?: number; required?: boolean; executor_kind?: string; executor_ref?: string }
  | { type: 'work_package_update'; project_id: string; mission_id: string; work_package_id: string; expected_version: number; changes: Record<string, unknown> }
  | { type: 'work_package_set_status'; project_id: string; mission_id: string; work_package_id: string; expected_version: number; status: string; blocked_reason?: string }
  | { type: 'work_package_add_dependency'; project_id: string; mission_id: string; work_package_id: string; dependency_id: string; expected_version: number }
  | { type: 'deliverable_create'; project_id: string; mission_id: string; work_package_id: string; name: string; description?: string; kind?: string; required?: boolean; expected_work_package_version?: number }
  | { type: 'deliverable_update'; project_id: string; mission_id: string; deliverable_id: string; expected_version: number; changes: Record<string, unknown> }
  | { type: 'deliverable_set_status'; project_id: string; mission_id: string; deliverable_id: string; expected_version: number; status: string }
  | { type: 'evidence_attach'; project_id: string; mission_id: string; work_package_id: string; kind: string; source_ref: string; description?: string; deliverable_id?: string }
  | { type: 'mission_subdag_propose'; project_id: string; mission_id: string; parent_task_id: string; reason: string; trigger?: string; tasks?: unknown[]; dependencies?: unknown[]; acceptance_criteria?: unknown[] }
  | { type: 'mission_subdag_get_history'; project_id: string; mission_id: string }
  | { type: 'mission_plan_evaluate'; project_id: string; mission_id: string; observations?: unknown[]; requirement_change?: string; architecture_change?: unknown }
  | { type: 'mission_adaptation_propose'; project_id: string; mission_id: string; proposal: unknown }
  | { type: 'mission_adaptation_get_history'; project_id: string; mission_id: string }
  | { type: 'criterion_create'; project_id: string; mission_id: string; owner_type: string; owner_id: string; description: string; required_evidence_kinds?: string[]; required?: boolean }
  | { type: 'criterion_set_status'; project_id: string; mission_id: string; criterion_id: string; expected_version: number; status: string; evidence_refs?: string[]; validation_note?: string }
  | { type: 'mission_execute_work_package'; project_id: string; mission_id: string; work_package_id: string; expected_mission_version: number; expected_work_package_version: number }
  | { type: 'mission_apply_execution'; project_id: string; mission_id: string; execution_id: string; expected_execution_version: number; confirmed: true }
  | { type: 'mission_review_execution'; project_id: string; mission_id: string; execution_id: string; decision: 'ACCEPT' | 'REJECT'; review_note: string; accepted_evidence_refs: string[]; expected_execution_version: number; validation_failed?: boolean }
  | { type: 'mission_retry_execution'; project_id: string; mission_id: string; execution_id: string; expected_execution_version: number }
  | { type: 'mission_cancel_execution'; project_id: string; mission_id: string; execution_id: string; expected_execution_version: number; confirmed: true }
  | { type: 'mission_release_stale_lock'; project_id: string; mission_id: string; execution_id: string; expected_execution_version: number; confirmed: true; minimum_age_seconds?: number }
  | { type: 'mission_subdag_propose'; project_id: string; mission_id: string; parent_task_id: string; base_graph_version?: number; reason?: string; trigger?: string; tasks: Array<Record<string, unknown>>; dependencies?: Array<[string, string]>; acceptance_criteria?: Array<Record<string, unknown>>; requested_scope?: Record<string, unknown> }
  | { type: 'mission_subdag_get_history'; project_id: string; mission_id: string }
  | { type: 'mission_swarm_status'; project_id: string; mission_id: string }
  | { type: 'mission_swarm_reassign'; project_id: string; mission_id: string; task_id: string; target_agent_id?: string }
  | { type: 'mission_collaboration_status'; project_id: string; mission_id: string }
  | { type: 'mission_collaboration_arbitrate'; project_id: string; mission_id: string; collaboration_id: string }
  | { type: 'mission_federation_status'; project_id?: string; mission_id?: string }
  | { type: 'mission_federation_scale'; project_id?: string; mission_id?: string; action?: string; subswarm_id?: string; count?: number }
  | { type: 'mission_federation_rebalance'; project_id?: string; mission_id?: string }
  | { type: 'mission_federation_switch_mode'; project_id?: string; mission_id?: string; mode?: string; execution_mode?: string }
  | { type: 'mission_autonomy_run'; project_id: string; mission_id: string; expected_mission_version: number; max_work_packages?: number; confirmed: boolean; test_mode?: boolean }
  | { type: 'mission_plan_decompose'; project_id: string; title: string; objective: string; mission_id?: string }
  | { type: 'mission_checkpoint_create'; project_id: string; mission_id: string; label?: string }
  | { type: 'mission_checkpoint_restore'; project_id: string; mission_id: string; checkpoint_id: string }
  | { type: 'mission_control_get'; scenario?: string; mission_id?: string; project_id?: string }
  | { type: 'mission_control_event_stream'; mission_id?: string; project_id?: string; scenario?: string; since_sequence?: number }
  | { type: 'mission_control_command'; command_type?: CommandType | string; command_id?: string; mission_id?: string; project_id?: string; user_id?: string; target_task_id?: string | null; requested_at?: number; expected_mission_version?: number; expected_task_version?: number | null; payload?: Record<string, unknown>; reason?: string | null; idempotency_key?: string }
  | { type: 'mission_intent_preview'; mission_id: string; project_id?: string; text?: string; delta?: Record<string, unknown> }
  | { type: 'mission_intent_change'; mission_id: string; project_id?: string; text?: string; delta?: Record<string, unknown>; pre_approved?: boolean }
  | { type: 'mission_predict_impact'; project_id?: string; mission_id?: string; text?: string; directive?: string; delta?: Record<string, unknown>; operation?: string; reason?: string; user_id?: string }
  | { type: 'mission_get_predictions'; project_id?: string; mission_id?: string }
  | { type: 'mission_understanding_get'; project_id?: string; mission_id?: string; prompt?: string; objective?: string }
  | { type: 'mission_understanding_review'; project_id?: string; mission_id?: string; action?: string; feedback?: string }
  | { type: 'mission_timeline_get'; project_id?: string; mission_id?: string };

export interface AstSymbol {
  name: string;
  line?: number;
  code?: string;
}

export interface AstFileSymbols {
  type?: string;
  classes?: AstSymbol[];
  functions?: AstSymbol[];
  imports?: string[];
  exports?: string[];
}

export type AstState = Record<string, AstFileSymbols>;

export interface ProjectSummary {
  project_id: string;
  project_name: string;
  root_path: string;
}

export interface SuggestedCommand {
  kind: string;
  command: string;
  source: string;
}

export interface ProjectContextData {
  project_id: string;
  root_path: string;
  project_name: string;
  python_executable: string | null;
  runtime_source: string;
  runtime_version: string | null;
  stack: string[];
  frameworks: string[];
  package_managers: string[];
  entrypoints: string[];
  source_roots: string[];
  package_scripts: Record<string, string>;
  suggested_commands: SuggestedCommand[];
  git_state: Record<string, unknown>;
  ast_index: Record<string, unknown>;
  last_indexed_at: string | null;
  diagnostics: Array<Record<string, string>>;
}

export interface ProjectReference {
  kind: string;
  file: string;
  line: number;
  confirmed: boolean;
  text: string;
  symbol_kind?: string;
}

export interface ProjectReferenceResult {
  symbol: string;
  definitions: ProjectReference[];
  references: ProjectReference[];
}

export interface ArchitectureEntrypoint {
  path: string;
  kind: string;
  source: string;
  confidence: number;
  resolution_method: string;
  status: string;
}

export interface ArchitectureKeySymbol {
  name: string;
  file_path: string;
  line_number: number;
  end_line: number;
  symbol_type: string;
  signature: string;
  docstring: string;
  is_exported: boolean;
  parent_symbol: string | null;
  metadata?: Record<string, unknown>;
  referenced_by?: string[];
  calls?: string[];
}

export interface ArchitecturePackage {
  name: string;
  path: string;
  kind: string;
  dependencies: string[];
}

export interface ArchitectureService {
  name: string;
  category: string;
  root_path: string;
  entrypoints: string[];
  files?: string[];
}

export interface ArchitectureFile {
  path: string;
  size_bytes: number;
  sha256: string;
  language: string;
}

export interface ArchitectureDependency {
  name: string;
  version: string;
  source: string;
  is_dev: boolean;
  category?: 'RUNTIME' | 'DEV' | 'BUILD' | 'TOOLS';
}

export interface ArchitectureFreshness {
  status: 'FRESH' | 'PARTIALLY_STALE' | 'STALE';
  changed_files?: string[];
  added_files?: string[];
  deleted_files?: string[];
  config_changed?: boolean;
  reason?: string;
  last_indexed_at?: string;
}

export interface ArchitectureSnapshot {
  project: {
    project_id: string;
    project_name: string;
    root_path: string;
  };
  stack: {
    languages: string[];
    frameworks: string[];
    package_managers: string[];
    build_tools: string[];
    test_frameworks: string[];
    containerization: string[];
    evidence?: Record<string, {
      source: string;
      confidence: number;
      resolution_method: string;
      status: string;
    }>;
  };
  entrypoints: ArchitectureEntrypoint[];
  packages: ArchitecturePackage[];
  services: ArchitectureService[];
  files: ArchitectureFile[];
  symbols: {
    total_count: number;
    classes_count: number;
    functions_count: number;
    interfaces_count: number;
    key_symbols: ArchitectureKeySymbol[];
  };
  imports?: {
    total_imports: number;
    internal_imports: number;
    external_imports: number;
    edges: Array<{
      source: string;
      target: string;
      is_external: boolean;
      symbol_name?: string;
    }>;
  };
  dependencies: ArchitectureDependency[];
  architecture?: {
    summary_tree?: string;
    data_flows?: string[];
    components_count?: number;
  };
  staleness?: string;
  freshness?: ArchitectureFreshness;
  confidence?: number;
  generated_at?: string;
}

export interface CodingValidationResult {
  kind: string;
  command: string;
  required: boolean;
  exit_code: number;
  stdout: string;
  stderr: string;
  duration_seconds: number;
}

export interface CodingProposedChange {
  file: string;
  operation: string;
  symbol?: string | null;
  previous_excerpt: string;
  proposed_excerpt: string;
  reason: string;
  unified_diff: string;
  before_hash?: string | null;
  after_hash: string;
  existed: boolean;
}

export interface CodingChangePlan {
  objective: string;
  affected_files: string[];
  affected_symbols: string[];
  intended_changes: Array<{ file: string; symbol?: string | null; change: string }>;
  risks: string[];
  validations: Array<{ kind: string; command: string; source: string; required: boolean }>;
}

export interface CodingSessionData {
  session_id: string;
  project_id: string;
  objective: string;
  project_context_snapshot: ProjectContextData | Record<string, unknown>;
  affected_files: string[];
  proposed_changes: CodingProposedChange[];
  applied_changes: Array<Record<string, unknown>>;
  validation_results: CodingValidationResult[];
  checkpoint: Record<string, unknown>;
  status: string;
  errors: string[];
  change_plan: CodingChangePlan;
  patch_metrics?: {
    context_tokens_estimated?: number;
    context_lines?: number;
    lines_added?: number;
    lines_removed?: number;
    validation_passed?: number;
    validation_total?: number;
    surgical_context_used?: boolean;
  };
  created_at: string;
  updated_at: string;
}

export interface SystemMessage {
  type: 'system';
  content: string;
}

export interface ChatProtocolMessage {
  type: 'chat';
  sender: string;
  role: string;
  content: string;
  audio?: string;
  study_card?: StudyChatCard;
  rag_sources?: VaultRagSource[];
  web_sources?: WebSourceCitation[];
}

export interface WebResearchStatusMessage {
  type: 'web_research_status';
  operation_id: string;
  status: WebResearchStatusPayload['status'];
  stage: string;
  query?: string;
  message?: string;
  pages_consulted: WebPageConsultedItem[];
  sources_count: number;
  error?: string | null;
  correlation_id?: string;
  updated_at?: string;
}

export interface WebSearchResultMessage {
  type: 'web_search_result';
  operation_id: string;
  query: string;
  hits: WebSourceCitation[];
  cancelled?: boolean;
  error?: string;
}

export interface WebFetchPageResultMessage {
  type: 'web_fetch_page_result';
  ok: boolean;
  url?: string;
  error?: string;
  page?: {
    title: string;
    url: string;
    domain: string;
    published_at?: string | null;
    excerpt: string;
    content_text: string;
    injection_filtered?: boolean;
  };
}

export interface StateMessage {
  type: 'state';
  value: RuntimeState;
}

export type VoiceCaptureMode = 'hands_free' | 'single' | 'off';
export type VoiceLanguage = 'auto' | 'pt' | 'en';

export interface VoiceStatusMessage {
  type: 'voice_status';
  status: string;
  engine?: string;
  text?: string;
  mode?: VoiceCaptureMode | string;
  language?: VoiceLanguage | string;
  detected_language?: string;
  model?: string;
  vad_backend?: string;
  capture_backend?: string;
  tts_available?: boolean;
  tts_backend?: string;
  device_name?: string;
  level?: number;
  error_code?: string;
  error?: string;
  auto_send?: boolean;
  hands_free?: boolean;
  speaking?: boolean;
  interrupted?: boolean;
  session_resumable?: boolean;
}

export interface FileMessage {
  type: 'file';
  filename: string;
  content: string;
}

export interface KanbanMessage {
  type: 'kanban';
  card_id: string;
  status: KanbanColumn | string;
}

export interface TemplateChangedMessage {
  type: 'template_changed';
  template_name: string;
  name: string;
  description: string;
  agents: Agent[];
  tasks: Task[];
  suggestions: TemplateSuggestion[];
}

export interface ArenaUpdateMessage {
  type: 'arena_update';
  model_id: keyof ArenaState;
  status: string;
  content: string;
  time: number | string;
  tokens: number | string;
}

export interface ProjectOutputMessage {
  type: 'project_output';
  project_id?: string;
  content: string;
}

export interface ProjectStatusMessage {
  type: 'project_status';
  project_id?: string;
  running: boolean;
  preview_url?: string;
}

export interface CompleteMessage {
  type: 'complete';
  result?: string;
}

export type ObsidianVaultConnectionState = 'unconfigured' | 'connected' | 'error';

export interface ObsidianVaultStatus {
  state: ObsidianVaultConnectionState;
  configured: boolean;
  source: string;
  vault_name: string | null;
  display_location: string | null;
  notes_count: number;
  error_code?: string | null;
  error_message?: string | null;
}

export interface ObsidianVaultStatusMessage {
  type: 'obsidian_vault_status';
  status: ObsidianVaultStatus;
  notes: string[];
}

export interface NotesListMessage {
  type: 'notes_list';
  notes: string[];
  vault_state?: ObsidianVaultConnectionState;
}

export interface NoteContentMessage {
  type: 'note_content';
  filename: string;
  content: string;
}

export interface NoteSavedMessage {
  type: 'note_saved';
  filename: string;
  result: string;
}

export interface ObsidianRagStatusResultMessage {
  type: 'obsidian_rag_status_result';
  status: VaultRagStatusData;
  sync_summary?: VaultRagSyncSummary;
  cancel_requested?: boolean;
  error?: string;
}

export interface ObsidianRagSearchResultMessage {
  type: 'obsidian_rag_search_result';
  query: string;
  hits: VaultRagSource[];
  status: VaultRagStatusData;
  latency_ms: number;
}


export interface VaultDiagnosticsData {
  total_notes: number;
  genuine_orphans: number;
  broken_links: number;
  notes_requiring_improvement: number;
  pending_proposals: number;
  accepted_improvements: number;
  rejected_suggestions: number;
  last_audit?: string;
  quality_average: number;
  outgoing_edges?: number;
  incoming_edges_total?: number;
  genuine_orphans_list?: string[];
  moc_only_count?: number;
  moc_only_notes_list?: string[];
  broken_links_list?: Array<{ source: string; target: string }>;
  missing_attachments_count?: number;
  code_examples_ignored_count?: number;
  quality_distribution?: {
    ge_80: number;
    between_70_79: number;
    between_60_69: number;
    lt_60: number;
    total_audited: number;
  };
  queue_metrics?: {
    is_paused: boolean;
    is_running: boolean;
    active_item_id: string | null;
    items_processed: number;
    queue_total: number;
    pending_count: number;
    applied_count: number;
    proposals_count: number;
    auto_mode_enabled?: boolean;
    last_model_used?: string | null;
    last_batch_result?: any;
    last_run_timestamp?: string | null;
  };
  graph_nodes?: Array<{
    id: string;
    label: string;
    folder?: string;
    in_degree: number;
    out_degree: number;
    degree: number;
    score?: number | null;
    is_orphan?: boolean;
    is_hub?: boolean;
  }>;
  graph_edges?: Array<{ source: string; target: string }>;
}

export interface QueueWorkerStatusMessage {
  type: 'queue_worker_status';
  worker_state: {
    is_paused: boolean;
    is_running: boolean;
    active_item_id: string | null;
    items_processed: number;
    queue_total: number;
    pending_count: number;
    applied_count: number;
    proposals_count: number;
    last_run_timestamp?: string | null;
  };
  queue?: NoteImprovementItem[];
  action?: string;
}

export interface ImprovementBatchResultMessage {
  type: 'improvement_batch_result';
  proposals: Array<any>;
  count_processed: number;
  diagnostics: VaultDiagnosticsData;
}

export interface NoteImprovementItem {
  item_id: string;
  note_path: string;
  stem: string;
  priority_score: number;
  overall_score: number;
  epistemic_classification: string;
  findings: Array<{
    dimension: string;
    what_is_missing: string;
    why_it_matters: string;
    evidence_supporting_finding: string;
    recommended_improvement: string;
  }>;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface VaultDiagnosticsMessage {
  type: 'vault_diagnostics';
  diagnostics: VaultDiagnosticsData;
  queue: NoteImprovementItem[];
}

export interface NoteQualityAuditMessage {
  type: 'note_quality_audit';
  audit: {
    rel_path: string;
    stem: string;
    overall_score: number;
    epistemic_classification: string;
    dimension_scores: Record<string, number>;
    word_count: number;
    outgoing_links_count: number;
    findings_count: number;
    findings: Array<{
      dimension: string;
      what_is_missing: string;
      why_it_matters: string;
      evidence_supporting_finding: string;
      recommended_improvement: string;
    }>;
    needs_improvement: boolean;
  };
}

export interface NoteEnrichmentResultMessage {
  type: 'note_enrichment_result';
  proposal: {
    proposal_id: string;
    rel_path: string;
    stem: string;
    backup_path: string;
    proposed_relationships: Array<{
      source_note: string;
      target_note: string;
      target_path: string;
      relationship_type: string;
      justification: string;
      confidence: number;
      creation_method: string;
      validation_status: string;
    }>;
    original_length: number;
    enriched_length: number;
    status: string;
    created_at: string;
  };
}

export interface NoteRollbackResultMessage {
  type: 'note_rollback_result';
  success: boolean;
  filename: string;
}

export interface RulesMessage {
  type: 'rules_list' | 'rules_updated';
  rules: RuleMemory[];
}

export interface ArchitectureMessage {
  type: 'architecture_list' | 'architecture_updated';
  architecture: ArchitectureMemory[];
}

export interface DecisionsMessage {
  type: 'decisions_list' | 'decisions_updated';
  decisions: EngineeringDecision[];
}

export interface PlannerStateMessage {
  type: 'planner_state';
  data: PlannerState | null;
}

export interface MissionListMessage {
  type: 'mission_list';
  project_id: string;
  missions: MissionData[];
}

export interface MissionSnapshotMessage {
  type: 'mission_snapshot';
  data: MissionSnapshot | null;
}

export interface CanonicalMissionEvent {
  event_id: string;
  event_type: string;
  mission_id: string;
  project_id: string;
  execution_id: string;
  sequence: number;
  timestamp: number;
  payload: Record<string, unknown>;
}

export interface MissionEventMessage {
  type: 'mission_event';
  event: CanonicalMissionEvent;
}

export interface MissionDeletedMessage {
  type: 'mission_deleted';
  mission_id: string;
  project_id: string;
}

export interface AstStateMessage {
  type: 'ast_state';
  project_id?: string;
  data: AstState | null;
}

export interface ProjectsListMessage {
  type: 'projects_list';
  projects: ProjectSummary[];
}

export interface ProjectContextMessage {
  type: 'project_context';
  context: ProjectContextData | null;
  files: Record<string, string>;
  file_hashes: Record<string, string>;
  symbols: AstState;
  architecture_snapshot?: ArchitectureSnapshot | null;
}

export interface ArchitectureSnapshotMessage {
  type: 'architecture_snapshot';
  project_id: string;
  data: ArchitectureSnapshot | null;
}

export interface ProjectFileSaveResultMessage {
  type: 'project_file_save_result';
  ok: boolean;
  project_id: string;
  filename: string;
  sha256: string;
  size_bytes: number;
  error: string;
}

export interface ProjectDeletedMessage {
  type: 'project_deleted';
  ok: boolean;
  project_id: string;
  was_active: boolean;
}

export interface ProjectDeleteErrorMessage {
  type: 'project_delete_error';
  project_id: string;
  error: string;
}

export interface ProjectFileDeletedMessage {
  type: 'project_file_deleted';
  ok: boolean;
  project_id: string;
  filename: string;
}

export interface ProjectFileDeleteErrorMessage {
  type: 'project_file_delete_error';
  project_id: string;
  filename: string;
  error: string;
}

export interface ProjectReferencesMessage {
  type: 'project_references';
  project_id?: string;
  data: ProjectReferenceResult;
}

export interface SemanticResultsMessage {
  type: 'semantic_results';
  project_id?: string;
  query: string;
  content: string;
}

export interface CodingSessionMessage {
  type: 'coding_session';
  data: CodingSessionData | null;
}

export interface UiMessage {
  type: 'ui' | 'ui_action';
  action: UiAction;
}

export interface UiThemeMessage {
  type: 'ui_theme';
  theme: string;
}

export interface UnknownServerMessage {
  type: 'unknown';
  originalType: string;
  payload: Record<string, unknown>;
}

export interface SandboxStatusMessage {
  type: 'sandbox_status';
  status: {
    mode: 'docker' | 'local_fallback';
    port: number;
    is_docker: boolean;
  };
}

export interface LectureQuizQuestion {
  id: string;
  question: string;
  options: string[];
  correct_index: number;
  explanation: string;
}

export interface LectureCueItem {
  cue: string;
  idea: string;
}

export interface LectureTransferQuestion {
  id: string;
  scenario: string;
  expected_concept: string;
}

export interface LectureLessonData {
  topic: string;
  subject: string;
  professor: string;
  date: string;
  markdown_path: string;
  markdown_content: string;
  summary: string;
  cue_column: LectureCueItem[];
  quiz: LectureQuizQuestion[];
  transfer_question: LectureTransferQuestion;
}

export interface LectureHistoryItem {
  title: string;
  subject: string;
  date: string;
  markdown_path?: string;
  status: string;
}

export interface LectureQuizResult {
  topic: string;
  score: number;
  total_questions: number;
  correct_answers: number;
  feedback: string;
  transfer_passed: boolean;
  transfer_feedback: string;
  student_mastery: number;
  next_review_days: number;
  next_review_timestamp: number;
}

export interface LectureLessonGeneratedMessage {
  type: 'lecture_lesson_generated';
  lesson: LectureLessonData;
}

export interface LectureQuizEvaluatedMessage {
  type: 'lecture_quiz_evaluated';
  topic: string;
  score: number;
  total_questions: number;
  correct_answers: number;
  feedback: string;
  transfer_passed: boolean;
  transfer_feedback: string;
  student_mastery: number;
  next_review_days: number;
  next_review_timestamp: number;
}

export interface LectureHistoryResponseMessage {
  type: 'lecture_history_response';
  history: LectureHistoryItem[];
}

export interface LectureStatusResponseMessage {
  type: 'lecture_status_response';
  is_recording: boolean;
  session?: Record<string, unknown>;
}

export interface LectureRecordingStartedMessage {
  type: 'lecture_recording_started';
  session: Record<string, unknown>;
}

export interface LectureSynthesisCompletedMessage {
  type: 'lecture_synthesis_completed';
  session: Record<string, unknown>;
  markdown_path: string;
}

export interface SentinelStatusData {
  schema_version: number;
  status: 'RUNNING' | 'PAUSED' | 'STOPPED';
  lifecycle_state: 'STARTING' | 'BASELINE_RUNNING' | 'READY' | 'DEGRADED' | 'FAILED' | 'PAUSED' | 'STOPPED';
  shadow_mode?: boolean;
  shadow_state?: string;
  posture: 'GOOD' | 'MONITORING' | 'ATTENTION' | 'HIGH_RISK' | 'DEGRADED' | 'UNKNOWN';
  is_baseline_ready: boolean;
  degraded_reason?: string | null;
  degraded_collectors?: string[];
  baseline_duration_seconds?: number;
  is_auditing_now: boolean;
  scan_interval_seconds: number;
  total_scans: number;
  last_scan_time: number;
  last_scan_duration_seconds: number;
  next_scan_in_seconds: number;
  active_baseline_id: string | null;
  open_events_count: number;
  high_risk_events_count: number;
  actions_count?: number;
  pending_actions_count?: number;
  cpu_percent: number;
  memory_mb: number;
}

export interface SentinelActionData {
  action_id: string;
  incident_id: string;
  action_type: 'TERMINATE_PROCESS' | 'DISABLE_SCHEDULED_TASK' | 'BLOCK_NETWORK_ENDPOINT' | 'QUARANTINE_FILE' | 'MARK_KNOWN_GOOD';
  target: string;
  rationale: string;
  evidence_ids: string[];
  permission_level: 'READ_ONLY' | 'LOW_RISK_MUTATION' | 'HIGH_RISK_MUTATION' | 'CRITICAL_MUTATION';
  requested_by: string;
  approval_required: boolean;
  approved_by?: string | null;
  approval_session_id?: string | null;
  approval_timestamp?: number | null;
  pre_state?: Record<string, unknown>;
  execution_result?: Record<string, unknown>;
  post_state?: Record<string, unknown>;
  verification_result?: Record<string, unknown>;
  rollback_available: boolean;
  rollback_plan?: string;
  rollback_result?: Record<string, unknown> | null;
  status: 'PROPOSED' | 'WAITING_APPROVAL' | 'APPROVED' | 'EXECUTING' | 'VERIFYING' | 'COMPLETED' | 'FAILED' | 'ROLLED_BACK' | 'REJECTED';
  created_at: number;
  updated_at: number;
  error_message?: string | null;
  schema_version?: number;
}

export interface SentinelHumanReviewData {
  operator?: string;
  final_classification?: string;
  reason?: string;
  is_false_positive?: boolean;
  timestamp: number;
}

export interface SentinelSecurityEventData {
  event_id: string;
  fingerprint: string;
  timestamp: number;
  first_seen: number;
  last_seen: number;
  occurrence_count: number;
  category: string;
  severity: 'BENIGN' | 'SUSPICIOUS' | 'HIGH_RISK' | 'CONFIRMED_MALICIOUS' | 'UNKNOWN';
  confidence: number;
  evidence_ids: string[];
  rationale: string;
  recommended_action: string;
  affected_process?: Record<string, unknown> | null;
  affected_network_endpoint?: Record<string, unknown> | null;
  status: string;
  is_known_good: boolean;
  observation_timeline: Array<{ timestamp: number; note: string }>;
  model_classification?: string;
  human_review?: SentinelHumanReviewData | null;
  schema_version?: number;
}

export interface SentinelStatusMessage {
  type: 'sentinel_status';
  data: SentinelStatusData;
}

export interface SentinelAuditCompletedMessage {
  type: 'sentinel_audit_completed';
  data: Record<string, unknown>;
}

export interface SentinelEventMessage {
  type: 'sentinel_event';
  event: SentinelSecurityEventData;
}

export interface SentinelBaselineMessage {
  type: 'sentinel_baseline';
  data: Record<string, unknown> | null;
}

export interface SentinelKnownGoodUpdatedMessage {
  type: 'sentinel_known_good_updated';
  item_key: string;
  status: string;
}

export interface SentinelActionProposedMessage {
  type: 'sentinel_action_proposed';
  action: SentinelActionData;
}

export interface SentinelActionResultMessage {
  type: 'sentinel_action_result';
  action_id: string;
  success: boolean;
  action?: SentinelActionData | null;
  message: string;
}

export interface SentinelActionsListMessage {
  type: 'sentinel_actions_list';
  data: SentinelActionData[];
}

export type PermissionRiskLevel = 'READ_ONLY' | 'LOW_RISK_MUTATION' | 'HIGH_RISK_MUTATION' | 'CRITICAL_MUTATION';

export type PermissionRequestStatus =
  | 'REQUESTED'
  | 'WAITING_FOR_USER'
  | 'APPROVED'
  | 'DENIED'
  | 'EXPIRED'
  | 'CAPABILITY_CHECKING'
  | 'AVAILABLE'
  | 'INSTALLATION_REQUIRED'
  | 'ADMIN_PRIVILEGE_REQUIRED'
  | 'UNSUPPORTED'
  | 'BLOCKED_BY_POLICY'
  | 'BLOCKED_REQUIRED_CAPABILITY'
  | 'WAITING_FOR_CAPABILITY'
  | 'READY_TO_EXECUTE'
  | 'EXECUTION_READY'
  | 'EXECUTED'
  | 'FAILED';

export interface PermissionRequestData {
  request_id: string;
  tool_name: string;
  requested_operation: string;
  reason: string;
  risk_level: PermissionRiskLevel;
  required_privileges: string;
  affected_resources: string[];
  mission_id?: string | null;
  project_id?: string | null;
  execution_id?: string | null;
  agent_id?: string | null;
  tool_type?: string;
  installation_required: boolean;
  installer_source?: string | null;
  installer_version?: string | null;
  installer_checksum?: string | null;
  alternative_available: boolean;
  fallback_description?: string | null;
  created_at: number;
  expires_at: number;
  status: PermissionRequestStatus;
  policy_reason?: string | null;
  decision_evidence?: Record<string, unknown>;
  user_decision?: string | null;
  decided_at?: number | null;
  decided_by?: string | null;
  session_id?: string | null;
  rollback_available?: boolean;
  rollback_plan?: string | null;
  capability_result?: Record<string, unknown> | null;
  execution_result?: Record<string, unknown> | null;
  classification?: 'REQUIRED' | 'OPTIONAL' | 'ALTERNATIVE';
  required_for?: string | null;
  acceptance_criteria?: string[];
  fallback?: string | null;
  fallback_capability?: string | null;
  fallback_satisfies_acceptance_criteria?: boolean;
  fallback_limitations?: string | null;
  components?: string[];
  approval_semantic?: 'AUTHORIZE_USE' | 'AUTHORIZE_INSTALLATION' | 'USE_LIMITED_FALLBACK' | 'CANCEL';
  capability_status?: string | null;
}

export interface ActionConfirmRequestMessage {
  type: 'action_confirm_request';
  request_id: string;
  tool_name: string;
  reason: string;
  risk_level: PermissionRiskLevel;
  required_privileges: string;
  affected_resources: string[];
  installation_required: boolean;
  fallback?: string | null;
  expiry: number;
  reversible?: boolean;
  rollback?: string | null;
}

export interface PermissionRequestCreatedMessage {
  type: 'permission_request_created';
  request: PermissionRequestData;
}

export interface PermissionRequestApprovedMessage {
  type: 'permission_request_approved';
  request_id?: string;
  request?: PermissionRequestData;
  success?: boolean;
  error?: string;
}

export interface PermissionRequestDeniedMessage {
  type: 'permission_request_denied';
  request_id?: string;
  request?: PermissionRequestData;
  success?: boolean;
  reason?: string;
  fallback_available?: boolean;
  fallback_description?: string | null;
}

export interface PermissionRequestExpiredMessage {
  type: 'permission_request_expired';
  request_id: string;
}

export interface PermissionCapabilityResultMessage {
  type: 'permission_capability_result';
  request_id: string;
  mission_id?: string;
  project_id?: string;
  execution_id?: string;
  status: PermissionRequestStatus;
  capability: Record<string, unknown>;
}

export interface PermissionExecutionResultMessage {
  type: 'permission_execution_result';
  request_id: string;
  mission_id?: string;
  project_id?: string;
  execution_id?: string;
  status: string;
  result?: Record<string, unknown>;
  error?: string;
  rollback?: Record<string, unknown>;
}

export interface PermissionPendingListMessage {
  type: 'permission_pending_list';
  data: PermissionRequestData[];
}

export type ActionBusState =
  | 'ACCEPTED'
  | 'RUNNING'
  | 'WAITING_APPROVAL'
  | 'SUCCEEDED'
  | 'FAILED'
  | 'REJECTED'
  | 'UNAVAILABLE'
  | 'NOT_IMPLEMENTED'
  | 'CANCELLED';

export interface ActionBusErrorData {
  code: string;
  message: string;
  details?: Record<string, unknown> | null;
}

export interface ActionStatusData {
  request_id: string;
  action: string;
  state: ActionBusState;
  target_role?: string | null;
  caller_role?: string | null;
  operation_id?: string | null;
  timestamp: string;
  hop_count?: number;
  error?: ActionBusErrorData | null;
  result?: Record<string, unknown> | null;
}

export interface ActionStatusMessage extends ActionStatusData {
  type: 'action_status';
}

export interface ActionOperationsListMessage {
  type: 'action_operations_list';
  operations: ActionStatusData[];
}

export interface ActionCancelResultMessage {
  type: 'action_cancel_result';
  success: boolean;
  operation_id?: string;
  operation?: ActionStatusData;
  error?: string;
}

export interface OrchestrationStepData {
  step_id: string;
  title: string;
  owner_agent: string;
  module: string;
  action: string;
  status: string;
  depends_on: string[];
  mutating: boolean;
  risk_level: string;
  attempt_count: number;
  started_at?: string | null;
  finished_at?: string | null;
  permission_request_id?: string | null;
  authorizer?: string | null;
  executor?: string | null;
  verification?: Record<string, unknown> | null;
  output?: Record<string, unknown> | null;
  outputs?: Record<string, unknown> | null;
  error?: string | null;
  recovery_note?: string | null;
  wave_index?: number;
  subagent_id?: string | null;
  context_scope?: string | null;
  live_logs?: Array<string | { timestamp?: string; level?: string; message?: string }>;
  duration_ms?: number | null;
}

export interface OrchestrationRunData {
  run_id: string;
  operation_id?: string | null;
  plan?: {
    plan_id?: string;
    goal?: string;
    steps?: Record<string, unknown>[];
    proposer?: string;
  };
  status: string;
  progress_percentage: number;
  execution_mode?: 'sequential' | 'parallel_swarm' | string;
  max_concurrency?: number;
  active_wave?: number;
  total_waves?: number;
  active_subagents?: number;
  final_summary?: string | null;
  reasoning_mode?: 'auto' | 'fast' | 'deep' | 'off' | string;
  llm_provider?: 'auto' | 'gemini' | 'ollama' | string;
  resolved_provider?: 'gemini' | 'ollama' | 'none' | string | null;
  resolved_model?: string | null;
  llm_concurrency?: number;
  vram_guard_active?: boolean;
  proposer?: string;
  caller_role?: string;
  steps: OrchestrationStepData[];
  checkpoints?: Record<string, unknown>[];
  recovery_events?: Record<string, unknown>[];
  environment_snapshot?: ComputerEnvironmentContextData | null;
  created_at?: string;
  updated_at?: string;
  error?: string | null;
}

export interface ComputerObservedState {
  surface: string;
  capture_method: string;
  capture_available: boolean;
  input_available: boolean;
  active_window_title: string;
  active_window_bounds?: { x?: number; y?: number; width?: number; height?: number } | null;
  visible_windows?: string[];
  browser_url: string;
  browser_title: string;
  screen_size?: { width: number; height: number };
  frame_sha256?: string | null;
  frame_delta_score?: number;
  screenshot_data_url?: string | null;
  numbered_targets?: Array<{
    target_id: number;
    label: string;
    name?: string;
    role: string;
    control_type?: string;
    source?: string;
    selector?: string;
    automation_id?: string;
    control_name?: string;
    bounds?: { x: number; y: number; width: number; height: number } | null;
    center?: { x: number; y: number } | null;
    compact_line?: string;
  }>;
  last_observed_iso?: string;
  stale: boolean;
  unavailable_reason?: string | null;
  ui_elements?: Record<string, unknown>[];
  dom_elements?: Record<string, unknown>[];
}

export interface ComputerInferredState {
  active_context_kind: string;
  interactive_targets_count: number;
  surface_ready_for_interaction: boolean;
  confidence: number;
  uncertainty: number;
  limitations: string[];
  summary: string;
}

export interface ComputerExpectedState {
  expected_window_title_contains?: string | null;
  expected_url_contains?: string | null;
  expected_element_present?: string | null;
  expected_text_present?: string | null;
  expected_visual_change?: boolean;
  verification_status: string;
  divergences: string[];
  checked_at?: string | null;
}

export interface ComputerEnvironmentContextData {
  observed_state: ComputerObservedState;
  inferred_state: ComputerInferredState;
  expected_state: ComputerExpectedState;
  perception_loop?: {
    running: boolean;
    paused: boolean;
    interval_ms: number;
    frames_captured_total: number;
    history_count: number;
  };
  recent_observations?: Record<string, unknown>[];
  recent_actions?: Record<string, unknown>[];
}

export interface OrchestrationStatusMessage {
  type: 'orchestration_status';
  run_id: string;
  operation_id?: string | null;
  status: string;
  progress_percentage: number;
  run: OrchestrationRunData;
  timestamp?: string;
}

export interface ComputerContextUpdatedMessage {
  type: 'computer_context_updated';
  context: ComputerEnvironmentContextData;
  timestamp?: string;
}

export interface MissionSubDagHistoryMessage {
  type: 'mission_subdag_history';
  mission_id: string;
  history: ExpansionRecord[];
}

export interface MissionSubDagProposalResultMessage {
  type: 'mission_subdag_proposal_result';
  proposal_id: string;
  success: boolean;
  message: string;
  record?: ExpansionRecord | null;
}

export interface AdaptationRecordData {
  adaptation_id: string;
  proposal_id: string;
  mission_id: string;
  graph_version_before: number;
  graph_version_after: number;
  decision: string;
  trigger: string;
  reason: string;
  tasks_added: string[];
  tasks_removed: string[];
  tasks_modified: string[];
  tasks_preserved: string[];
  edges_added: string[][];
  edges_removed: string[][];
  evidence_ids: string[];
  timestamp: string;
  strategy_fingerprint: string;
}

export interface MissionAdaptationHistoryMessage {
  type: 'mission_adaptation_history';
  mission_id: string;
  history: AdaptationRecordData[];
}

export interface MissionAdaptationProposalResultMessage {
  type: 'mission_adaptation_proposal_result';
  mission_id: string;
  proposal_id: string;
  success: boolean;
  message: string;
  record?: AdaptationRecordData | null;
}

export interface MissionPlanEvaluationResultMessage {
  type: 'mission_plan_evaluation_result';
  mission_id: string;
  result: {
    decision: string;
    reason: string;
    trigger: string;
    observations: Array<Record<string, unknown>>;
    affected_tasks: string[];
    recommended_proposal?: Record<string, unknown> | null;
    metrics: Record<string, unknown>;
  };
}

export interface MissionControlStateMessage {
  type: 'mission_control_state';
  state: MissionControlStateData;
}

export interface MissionControlCommandResultMessage {
  type: 'mission_control_command_result';
  result: MissionControlCommandResultData;
}

export interface MissionIntentPreviewResultMessage {
  type: 'mission_intent_preview_result';
  project_id?: string;
  mission_id: string;
  resolved: boolean;
  status: string;
  reason?: string;
  confidence: number;
  data: Record<string, unknown>;
  conflicts?: Array<Record<string, unknown>>;
  impact?: Record<string, unknown>;
  clarification_prompt?: string | null;
}

export interface MissionIntentResultMessage {
  type: 'mission_intent_result';
  project_id?: string;
  command_id?: string;
  mission_id: string;
  status: string;
  reason: string;
  mission_version?: number;
  intent_version?: number;
  plan_version?: number;
  data?: MissionControlStateData;
  details?: Record<string, unknown>;
}

export interface SafetyRefusalData {
  is_allowed: boolean;
  status: string;
  category: string;
  policy_rule: string;
  reason: string;
  sanitized_intent: string;
  request_id: string;
  timestamp: string;
}

export interface CodingSessionErrorMessage {
  type: 'coding_session_error';
  error: string;
}

export interface SafetyRefusalMessage {
  type: 'safety_refusal';
  data: SafetyRefusalData;
}

export interface LectureErrorMessage {
  type: 'lecture_error';
  message: string;
  session?: Record<string, unknown>;
}

export interface ProjectIntakeStatusMessage {
  type: 'project_intake_status';
  project_id?: string;
  status: string;
}

export interface SentinelReviewResultMessage {
  type: 'sentinel_review_result';
  event_id: string;
  success: boolean;
  review?: Record<string, unknown> | null;
}

export interface SentinelShadowTelemetryMessage {
  type: 'sentinel_shadow_telemetry';
  data: Record<string, unknown>;
}

export interface MissionUnderstandingMessage {
  type: 'mission_understanding';
  project_id?: string;
  understanding: PreExecutionUnderstanding;
}

export interface MissionUnderstandingReviewAckMessage {
  type: 'mission_understanding_review_ack';
  project_id?: string;
  mission_id?: string | null;
  action: string;
  status: string;
}

export interface MissionTimelineMessage {
  type: 'mission_timeline';
  project_id?: string;
  mission_id: string;
  timeline: Record<string, unknown>;
}

export interface MissionControlEventsMessage {
  type: 'mission_control_events';
  project_id?: string;
  scenario?: string;
  count: number;
  events: Array<Record<string, unknown>>;
}

export interface ErrorProtocolMessage {
  type: 'error';
  message: string;
}

export type NormalizedServerMessage =
  | SystemMessage
  | ChatProtocolMessage
  | StateMessage
  | VoiceStatusMessage
  | FileMessage
  | KanbanMessage
  | TemplateChangedMessage
  | ArenaUpdateMessage
  | ProjectOutputMessage
  | ProjectStatusMessage
  | CompleteMessage
  | NotesListMessage
  | ObsidianVaultStatusMessage
  | ObsidianRagStatusResultMessage
  | ObsidianRagSearchResultMessage
  | WebResearchStatusMessage
  | WebSearchResultMessage
  | WebFetchPageResultMessage
  | NoteContentMessage
  | NoteSavedMessage
  | VaultDiagnosticsMessage
  | NoteQualityAuditMessage
  | NoteEnrichmentResultMessage
  | NoteRollbackResultMessage
  | QueueWorkerStatusMessage
  | ImprovementBatchResultMessage
  | RulesMessage
  | ArchitectureMessage
  | DecisionsMessage
  | PlannerStateMessage
  | MissionListMessage
  | MissionControlStateMessage
  | MissionControlCommandResultMessage
  | MissionIntentPreviewResultMessage
  | MissionIntentResultMessage
  | MissionSnapshotMessage
  | MissionEventMessage
  | MissionDeletedMessage
  | AstStateMessage
  | ArchitectureSnapshotMessage
  | ProjectsListMessage
  | ProjectContextMessage
  | ProjectFileSaveResultMessage
  | ProjectDeletedMessage
  | ProjectDeleteErrorMessage
  | ProjectFileDeletedMessage
  | ProjectFileDeleteErrorMessage
  | ProjectReferencesMessage
  | SemanticResultsMessage
  | CodingSessionMessage
  | CodingSessionErrorMessage
  | SafetyRefusalMessage
  | ProjectIntakeStatusMessage
  | UiMessage
  | UiThemeMessage
  | SandboxStatusMessage
  | LectureErrorMessage
  | LectureLessonGeneratedMessage
  | LectureQuizEvaluatedMessage
  | LectureHistoryResponseMessage
  | LectureStatusResponseMessage
  | LectureRecordingStartedMessage
  | LectureSynthesisCompletedMessage
  | { type: 'lecture_status' | 'lecture_history' | 'lecture_started' | 'lecture_transcribing_started' | 'lecture_session_update' | 'lecture_audio_level';[key: string]: unknown }
  | SentinelStatusMessage
  | SentinelAuditCompletedMessage
  | SentinelEventMessage
  | SentinelBaselineMessage
  | SentinelKnownGoodUpdatedMessage
  | SentinelActionProposedMessage
  | SentinelActionResultMessage
  | SentinelActionsListMessage
  | SentinelReviewResultMessage
  | SentinelShadowTelemetryMessage
  | OrchestrationStatusMessage
  | ComputerContextUpdatedMessage
  | ActionConfirmRequestMessage
  | PermissionRequestCreatedMessage
  | PermissionRequestApprovedMessage
  | PermissionRequestDeniedMessage
  | PermissionRequestExpiredMessage
  | PermissionCapabilityResultMessage
  | PermissionExecutionResultMessage
  | PermissionPendingListMessage
  | MissionSubDagHistoryMessage
  | MissionSubDagProposalResultMessage
  | MissionAdaptationHistoryMessage
  | MissionAdaptationProposalResultMessage
  | MissionPlanEvaluationResultMessage
  | MissionControlEventsMessage
  | MissionUnderstandingMessage
  | MissionUnderstandingReviewAckMessage
  | MissionTimelineMessage
  | { type: 'mission_predict_impact_result' | 'mission_predictions_result' | 'mission_checkpoint_created' | 'mission_checkpoint_restored' | 'mission_plan_status' | 'mission_collaboration_status_response' | 'mission_collaboration_arbitrate_response' | 'mission_swarm_status_response' | 'mission_swarm_reassign_response' | 'mission_federation_status_response' | 'mission_federation_scale_response' | 'mission_federation_rebalance_response' | 'mission_federation_switch_mode_response' | 'mission_architecture_evolution_status_result' | 'mission_architecture_evolution_observe_result' | 'mission_architecture_evolution_evaluate_result' | 'mission_self_modification_status_result' | 'mission_self_modification_execute_result' | 'mission_self_modification_rollback_result' | 'mission_multi_agent_coordination_status_result' | 'mission_multi_agent_intent_submit_result' | 'mission_multi_agent_arbitrate_result' | 'mission_multi_agent_schedule_result';[key: string]: unknown }
  | { type: 'IMPACT_APPLIED' | 'IMPACT_OUTCOME_RECORDED' | 'IMPACT_PREDICTION_REJECTED' | 'IMPACT_PREDICTION_STARTED' | 'IMPACT_PREDICTION_COMPLETED' | 'IMPACT_PREDICTION_STALE' | 'IMPACT_REVIEW_REQUIRED';[key: string]: unknown }
  | { type: 'study_documents_list'; documents: any[]; event?: string }
  | { type: 'study_document_ready'; document: any; event?: string }
  | { type: 'study_document_uploaded'; document: any; event?: string }
  | { type: 'study_document_deleted'; document_id: string; success?: boolean; event?: string }
  | { type: 'study_document_processing'; filename: string; status: string }
  | { type: 'study_document_details'; document: any; notes?: any[]; highlights?: any[] }
  | { type: 'study_note_added'; note: any; request_id?: string }
  | { type: 'study_highlight_added'; highlight: any; request_id?: string }
  | { type: 'study_quiz_ready'; quiz: any; document_id?: string; request_id?: string }
  | { type: 'study_quiz_evaluated'; score: number; quiz_id?: string; request_id?: string; results?: any; evaluation?: any;[key: string]: any }

  | { type: 'study_flashcards_list'; flashcards: any[] }
  | { type: 'study_flashcard_updated'; flashcard: any }
  | { type: 'study_document_failed'; filename: string; error: string; request_id?: string }
  | { type: 'study_video_url_ingested'; document: any; request_id?: string }
  | { type: 'study_contextual_assist_result'; document_id: string; request_id?: string;[key: string]: any }
  | { type: 'study_ask_paper_result'; document_id: string; answer: string; sources?: string[]; request_id?: string }
  | { type: 'study_document_file_result'; document_id: string; content_base64?: string; filename?: string; error?: string; request_id?: string }
  | { type: 'study_summary_ready'; document_id: string; mode?: string; summary: any; summaries?: any; request_id?: string }
  | { type: 'study_synthesis_ready'; common_points: string[]; differences: string[]; shared_concepts: string[]; contradictions: string[]; idea_evolution: string[]; document_count?: number; titles?: string[]; generation_mode?: string; request_id?: string }
  | { type: 'study_notes_ready'; document_id: string; cornell: any; request_id?: string }
  | { type: 'study_search_rag_result'; document_id?: string; results: any[]; error?: string; request_id?: string }
  | { type: 'study_knowledge_saved'; title: string; vault_path: string; request_id?: string }
  | { type: 'study_generation_cancelled'; document_id?: string; cancelled?: boolean; request_id?: string }
  | { type: 'study_error'; message: string; request_id?: string }
  | { type: 'study_collections_list'; collections: any[] }
  | { type: 'study_collection_created'; collection: any }
  | { type: 'study_folder_linked'; collection_id: string; folder_path: string; status: string; sync_report?: any; request_id?: string }
  | { type: 'study_folder_unlinked'; collection_id: string; folder_path: string; status: string; materials_removed_from_collection?: number; request_id?: string }
  | { type: 'study_folder_synced'; report: any; request_id?: string }
  | { type: 'study_ask_course_result'; collection_id: string; question: string; answer: string; sources: string[]; evidence?: string; evidence_status?: string; course_name?: string; referenced_documents?: string[]; request_id?: string }
  | { type: 'study_course_details'; collection_id: string; name: string; subject: string; linked_folders: any[]; materials: any[]; request_id?: string }
  | { type: 'study_document_ast_result'; document_id: string; ast: any; request_id?: string; error?: string }
  | { type: 'study_academic_reasoning_result'; document_id: string; dossier: any; request_id?: string; error?: string }
  | { type: 'study_academic_reasoning_progress'; document_id: string; stage: string; progress: number; message: string; request_id?: string }
  | { type: 'study_editorial_plan_result'; document_id: string; plan: any; plan_status?: any; request_id?: string; error?: string }
  | { type: 'study_editorial_plan_progress'; document_id: string; stage: string; progress: number; message: string; request_id?: string }
  | { type: 'study_generated_document_status_result'; document_id: string; status: any; request_id?: string; error?: string }
  | { type: 'study_generated_document_progress'; document_id: string; stage: string; progress: number; message: string; request_id?: string }
  | { type: 'study_generated_document_result'; document_id: string; result: any; status?: any; request_id?: string; error?: string }
  | { type: 'study_generated_document_file_result'; document_id: string; format: string; filename: string; file_path: string; size_bytes: number; mime_type: string; base64_data: string; request_id?: string; error?: string }
  | { type: 'study_flashcard_reviewed'; flashcard: any; request_id?: string }
  | { type: 'study_mode_progress_event'; document_id: string; stage: string; progress: number; message: string; request_id?: string }
  | { type: 'study_mode_readiness_result'; document_id: string; readiness: any; request_id?: string }
  | { type: 'study_mode_flashcards_result'; document_id: string; deck: any; cards: any[]; readiness?: any; request_id?: string }
  | { type: 'study_mode_flashcard_saved'; document_id: string; flashcard: any; request_id?: string }
  | { type: 'study_mode_flashcard_deleted'; document_id: string; card_id: string; deleted: boolean; request_id?: string }
  | { type: 'study_mode_flashcard_reviewed'; document_id: string; flashcard: any; srs_state: any; progress: any; request_id?: string }
  | { type: 'study_mode_cornell_result'; document_id: string; cornell: any; readiness?: any; request_id?: string }
  | { type: 'study_mode_cornell_entry_saved'; document_id: string; entry: any; request_id?: string }
  | { type: 'study_mode_cornell_note_saved'; document_id: string; section_id: string; personal_note: any; request_id?: string }
  | { type: 'study_mode_cornell_exported'; document_id: string; vault_path: string; markdown: string; request_id?: string }
  | { type: 'study_mode_assessments_result'; document_id: string; assessments: any[]; history: any[]; readiness?: any; request_id?: string }
  | { type: 'study_mode_assessment_generated'; document_id: string; assessment: any; request_id?: string }
  | { type: 'study_mode_question_checked'; document_id: string; outcome: any; request_id?: string }
  | { type: 'study_mode_assessment_submitted'; document_id: string; attempt: any; progress: any; request_id?: string }
  | { type: 'study_mode_active_recall_result'; document_id: string; prompts: any[]; history?: any[]; readiness?: any; request_id?: string }
  | { type: 'study_mode_active_recall_submitted'; document_id: string; attempt: any; srs_state: any; progress: any; request_id?: string }
  | { type: 'study_mode_daily_queue_result'; document_id: string; queue: any; request_id?: string }
  | { type: 'study_mode_progress_result'; document_id: string; progress: any; request_id?: string }
  | { type: 'study_mode_session_updated'; document_id: string; session: any; request_id?: string }
  | { type: 'study_mode_sessions_list'; document_id?: string; sessions: any[]; request_id?: string }
  | { type: 'study_operation_status'; operation: StudyOperationStatusPayload; request_id?: string }
  | { type: 'study_navigate'; navigation: StudyNavigatePayload }
  | { type: 'study_video_context_result'; document_id: string; timestamp: number; context: Record<string, unknown>; request_id?: string }
  | { type: 'study_explain_video_moment_result'; document_id: string; timestamp: number;[key: string]: unknown }
  | { type: 'study_explain_video_visual_result'; document_id: string; timestamp: number;[key: string]: unknown }
  | { type: 'study_search_video_transcript_result'; document_id: string; query: string; occurrences: number; results: unknown[]; request_id?: string }
  | { type: 'study_ask_video_result'; document_id: string; question: string;[key: string]: unknown }
  | { type: 'study_video_note_saved'; document_id: string; note: Record<string, unknown>; request_id?: string }
  | { type: 'study_video_progress_updated'; document_id: string; progress: Record<string, unknown>; request_id?: string }
  | { type: 'study_progress_updated'; document_id?: string;[key: string]: unknown }
  | { type: 'study_document_retried'; document_id?: string;[key: string]: unknown }
  | ActionStatusMessage
  | ActionOperationsListMessage
  | ActionCancelResultMessage
  | OrchestrationStatusMessage
  | ComputerContextUpdatedMessage
  | { type: `workflow_${string}`;[key: string]: unknown }
  | ErrorProtocolMessage
  | UnknownServerMessage;

export type ServerMessage = NormalizedServerMessage & { request_id?: string };

export interface ComputerScreenDirectiveContext {
  active_domain: 'screen';
  selected_target_id?: number | null;
  selected_target_label?: string | null;
  active_window_title?: string | null;
}

export type ClientMessage =
  | {
      type: 'directive';
      text: string;
      attachments?: ChatAttachment[];
      study_context?: StudyUiContextPayload;
      screen_context?: ComputerScreenDirectiveContext;
    }
  | { type: 'select_template'; template: string }
  | { type: 'toggle_voice'; active: boolean; mode?: VoiceCaptureMode; language?: VoiceLanguage }
  | { type: 'voice_set_mode'; mode: VoiceCaptureMode; language?: VoiceLanguage }
  | { type: 'voice_set_language'; language: VoiceLanguage }
  | { type: 'voice_cancel'; reason?: string }
  | { type: 'voice_speak'; text: string; language?: VoiceLanguage; resume_listening?: boolean }
  | { type: 'voice_stop_speaking' }
  | { type: 'voice_resume_listening' }
  | { type: 'voice_get_status' }
  | { type: 'run_project'; project_id?: string }
  | { type: 'stop_project' }
  | { type: 'obsidian_get_vault_status' }
  | { type: 'obsidian_remove_vault' }
  | { type: 'obsidian_rag_status'; scan_disk?: boolean; request_id?: string }
  | { type: 'obsidian_rag_reindex'; force?: boolean; request_id?: string }
  | { type: 'obsidian_rag_cancel'; request_id?: string }
  | { type: 'obsidian_rag_search'; query: string; limit?: number; request_id?: string }
  | { type: 'web_search_query'; query: string; max_results?: number; operation_id?: string; request_id?: string }
  | { type: 'web_fetch_page'; url: string; request_id?: string }
  | { type: 'web_research_cancel'; operation_id?: string; request_id?: string }
  | { type: 'get_notes' }
  | { type: 'read_note'; filename: string }
  | { type: 'save_note'; filename: string; content: string }
  | { type: 'get_vault_diagnostics' }
  | { type: 'audit_note_quality'; filename: string }
  | { type: 'enrich_note'; filename: string; auto_apply?: boolean }
  | { type: 'rollback_note'; filename: string; backup_path?: string }
  | { type: 'get_queue_status' }
  | { type: 'pause_queue_worker' }
  | { type: 'resume_queue_worker' }
  | { type: 'start_improvement_batch'; batch_size?: number }
  | { type: 'delete_rule'; key: string }
  | { type: 'delete_architecture'; module: string }
  | { type: 'delete_decision'; decision: string }
  | { type: 'get_rules' }
  | { type: 'get_planner_state' }
  | { type: 'get_ast_state'; project_id?: string }
  | { type: 'list_projects' }
  | { type: 'create_project'; project_id: string; project_name?: string; template?: string }
  | { type: 'delete_project'; project_id: string }
  | { type: 'open_project'; project_id: string }
  | { type: 'create_project_file'; project_id: string; filename: string; content?: string }
  | { type: 'rename_project_file'; project_id: string; old_filename: string; new_filename: string }
  | { type: 'save_project_file'; project_id: string; filename: string; content: string; expected_sha256: string }
  | { type: 'delete_project_file'; project_id: string; filename: string }
  | { type: 'index_project'; project_id: string }
  | { type: 'find_references'; project_id: string; symbol: string }
  | { type: 'semantic_search'; project_id: string; query: string }
  | { type: 'create_coding_session'; project_id: string; objective: string }
  | { type: 'apply_coding_session'; project_id: string; session_id: string }
  | { type: 'rollback_coding_session'; project_id: string; session_id: string; confirmed: boolean }
  | { type: 'get_coding_session'; project_id: string }
  | { type: 'start_lecture_recording'; subject?: string; title?: string; professor?: string }
  | { type: 'stop_lecture_recording' }
  | { type: 'get_lecture_status' }
  | { type: 'list_lecture_history' }
  | { type: 'generate_lecture_lesson'; topic: string; subject?: string; professor?: string }
  | { type: 'submit_lecture_quiz'; topic: string; answers: Record<string, number>; transfer_answer: string }
  | { type: 'sentinel_get_status' }
  | { type: 'sentinel_run_audit' }
  | { type: 'sentinel_get_baseline' }
  | { type: 'sentinel_accept_known_good'; item_key: string; reason?: string; user?: string }
  | { type: 'sentinel_get_actions' }
  | { type: 'sentinel_approve_action'; action_id: string; user?: string; session_id?: string; incident_id?: string }
  | { type: 'sentinel_reject_action'; action_id: string; reason?: string; user?: string }
  | { type: 'sentinel_rollback_action'; action_id: string; user?: string; session_id?: string }
  | { type: 'sentinel_get_shadow_telemetry' }
  | { type: 'sentinel_submit_review'; event_id: string; final_classification: string; reason?: string; operator?: string }
  | { type: 'study_upload_document'; filename: string; title?: string; subject?: string; content_base64?: string; content_text?: string; source_type?: string; file_path?: string; import_token?: string }
  | { type: 'study_ingest_video_url'; url: string; title?: string; subject?: string; collection_id?: string; request_id?: string }
  | { type: 'study_list_documents' }
  | { type: 'study_get_document'; document_id: string }
  | { type: 'study_get_document_file'; document_id: string; request_id?: string }
  | { type: 'study_contextual_assist'; document_id: string; action: string; selected_text?: string; text?: string; section_id?: string; media_id?: string; level?: string; page_number?: number; target_language?: string; request_id?: string }
  | { type: 'study_ask_paper'; document_id: string; query?: string; question?: string; section_id?: string; request_id?: string }
  | { type: 'study_generate_summary'; document_id: string; mode?: string; force_regenerate?: boolean; request_id?: string }
  | { type: 'study_synthesize_documents'; document_ids: string[]; request_id?: string }
  | { type: 'study_generate_cornell'; document_id: string; request_id?: string }
  | { type: 'study_save_to_knowledge'; title: string; content?: string; markdown_content?: string; subject?: string; source_document_ids?: string[]; document_id?: string; request_id?: string }
  | { type: 'study_save_to_vault'; title: string; content?: string; markdown_content?: string; subject?: string; source_document_ids?: string[]; request_id?: string }
  | { type: 'study_generate_quiz'; document_id: string; question_count?: number; request_id?: string }
  | { type: 'study_submit_quiz'; quiz_id: string; answers: Record<string, number | string>; transfer_answer?: string; request_id?: string }
  | { type: 'study_search_rag'; query: string; document_id?: string; request_id?: string }
  | { type: 'study_list_flashcards'; document_id: string }
  | { type: 'study_review_flashcard'; card_id: string; rating: string }
  | { type: 'study_add_reading_note'; document_id: string; page: number; selection?: string; note: string; section_id?: string }
  | { type: 'study_add_highlight'; document_id: string; page: number; selected_text: string; context?: string; color?: string }
  | { type: 'study_update_progress'; document_id: string; current_page?: number; current_section?: string; completion_percentage?: number; progress_percent?: number; request_id?: string }
  | { type: 'study_get_video_context'; document_id: string; timestamp?: number; request_id?: string }
  | { type: 'study_explain_video_moment'; document_id: string; timestamp: number; request_id?: string }
  | { type: 'study_explain_video_visual'; document_id: string; timestamp: number; request_id?: string }
  | { type: 'study_search_video_transcript'; document_id: string; query: string; request_id?: string }
  | { type: 'study_ask_video'; document_id: string; question: string; timestamp?: number; request_id?: string }
  | { type: 'study_save_video_note'; document_id: string; timestamp: number; note_text: string; frame_id?: string; selected_text?: string; request_id?: string }
  | { type: 'study_update_video_progress'; document_id: string; timestamp: number; progress_percent?: number; request_id?: string }
  | { type: 'study_delete_document'; document_id: string; delete_file?: boolean }
  | { type: 'study_list_collections' }
  | { type: 'study_create_collection'; name: string; subject?: string; document_ids?: string[] }
  | { type: 'study_link_folder'; collection_id: string; folder_path: string; sync_enabled?: boolean; recursive?: boolean; request_id?: string }
  | { type: 'study_unlink_folder'; collection_id: string; folder_path: string; remove_materials?: boolean; request_id?: string }
  | { type: 'study_sync_folder'; collection_id: string; folder_path?: string; request_id?: string }
  | { type: 'study_ask_course'; collection_id: string; question: string; request_id?: string }
  | { type: 'study_get_course_details'; collection_id: string; request_id?: string }
  | { type: 'study_retry_document'; document_id: string; request_id?: string }
  | { type: 'study_cancel_generation'; document_id?: string; request_id?: string }
  | { type: 'study_get_document_ast'; document_id: string; request_id?: string }
  | { type: 'study_get_academic_reasoning'; document_id: string; request_id?: string }
  | { type: 'study_generate_academic_reasoning'; document_id: string; force_recompute?: boolean; request_id?: string }
  | { type: 'study_get_editorial_plan'; document_id: string; request_id?: string }
  | { type: 'study_generate_editorial_plan'; document_id: string; force_recompute?: boolean; auto_generate_dossier?: boolean; request_id?: string }
  | { type: 'study_get_generated_document_status'; document_id: string; request_id?: string }
  | { type: 'study_generate_study_document'; document_id: string; force_recompute?: boolean; auto_generate_plan?: boolean; design_profile_id?: string; export_docx?: boolean; request_id?: string }
  | { type: 'study_get_generated_document_file'; document_id: string; format?: string; version?: number; request_id?: string }
  | { type: 'study_mode_get_readiness'; document_id: string; request_id?: string }
  | { type: 'study_mode_get_flashcards'; document_id: string; request_id?: string }
  | { type: 'study_mode_generate_flashcards'; document_id: string; force_regenerate?: boolean; target_cards?: number; request_id?: string }
  | { type: 'study_mode_edit_flashcard'; document_id: string; card_id: string; front?: string; back?: string; topic?: string; question_difficulty?: string; request_id?: string }
  | { type: 'study_mode_delete_flashcard'; document_id: string; card_id: string; request_id?: string }
  | { type: 'study_mode_create_flashcard'; document_id: string; front: string; back: string; topic?: string; chapter_id?: string; section_id?: string; question_difficulty?: string; card_type?: string; request_id?: string }
  | { type: 'study_mode_regenerate_flashcard'; document_id: string; card_id: string; allow_overwrite_edited?: boolean; request_id?: string }
  | { type: 'study_mode_review_flashcard'; document_id: string; card_id: string; rating: string; confidence?: number; request_id?: string }
  | { type: 'study_mode_get_cornell'; document_id: string; request_id?: string }
  | { type: 'study_mode_generate_cornell'; document_id: string; force_regenerate?: boolean; request_id?: string }
  | { type: 'study_mode_edit_cornell_entry'; document_id: string; section_id: string; summary_section?: string; explanations?: string[]; supporting_details?: string[]; cue_column?: any[]; is_important?: boolean; request_id?: string }
  | { type: 'study_mode_add_cornell_note'; document_id: string; section_id: string; content: string; is_important?: boolean; request_id?: string }
  | { type: 'study_mode_export_cornell_vault'; document_id: string; request_id?: string }
  | { type: 'study_mode_get_assessments'; document_id: string; request_id?: string }
  | { type: 'study_mode_generate_assessment'; document_id: string; config?: Record<string, unknown>; request_id?: string }
  | { type: 'study_mode_check_question'; document_id: string; assessment_id: string; question_id: string; answer: unknown; use_llm_for_open?: boolean; request_id?: string }
  | { type: 'study_mode_submit_assessment'; document_id: string; assessment_id: string; answers: Record<string, unknown>; use_llm_for_open?: boolean; request_id?: string }
  | { type: 'study_mode_get_active_recall'; document_id: string; request_id?: string }
  | { type: 'study_mode_generate_active_recall'; document_id: string; force_regenerate?: boolean; target_prompts?: number; request_id?: string }
  | { type: 'study_mode_submit_active_recall'; document_id: string; prompt_id: string; student_response: string; self_confidence: number; outline_used?: boolean; use_llm?: boolean; request_id?: string }
  | { type: 'study_mode_get_daily_queue'; document_id: string; daily_new_limit?: number; daily_review_limit?: number; request_id?: string }
  | { type: 'study_mode_get_progress'; document_id: string; recompute?: boolean; request_id?: string }
  | { type: 'study_mode_start_session'; document_id: string; mode: string; title?: string; items?: Array<{ item_id: string; item_type: string; queue_category?: string; title?: string; topic?: string; chapter_id?: string; section_id?: string }>; item_ids?: string[]; config?: Record<string, unknown>; request_id?: string }
  | { type: 'study_mode_update_session'; session_id: string; document_id?: string; item_id?: string; item_type?: string; partial_response?: unknown; outcome?: unknown; next_index?: number; mark_completed?: boolean; request_id?: string }
  | { type: 'study_mode_pause_session'; session_id: string; document_id?: string; request_id?: string }
  | { type: 'study_mode_resume_session'; session_id: string; document_id?: string; request_id?: string }
  | { type: 'study_mode_complete_session'; session_id: string; document_id?: string; summary_stats?: Record<string, unknown>; request_id?: string }
  | { type: 'study_mode_list_sessions'; document_id?: string; status?: string; request_id?: string }
  | { type: 'study_cancel_operation'; operation_id?: string; document_id?: string; request_id?: string }
  | { type: 'study_get_operation_status'; operation_id: string; request_id?: string }
  | { type: 'action_confirm_response'; request_id: string; decision: 'APPROVE' | 'DENY' | 'REJECT'; user?: string; session_id?: string }
  | { type: 'permission_get_pending' }
  | { type: 'permission_approve'; request_id: string; user?: string; session_id?: string; project_id?: string; mission_id?: string }
  | { type: 'permission_deny'; request_id: string; reason?: string; user?: string; session_id?: string; project_id?: string; mission_id?: string }
  | { type: 'permission_rollback'; request_id: string; user?: string; session_id?: string }
  | { type: 'permission_resolve_choice'; request_id: string; action: string; user?: string; session_id?: string }
  | { type: 'action_get_operations'; request_id?: string }
  | { type: 'action_cancel'; operation_id: string; reason?: string; request_id?: string }
  | { type: 'orchestration_plan'; goal: string; steps: Record<string, unknown>[]; proposer?: string; run_id?: string; request_id?: string }
  | { type: 'orchestration_query'; operation?: 'list' | 'get' | 'capabilities'; run_id?: string; limit?: number; request_id?: string }
  | { type: 'orchestration_execute'; run_id?: string; goal?: string; steps?: Record<string, unknown>[]; resume?: boolean; permission_grants?: Record<string, string>; permission_request_id?: string; start_continuous_perception?: boolean; async?: boolean; request_id?: string }
  | { type: 'orchestration_cancel'; run_id: string; reason?: string; request_id?: string }
  | { type: 'computer_perceive'; surface?: 'auto' | 'browser_dom' | 'windows_uia' | 'desktop_win32'; url?: string; continuous?: boolean; interval_ms?: number; request_id?: string }
  | { type: `workflow_${string}`;[key: string]: unknown }
  | MissionClientOperation;

const isRecord = (value: unknown): value is Record<string, unknown> => {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
};

const asString = (value: unknown, fallback = ''): string => {
  return typeof value === 'string' ? value : fallback;
};

const asBoolean = (value: unknown, fallback = false): boolean => {
  return typeof value === 'boolean' ? value : (value !== undefined && value !== null ? Boolean(value) : fallback);
};

const asNumber = (value: unknown, fallback = 0): number => {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
};

const asStringArray = (value: unknown): string[] => {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
};

const asRecordArray = (value: unknown): Record<string, unknown>[] => {
  return Array.isArray(value) ? value.filter(isRecord) : [];
};

export const VALID_ACTION_STATES = new Set<ActionBusState>([
  'ACCEPTED',
  'RUNNING',
  'WAITING_APPROVAL',
  'SUCCEEDED',
  'FAILED',
  'REJECTED',
  'UNAVAILABLE',
  'NOT_IMPLEMENTED',
  'CANCELLED',
]);

export const FORBIDDEN_PRIVILEGE_OVERRIDE_KEYS = new Set<string>([
  'caller_role',
  'source_role',
  'risk_level',
  'permission_decision',
  'user_decision',
  'decision_evidence',
  'capability_status',
  'approved_override',
  'execute_action',
  'ui_action',
]);

export const FORBIDDEN_UI_EVENT_COMMAND_KEYS = new Set<string>([
  'execute',
  'execute_action',
  'execute_tool',
  'execute_immediately',
  'bypass_permissions',
  'command',
  'run_command',
  'ui_action',
  'permission_decision',
  'user_decision',
  'approved_override',
  'pre_approved',
  'risk_level',
]);

/**
 * Strips client-supplied privilege, identity, or risk override fields from outgoing
 * messages before transport dispatch so UI forms cannot spoof authority or risk.
 */
export const sanitizeOutgoingClientMessage = <T extends Record<string, unknown>>(message: T): T => {
  const msgType = typeof message.type === 'string' ? message.type : '';
  const sanitized: Record<string, unknown> = {};

  for (const [key, value] of Object.entries(message)) {
    if (FORBIDDEN_PRIVILEGE_OVERRIDE_KEYS.has(key)) {
      continue;
    }
    if (
      key === 'payload' &&
      msgType !== 'workflow_custom_node_register' &&
      isRecord(value)
    ) {
      const cleanedNested: Record<string, unknown> = {};
      for (const [nk, nv] of Object.entries(value)) {
        if (!FORBIDDEN_PRIVILEGE_OVERRIDE_KEYS.has(nk)) {
          cleanedNested[nk] = nv;
        }
      }
      sanitized[key] = cleanedNested;
      continue;
    }
    sanitized[key] = value;
  }

  return sanitized as T;
};

/** Returns true if a state notification event attempts to inject UI commands or permission overrides. */
export const hasForbiddenUiEventCommandFields = (raw: Record<string, unknown>): boolean => {
  for (const key of Object.keys(raw)) {
    if (FORBIDDEN_UI_EVENT_COMMAND_KEYS.has(key)) {
      return true;
    }
  }
  return false;
};

export const normalizeActionStatusData = (value: unknown): ActionStatusData | null => {
  if (!isRecord(value) || hasForbiddenUiEventCommandFields(value)) {
    return null;
  }
  const requestId = asString(value.request_id).trim();
  const operationId = typeof value.operation_id === 'string' && value.operation_id.trim()
    ? value.operation_id.trim()
    : null;
  const action = asString(value.action).trim();
  const state = asString(value.state).trim() as ActionBusState;

  if ((!requestId && !operationId) || !action || !VALID_ACTION_STATES.has(state)) {
    return null;
  }

  const rawError = value.error;
  const normalizedError: ActionBusErrorData | null = isRecord(rawError)
    ? {
        code: asString(rawError.code, 'ACTION_ERROR'),
        message: asString(rawError.message, 'Erro ao executar ação.'),
        details: isRecord(rawError.details) ? rawError.details : null,
      }
    : typeof rawError === 'string' && rawError.trim()
    ? { code: 'ACTION_ERROR', message: rawError.trim(), details: null }
    : null;

  return {
    request_id: requestId || operationId || '',
    action,
    state,
    target_role: value.target_role ? asString(value.target_role) : null,
    caller_role: value.caller_role ? asString(value.caller_role) : null,
    operation_id: operationId,
    timestamp: asString(value.timestamp),
    hop_count: typeof value.hop_count === 'number' && Number.isFinite(value.hop_count)
      ? value.hop_count
      : undefined,
    error: normalizedError,
    result: isRecord(value.result) ? value.result : null,
  };
};

const normalizeAgents = (value: unknown): Agent[] => {
  return asRecordArray(value).map((agent) => ({
    id: asString(agent.id),
    name: asString(agent.name),
    role: asString(agent.role),
    icon: asString(agent.icon, 'shield-check'),
  }));
};

const normalizeTasks = (value: unknown): Task[] => {
  return asRecordArray(value).map((task) => ({
    id: asString(task.id),
    title: asString(task.title),
    agent: asString(task.agent, 'pm'),
  }));
};

const normalizeSuggestions = (value: unknown): TemplateSuggestion[] => {
  return asRecordArray(value).map((suggestion) => ({
    label: asString(suggestion.label),
    prompt: asString(suggestion.prompt),
  }));
};

const normalizeRules = (value: unknown): RuleMemory[] => {
  return asRecordArray(value).map((rule) => ({
    rule_key: asString(rule.rule_key),
    description: asString(rule.description),
    correction: asString(rule.correction),
  }));
};

const normalizeArchitecture = (value: unknown): ArchitectureMemory[] => {
  return asRecordArray(value).map((item) => ({
    module: asString(item.module),
    purpose: asString(item.purpose),
    dependencies: asString(item.dependencies),
    constraints: asString(item.constraints),
  }));
};

const normalizeDecisions = (value: unknown): EngineeringDecision[] => {
  return asRecordArray(value).map((item) => ({
    decision: asString(item.decision),
    reason: asString(item.reason),
    impact: asString(item.impact),
  }));
};

const normalizePlanner = (value: unknown): PlannerState | null => {
  if (!isRecord(value)) return null;
  const goal = asString(value.goal).trim();
  const status = asString(value.status);
  const steps = asRecordArray(value.steps).map((step) => ({
    id: typeof step.id === 'number' || typeof step.id === 'string' ? step.id : '',
    action: asString(step.action),
    status: asString(step.status),
  }));
  if (['NONE', 'DONE', 'COMPLETED'].includes(status.toUpperCase())) return null;
  if (!goal && steps.length === 0) return null;
  return {
    goal,
    status,
    steps,
  };
};

const normalizeMission = (value: Record<string, unknown>): MissionData => ({
  mission_id: asString(value.mission_id),
  project_id: asString(value.project_id),
  title: asString(value.title),
  objective: asString(value.objective),
  description: asString(value.description),
  status: asString(value.status),
  created_at: asString(value.created_at),
  updated_at: asString(value.updated_at),
  started_at: typeof value.started_at === 'string' ? value.started_at : null,
  completed_at: typeof value.completed_at === 'string' ? value.completed_at : null,
  current_phase: asString(value.current_phase),
  progress: asNumber(value.progress),
  metadata: isRecord(value.metadata) ? value.metadata : {},
  version: asNumber(value.version, 1),
  project_name: asString(value.project_name) || (isRecord(value.metadata) && typeof value.metadata.project_name === 'string' ? value.metadata.project_name : undefined),
  project_path: asString(value.project_path) || (isRecord(value.metadata) && typeof value.metadata.project_path === 'string' ? value.metadata.project_path : undefined),
  execution_id: asString(value.execution_id) || (isRecord(value.metadata) && typeof value.metadata.execution_id === 'string' ? value.metadata.execution_id : undefined),
  current_stage: asString(value.current_stage) || (isRecord(value.metadata) && typeof value.metadata.current_stage === 'string' ? value.metadata.current_stage : undefined),
  last_event_at: typeof value.last_event_at === 'number' ? value.last_event_at : (isRecord(value.metadata) && typeof value.metadata.last_event_at === 'number' ? (value.metadata.last_event_at as number) : undefined),
  last_event_sequence: typeof value.last_event_sequence === 'number' ? value.last_event_sequence : (isRecord(value.metadata) && typeof value.metadata.last_event_sequence === 'number' ? (value.metadata.last_event_sequence as number) : undefined),
});

const normalizeMissionSnapshot = (value: unknown): MissionSnapshot | null => {
  if (!isRecord(value) || !isRecord(value.mission)) return null;
  return {
    mission: normalizeMission(value.mission),
    work_packages: asRecordArray(value.work_packages).map((item) => ({
      work_package_id: asString(item.work_package_id),
      mission_id: asString(item.mission_id),
      title: asString(item.title),
      description: asString(item.description),
      type: asString(item.type),
      status: asString(item.status),
      stored_status: item.stored_status ? asString(item.stored_status) : undefined,
      priority: asNumber(item.priority),
      dependencies: asStringArray(item.dependencies),
      acceptance_criteria: asStringArray(item.acceptance_criteria),
      required_deliverables: asStringArray(item.required_deliverables),
      executor_kind: asString(item.executor_kind),
      executor_ref: asString(item.executor_ref),
      blocked_reason: asString(item.blocked_reason),
      required: item.required === undefined ? true : asBoolean(item.required),
      version: asNumber(item.version, 1),
      created_at: asString(item.created_at),
      updated_at: asString(item.updated_at),
    })),
    deliverables: asRecordArray(value.deliverables).map((item) => ({
      deliverable_id: asString(item.deliverable_id),
      mission_id: asString(item.mission_id),
      work_package_id: asString(item.work_package_id),
      name: asString(item.name),
      description: asString(item.description),
      kind: asString(item.kind),
      status: asString(item.status),
      artifact_refs: asStringArray(item.artifact_refs),
      acceptance_criteria: asStringArray(item.acceptance_criteria),
      evidence_refs: asStringArray(item.evidence_refs),
      version: asNumber(item.version, 1),
      created_at: asString(item.created_at),
      updated_at: asString(item.updated_at),
    })),
    evidence: asRecordArray(value.evidence).map((item) => ({
      evidence_id: asString(item.evidence_id),
      mission_id: asString(item.mission_id),
      work_package_id: asString(item.work_package_id),
      deliverable_id: typeof item.deliverable_id === 'string' ? item.deliverable_id : null,
      kind: asString(item.kind),
      source_ref: asString(item.source_ref),
      description: asString(item.description),
      content_hash: typeof item.content_hash === 'string' ? item.content_hash : null,
      version: asNumber(item.version, 1),
      created_at: asString(item.created_at),
    })),
    acceptance_criteria: asRecordArray(value.acceptance_criteria).map((item) => ({
      criterion_id: asString(item.criterion_id),
      mission_id: asString(item.mission_id),
      owner_type: asString(item.owner_type),
      owner_id: asString(item.owner_id),
      description: asString(item.description),
      status: asString(item.status),
      required_evidence_kinds: asStringArray(item.required_evidence_kinds),
      evidence_refs: asStringArray(item.evidence_refs),
      validated_at: typeof item.validated_at === 'string' ? item.validated_at : null,
      validation_note: asString(item.validation_note),
      required: item.required === undefined ? true : asBoolean(item.required),
      version: asNumber(item.version, 1),
    })),
    executions: asRecordArray(value.executions).map((item) => ({
      execution_id: asString(item.execution_id),
      mission_id: asString(item.mission_id),
      work_package_id: asString(item.work_package_id),
      executor_kind: asString(item.executor_kind),
      executor_ref: asString(item.executor_ref),
      status: asString(item.status),
      started_at: typeof item.started_at === 'string' ? item.started_at : null,
      updated_at: asString(item.updated_at),
      completed_at: typeof item.completed_at === 'string' ? item.completed_at : null,
      attempt: asNumber(item.attempt, 1),
      input_snapshot: isRecord(item.input_snapshot) ? item.input_snapshot : {},
      output_summary: isRecord(item.output_summary) ? item.output_summary : {},
      artifact_refs: asStringArray(item.artifact_refs),
      evidence_refs: asStringArray(item.evidence_refs),
      validation_refs: asStringArray(item.validation_refs),
      primary_error: isRecord(item.primary_error)
        ? Object.fromEntries(Object.entries(item.primary_error).map(([key, entry]) => [key, asString(entry)]))
        : null,
      rollback_error: isRecord(item.rollback_error)
        ? Object.fromEntries(Object.entries(item.rollback_error).map(([key, entry]) => [key, asString(entry)]))
        : null,
      lock_owner: typeof item.lock_owner === 'string' ? item.lock_owner : null,
      lock_acquired_at: typeof item.lock_acquired_at === 'string' ? item.lock_acquired_at : null,
      heartbeat_at: typeof item.heartbeat_at === 'string' ? item.heartbeat_at : null,
      version: asNumber(item.version, 1),
      review_note: asString(item.review_note),
      previous_execution_id: typeof item.previous_execution_id === 'string' ? item.previous_execution_id : null,
    })),
    eligible_work_packages: asStringArray(value.eligible_work_packages),
    recent_events: asRecordArray(value.recent_events).map((item) => ({
      event_id: asString(item.event_id),
      mission_id: asString(item.mission_id),
      entity_type: asString(item.entity_type),
      entity_id: asString(item.entity_id),
      event_type: asString(item.event_type),
      timestamp: asString(item.timestamp),
      previous_version: asNumber(item.previous_version),
      new_version: asNumber(item.new_version),
      payload: isRecord(item.payload) ? item.payload : {},
    })),
    resumed_at: asString(value.resumed_at),
    read_only_execution: asBoolean(value.read_only_execution),
    controlled_execution: asBoolean(value.controlled_execution),
    autonomous_execution: asBoolean(value.autonomous_execution),
    executor_registry: isRecord(value.executor_registry)
      ? Object.fromEntries(Object.entries(value.executor_registry).filter(([, entry]) => isRecord(entry)).map(([key, entry]) => [key, {
        supported: asBoolean((entry as Record<string, unknown>).supported),
        executor: typeof (entry as Record<string, unknown>).executor === 'string' ? asString((entry as Record<string, unknown>).executor) : null,
        requires_apply_approval: asBoolean((entry as Record<string, unknown>).requires_apply_approval),
      }]))
      : undefined,
  };
};

const normalizeAst = (value: unknown): AstState | null => {
  if (!isRecord(value)) return null;
  return Object.fromEntries(
    Object.entries(value)
      .filter(([, fileValue]) => isRecord(fileValue))
      .map(([filename, fileValue]) => {
        const fileRecord = fileValue as Record<string, unknown>;
        return [
          filename,
          {
            type: asString(fileRecord.type),
            imports: asStringArray(fileRecord.imports),
            exports: asStringArray(fileRecord.exports),
            classes: asRecordArray(fileRecord.classes).map((symbol) => ({
              name: asString(symbol.name),
              line: typeof symbol.line === 'number' ? symbol.line : undefined,
              code: asString(symbol.code),
            })),
            functions: asRecordArray(fileRecord.functions).map((symbol) => ({
              name: asString(symbol.name),
              line: typeof symbol.line === 'number' ? symbol.line : undefined,
              code: asString(symbol.code),
            })),
          },
        ];
      }),
  );
};

const normalizeProjects = (value: unknown): ProjectSummary[] => {
  return asRecordArray(value).map((project) => ({
    project_id: asString(project.project_id),
    project_name: asString(project.project_name),
    root_path: asString(project.root_path),
  })).filter((project) => Boolean(project.project_id));
};

const normalizeProjectContext = (value: unknown): ProjectContextData | null => {
  if (!isRecord(value)) return null;
  const packageScripts = isRecord(value.package_scripts)
    ? Object.fromEntries(Object.entries(value.package_scripts).map(([key, item]) => [key, asString(item)]))
    : {};
  const gitState = isRecord(value.git_state) ? value.git_state : {};
  const astIndex = isRecord(value.ast_index) ? value.ast_index : {};
  return {
    project_id: asString(value.project_id),
    root_path: asString(value.root_path),
    project_name: asString(value.project_name),
    python_executable: typeof value.python_executable === 'string' ? value.python_executable : null,
    runtime_source: asString(value.runtime_source, 'unavailable'),
    runtime_version: typeof value.runtime_version === 'string' ? value.runtime_version : null,
    stack: asStringArray(value.stack),
    frameworks: asStringArray(value.frameworks),
    package_managers: asStringArray(value.package_managers),
    entrypoints: asStringArray(value.entrypoints),
    source_roots: asStringArray(value.source_roots),
    package_scripts: packageScripts,
    suggested_commands: asRecordArray(value.suggested_commands).map((command) => ({
      kind: asString(command.kind),
      command: asString(command.command),
      source: asString(command.source),
    })),
    git_state: gitState,
    ast_index: astIndex,
    last_indexed_at: typeof value.last_indexed_at === 'string' ? value.last_indexed_at : null,
    diagnostics: asRecordArray(value.diagnostics).map((diagnostic) => (
      Object.fromEntries(Object.entries(diagnostic).map(([key, item]) => [key, asString(item)]))
    )),
  };
};

const normalizeReference = (value: Record<string, unknown>): ProjectReference => ({
  kind: asString(value.kind),
  file: asString(value.file),
  line: typeof value.line === 'number' ? value.line : 0,
  confirmed: asBoolean(value.confirmed),
  text: asString(value.text),
  symbol_kind: value.symbol_kind ? asString(value.symbol_kind) : undefined,
});

const normalizeReferences = (value: unknown): ProjectReferenceResult => {
  if (!isRecord(value)) return { symbol: '', definitions: [], references: [] };
  return {
    symbol: asString(value.symbol),
    definitions: asRecordArray(value.definitions).map(normalizeReference),
    references: asRecordArray(value.references).map(normalizeReference),
  };
};

const normalizeCodingSession = (value: unknown): CodingSessionData | null => {
  if (!isRecord(value)) return null;
  const rawPlan = isRecord(value.change_plan) ? value.change_plan : {};
  const plan: CodingChangePlan = {
    objective: asString(rawPlan.objective),
    affected_files: asStringArray(rawPlan.affected_files),
    affected_symbols: asStringArray(rawPlan.affected_symbols),
    intended_changes: asRecordArray(rawPlan.intended_changes).map((item) => ({
      file: asString(item.file),
      symbol: item.symbol ? asString(item.symbol) : null,
      change: asString(item.change),
    })),
    risks: asStringArray(rawPlan.risks),
    validations: asRecordArray(rawPlan.validations).map((item) => ({
      kind: asString(item.kind),
      command: asString(item.command),
      source: asString(item.source),
      required: asBoolean(item.required),
    })),
  };
  return {
    session_id: asString(value.session_id),
    project_id: asString(value.project_id),
    objective: asString(value.objective),
    project_context_snapshot: isRecord(value.project_context_snapshot) ? value.project_context_snapshot : {},
    affected_files: asStringArray(value.affected_files),
    proposed_changes: asRecordArray(value.proposed_changes).map((item) => ({
      file: asString(item.file),
      operation: asString(item.operation),
      symbol: item.symbol ? asString(item.symbol) : null,
      previous_excerpt: asString(item.previous_excerpt),
      proposed_excerpt: asString(item.proposed_excerpt),
      reason: asString(item.reason),
      unified_diff: asString(item.unified_diff),
      before_hash: item.before_hash ? asString(item.before_hash) : null,
      after_hash: asString(item.after_hash),
      existed: asBoolean(item.existed),
    })),
    applied_changes: asRecordArray(value.applied_changes),
    validation_results: asRecordArray(value.validation_results).map((item) => ({
      kind: asString(item.kind),
      command: asString(item.command),
      required: asBoolean(item.required),
      exit_code: typeof item.exit_code === 'number' ? item.exit_code : -1,
      stdout: asString(item.stdout),
      stderr: asString(item.stderr),
      duration_seconds: typeof item.duration_seconds === 'number' ? item.duration_seconds : 0,
    })),
    checkpoint: isRecord(value.checkpoint) ? value.checkpoint : {},
    status: asString(value.status),
    errors: asStringArray(value.errors),
    change_plan: plan,
    created_at: asString(value.created_at),
    updated_at: asString(value.updated_at),
  };
};

export const normalizePermissionRequest = (raw: unknown): PermissionRequestData => {
  const value = isRecord(raw) ? raw : {};
  return {
    request_id: asString(value.request_id),
    tool_name: asString(value.tool_name),
    requested_operation: asString(value.requested_operation),
    reason: asString(value.reason),
    risk_level: asString(value.risk_level, 'LOW_RISK_MUTATION') as PermissionRiskLevel,
    required_privileges: asString(value.required_privileges, 'Userland'),
    affected_resources: asStringArray(value.affected_resources),
    mission_id: value.mission_id ? asString(value.mission_id) : null,
    project_id: value.project_id ? asString(value.project_id) : null,
    execution_id: value.execution_id ? asString(value.execution_id) : null,
    agent_id: value.agent_id ? asString(value.agent_id) : null,
    tool_type: asString(value.tool_type, 'binary'),
    installation_required: asBoolean(value.installation_required),
    installer_source: value.installer_source ? asString(value.installer_source) : null,
    installer_version: value.installer_version ? asString(value.installer_version) : null,
    installer_checksum: value.installer_checksum ? asString(value.installer_checksum) : null,
    alternative_available: asBoolean(value.alternative_available),
    fallback_description: value.fallback_description ? asString(value.fallback_description) : null,
    created_at: asNumber(value.created_at, Date.now() / 1000),
    expires_at: asNumber(value.expires_at, Date.now() / 1000 + 300),
    status: asString(value.status, 'REQUESTED') as PermissionRequestStatus,
    policy_reason: value.policy_reason ? asString(value.policy_reason) : null,
    decision_evidence: isRecord(value.decision_evidence) ? value.decision_evidence : {},
    user_decision: value.user_decision ? asString(value.user_decision) : null,
    decided_at: typeof value.decided_at === 'number' ? value.decided_at : null,
    decided_by: value.decided_by ? asString(value.decided_by) : null,
    session_id: value.session_id ? asString(value.session_id) : null,
    rollback_available: asBoolean(value.rollback_available),
    rollback_plan: value.rollback_plan ? asString(value.rollback_plan) : null,
    capability_result: isRecord(value.capability_result) ? value.capability_result : null,
    execution_result: isRecord(value.execution_result) ? value.execution_result : null,
    classification: (value.classification ? asString(value.classification) : 'REQUIRED') as 'REQUIRED' | 'OPTIONAL' | 'ALTERNATIVE',
    required_for: value.required_for ? asString(value.required_for) : null,
    acceptance_criteria: Array.isArray(value.acceptance_criteria) ? value.acceptance_criteria.map(String) : [],
    fallback: value.fallback ? asString(value.fallback) : null,
    fallback_capability: value.fallback_capability ? asString(value.fallback_capability) : null,
    fallback_satisfies_acceptance_criteria: asBoolean(value.fallback_satisfies_acceptance_criteria),
    fallback_limitations: value.fallback_limitations ? asString(value.fallback_limitations) : null,
    components: Array.isArray(value.components) ? value.components.map(String) : [],
    approval_semantic: (value.approval_semantic ? asString(value.approval_semantic) : 'AUTHORIZE_USE') as 'AUTHORIZE_USE' | 'AUTHORIZE_INSTALLATION' | 'USE_LIMITED_FALLBACK' | 'CANCEL',
    capability_status: value.capability_status ? asString(value.capability_status) : null,
  };
};

const normalizeServerPayload = (type: string, raw: Record<string, unknown>): NormalizedServerMessage | null => {
  switch (type) {
    case 'system':
      return { type, content: asString(raw.content) };
    case 'chat': {
      const normalizedRagSources: VaultRagSource[] | undefined = Array.isArray(raw.rag_sources)
        ? raw.rag_sources
          .filter((item): item is Record<string, unknown> => isRecord(item) && Boolean(asString(item.rel_path)))
          .map((item) => ({
            note_title: asString(item.note_title, asString(item.rel_path)),
            rel_path: asString(item.rel_path),
            section_heading: item.section_heading ? asString(item.section_heading) : undefined,
            excerpt: asString(item.excerpt),
            score: asNumber(item.score, 0),
            match_kind: asString(item.match_kind, 'hybrid'),
            source_origin: asString(item.source_origin, 'vault_associado'),
            tags: Array.isArray(item.tags) ? item.tags.map((t) => asString(t)).filter(Boolean) : undefined,
            line_start: typeof item.line_start === 'number' ? item.line_start : undefined,
            line_end: typeof item.line_end === 'number' ? item.line_end : undefined,
          }))
        : undefined;
      const normalizedWebSources: WebSourceCitation[] | undefined = Array.isArray(raw.web_sources)
        ? raw.web_sources
          .filter((item): item is Record<string, unknown> => isRecord(item) && Boolean(asString(item.url)))
          .map((item) => ({
            title: asString(item.title, asString(item.url)),
            url: asString(item.url),
            domain: asString(item.domain),
            excerpt: asString(item.excerpt),
            published_at: item.published_at ? asString(item.published_at) : null,
            provider: asString(item.provider, 'web'),
            fetched: asBoolean(item.fetched),
          }))
        : undefined;
      return {
        type,
        sender: asString(raw.sender, 'SISTEMA'),
        role: asString(raw.role, 'System'),
        content: asString(raw.content),
        audio: raw.audio ? asString(raw.audio) : undefined,
        study_card: isRecord(raw.study_card) ? (raw.study_card as unknown as StudyChatCard) : undefined,
        rag_sources: normalizedRagSources && normalizedRagSources.length > 0 ? normalizedRagSources : undefined,
        web_sources: normalizedWebSources && normalizedWebSources.length > 0 ? normalizedWebSources : undefined,
      };
    }
    case 'web_research_status': {
      const rawPages = Array.isArray(raw.pages_consulted) ? raw.pages_consulted : [];
      const pages: WebPageConsultedItem[] = rawPages
        .filter((p): p is Record<string, unknown> => isRecord(p))
        .map((p) => ({
          url: asString(p.url),
          domain: asString(p.domain),
          title: asString(p.title, asString(p.url)),
          status: asString(p.status, 'fetching'),
          published_at: p.published_at ? asString(p.published_at) : null,
          error: p.error ? asString(p.error) : null,
        }));
      return {
        type: 'web_research_status',
        operation_id: asString(raw.operation_id),
        status: asString(raw.status, 'SEARCHING'),
        stage: asString(raw.stage, asString(raw.status, 'SEARCHING')),
        query: raw.query ? asString(raw.query) : undefined,
        message: raw.message ? asString(raw.message) : undefined,
        pages_consulted: pages,
        sources_count: asNumber(raw.sources_count, 0),
        error: raw.error ? asString(raw.error) : null,
        correlation_id: raw.correlation_id ? asString(raw.correlation_id) : undefined,
        updated_at: raw.updated_at ? asString(raw.updated_at) : undefined,
      };
    }
    case 'web_search_result': {
      const rawHits = Array.isArray(raw.hits) ? raw.hits : [];
      const hits: WebSourceCitation[] = rawHits
        .filter((item): item is Record<string, unknown> => isRecord(item) && Boolean(asString(item.url)))
        .map((item) => ({
          title: asString(item.title, asString(item.url)),
          url: asString(item.url),
          domain: asString(item.domain),
          excerpt: asString(item.excerpt),
          published_at: item.published_at ? asString(item.published_at) : null,
          provider: asString(item.provider, 'web'),
          fetched: asBoolean(item.fetched),
        }));
      return {
        type: 'web_search_result',
        operation_id: asString(raw.operation_id),
        query: asString(raw.query),
        hits,
        cancelled: typeof raw.cancelled === 'boolean' ? raw.cancelled : undefined,
        error: raw.error ? asString(raw.error) : undefined,
      };
    }
    case 'web_fetch_page_result': {
      const p = isRecord(raw.page) ? raw.page : null;
      return {
        type: 'web_fetch_page_result',
        ok: asBoolean(raw.ok),
        url: raw.url ? asString(raw.url) : undefined,
        error: raw.error ? asString(raw.error) : undefined,
        page: p
          ? {
            title: asString(p.title),
            url: asString(p.url),
            domain: asString(p.domain),
            published_at: p.published_at ? asString(p.published_at) : null,
            excerpt: asString(p.excerpt),
            content_text: asString(p.content_text),
            injection_filtered: typeof p.injection_filtered === 'boolean' ? p.injection_filtered : undefined,
          }
          : undefined,
      };
    }
    case 'state':
      return { type, value: asString(raw.value, 'idle') };
    case 'voice_status':
      return {
        type,
        status: asString(raw.status, 'offline'),
        engine: raw.engine !== undefined && raw.engine !== null ? asString(raw.engine) : undefined,
        text: raw.text !== undefined && raw.text !== null ? asString(raw.text) : undefined,
        mode: raw.mode !== undefined && raw.mode !== null ? asString(raw.mode) : undefined,
        language: raw.language !== undefined && raw.language !== null ? asString(raw.language) : undefined,
        detected_language:
          raw.detected_language !== undefined && raw.detected_language !== null
            ? asString(raw.detected_language)
            : undefined,
        model: raw.model !== undefined && raw.model !== null ? asString(raw.model) : undefined,
        vad_backend:
          raw.vad_backend !== undefined && raw.vad_backend !== null ? asString(raw.vad_backend) : undefined,
        capture_backend:
          raw.capture_backend !== undefined && raw.capture_backend !== null
            ? asString(raw.capture_backend)
            : undefined,
        tts_available: typeof raw.tts_available === 'boolean' ? raw.tts_available : undefined,
        tts_backend:
          raw.tts_backend !== undefined && raw.tts_backend !== null ? asString(raw.tts_backend) : undefined,
        device_name:
          raw.device_name !== undefined && raw.device_name !== null ? asString(raw.device_name) : undefined,
        level: typeof raw.level === 'number' ? raw.level : undefined,
        error_code:
          raw.error_code !== undefined && raw.error_code !== null ? asString(raw.error_code) : undefined,
        error: raw.error !== undefined && raw.error !== null ? asString(raw.error) : undefined,
        auto_send: typeof raw.auto_send === 'boolean' ? raw.auto_send : undefined,
        hands_free: typeof raw.hands_free === 'boolean' ? raw.hands_free : undefined,
        speaking: typeof raw.speaking === 'boolean' ? raw.speaking : undefined,
        interrupted: typeof raw.interrupted === 'boolean' ? raw.interrupted : undefined,
        session_resumable:
          typeof raw.session_resumable === 'boolean' ? raw.session_resumable : undefined,
      };
    case 'file':
      return { type, filename: asString(raw.filename), content: asString(raw.content) };
    case 'kanban':
      return { type, card_id: asString(raw.card_id), status: asString(raw.status, 'backlog') };
    case 'template_changed':
      return {
        type,
        template_name: asString(raw.template_name),
        name: asString(raw.name),
        description: asString(raw.description),
        agents: normalizeAgents(raw.agents),
        tasks: normalizeTasks(raw.tasks),
        suggestions: normalizeSuggestions(raw.suggestions),
      };
    case 'arena_update':
      return {
        type,
        model_id: asString(raw.model_id, 'gemini') as keyof ArenaState,
        status: asString(raw.status),
        content: asString(raw.content),
        time: typeof raw.time === 'number' || typeof raw.time === 'string' ? raw.time : '-',
        tokens: typeof raw.tokens === 'number' || typeof raw.tokens === 'string' ? raw.tokens : '-',
      };
    case 'project_output':
      return {
        type,
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        content: asString(raw.content),
      };
    case 'project_status':
      return {
        type,
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        running: asBoolean(raw.running),
        preview_url: raw.preview_url ? asString(raw.preview_url) : undefined,
      };
    case 'complete':
      return { type, result: raw.result ? asString(raw.result) : undefined };
    case 'notes_list':
      return {
        type,
        notes: asStringArray(raw.notes),
        vault_state:
          raw.vault_state === 'unconfigured' ||
            raw.vault_state === 'connected' ||
            raw.vault_state === 'error'
            ? raw.vault_state
            : undefined,
      };
    case 'obsidian_rag_status_result': {
      const s = isRecord(raw.status) ? raw.status : {};
      const stateVal = s.vault_state;
      const idxVal = s.index_status;
      return {
        type: 'obsidian_rag_status_result',
        status: {
          vault_state:
            stateVal === 'connected' || stateVal === 'error' ? stateVal : 'unconfigured',
          vault_name: s.vault_name ? asString(s.vault_name) : null,
          display_location: s.display_location ? asString(s.display_location) : null,
          vault_key: s.vault_key ? asString(s.vault_key) : null,
          index_status:
            idxVal === 'indexed' ||
              idxVal === 'stale' ||
              idxVal === 'not_indexed' ||
              idxVal === 'error' ||
              idxVal === 'cancelled'
              ? idxVal
              : 'unconfigured',
          indexed_notes: asNumber(s.indexed_notes, 0),
          total_vault_notes: asNumber(s.total_vault_notes, 0),
          indexed_chunks: asNumber(s.indexed_chunks, 0),
          embedding_mode: asString(s.embedding_mode, 'local_ngram_v1'),
          embedding_model: s.embedding_model ? asString(s.embedding_model) : null,
          last_sync_ts: typeof s.last_sync_ts === 'number' ? s.last_sync_ts : null,
          last_duration_ms: typeof s.last_duration_ms === 'number' ? s.last_duration_ms : null,
          needs_reindex: asBoolean(s.needs_reindex),
          read_only: s.read_only !== false,
          error_message: s.error_message ? asString(s.error_message) : null,
        },
        sync_summary: isRecord(raw.sync_summary)
          ? {
            ok: asBoolean(raw.sync_summary.ok),
            cancelled: asBoolean(raw.sync_summary.cancelled),
            added: asNumber(raw.sync_summary.added, 0),
            updated: asNumber(raw.sync_summary.updated, 0),
            unchanged: asNumber(raw.sync_summary.unchanged, 0),
            deleted: asNumber(raw.sync_summary.deleted, 0),
            skipped_invalid: asNumber(raw.sync_summary.skipped_invalid, 0),
            duration_ms: asNumber(raw.sync_summary.duration_ms, 0),
          }
          : undefined,
        cancel_requested: typeof raw.cancel_requested === 'boolean' ? raw.cancel_requested : undefined,
        error: raw.error ? asString(raw.error) : undefined,
      };
    }
    case 'obsidian_rag_search_result': {
      const s = isRecord(raw.status) ? raw.status : {};
      const hits: VaultRagSource[] = Array.isArray(raw.hits)
        ? raw.hits
          .filter((item): item is Record<string, unknown> => isRecord(item) && Boolean(asString(item.rel_path)))
          .map((item) => ({
            note_title: asString(item.note_title, asString(item.rel_path)),
            rel_path: asString(item.rel_path),
            section_heading: item.section_heading ? asString(item.section_heading) : undefined,
            excerpt: asString(item.excerpt),
            score: asNumber(item.score, 0),
            match_kind: asString(item.match_kind, 'hybrid'),
            source_origin: asString(item.source_origin, 'vault_associado'),
            tags: Array.isArray(item.tags) ? item.tags.map((t) => asString(t)).filter(Boolean) : undefined,
            line_start: typeof item.line_start === 'number' ? item.line_start : undefined,
            line_end: typeof item.line_end === 'number' ? item.line_end : undefined,
          }))
        : [];
      const stateVal = s.vault_state;
      const idxVal = s.index_status;
      return {
        type: 'obsidian_rag_search_result',
        query: asString(raw.query),
        hits,
        status: {
          vault_state:
            stateVal === 'connected' || stateVal === 'error' ? stateVal : 'unconfigured',
          vault_name: s.vault_name ? asString(s.vault_name) : null,
          display_location: s.display_location ? asString(s.display_location) : null,
          vault_key: s.vault_key ? asString(s.vault_key) : null,
          index_status:
            idxVal === 'indexed' ||
              idxVal === 'stale' ||
              idxVal === 'not_indexed' ||
              idxVal === 'error' ||
              idxVal === 'cancelled'
              ? idxVal
              : 'unconfigured',
          indexed_notes: asNumber(s.indexed_notes, 0),
          total_vault_notes: asNumber(s.total_vault_notes, 0),
          indexed_chunks: asNumber(s.indexed_chunks, 0),
          embedding_mode: asString(s.embedding_mode, 'local_ngram_v1'),
          embedding_model: s.embedding_model ? asString(s.embedding_model) : null,
          last_sync_ts: typeof s.last_sync_ts === 'number' ? s.last_sync_ts : null,
          last_duration_ms: typeof s.last_duration_ms === 'number' ? s.last_duration_ms : null,
          needs_reindex: asBoolean(s.needs_reindex),
          read_only: s.read_only !== false,
          error_message: s.error_message ? asString(s.error_message) : null,
        },
        latency_ms: asNumber(raw.latency_ms, 0),
      };
    }
    case 'obsidian_vault_status': {
      const rawStatus = isRecord(raw.status) ? raw.status : {};
      const rawState = asString(rawStatus.state, 'unconfigured');
      const state: ObsidianVaultConnectionState =
        rawState === 'connected' || rawState === 'error' ? rawState : 'unconfigured';
      const notes = asStringArray(raw.notes);
      return {
        type: 'obsidian_vault_status',
        notes,
        status: {
          state,
          configured: asBoolean(rawStatus.configured, state !== 'unconfigured'),
          source: asString(rawStatus.source, 'none'),
          vault_name: typeof rawStatus.vault_name === 'string' ? rawStatus.vault_name : null,
          display_location:
            typeof rawStatus.display_location === 'string' ? rawStatus.display_location : null,
          notes_count: asNumber(rawStatus.notes_count, notes.length),
          error_code: typeof rawStatus.error_code === 'string' ? rawStatus.error_code : null,
          error_message:
            typeof rawStatus.error_message === 'string' ? rawStatus.error_message : null,
        },
      };
    }
    case 'note_content':
      return { type, filename: asString(raw.filename), content: asString(raw.content) };
    case 'note_saved':
      return { type, filename: asString(raw.filename), result: asString(raw.result) };
    case 'rules_list':
    case 'rules_updated':
      return { type, rules: normalizeRules(raw.rules) };
    case 'architecture_list':
    case 'architecture_updated':
      return { type, architecture: normalizeArchitecture(raw.architecture) };
    case 'decisions_list':
    case 'decisions_updated':
      return { type, decisions: normalizeDecisions(raw.decisions) };
    case 'planner_state':
      return { type, data: normalizePlanner(raw.data) };
    case 'mission_list':
      return { type, project_id: asString(raw.project_id), missions: asRecordArray(raw.missions).map(normalizeMission) };
    case 'mission_snapshot':
      return { type, data: normalizeMissionSnapshot(raw.data) };
    case 'mission_event':
      return {
        type: 'mission_event',
        event: isRecord(raw.event)
          ? {
            event_id: asString(raw.event.event_id),
            event_type: asString(raw.event.event_type),
            mission_id: asString(raw.event.mission_id),
            project_id: asString(raw.event.project_id),
            execution_id: asString(raw.event.execution_id),
            sequence: asNumber(raw.event.sequence),
            timestamp: asNumber(raw.event.timestamp),
            payload: isRecord(raw.event.payload) ? (raw.event.payload as Record<string, unknown>) : {},
          }
          : {
            event_id: '',
            event_type: '',
            mission_id: '',
            project_id: '',
            execution_id: '',
            sequence: 0,
            timestamp: Date.now(),
            payload: {},
          },
      };
    case 'mission_deleted':
      return {
        type: 'mission_deleted',
        mission_id: asString(raw.mission_id),
        project_id: asString(raw.project_id),
      };
    case 'ast_state':
      return {
        type,
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        data: normalizeAst(raw.data),
      };
    case 'architecture_snapshot':
      return {
        type: 'architecture_snapshot',
        project_id: asString(raw.project_id),
        data: isRecord(raw.data) ? (raw.data as unknown as ArchitectureSnapshot) : null,
      };
    case 'projects_list':
      return { type, projects: normalizeProjects(raw.projects) };
    case 'project_context':
      return {
        type,
        context: normalizeProjectContext(raw.context),
        files: isRecord(raw.files) ? Object.fromEntries(Object.entries(raw.files).map(([key, value]) => [key, asString(value)])) : {},
        file_hashes: isRecord(raw.file_hashes) ? Object.fromEntries(Object.entries(raw.file_hashes).map(([key, value]) => [key, asString(value)])) : {},
        symbols: normalizeAst(raw.symbols) ?? {},
        architecture_snapshot: isRecord(raw.architecture_snapshot) ? (raw.architecture_snapshot as unknown as ArchitectureSnapshot) : undefined,
      };
    case 'project_file_save_result':
      return {
        type,
        ok: asBoolean(raw.ok),
        project_id: asString(raw.project_id),
        filename: asString(raw.filename),
        sha256: asString(raw.sha256),
        size_bytes: asNumber(raw.size_bytes),
        error: asString(raw.error),
      };
    case 'project_references':
      return {
        type,
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        data: normalizeReferences(raw.data),
      };
    case 'semantic_results':
      return {
        type,
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        query: asString(raw.query),
        content: asString(raw.content),
      };
    case 'coding_session':
      return { type, data: normalizeCodingSession(raw.data) };
    case 'lecture_lesson_generated':
      return {
        type,
        lesson: (raw.lesson as LectureLessonData) || {
          topic: '',
          subject: '',
          professor: '',
          date: '',
          markdown_path: '',
          markdown_content: '',
          summary: '',
          cue_column: [],
          quiz: [],
          transfer_question: { id: '', scenario: '', expected_concept: '' },
        },
      };
    case 'lecture_quiz_evaluated':
      return {
        type,
        topic: asString(raw.topic),
        score: asNumber(raw.score, 100),
        total_questions: asNumber(raw.total_questions, 3),
        correct_answers: asNumber(raw.correct_answers, 3),
        feedback: asString(raw.feedback),
        transfer_passed: asBoolean(raw.transfer_passed),
        transfer_feedback: asString(raw.transfer_feedback),
        student_mastery: asNumber(raw.student_mastery, 0.95),
        next_review_days: asNumber(raw.next_review_days, 3),
        next_review_timestamp: asNumber(raw.next_review_timestamp, 0),
      };
    case 'lecture_history_response':
      return {
        type,
        history: asRecordArray(raw.history).map((h) => ({
          title: asString(h.title),
          subject: asString(h.subject),
          date: asString(h.date),
          markdown_path: h.markdown_path ? asString(h.markdown_path) : undefined,
          status: asString(h.status, 'COMPLETED'),
        })),
      };
    case 'lecture_status_response':
      return {
        type,
        is_recording: asBoolean(raw.is_recording),
        session: isRecord(raw.session) ? raw.session : undefined,
      };
    case 'lecture_recording_started':
      return {
        type,
        session: isRecord(raw.session) ? raw.session : {},
      };
    case 'lecture_synthesis_completed':
      return {
        type,
        session: isRecord(raw.session) ? raw.session : {},
        markdown_path: asString(raw.markdown_path),
      };
    case 'sentinel_status':
      return {
        type,
        data: isRecord(raw.data)
          ? {
            schema_version: asNumber((raw.data as Record<string, unknown>).schema_version, 1),
            status: asString((raw.data as Record<string, unknown>).status, 'STOPPED') as 'RUNNING' | 'PAUSED' | 'STOPPED',
            lifecycle_state: asString((raw.data as Record<string, unknown>).lifecycle_state, 'STOPPED') as 'STARTING' | 'BASELINE_RUNNING' | 'READY' | 'DEGRADED' | 'FAILED' | 'PAUSED' | 'STOPPED',
            posture: asString((raw.data as Record<string, unknown>).posture, 'UNKNOWN') as 'GOOD' | 'MONITORING' | 'ATTENTION' | 'HIGH_RISK' | 'DEGRADED' | 'UNKNOWN',
            is_baseline_ready: asBoolean((raw.data as Record<string, unknown>).is_baseline_ready),
            degraded_reason: typeof (raw.data as Record<string, unknown>).degraded_reason === 'string' ? (raw.data as Record<string, unknown>).degraded_reason as string : null,
            degraded_collectors: asStringArray((raw.data as Record<string, unknown>).degraded_collectors),
            baseline_duration_seconds: asNumber((raw.data as Record<string, unknown>).baseline_duration_seconds, 0),
            is_auditing_now: asBoolean((raw.data as Record<string, unknown>).is_auditing_now),
            scan_interval_seconds: asNumber((raw.data as Record<string, unknown>).scan_interval_seconds, 60),
            total_scans: asNumber((raw.data as Record<string, unknown>).total_scans, 0),
            last_scan_time: asNumber((raw.data as Record<string, unknown>).last_scan_time, 0),
            last_scan_duration_seconds: asNumber((raw.data as Record<string, unknown>).last_scan_duration_seconds, 0),
            next_scan_in_seconds: asNumber((raw.data as Record<string, unknown>).next_scan_in_seconds, 0),
            active_baseline_id: typeof (raw.data as Record<string, unknown>).active_baseline_id === 'string' ? (raw.data as Record<string, unknown>).active_baseline_id as string : null,
            open_events_count: asNumber((raw.data as Record<string, unknown>).open_events_count, 0),
            high_risk_events_count: asNumber((raw.data as Record<string, unknown>).high_risk_events_count, 0),
            cpu_percent: asNumber((raw.data as Record<string, unknown>).cpu_percent, 0),
            memory_mb: asNumber((raw.data as Record<string, unknown>).memory_mb, 0),
          }
          : {
            schema_version: 1,
            status: 'STOPPED',
            lifecycle_state: 'STOPPED',
            posture: 'UNKNOWN',
            is_baseline_ready: false,
            degraded_reason: null,
            degraded_collectors: [],
            baseline_duration_seconds: 0,
            is_auditing_now: false,
            scan_interval_seconds: 60,
            total_scans: 0,
            last_scan_time: 0,
            last_scan_duration_seconds: 0,
            next_scan_in_seconds: 0,
            active_baseline_id: null,
            open_events_count: 0,
            high_risk_events_count: 0,
            cpu_percent: 0,
            memory_mb: 0,
          },
      };
    case 'sentinel_audit_completed':
      return { type, data: isRecord(raw.data) ? (raw.data as Record<string, unknown>) : {} };
    case 'sentinel_event': {
      const ev = isRecord(raw.event) ? (raw.event as Record<string, unknown>) : {};
      return {
        type,
        event: {
          event_id: asString(ev.event_id),
          fingerprint: asString(ev.fingerprint),
          timestamp: asNumber(ev.timestamp),
          first_seen: asNumber(ev.first_seen),
          last_seen: asNumber(ev.last_seen),
          occurrence_count: asNumber(ev.occurrence_count, 1),
          category: asString(ev.category),
          severity: asString(ev.severity, 'UNKNOWN') as 'BENIGN' | 'SUSPICIOUS' | 'HIGH_RISK' | 'CONFIRMED_MALICIOUS' | 'UNKNOWN',
          confidence: asNumber(ev.confidence, 1.0),
          evidence_ids: asStringArray(ev.evidence_ids),
          rationale: asString(ev.rationale),
          recommended_action: asString(ev.recommended_action),
          affected_process: isRecord(ev.affected_process) ? (ev.affected_process as Record<string, unknown>) : null,
          affected_network_endpoint: isRecord(ev.affected_network_endpoint) ? (ev.affected_network_endpoint as Record<string, unknown>) : null,
          status: asString(ev.status, 'OPEN'),
          is_known_good: asBoolean(ev.is_known_good),
          observation_timeline: asRecordArray(ev.observation_timeline).map((ot) => ({
            timestamp: asNumber(ot.timestamp),
            note: asString(ot.note),
          })),
        },
      };
    }
    case 'sentinel_baseline':
      return { type, data: isRecord(raw.data) ? (raw.data as Record<string, unknown>) : null };
    case 'sentinel_known_good_updated':
      return { type, item_key: asString(raw.item_key), status: asString(raw.status) };
    case 'sentinel_action_proposed': {
      const act = isRecord(raw.action) ? (raw.action as Record<string, unknown>) : {};
      return { type, action: normalizeSentinelAction(act) };
    }
    case 'sentinel_action_result':
      return {
        type,
        action_id: asString(raw.action_id),
        success: asBoolean(raw.success),
        action: isRecord(raw.action) ? normalizeSentinelAction(raw.action as Record<string, unknown>) : null,
        message: asString(raw.message),
      };
    case 'sentinel_actions_list':
      return {
        type,
        data: asRecordArray(raw.data).map(normalizeSentinelAction),
      };
    case 'action_confirm_request': {
      const reqId = asString(raw.request_id).trim();
      const toolName = asString(raw.tool_name).trim();
      if (!reqId || !toolName) {
        return null;
      }
      return {
        type,
        request_id: reqId,
        tool_name: toolName,
        reason: asString(raw.reason),
        risk_level: asString(raw.risk_level, 'LOW_RISK_MUTATION') as PermissionRiskLevel,
        required_privileges: asString(raw.required_privileges),
        affected_resources: asStringArray(raw.affected_resources),
        installation_required: asBoolean(raw.installation_required),
        fallback: raw.fallback ? asString(raw.fallback) : null,
        expiry: asNumber(raw.expiry, Date.now() / 1000 + 300),
        reversible: asBoolean(raw.reversible),
        rollback: raw.rollback ? asString(raw.rollback) : null,
      };
    }
    case 'permission_request_created': {
      if (!isRecord(raw.request)) {
        return null;
      }
      const req = normalizePermissionRequest(raw.request);
      if (!req.request_id.trim() || !req.tool_name.trim()) {
        return null;
      }
      return {
        type,
        request: req,
      };
    }
    case 'action_status': {
      const parsed = normalizeActionStatusData(raw);
      if (!parsed) {
        return null;
      }
      return {
        type: 'action_status',
        ...parsed,
      };
    }
    case 'action_operations_list': {
      if (!Array.isArray(raw.operations)) {
        return null;
      }
      const operations = raw.operations
        .map(normalizeActionStatusData)
        .filter((item): item is ActionStatusData => item !== null);
      return {
        type: 'action_operations_list',
        operations,
      };
    }
    case 'action_cancel_result':
      return {
        type: 'action_cancel_result',
        success: asBoolean(raw.success, false),
        operation_id: raw.operation_id ? asString(raw.operation_id) : undefined,
        operation: raw.operation ? normalizeActionStatusData(raw.operation) ?? undefined : undefined,
        error: raw.error ? asString(raw.error) : undefined,
      };
    case 'orchestration_status': {
      if (!isRecord(raw.run) || !asString(raw.run.run_id || raw.run_id).trim()) {
        return null;
      }
      const runRaw = raw.run;
      const runId = asString(runRaw.run_id || raw.run_id).trim();
      const status = asString(runRaw.status || raw.status, 'RUNNING');
      return {
        type: 'orchestration_status',
        run_id: runId,
        operation_id: runRaw.operation_id
          ? asString(runRaw.operation_id)
          : (raw.operation_id ? asString(raw.operation_id) : undefined),
        status,
        progress_percentage: asNumber(runRaw.progress_percentage ?? raw.progress_percentage, 0),
        run: {
          run_id: runId,
          operation_id: runRaw.operation_id ? asString(runRaw.operation_id) : null,
          plan: isRecord(runRaw.plan) ? (runRaw.plan as OrchestrationRunData['plan']) : undefined,
          status,
          progress_percentage: asNumber(runRaw.progress_percentage, 0),
          proposer: runRaw.proposer ? asString(runRaw.proposer) : undefined,
          caller_role: runRaw.caller_role ? asString(runRaw.caller_role) : undefined,
          steps: Array.isArray(runRaw.steps)
            ? (runRaw.steps.filter(isRecord) as unknown as OrchestrationStepData[])
            : [],
          checkpoints: asRecordArray(runRaw.checkpoints),
          recovery_events: asRecordArray(runRaw.recovery_events),
          environment_snapshot: isRecord(runRaw.environment_snapshot)
            ? (runRaw.environment_snapshot as unknown as ComputerEnvironmentContextData)
            : null,
          created_at: runRaw.created_at ? asString(runRaw.created_at) : undefined,
          updated_at: runRaw.updated_at ? asString(runRaw.updated_at) : undefined,
          error: runRaw.error ? asString(runRaw.error) : null,
        },
        timestamp: raw.timestamp ? asString(raw.timestamp) : undefined,
      };
    }
    case 'computer_context_updated': {
      if (!isRecord(raw.context)) {
        return null;
      }
      const ctx = raw.context as unknown as ComputerEnvironmentContextData;
      if (!isRecord(ctx.observed_state) || !isRecord(ctx.inferred_state) || !isRecord(ctx.expected_state)) {
        return null;
      }
      return {
        type: 'computer_context_updated',
        context: ctx,
        timestamp: raw.timestamp ? asString(raw.timestamp) : undefined,
      };
    }
    case 'orchestration_status': {
      const runObj = isRecord(raw.run) ? (raw.run as unknown as OrchestrationRunData) : null;
      const runId = asString(raw.run_id || runObj?.run_id);
      if (!runObj || !runId) {
        return null;
      }
      return {
        type: 'orchestration_status',
        run_id: runId,
        operation_id: typeof raw.operation_id === 'string' ? raw.operation_id : runObj.operation_id ?? null,
        status: asString(raw.status || runObj.status || 'UNKNOWN'),
        progress_percentage: asNumber(raw.progress_percentage ?? runObj.progress_percentage, 0),
        run: runObj,
        timestamp: raw.timestamp ? asString(raw.timestamp) : undefined,
      };
    }
    case 'computer_context_updated': {
      const ctxObj = isRecord(raw.context) ? (raw.context as unknown as ComputerEnvironmentContextData) : null;
      if (!ctxObj || !isRecord(ctxObj.observed_state) || !isRecord(ctxObj.inferred_state) || !isRecord(ctxObj.expected_state)) {
        return null;
      }
      return {
        type: 'computer_context_updated',
        context: ctxObj,
        timestamp: raw.timestamp ? asString(raw.timestamp) : undefined,
      };
    }
    case 'permission_request_approved':
      return {
        type,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
        request: raw.request ? normalizePermissionRequest(raw.request) : undefined,
        success: asBoolean(raw.success, true),
        error: raw.error ? asString(raw.error) : undefined,
      };
    case 'permission_request_denied':
      return {
        type,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
        request: raw.request ? normalizePermissionRequest(raw.request) : undefined,
        success: asBoolean(raw.success, true),
        reason: raw.reason ? asString(raw.reason) : undefined,
        fallback_available: asBoolean(raw.fallback_available),
        fallback_description: raw.fallback_description ? asString(raw.fallback_description) : null,
      };
    case 'permission_request_expired':
      return {
        type,
        request_id: asString(raw.request_id),
      };
    case 'permission_capability_result':
      return {
        type,
        request_id: asString(raw.request_id),
        mission_id: raw.mission_id ? asString(raw.mission_id) : undefined,
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        execution_id: raw.execution_id ? asString(raw.execution_id) : undefined,
        status: asString(raw.status, 'AVAILABLE') as PermissionRequestStatus,
        capability: isRecord(raw.capability) ? raw.capability : {},
      };
    case 'permission_execution_result':
      return {
        type,
        request_id: asString(raw.request_id),
        mission_id: raw.mission_id ? asString(raw.mission_id) : undefined,
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        execution_id: raw.execution_id ? asString(raw.execution_id) : undefined,
        status: asString(raw.status),
        result: isRecord(raw.result) ? raw.result : undefined,
        error: raw.error ? asString(raw.error) : undefined,
        rollback: isRecord(raw.rollback) ? raw.rollback : undefined,
      };
    case 'permission_pending_list':
      return {
        type,
        data: asRecordArray(raw.data).map(normalizePermissionRequest),
      };
    case 'mission_subdag_history':
      return {
        type,
        mission_id: asString(raw.mission_id),
        history: asRecordArray(raw.history).map((item) => ({
          proposal_id: asString(item.proposal_id),
          mission_id: asString(item.mission_id),
          parent_task_id: asString(item.parent_task_id),
          subdag_id: asString(item.subdag_id),
          graph_version_before: asNumber(item.graph_version_before, 1),
          graph_version_after: asNumber(item.graph_version_after, 2),
          trigger: asString(item.trigger),
          reason: asString(item.reason),
          tasks_added: Array.isArray(item.tasks_added) ? item.tasks_added.map((t) => asString(t)) : [],
          edges_added: Array.isArray(item.edges_added) ? (item.edges_added as Array<[string, string]>) : [],
          validation_result: isRecord(item.validation_result) ? item.validation_result : {},
          timestamp: asString(item.timestamp),
        })),
      };
    case 'mission_subdag_proposal_result':
      return {
        type,
        proposal_id: asString(raw.proposal_id),
        success: asBoolean(raw.success),
        message: asString(raw.message),
        record: isRecord(raw.record) ? (raw.record as unknown as ExpansionRecord) : null,
      };
    case 'mission_adaptation_history':
      return {
        type,
        mission_id: asString(raw.mission_id),
        history: asRecordArray(raw.history).map((item) => ({
          adaptation_id: asString(item.adaptation_id),
          proposal_id: asString(item.proposal_id),
          mission_id: asString(item.mission_id),
          graph_version_before: asNumber(item.graph_version_before, 1),
          graph_version_after: asNumber(item.graph_version_after, 2),
          decision: asString(item.decision),
          trigger: asString(item.trigger),
          reason: asString(item.reason),
          tasks_added: Array.isArray(item.tasks_added) ? item.tasks_added.map(String) : [],
          tasks_removed: Array.isArray(item.tasks_removed) ? item.tasks_removed.map(String) : [],
          tasks_modified: Array.isArray(item.tasks_modified) ? item.tasks_modified.map(String) : [],
          tasks_preserved: Array.isArray(item.tasks_preserved) ? item.tasks_preserved.map(String) : [],
          edges_added: Array.isArray(item.edges_added) ? (item.edges_added as string[][]) : [],
          edges_removed: Array.isArray(item.edges_removed) ? (item.edges_removed as string[][]) : [],
          evidence_ids: Array.isArray(item.evidence_ids) ? item.evidence_ids.map(String) : [],
          timestamp: asString(item.timestamp),
          strategy_fingerprint: asString(item.strategy_fingerprint),
        })),
      };
    case 'mission_adaptation_proposal_result':
      return {
        type,
        mission_id: asString(raw.mission_id),
        proposal_id: asString(raw.proposal_id),
        success: asBoolean(raw.success),
        message: asString(raw.message),
        record: isRecord(raw.record) ? (raw.record as unknown as AdaptationRecordData) : null,
      };
    case 'mission_plan_evaluation_result':
      return {
        type,
        mission_id: asString(raw.mission_id),
        result: isRecord(raw.result) ? (raw.result as unknown as MissionPlanEvaluationResultMessage['result']) : {
          decision: 'KEEP_PLAN',
          reason: '',
          trigger: 'RUNTIME_FAILURE',
          observations: [],
          affected_tasks: [],
          metrics: {},
        },
      };
    case 'mission_control_state':
      return {
        type,
        state: (isRecord(raw.state) ? raw.state : raw) as unknown as MissionControlStateData,
      };
    case 'mission_control_command_result':
      return {
        type,
        result: (isRecord(raw.result) ? raw.result : raw) as unknown as MissionControlCommandResultData,
      };
    case 'mission_intent_preview_result':
      return {
        type,
        project_id: typeof raw.project_id === 'string' ? raw.project_id : undefined,
        mission_id: asString(raw.mission_id),
        resolved: Boolean(raw.resolved),
        status: asString(raw.status),
        reason: asString(raw.reason),
        confidence: typeof raw.confidence === 'number' ? raw.confidence : 1.0,
        data: isRecord(raw.data) ? raw.data : {},
        conflicts: Array.isArray(raw.conflicts) ? (raw.conflicts as Array<Record<string, unknown>>) : [],
        impact: isRecord(raw.impact) ? (raw.impact as Record<string, unknown>) : {},
        clarification_prompt: raw.clarification_prompt ? asString(raw.clarification_prompt) : null,
      } as MissionIntentPreviewResultMessage;
    case 'mission_intent_result':
      return {
        type,
        project_id: typeof raw.project_id === 'string' ? raw.project_id : undefined,
        command_id: asString(raw.command_id),
        mission_id: asString(raw.mission_id),
        status: asString(raw.status),
        reason: asString(raw.reason),
        mission_version: typeof raw.mission_version === 'number' ? raw.mission_version : undefined,
        intent_version: typeof raw.intent_version === 'number' ? raw.intent_version : undefined,
        plan_version: typeof raw.plan_version === 'number' ? raw.plan_version : undefined,
        data: isRecord(raw.data) ? (raw.data as unknown as MissionControlStateData) : undefined,
        details: isRecord(raw.details) ? (raw.details as Record<string, unknown>) : {},
      } as MissionIntentResultMessage;
    case 'ui':
    case 'ui_action':
      return { type, action: asString(raw.action) };
    case 'ui_theme':
      return { type, theme: asString(raw.theme) };
    case 'study_documents_list':
      return {
        type: 'study_documents_list',
        documents: Array.isArray(raw.documents) ? (raw.documents as any[]) : [],
        event: raw.event ? asString(raw.event) : undefined,
      };
    case 'study_document_ready':
      return {
        type: 'study_document_ready',
        document: raw.document,
        event: raw.event ? asString(raw.event) : undefined,
      };
    case 'study_document_uploaded':
      return {
        type: 'study_document_uploaded',
        document: raw.document,
        event: raw.event ? asString(raw.event) : undefined,
      };
    case 'study_document_deleted':
      return {
        type: 'study_document_deleted',
        document_id: asString(raw.document_id),
        success: Boolean(raw.success),
        event: raw.event ? asString(raw.event) : undefined,
      };
    case 'study_document_processing':
      return {
        type: 'study_document_processing',
        filename: asString(raw.filename),
        status: asString(raw.status),
      };
    case 'study_document_details':
      return {
        type: 'study_document_details',
        document: raw.document,
        notes: Array.isArray(raw.notes) ? raw.notes : [],
        highlights: Array.isArray(raw.highlights) ? raw.highlights : [],
      };
    case 'study_quiz_ready':
      return {
        type: 'study_quiz_ready',
        quiz: raw.quiz,
        document_id: raw.document_id ? asString(raw.document_id) : undefined,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_quiz_evaluated':
      return {
        ...raw,
        type: 'study_quiz_evaluated',
        quiz_id: raw.quiz_id ? asString(raw.quiz_id) : undefined,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
        score: asNumber(raw.score),
        results: raw.results,
        evaluation: raw.evaluation,
      };
    case 'study_flashcards_list':
      return {
        type: 'study_flashcards_list',
        flashcards: Array.isArray(raw.flashcards) ? raw.flashcards : [],
      };
    case 'study_flashcard_updated':
      return {
        type: 'study_flashcard_updated',
        flashcard: raw.flashcard,
      };
    case 'study_document_failed':
      return {
        type: 'study_document_failed',
        filename: asString(raw.filename),
        error: asString(raw.error),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_video_url_ingested':
      return {
        type: 'study_video_url_ingested',
        document: raw.document,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_contextual_assist_result':
      return {
        type: 'study_contextual_assist_result',
        document_id: asString(raw.document_id),
        ...raw,
      };
    case 'study_ask_paper_result':
      return {
        type: 'study_ask_paper_result',
        document_id: asString(raw.document_id),
        answer: asString(raw.answer),
        sources: Array.isArray(raw.sources) ? (raw.sources as string[]) : [],
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_document_file_result':
      return {
        type: 'study_document_file_result',
        document_id: asString(raw.document_id),
        content_base64: raw.content_base64 ? asString(raw.content_base64) : undefined,
        filename: raw.filename ? asString(raw.filename) : undefined,
        error: raw.error ? asString(raw.error) : undefined,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_collections_list':
      return {
        type: 'study_collections_list',
        collections: Array.isArray(raw.collections) ? (raw.collections as any[]) : [],
      };
    case 'study_collection_created':
      return {
        type: 'study_collection_created',
        collection: raw.collection,
      };
    case 'study_folder_linked':
      return {
        type: 'study_folder_linked',
        collection_id: asString(raw.collection_id),
        folder_path: asString(raw.folder_path),
        status: asString(raw.status),
        sync_report: raw.sync_report,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_folder_unlinked':
      return {
        type: 'study_folder_unlinked',
        collection_id: asString(raw.collection_id),
        folder_path: asString(raw.folder_path),
        status: asString(raw.status),
        materials_removed_from_collection: typeof raw.materials_removed_from_collection === 'number' ? raw.materials_removed_from_collection : 0,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_folder_synced':
      return {
        type: 'study_folder_synced',
        report: raw.report,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_ask_course_result':
      return {
        type: 'study_ask_course_result',
        collection_id: asString(raw.collection_id),
        question: asString(raw.question),
        answer: asString(raw.answer),
        sources: Array.isArray(raw.sources) ? (raw.sources as string[]) : [],
        evidence: raw.evidence ? asString(raw.evidence) : undefined,
        evidence_status: raw.evidence_status ? asString(raw.evidence_status) : undefined,
        course_name: raw.course_name ? asString(raw.course_name) : undefined,
        referenced_documents: Array.isArray(raw.referenced_documents) ? (raw.referenced_documents as string[]) : [],
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_summary_ready':
      return {
        type: 'study_summary_ready',
        document_id: asString(raw.document_id),
        mode: raw.mode ? asString(raw.mode) : undefined,
        summary: raw.summary,
        summaries: raw.summaries,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_synthesis_ready':
      return {
        type: 'study_synthesis_ready',
        common_points: asStringArray(raw.common_points),
        differences: asStringArray(raw.differences),
        shared_concepts: asStringArray(raw.shared_concepts),
        contradictions: asStringArray(raw.contradictions),
        idea_evolution: asStringArray(raw.idea_evolution),
        document_count: typeof raw.document_count === 'number' ? raw.document_count : undefined,
        titles: Array.isArray(raw.titles) ? asStringArray(raw.titles) : undefined,
        generation_mode: raw.generation_mode ? asString(raw.generation_mode) : undefined,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_notes_ready':
      return {
        type: 'study_notes_ready',
        document_id: asString(raw.document_id),
        cornell: raw.cornell,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_search_rag_result':
      return {
        type: 'study_search_rag_result',
        document_id: raw.document_id ? asString(raw.document_id) : undefined,
        results: Array.isArray(raw.results) ? raw.results : [],
        error: raw.error ? asString(raw.error) : undefined,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_knowledge_saved':
      return {
        type: 'study_knowledge_saved',
        title: asString(raw.title),
        vault_path: asString(raw.vault_path),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_generation_cancelled':
      return {
        type: 'study_generation_cancelled',
        document_id: raw.document_id ? asString(raw.document_id) : undefined,
        cancelled: asBoolean(raw.cancelled, true),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_note_added':
      return {
        type: 'study_note_added',
        note: raw.note,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_highlight_added':
      return {
        type: 'study_highlight_added',
        highlight: raw.highlight,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_document_ast_result':
      return {
        type: 'study_document_ast_result',
        document_id: asString(raw.document_id),
        ast: raw.ast,
        error: raw.error ? asString(raw.error) : undefined,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_academic_reasoning_result':
      return {
        type: 'study_academic_reasoning_result',
        document_id: asString(raw.document_id),
        dossier: raw.dossier,
        error: raw.error ? asString(raw.error) : undefined,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_academic_reasoning_progress':
      return {
        type: 'study_academic_reasoning_progress',
        document_id: asString(raw.document_id),
        stage: asString(raw.stage),
        progress: asNumber(raw.progress, 0),
        message: asString(raw.message),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_editorial_plan_result':
      return {
        type: 'study_editorial_plan_result',
        document_id: asString(raw.document_id),
        plan: raw.plan ?? null,
        plan_status: raw.plan_status ?? null,
        error: raw.error ? asString(raw.error) : undefined,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_editorial_plan_progress':
      return {
        type: 'study_editorial_plan_progress',
        document_id: asString(raw.document_id),
        stage: asString(raw.stage),
        progress: asNumber(raw.progress, 0),
        message: asString(raw.message),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_generated_document_status_result':
      return {
        type: 'study_generated_document_status_result',
        document_id: asString(raw.document_id),
        status: raw.status ?? null,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_generated_document_progress':
      return {
        type: 'study_generated_document_progress',
        document_id: asString(raw.document_id),
        stage: asString(raw.stage),
        progress: asNumber(raw.progress, 0),
        message: asString(raw.message),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_generated_document_result':
      return {
        type: 'study_generated_document_result',
        document_id: asString(raw.document_id),
        result: raw.result ?? null,
        status: raw.status ?? null,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_generated_document_file_result':
      return {
        type: 'study_generated_document_file_result',
        document_id: asString(raw.document_id),
        format: asString(raw.format, 'pdf'),
        filename: asString(raw.filename, 'documento.pdf'),
        file_path: asString(raw.file_path),
        size_bytes: asNumber(raw.size_bytes, 0),
        mime_type: asString(raw.mime_type, 'application/pdf'),
        base64_data: asString(raw.base64_data),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_error':
      return {
        type: 'study_error',
        message: asString(raw.message, asString(raw.error, 'Erro no módulo de estudo')),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'vault_diagnostics':
      return {
        type: 'vault_diagnostics',
        diagnostics: (raw.diagnostics as VaultDiagnosticsData) || {
          total_notes: 256,
          genuine_orphans: 0,
          broken_links: 25,
          notes_requiring_improvement: 0,
          pending_proposals: 0,
          accepted_improvements: 0,
          rejected_suggestions: 0,
          last_audit: '',
          quality_average: 78.5,
        },
        queue: Array.isArray(raw.queue) ? (raw.queue as NoteImprovementItem[]) : [],
      };
    case 'note_quality_audit':
      return {
        type: 'note_quality_audit',
        audit: raw.audit as NoteQualityAuditMessage['audit'],
      };
    case 'note_enrichment_result':
      return {
        type: 'note_enrichment_result',
        proposal: raw.proposal as NoteEnrichmentResultMessage['proposal'],
      };
    case 'note_rollback_result':
      return {
        type: 'note_rollback_result',
        success: Boolean(raw.success),
        filename: asString(raw.filename),
      };
    case 'queue_worker_status':
      return {
        type: 'queue_worker_status',
        worker_state: (raw.worker_state as any) || {
          is_paused: false,
          is_running: false,
          active_item_id: null,
          items_processed: 0,
          queue_total: 0,
          pending_count: 0,
          applied_count: 0,
          proposals_count: 0,
        },
        queue: Array.isArray(raw.queue) ? (raw.queue as NoteImprovementItem[]) : undefined,
        action: raw.action ? asString(raw.action) : undefined,
      };
    case 'improvement_batch_result':
      return {
        type: 'improvement_batch_result',
        proposals: Array.isArray(raw.proposals) ? raw.proposals : [],
        count_processed: Number(raw.count_processed || 0),
        diagnostics: raw.diagnostics as VaultDiagnosticsData,
      };
    case 'study_course_details':
      return {
        type: 'study_course_details',
        collection_id: asString(raw.collection_id),
        name: asString(raw.name),
        subject: asString(raw.subject),
        linked_folders: Array.isArray(raw.linked_folders) ? raw.linked_folders : [],
        materials: Array.isArray(raw.materials) ? raw.materials : [],
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_flashcard_reviewed':
      return {
        type: 'study_flashcard_reviewed',
        flashcard: raw.flashcard,
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_mode_progress_event':
      return {
        type: 'study_mode_progress_event',
        document_id: asString(raw.document_id),
        stage: asString(raw.stage),
        progress: asNumber(raw.progress, 0),
        message: asString(raw.message),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_mode_readiness_result':
    case 'study_mode_flashcards_result':
    case 'study_mode_flashcard_saved':
    case 'study_mode_flashcard_deleted':
    case 'study_mode_flashcard_reviewed':
    case 'study_mode_cornell_result':
    case 'study_mode_cornell_entry_saved':
    case 'study_mode_cornell_note_saved':
    case 'study_mode_cornell_exported':
    case 'study_mode_assessments_result':
    case 'study_mode_assessment_generated':
    case 'study_mode_question_checked':
    case 'study_mode_assessment_submitted':
    case 'study_mode_active_recall_result':
    case 'study_mode_active_recall_submitted':
    case 'study_mode_daily_queue_result':
    case 'study_mode_progress_result':
    case 'study_mode_session_updated':
    case 'study_mode_sessions_list':
      return {
        ...(raw as Record<string, unknown>),
        type,
      } as ServerMessage;
    case 'study_operation_status':
      return {
        type: 'study_operation_status',
        operation: isRecord(raw.operation)
          ? (raw.operation as unknown as StudyOperationStatusPayload)
          : ({ operation_id: '', status: 'UNKNOWN' } as StudyOperationStatusPayload),
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_navigate':
      return {
        type: 'study_navigate',
        navigation: isRecord(raw.navigation)
          ? (raw.navigation as unknown as StudyNavigatePayload)
          : ({ tab: 'library' } as StudyNavigatePayload),
      };
    case 'coding_session_error':
      return {
        type: 'coding_session_error',
        error: asString(raw.error),
      };
    case 'safety_refusal':
      return {
        type: 'safety_refusal',
        data: isRecord(raw.data)
          ? {
            is_allowed: asBoolean(raw.data.is_allowed, false),
            status: asString(raw.data.status, 'REFUSED'),
            category: asString(raw.data.category),
            policy_rule: asString(raw.data.policy_rule),
            reason: asString(raw.data.reason),
            sanitized_intent: asString(raw.data.sanitized_intent),
            request_id: asString(raw.data.request_id),
            timestamp: asString(raw.data.timestamp),
          }
          : {
            is_allowed: false,
            status: 'REFUSED',
            category: '',
            policy_rule: '',
            reason: asString(raw.reason),
            sanitized_intent: '',
            request_id: '',
            timestamp: '',
          },
      };
    case 'error':
      return {
        type: 'error',
        message: asString(raw.message, asString(raw.error)),
      };
    case 'lecture_error':
      return {
        type: 'lecture_error',
        message: asString(raw.message, asString(raw.error)),
        session: isRecord(raw.session) ? raw.session : undefined,
      };
    case 'lecture_status':
    case 'lecture_history':
    case 'lecture_started':
    case 'lecture_transcribing_started':
    case 'lecture_session_update':
    case 'lecture_audio_level':
      return {
        ...(raw as Record<string, unknown>),
        type,
      } as NormalizedServerMessage;
    case 'project_intake_status':
      return {
        type: 'project_intake_status',
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        status: asString(raw.status),
      };
    case 'project_deleted':
      return {
        type: 'project_deleted',
        ok: asBoolean(raw.ok),
        project_id: asString(raw.project_id),
        was_active: asBoolean(raw.was_active),
      };
    case 'project_delete_error':
      return {
        type: 'project_delete_error',
        project_id: asString(raw.project_id),
        error: asString(raw.error),
      };
    case 'project_file_deleted':
      return {
        type: 'project_file_deleted',
        ok: asBoolean(raw.ok),
        project_id: asString(raw.project_id),
        filename: asString(raw.filename),
      };
    case 'project_file_delete_error':
      return {
        type: 'project_file_delete_error',
        project_id: asString(raw.project_id),
        filename: asString(raw.filename),
        error: asString(raw.error),
      };
    case 'sentinel_review_result':
      return {
        type: 'sentinel_review_result',
        event_id: asString(raw.event_id),
        success: asBoolean(raw.success),
        review: isRecord(raw.review) ? raw.review : null,
      };
    case 'sentinel_shadow_telemetry':
      return {
        type: 'sentinel_shadow_telemetry',
        data: isRecord(raw.data) ? raw.data : {},
      };
    case 'mission_understanding':
      return {
        type: 'mission_understanding',
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        understanding: raw.understanding as PreExecutionUnderstanding,
      };
    case 'mission_understanding_review_ack':
      return {
        type: 'mission_understanding_review_ack',
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        mission_id: typeof raw.mission_id === 'string' ? raw.mission_id : null,
        action: asString(raw.action),
        status: asString(raw.status),
      };
    case 'mission_timeline':
      return {
        type: 'mission_timeline',
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        mission_id: asString(raw.mission_id),
        timeline: isRecord(raw.timeline) ? raw.timeline : {},
      };
    case 'mission_control_events':
      return {
        type: 'mission_control_events',
        project_id: raw.project_id ? asString(raw.project_id) : undefined,
        scenario: raw.scenario ? asString(raw.scenario) : undefined,
        count: asNumber(raw.count),
        events: asRecordArray(raw.events),
      };
    case 'mission_predict_impact_result':
    case 'mission_predictions_result':
    case 'mission_checkpoint_created':
    case 'mission_checkpoint_restored':
    case 'mission_plan_status':
    case 'mission_collaboration_status_response':
    case 'mission_collaboration_arbitrate_response':
    case 'mission_swarm_status_response':
    case 'mission_swarm_reassign_response':
    case 'mission_federation_status_response':
    case 'mission_federation_scale_response':
    case 'mission_federation_rebalance_response':
    case 'mission_federation_switch_mode_response':
    case 'mission_architecture_evolution_status_result':
    case 'mission_architecture_evolution_observe_result':
    case 'mission_architecture_evolution_evaluate_result':
    case 'mission_self_modification_status_result':
    case 'mission_self_modification_execute_result':
    case 'mission_self_modification_rollback_result':
    case 'mission_multi_agent_coordination_status_result':
    case 'mission_multi_agent_intent_submit_result':
    case 'mission_multi_agent_arbitrate_result':
    case 'mission_multi_agent_schedule_result':
    case 'IMPACT_APPLIED':
    case 'IMPACT_OUTCOME_RECORDED':
    case 'IMPACT_PREDICTION_REJECTED':
    case 'IMPACT_PREDICTION_STARTED':
    case 'IMPACT_PREDICTION_COMPLETED':
    case 'IMPACT_PREDICTION_STALE':
    case 'IMPACT_REVIEW_REQUIRED':
      return {
        ...(raw as Record<string, unknown>),
        type,
      } as NormalizedServerMessage;
    case 'study_video_context_result':
      return {
        type: 'study_video_context_result',
        document_id: asString(raw.document_id),
        timestamp: asNumber(raw.timestamp),
        context: isRecord(raw.context) ? raw.context : {},
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_explain_video_moment_result':
    case 'study_explain_video_visual_result':
      return {
        ...(raw as Record<string, unknown>),
        type,
        document_id: asString(raw.document_id),
        timestamp: asNumber(raw.timestamp),
      };
    case 'study_search_video_transcript_result':
      return {
        type: 'study_search_video_transcript_result',
        document_id: asString(raw.document_id),
        query: asString(raw.query),
        occurrences: asNumber(raw.occurrences),
        results: Array.isArray(raw.results) ? raw.results : [],
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_ask_video_result':
      return {
        ...(raw as Record<string, unknown>),
        type: 'study_ask_video_result',
        document_id: asString(raw.document_id),
        question: asString(raw.question),
      };
    case 'study_video_note_saved':
      return {
        type: 'study_video_note_saved',
        document_id: asString(raw.document_id),
        note: isRecord(raw.note) ? raw.note : {},
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_video_progress_updated':
      return {
        type: 'study_video_progress_updated',
        document_id: asString(raw.document_id),
        progress: isRecord(raw.progress) ? raw.progress : {},
        request_id: raw.request_id ? asString(raw.request_id) : undefined,
      };
    case 'study_progress_updated':
    case 'study_document_retried':
      return {
        ...(raw as Record<string, unknown>),
        type,
        document_id: raw.document_id ? asString(raw.document_id) : undefined,
      };
    default:
      if (type.startsWith('workflow_')) {
        if (
          (type === 'workflow_run_updated' ||
            type === 'workflow_run_started' ||
            type === 'workflow_run_start_result') &&
          'run' in raw &&
          (!isRecord(raw.run) || !asString(raw.run.id).trim() || !asString(raw.run.status).trim())
        ) {
          return null;
        }
        if (
          type === 'workflow_step_updated' &&
          'step' in raw &&
          (!isRecord(raw.step) || !asString(raw.step.status).trim())
        ) {
          return null;
        }
        if (
          type === 'workflow_notification' &&
          'notification' in raw &&
          (!isRecord(raw.notification) || !asString(raw.notification.id).trim())
        ) {
          return null;
        }
        return {
          ...(raw as Record<string, unknown>),
          type: type as `workflow_${string}`,
        } as NormalizedServerMessage;
      }
      return { type: 'unknown', originalType: type, payload: raw };
  }
};

const STATE_NOTIFICATION_EVENT_TYPES = new Set([
  'system',
  'state',
  'voice_status',
  'action_status',
  'study_operation_status',
  'mission_understanding',
  'orchestration_status',
  'computer_context_updated',
]);

export const normalizeServerMessage = (raw: unknown): ServerMessage | null => {
  if (!isRecord(raw)) return null;
  const type = asString(raw.type, 'unknown');
  if (STATE_NOTIFICATION_EVENT_TYPES.has(type) && hasForbiddenUiEventCommandFields(raw)) {
    return null;
  }
  const normalized = normalizeServerPayload(type, raw) as ServerMessage | null;
  if (!normalized) return null;
  const requestId =
    typeof raw.request_id === 'string' && raw.request_id.trim()
      ? raw.request_id.trim()
      : undefined;
  if (requestId && !normalized.request_id) {
    normalized.request_id = requestId;
  }
  return normalized;
};

export const normalizeSentinelAction = (raw: Record<string, unknown>): SentinelActionData => ({
  action_id: asString(raw.action_id),
  incident_id: asString(raw.incident_id),
  action_type: asString(raw.action_type, 'MARK_KNOWN_GOOD') as SentinelActionData['action_type'],
  target: asString(raw.target),
  rationale: asString(raw.rationale),
  evidence_ids: asStringArray(raw.evidence_ids),
  permission_level: asString(raw.permission_level, 'LOW_RISK_MUTATION') as SentinelActionData['permission_level'],
  requested_by: asString(raw.requested_by, 'sentinel_correlation_engine'),
  approval_required: asBoolean(raw.approval_required, true),
  approved_by: typeof raw.approved_by === 'string' ? raw.approved_by : null,
  approval_session_id: typeof raw.approval_session_id === 'string' ? raw.approval_session_id : null,
  approval_timestamp: typeof raw.approval_timestamp === 'number' ? raw.approval_timestamp : null,
  pre_state: isRecord(raw.pre_state) ? (raw.pre_state as Record<string, unknown>) : {},
  execution_result: isRecord(raw.execution_result) ? (raw.execution_result as Record<string, unknown>) : {},
  post_state: isRecord(raw.post_state) ? (raw.post_state as Record<string, unknown>) : {},
  verification_result: isRecord(raw.verification_result) ? (raw.verification_result as Record<string, unknown>) : {},
  rollback_available: asBoolean(raw.rollback_available, false),
  rollback_plan: asString(raw.rollback_plan),
  rollback_result: isRecord(raw.rollback_result) ? (raw.rollback_result as Record<string, unknown>) : null,
  status: asString(raw.status, 'PROPOSED') as SentinelActionData['status'],
  created_at: asNumber(raw.created_at, Date.now() / 1000),
  updated_at: asNumber(raw.updated_at, Date.now() / 1000),
  error_message: typeof raw.error_message === 'string' ? raw.error_message : null,
  schema_version: asNumber(raw.schema_version, 1),
});

// ==========================================
// PHASE 35: Mission Control Center & Explainable Autonomous Execution UX
// ==========================================

export type MissionControlStatus =
  | 'PLANNING'
  | 'READY'
  | 'RUNNING'
  | 'PAUSED'
  | 'REPAIRING'
  | 'REPLANNING'
  | 'VALIDATING'
  | 'BLOCKED'
  | 'CANCELLING'
  | 'CANCELLED'
  | 'COMPLETED'
  | 'FAILED'
  | 'RECOVERING'
  | 'AWAITING_HUMAN_APPROVAL';

export type CommandType =
  | 'APPROVE'
  | 'PAUSE'
  | 'RESUME'
  | 'CANCEL'
  | 'CHANGE_PRIORITY'
  | 'REORDER';

export type CommandStatus =
  | 'ACCEPTED'
  | 'REJECTED'
  | 'STALE'
  | 'SECURITY_BLOCK'
  | 'INVALID_STATE'
  | 'NOT_FOUND'
  | 'CONFLICT';

export type PriorityLevel = 'CRITICAL' | 'HIGH' | 'NORMAL' | 'LOW';

export interface UserAuditRecordData {
  command_id: string;
  user_id: string;
  command_type: string;
  target_task_id?: string | null;
  status: string;
  reason: string;
  old_state: string;
  new_state: string;
  mission_version: number;
  timestamp: number;
}

export interface MissionControlCommandPayload {
  command_id: string;
  mission_id: string;
  command_type: CommandType;
  user_id?: string;
  target_task_id?: string | null;
  requested_at?: number;
  expected_mission_version?: number;
  expected_task_version?: number | null;
  payload?: Record<string, unknown>;
  reason?: string | null;
  idempotency_key?: string;
}

export interface MissionControlCommandResultData {
  command_id: string;
  mission_id: string;
  status: CommandStatus;
  reason: string;
  mission_version: number;
  data?: MissionControlStateData;
  details?: Record<string, unknown>;
}

export type MissionControlStage =
  | 'UNDERSTANDING'
  | 'PLANNING'
  | 'EXECUTION'
  | 'VALIDATION'
  | 'REPAIR'
  | 'COMPLETION';

export interface WhyPanelItemData {
  action: string;
  reason: string;
  source: string;
  evidence: string;
}

export interface SwarmAgentDetailData {
  agent_id: string;
  name: string;
  role: string;
  status: string;
  current_task: string;
  files_touched: string[];
  completed_tasks_count: number;
  failures_count: number;
  handoffs_count: number;
}

export interface RepairExplainabilityData {
  failure_title: string;
  diagnosis: string;
  patch_description: string;
  files_changed: string[];
  validation_result: string;
  duration_ms: number;
}

export interface ReplanExplainabilityData {
  old_plan_summary: string;
  new_plan_summary: string;
  why_changed: string;
  trigger: string;
  tasks_added: string[];
  tasks_modified: string[];
}

export interface RecoveryExplainabilityData {
  worker_failed_id: string;
  checkpoint_id: string;
  state_restored_at: number;
  recovered_tasks: string[];
  duplicate_work_prevented: boolean;
  recovery_duration_seconds: number;
}

export interface MissionControlEventData {
  event_id: string;
  mission_id: string;
  timestamp: number;
  type: string;
  event_type?: string;
  stage: string;
  title: string;
  agent: string;
  details?: Record<string, unknown>;
  payload?: Record<string, unknown>;
}

export interface MissionControlRequirementData {
  id: string;
  desc: string;
  source: 'USER_REQUIREMENT' | 'SYSTEM_ASSUMPTION' | 'USER_INTENT_DELTA' | string;
  status:
  | 'IDENTIFIED'
  | 'PLANNED'
  | 'IMPLEMENTED'
  | 'VALIDATED'
  | 'MODIFIED'
  | 'SUPERSEDED'
  | 'REMOVED'
  | 'BLOCKED'
  | 'REQUIRES_REVALIDATION'
  | 'INFERRED'
  | string;
  verification_status: 'VERIFIED' | 'INFERRED' | 'UNKNOWN' | string;
  rationale?: string;
}

export interface MissionControlTaskData {
  id: string;
  title: string;
  owner: string;
  priority: string;
  dependencies: string[];
  evidence: string;
  duration_seconds: number;
  status: string;
  approval_status?: string;
}

export interface MissionControlEvidenceData {
  type: string;
  status: string;
  timestamp: number;
  source: string;
  details: Record<string, unknown>;
}

export interface MissionControlArtifactData {
  name: string;
  path: string;
  type: string;
  summary: string;
  line_target?: number;
  symbol_target?: string;
}

export interface MissionControlStateData {
  mission_id: string;
  project_id?: string;
  project_name?: string;
  project_path?: string;
  execution_id?: string;
  user_goal: string;
  interpreted_goal: string;
  status: MissionControlStatus;
  current_stage: MissionControlStage;
  elapsed_time_seconds: number;
  progress_percentage: number;
  eta_seconds: number;
  active_agents_count: number;
  requirements_count: number;
  requirements_validated_count: number;
  time_to_first_output_seconds: number;
  time_to_first_validated_seconds: number;
  time_to_useful_result_seconds: number;
  total_duration_seconds: number;
  user_effort_score: number;
  output_quality_score: number;
  execution_success: boolean;
  requirement_satisfaction: boolean;
  validation_evidence: boolean;
  is_user_useful: boolean;
  requirements: MissionControlRequirementData[];
  assumptions: MissionControlRequirementData[];
  unknowns: string[];
  tasks: MissionControlTaskData[];
  agents: SwarmAgentDetailData[];
  why_items: WhyPanelItemData[];
  repairs: RepairExplainabilityData[];
  replans: ReplanExplainabilityData[];
  recoveries: RecoveryExplainabilityData[];
  evidence: MissionControlEvidenceData[];
  artifacts: MissionControlArtifactData[];
  events: MissionControlEventData[];
  final_result: Record<string, unknown>;
  mission_version?: number;
  command_history?: UserAuditRecordData[];
  intent_version?: number;
  plan_version?: number;
  intent?: Record<string, unknown> | null;
  intent_history?: Array<Record<string, unknown>>;
  requirement_diff?: any[] | Record<string, unknown> | null;
  plan_diff?: any[] | Record<string, unknown> | null;
  evidence_impact?: any[] | Record<string, unknown> | null;
}


