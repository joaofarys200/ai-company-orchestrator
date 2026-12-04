//! Incremental, deterministic-first Clarification Engine for Workflow Studio Interviews.
//!
//! Separates functional requirements (Category A), autonomous technical decisions (Category B),
//! and genuinely indispensable external inputs (Category C). Ensures:
//! - Sub-second transitions with 0 LLM calls for choices, concrete answers, pre-planned queues, and delegations.
//! - Zero question repetition via persistent IDs, states, prompt/slot normalization, and idempotency keys.
//! - Natural handling of delegation expressions ("Não sei", "Escolhe tu", etc.) without infinite loops.
//! - Stage-by-stage timing metrics & correlation IDs for observability.

use std::collections::{HashSet, VecDeque};

use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use uuid::Uuid;

use crate::workflows::persistence::now_iso;
use crate::workflows::types::InterviewSessionRecord;

pub const MAX_CLARIFICATION_QUESTIONS: usize = 4;
pub const MAX_CLARIFICATION_TURNS: usize = 5;
const MAX_PROCESSED_SUBMISSIONS: usize = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum QuestionCategory {
    Functional,
    Technical,
    Indispensable,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum QuestionState {
    Pending,
    Answered,
    Resolved,
    Skipped,
    Superseded,
}

impl QuestionState {
    pub fn is_closed(self) -> bool {
        !matches!(self, Self::Pending)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClarificationQuestion {
    pub id: String,
    #[serde(default)]
    pub slot_key: String,
    #[serde(default = "default_question_category")]
    pub category: QuestionCategory,
    #[serde(default = "default_question_state")]
    pub state: QuestionState,
    #[serde(default)]
    pub priority: u32,
    pub prompt: String,
    #[serde(default = "default_field_type")]
    pub field_type: String,
    #[serde(default = "default_true")]
    pub required: bool,
    #[serde(default)]
    pub options: Option<Value>,
    #[serde(default)]
    pub placeholder: Option<String>,
    #[serde(default)]
    pub default_value: Option<Value>,
    #[serde(default)]
    pub help_text: Option<String>,
    #[serde(default)]
    pub safe_default: Option<Value>,
    #[serde(default)]
    pub raw_answer: Option<Value>,
    #[serde(default)]
    pub normalized_answer: Option<Value>,
    #[serde(default)]
    pub delegated_to_jarvis: bool,
    #[serde(default)]
    pub resolution_note: Option<String>,
    #[serde(default)]
    pub answered_at: Option<String>,
    #[serde(default)]
    pub reformulation_count: u8,
}

fn default_question_category() -> QuestionCategory {
    QuestionCategory::Functional
}
fn default_question_state() -> QuestionState {
    QuestionState::Pending
}
fn default_field_type() -> String {
    "text".to_string()
}
fn default_true() -> bool {
    true
}

impl ClarificationQuestion {
    /// Serializes into the frontend `InterviewQuestion` contract while preserving metadata.
    pub fn to_ui_value(&self) -> Value {
        json!({
            "id": self.id,
            "slot_key": self.slot_key,
            "category": self.category,
            "prompt": self.prompt,
            "field_type": self.field_type,
            "required": self.required,
            "options": self.options,
            "placeholder": self.placeholder,
            "default_value": self.default_value,
            "help_text": self.help_text,
        })
    }

    pub fn from_raw_value(raw: &Value, priority_fallback: u32) -> Option<Self> {
        let obj = raw.as_object()?;
        let id = obj
            .get("id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(String::from)?;
        let prompt = obj
            .get("prompt")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(String::from)?;

        let slot_key = obj
            .get("slot_key")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(fold_identifier)
            .unwrap_or_else(|| derive_slot_key(&id, &prompt));

        let field_type = obj
            .get("field_type")
            .or_else(|| obj.get("kind"))
            .and_then(Value::as_str)
            .map(normalize_field_type)
            .unwrap_or_else(|| "text".to_string());

        let options = normalize_question_options(obj.get("options"));
        let category = match obj.get("category").and_then(Value::as_str) {
            Some("technical") => QuestionCategory::Technical,
            Some("indispensable") => QuestionCategory::Indispensable,
            Some("functional") => {
                if is_technical_implementation_question(&prompt, &slot_key, options.as_ref()) {
                    QuestionCategory::Technical
                } else {
                    QuestionCategory::Functional
                }
            }
            _ => {
                if is_technical_implementation_question(&prompt, &slot_key, options.as_ref()) {
                    QuestionCategory::Technical
                } else if infer_indispensable_slot(&slot_key, &prompt) {
                    QuestionCategory::Indispensable
                } else {
                    QuestionCategory::Functional
                }
            }
        };

        let default_value = normalize_optional_default(
            obj.get("default_value"),
            &field_type,
        );
        let safe_default = normalize_optional_default(
            obj.get("safe_default"),
            &field_type,
        );

        Some(Self {
            id,
            slot_key,
            category,
            state: QuestionState::Pending,
            priority: obj
                .get("priority")
                .and_then(Value::as_u64)
                .map(|p| p as u32)
                .unwrap_or(priority_fallback),
            prompt,
            field_type,
            required: obj.get("required").and_then(Value::as_bool).unwrap_or(true),
            options,
            placeholder: obj.get("placeholder").and_then(Value::as_str).map(String::from),
            default_value,
            help_text: obj.get("help_text").and_then(Value::as_str).map(String::from),
            safe_default,
            raw_answer: None,
            normalized_answer: None,
            delegated_to_jarvis: false,
            resolution_note: None,
            answered_at: None,
            reformulation_count: 0,
        })
    }
}

fn normalize_question_options(raw: Option<&Value>) -> Option<Value> {
    let arr = raw?.as_array()?;
    let mut normalized = Vec::with_capacity(arr.len());
    for item in arr {
        match item {
            Value::String(s) => {
                let trimmed = s.trim();
                if !trimmed.is_empty() {
                    normalized.push(json!({
                        "value": fold_identifier(trimmed),
                        "label": trimmed,
                        "description": Value::Null,
                    }));
                }
            }
            Value::Object(_) => normalized.push(item.clone()),
            _ => {}
        }
    }
    if normalized.is_empty() {
        None
    } else {
        Some(Value::Array(normalized))
    }
}

fn normalize_optional_default(raw: Option<&Value>, field_type: &str) -> Option<Value> {
    let val = raw?;
    if val.is_null() {
        return None;
    }
    if let Some(s) = val.as_str() {
        if s.trim().is_empty() {
            return None;
        }
    }
    if field_type != "boolean" && val.as_bool() == Some(false) {
        return None;
    }
    Some(val.clone())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TechnicalDecisionRecord {
    pub id: String,
    pub topic: String,
    pub decision: String,
    pub rationale: String,
    pub source: String,
    pub decided_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProcessedSubmissionRecord {
    pub idempotency_key: String,
    pub question_id: String,
    pub processed_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct InitialPlanMetrics {
    pub initial_plan_received_at: String,
    pub initial_context_build_duration_ms: u64,
    pub initial_prompt_tokens: Option<u64>,
    pub initial_output_tokens: Option<u64>,
    pub initial_llm_duration_ms: u64,
    pub initial_json_validation_duration_ms: u64,
    pub initial_persistence_duration_ms: u64,
    pub first_question_ready_duration_ms: u64,
    pub initial_total_duration_ms: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct InterviewStepMetrics {
    pub correlation_id: String,
    pub interview_id: String,
    pub question_id: Option<String>,
    pub answer_received_at: String,
    pub answer_persisted_at: String,
    pub context_update_duration_ms: u64,
    pub answer_interpretation_duration_ms: u64,
    pub llm_call_count: u32,
    pub llm_total_duration_ms: u64,
    pub planning_duration_ms: u64,
    pub next_question_generation_duration_ms: u64,
    pub ipc_roundtrip_duration_ms: u64,
    pub total_response_cycle_ms: u64,
    pub resolution_path: String,
    pub duplicate_ignored: bool,
    #[serde(default)]
    pub interpretation_strategy: String,
    #[serde(default)]
    pub deterministic_attempt_duration_ms: u64,
    #[serde(default)]
    pub contextual_attempt_duration_ms: u64,
    #[serde(default)]
    pub fallback_llm_duration_ms: u64,
    #[serde(default)]
    pub fallback_llm_call_count: u32,
    #[serde(default)]
    pub incremental_context_size: usize,
    #[serde(default)]
    pub prompt_tokens: Option<u64>,
    #[serde(default)]
    pub output_tokens: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClarificationState {
    #[serde(default = "default_schema_ver")]
    pub schema_version: u32,
    #[serde(default)]
    pub questions: Vec<ClarificationQuestion>,
    #[serde(default)]
    pub requirements: Map<String, Value>,
    #[serde(default)]
    pub technical_decisions: Vec<TechnicalDecisionRecord>,
    #[serde(default)]
    pub limitations_and_defaults: Vec<String>,
    #[serde(default)]
    pub processed_submissions: VecDeque<ProcessedSubmissionRecord>,
    #[serde(default)]
    pub asked_prompt_hashes: Vec<String>,
    #[serde(default)]
    pub pending_slot_hints: Vec<String>,
    #[serde(default)]
    pub plan_generation: u64,
    #[serde(default = "default_bg_status")]
    pub background_enrichment_status: String,
    #[serde(default)]
    pub draft_intent_spec: Option<Value>,
    #[serde(default)]
    pub answered_turn_count: usize,
    #[serde(default = "default_max_turns")]
    pub max_clarification_turns: usize,
    #[serde(default)]
    pub reopen_count: u8,
    #[serde(default)]
    pub initial_metrics: Option<InitialPlanMetrics>,
    #[serde(default)]
    pub last_metrics: Option<InterviewStepMetrics>,
}

fn default_schema_ver() -> u32 {
    1
}
fn default_max_turns() -> usize {
    MAX_CLARIFICATION_TURNS
}
fn default_bg_status() -> String {
    "idle".to_string()
}

impl Default for ClarificationState {
    fn default() -> Self {
        Self {
            schema_version: 1,
            questions: Vec::new(),
            requirements: Map::new(),
            technical_decisions: Vec::new(),
            limitations_and_defaults: Vec::new(),
            processed_submissions: VecDeque::new(),
            asked_prompt_hashes: Vec::new(),
            pending_slot_hints: Vec::new(),
            plan_generation: 1,
            background_enrichment_status: "idle".to_string(),
            draft_intent_spec: None,
            answered_turn_count: 0,
            max_clarification_turns: MAX_CLARIFICATION_TURNS,
            reopen_count: 0,
            initial_metrics: None,
            last_metrics: None,
        }
    }
}

impl ClarificationState {
    pub fn ensure_hydrated_from_session(session: &mut InterviewSessionRecord) -> Self {
        if let Some(existing) = session.clarification_state.clone() {
            return existing;
        }
        let mut st = ClarificationState::default();
        st.seed_objective_hints(&session.objective);
        // Backfill legacy interviews created prior to clarification_state tracking.
        for (idx, item) in session.history.iter().enumerate() {
            if let Some(q_val) = item.get("question") {
                if let Some(mut q) = ClarificationQuestion::from_raw_value(q_val, idx as u32) {
                    let ans = item.get("answer").cloned().unwrap_or(Value::Null);
                    q.state = QuestionState::Answered;
                    q.raw_answer = Some(ans.clone());
                    q.normalized_answer = Some(ans.clone());
                    if !ans.is_null() {
                        st.requirements.insert(q.slot_key.clone(), ans);
                    }
                    st.record_asked_hash(&q.prompt);
                    st.questions.push(q);
                    st.answered_turn_count += 1;
                }
            }
        }
        if let Some(ref cur_q) = session.current_question {
            if let Some(q) = ClarificationQuestion::from_raw_value(cur_q, st.questions.len() as u32)
            {
                if !st.questions.iter().any(|x| x.id == q.id) {
                    st.record_asked_hash(&q.prompt);
                    st.questions.push(q);
                }
            }
        }
        if let Some(ref sp) = session.spec {
            st.draft_intent_spec = Some(sp.clone());
        }
        st
    }

    pub fn seed_objective_hints(&mut self, objective: &str) {
        let lower = objective.to_lowercase();
        let folded = fold_pt_ascii(objective);

        // Extract explicit URLs or GitHub owner/repo patterns
        if let Some(url) = extract_first_url(objective) {
            self.requirements
                .entry("source_url".to_string())
                .or_insert_with(|| Value::String(url));
        }
        // Extract explicit Windows or Unix file path mentioned in objective
        if let Some(path_str) = extract_explicit_path(objective) {
            self.requirements
                .entry("input_path".to_string())
                .or_insert_with(|| Value::String(path_str));
        }
        // Schedule hints already explicit in objective
        if folded.contains("todos os dias") || folded.contains("diario") || folded.contains("diariamente") {
            self.requirements
                .entry("schedule_frequency".to_string())
                .or_insert_with(|| Value::String("daily".to_string()));
        } else if folded.contains("semanal") || folded.contains("todas as semanas") {
            self.requirements
                .entry("schedule_frequency".to_string())
                .or_insert_with(|| Value::String("weekly".to_string()));
        }
        if lower.contains("excel") || lower.contains(".xlsx") || lower.contains(".xls") {
            self.record_technical_decision(
                "excel_reader",
                "Leitura estruturada local de ficheiros Excel (.xlsx/.xls)",
                "Decisão técnica autónoma do JARVIS OS para processar folhas de cálculo sem pedir bibliotecas ao utilizador.",
                "autonomous_planner",
            );
        }
        if (lower.contains("vídeo") || lower.contains("video")) && lower.contains("descarreg") {
            self.record_technical_decision(
                "video_downloader",
                "Descarregador CLI/HTTP seguro integrado (yt-dlp com fallback HTTP direto)",
                "Decisão técnica autónoma do JARVIS OS: o utilizador não precisa escolher ferramenta ou flags de linha de comandos.",
                "autonomous_planner",
            );
        }
    }

    pub fn record_asked_hash(&mut self, prompt: &str) {
        let h = normalize_prompt_key(prompt);
        if !h.is_empty() && !self.asked_prompt_hashes.contains(&h) {
            self.asked_prompt_hashes.push(h);
        }
    }

    pub fn is_already_asked_or_resolved(&self, q_id: &str, slot_key: &str, prompt: &str) -> bool {
        let p_key = normalize_prompt_key(prompt);
        let q_id_norm = fold_identifier(q_id);
        let slot_norm = fold_identifier(slot_key);
        if !p_key.is_empty() && self.asked_prompt_hashes.iter().any(|x| x == &p_key) {
            return true;
        }
        if !slot_norm.is_empty() && self.requirements.contains_key(&slot_norm) {
            // Do not re-ask a slot already resolved unless explicitly reopened
            return true;
        }
        self.questions.iter().any(|existing| {
            let ex_id = fold_identifier(&existing.id);
            let ex_slot = fold_identifier(&existing.slot_key);
            let ex_prompt = normalize_prompt_key(&existing.prompt);
            (existing.state.is_closed() && (ex_id == q_id_norm || (!slot_norm.is_empty() && ex_slot == slot_norm)))
                || (!p_key.is_empty() && ex_prompt == p_key)
        })
    }

    pub fn record_technical_decision(
        &mut self,
        topic: &str,
        decision: &str,
        rationale: &str,
        source: &str,
    ) {
        let t_norm = fold_identifier(topic);
        if let Some(existing) = self
            .technical_decisions
            .iter_mut()
            .find(|d| fold_identifier(&d.topic) == t_norm)
        {
            existing.decision = decision.to_string();
            existing.rationale = rationale.to_string();
            existing.source = source.to_string();
            existing.decided_at = now_iso();
            return;
        }
        self.technical_decisions.push(TechnicalDecisionRecord {
            id: format!("td_{}", Uuid::new_v4().simple()),
            topic: topic.to_string(),
            decision: decision.to_string(),
            rationale: rationale.to_string(),
            source: source.to_string(),
            decided_at: now_iso(),
        });
    }

    pub fn record_limitation(&mut self, msg: impl Into<String>) {
        let m = msg.into();
        if !self.limitations_and_defaults.contains(&m) {
            self.limitations_and_defaults.push(m);
        }
    }

    pub fn has_processed_submission(&self, idempotency_key: &str) -> bool {
        if idempotency_key.is_empty() {
            return false;
        }
        self.processed_submissions
            .iter()
            .any(|s| s.idempotency_key == idempotency_key)
    }

    pub fn push_processed_submission(&mut self, idempotency_key: &str, question_id: &str) {
        if idempotency_key.is_empty() {
            return;
        }
        if self.has_processed_submission(idempotency_key) {
            return;
        }
        self.processed_submissions.push_back(ProcessedSubmissionRecord {
            idempotency_key: idempotency_key.to_string(),
            question_id: question_id.to_string(),
            processed_at: now_iso(),
        });
        while self.processed_submissions.len() > MAX_PROCESSED_SUBMISSIONS {
            self.processed_submissions.pop_front();
        }
    }

    pub fn next_pending_question(&self) -> Option<&ClarificationQuestion> {
        self.questions
            .iter()
            .filter(|q| q.state == QuestionState::Pending)
            .min_by_key(|q| q.priority)
    }

    pub fn pending_count(&self) -> usize {
        self.questions
            .iter()
            .filter(|q| q.state == QuestionState::Pending)
            .count()
    }
}

/// Folds Portuguese accents/diacritics and ASCII-lowercases for deterministic matching.
pub fn fold_pt_ascii(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut prev_space = true;
    for ch in input.chars() {
        let mapped = match ch {
            'á' | 'à' | 'â' | 'ã' | 'ä' | 'Á' | 'À' | 'Â' | 'Ã' | 'Ä' => 'a',
            'é' | 'è' | 'ê' | 'ë' | 'É' | 'È' | 'Ê' | 'Ë' => 'e',
            'í' | 'ì' | 'î' | 'ï' | 'Í' | 'Ì' | 'Î' | 'Ï' => 'i',
            'ó' | 'ò' | 'ô' | 'õ' | 'ö' | 'Ó' | 'Ò' | 'Ô' | 'Õ' | 'Ö' => 'o',
            'ú' | 'ù' | 'û' | 'ü' | 'Ú' | 'Ù' | 'Û' | 'Ü' => 'u',
            'ç' | 'Ç' => 'c',
            'ñ' | 'Ñ' => 'n',
            _ => ch.to_ascii_lowercase(),
        };
        if mapped.is_whitespace() {
            if !prev_space {
                out.push(' ');
                prev_space = true;
            }
        } else {
            out.push(mapped);
            prev_space = false;
        }
    }
    out.trim().to_string()
}

pub fn fold_identifier(input: &str) -> String {
    let folded = fold_pt_ascii(input);
    let mut out = String::with_capacity(folded.len());
    let mut prev_us = true;
    for ch in folded.chars() {
        if ch.is_ascii_alphanumeric() {
            out.push(ch);
            prev_us = false;
        } else if !prev_us {
            out.push('_');
            prev_us = true;
        }
    }
    out.trim_matches('_').to_string()
}

pub fn normalize_prompt_key(prompt: &str) -> String {
    let folded = fold_pt_ascii(prompt);
    let mut out = String::with_capacity(folded.len());
    let mut prev_space = true;
    for ch in folded.chars() {
        if ch.is_ascii_alphanumeric() {
            out.push(ch);
            prev_space = false;
        } else if !prev_space {
            out.push(' ');
            prev_space = true;
        }
    }
    out.trim().to_string()
}

fn normalize_field_type(raw: &str) -> String {
    match raw.trim().to_ascii_lowercase().as_str() {
        "single_choice" | "select" | "radio" | "choice" => "single_choice".to_string(),
        "multi_choice" | "multiselect" | "checkbox" => "multi_choice".to_string(),
        "boolean" | "bool" | "toggle" => "boolean".to_string(),
        "schedule" | "cron" => "schedule".to_string(),
        "number" | "integer" | "int" | "float" => "number".to_string(),
        _ => "text".to_string(),
    }
}

fn derive_slot_key(id: &str, prompt: &str) -> String {
    let f_prompt = fold_pt_ascii(prompt);
    if f_prompt.contains("excel") && (f_prompt.contains("caminho") || f_prompt.contains("ficheiro"))
    {
        return "input_excel_path".to_string();
    }
    if (f_prompt.contains("pasta") || f_prompt.contains("destino") || f_prompt.contains("diretorio"))
        && !f_prompt.contains("excel")
    {
        return "output_folder".to_string();
    }
    if f_prompt.contains("coluna") {
        return "excel_url_column".to_string();
    }
    if f_prompt.contains("horario") || f_prompt.contains("frequencia") || f_prompt.contains("quando")
    {
        return "schedule_timing".to_string();
    }
    if f_prompt.contains("canal") || f_prompt.contains("notifica") {
        return "notification_target".to_string();
    }
    if f_prompt.contains("repositorio") || f_prompt.contains("github") {
        return "github_repositories".to_string();
    }
    fold_identifier(id)
}

fn infer_indispensable_slot(slot_key: &str, prompt: &str) -> bool {
    let s = fold_identifier(slot_key);
    let p = fold_pt_ascii(prompt);
    s.contains("input")
        || s.contains("source_url")
        || s.contains("github_repo")
        || s.contains("account")
        || p.contains("caminho do ficheiro")
        || p.contains("url do")
        || p.contains("qual o ficheiro")
        || p.contains("que repositorios")
}

/// Detects Category B technical implementation questions that JARVIS MUST resolve autonomously.
pub fn is_technical_implementation_question(
    prompt: &str,
    slot_key: &str,
    options: Option<&Value>,
) -> bool {
    let p = fold_pt_ascii(prompt);
    let s = fold_identifier(slot_key);
    let opts_text = options
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .map(|o| {
                    let lbl = o.get("label").and_then(Value::as_str).unwrap_or("");
                    let val = o.get("value").and_then(Value::as_str).unwrap_or("");
                    let desc = o.get("description").and_then(Value::as_str).unwrap_or("");
                    format!("{lbl} {val} {desc}")
                })
                .collect::<Vec<_>>()
                .join(" ")
        })
        .map(|raw| fold_pt_ascii(&raw))
        .unwrap_or_default();

    let combined = format!("{p} {s} {opts_text}");

    let strong_technical_markers = [
        "cli ou agente",
        "agente ou cli",
        "escolhe entre cli",
        "via cli ou",
        "yt-dlp",
        "yt_dlp",
        "playwright",
        "selenium",
        "puppeteer",
        "beautifulsoup",
        "openpyxl",
        "pandas",
        "integration.test_runner",
        "integration.http_request",
        "integration.filesystem",
        "agent.alex",
        "agent.devon",
        "agent.clara",
        "agent.quinn",
        "comando exato",
        "exact command",
        "linha de comandos",
        "ferramenta cli",
        "parametros cli",
        "argumentos cli",
        "que biblioteca",
        "qual biblioteca",
        "qual framework",
        "que framework",
        "que ferramenta tecnica",
        "qual ferramenta de download",
        "metodo de execucao tecnico",
        "tipo de no",
        "node_type",
        "sintaxe do comando",
    ];
    if strong_technical_markers.iter().any(|m| combined.contains(m)) {
        return true;
    }

    // Slot-level patterns for tool/command/library questions
    if s.contains("cli_command")
        || s.contains("tool_choice")
        || s.contains("execution_tool")
        || s.contains("python_library")
        || s.contains("library_choice")
        || s.contains("agent_vs_cli")
        || s.contains("download_tool")
    {
        return true;
    }

    // Heuristic: asking to pick between technical execution backends
    if (p.contains("qual") || p.contains("que") || p.contains("escolhe"))
        && (p.contains("ferramenta") || p.contains("biblioteca") || p.contains("comando"))
        && (p.contains("usar") || p.contains("executar") || p.contains("descarregar") || p.contains("ler"))
    {
        return true;
    }

    false
}

/// Detects user delegation phrases in Portuguese (and common English variants).
pub fn is_delegation_expression(answer: &Value) -> bool {
    let raw = match answer.as_str() {
        Some(s) => s,
        None => return false,
    };
    let clean = normalize_prompt_key(raw);
    if clean.is_empty() {
        return false;
    }

    // If the user provided an actual path or URL alongside "não sei", let semantic/extraction check handle concrete part,
    // unless the whole reply is concise or pure delegation.
    let has_path_or_url = raw.contains(":\\") || raw.contains(":/") || raw.contains("http://") || raw.contains("https://");
    if has_path_or_url && clean.len() > 45 {
        return false;
    }

    let delegation_phrases = [
        "nao sei",
        "nao faco ideia",
        "nao faco a minima",
        "nao faco a minima ideia",
        "nao sei dizer",
        "nao tenho a certeza",
        "escolhe tu",
        "decide tu",
        "tu decides",
        "tu escolhes",
        "podes escolher",
        "podes decidir",
        "faz como achares melhor",
        "como achares melhor",
        "o que achares melhor",
        "o que considerares melhor",
        "o que for mais adequado",
        "o que for melhor",
        "usa a opcao que considerares melhor",
        "usa o que achares melhor",
        "usa o que considerares melhor",
        "nao tenho preferencia",
        "sem preferencia",
        "tanto faz",
        "por mim tanto faz",
        "qualquer um",
        "qualquer uma",
        "fica ao teu criterio",
        "ao teu criterio",
        "deixo contigo",
        "e contigo",
        "automatico",
        "auto",
        "idk",
        "i dont know",
        "i don t know",
        "you choose",
        "you decide",
        "up to you",
        "no preference",
        "whatever works",
    ];

    if delegation_phrases.iter().any(|p| clean == *p) {
        return true;
    }

    // Substring match bounded to avoid false positives on long non-delegation explanations.
    if clean.split_whitespace().count() <= 14 {
        return delegation_phrases.iter().any(|p| {
            clean.starts_with(p)
                || clean.ends_with(p)
                || clean.contains(&format!(" {p} "))
                || (*p != "auto" && clean.contains(p))
        });
    }

    false
}

/// Generates an autonomous technical decision & safe value without troubling the user.
pub fn resolve_technical_decision_autonomously(
    q: &ClarificationQuestion,
    objective: &str,
) -> (Value, String, String) {
    let obj_lower = fold_pt_ascii(objective);
    let q_folded = fold_pt_ascii(&q.prompt);
    let slot = fold_identifier(&q.slot_key);

    if q_folded.contains("cli ou agente")
        || q_folded.contains("yt-dlp")
        || q_folded.contains("comando")
        || slot.contains("cli")
        || slot.contains("tool")
        || slot.contains("download")
    {
        let tool = if obj_lower.contains("video") || obj_lower.contains("youtube") || q_folded.contains("yt-dlp") {
            "yt-dlp com fallback HTTP seguro + leitura estruturada de Excel"
        } else {
            "Execução CLI segura integrada com fallback estruturado"
        };
        return (
            Value::String(tool.to_string()),
            "O JARVIS selecionou automaticamente a ferramenta CLI e parâmetros seguros adequados ao objetivo."
                .to_string(),
            format!("Ferramenta técnica definida automaticamente pelo JARVIS: {tool}."),
        );
    }

    if slot.contains("excel_url_column") || q_folded.contains("coluna") {
        let val = "Deteção automática de coluna com links (URL / Link / Video / Link_Video)";
        return (
            Value::String(val.to_string()),
            "O workflow detetará automaticamente a primeira coluna contendo URLs válidas no Excel."
                .to_string(),
            "Coluna do Excel: deteção automática de URLs aplicada.".to_string(),
        );
    }

    if slot.contains("output_folder") || q_folded.contains("pasta") || q_folded.contains("destino") {
        let val = q
            .default_value
            .as_ref()
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("Downloads/JARVIS_Workflow_Output");
        return (
            Value::String(val.to_string()),
            format!("Pasta de destino padrão selecionada com segurança: `{val}`."),
            format!("Pasta de saída definida automaticamente: `{val}`."),
        );
    }

    if slot.contains("schedule") || q.field_type == "schedule" {
        let val = q
            .default_value
            .as_ref()
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .unwrap_or("0 9 * * *");
        return (
            Value::String(val.to_string()),
            "Agendamento padrão seguro definido para as 09:00 diárias (editável no canvas)."
                .to_string(),
            format!("Horário definido automaticamente: `{val}`."),
        );
    }

    if let Some(ref sd) = q.safe_default {
        return (
            sd.clone(),
            "Aplicado valor predefinido seguro recomendado pelo JARVIS.".to_string(),
            format!("Opção selecionada automaticamente: {sd}."),
        );
    }
    if let Some(ref dv) = q.default_value {
        if !dv.as_str().map(str::trim).is_some_and(|s| s.is_empty()) {
            return (
                dv.clone(),
                "Aplicado valor sugerido pelo plano do JARVIS.".to_string(),
                format!("Valor definido automaticamente: {dv}."),
            );
        }
    }
    if let Some(opts) = q.options.as_ref().and_then(Value::as_array) {
        if let Some(first) = opts.first() {
            let val = first
                .get("value")
                .or_else(|| first.get("label"))
                .cloned()
                .unwrap_or_else(|| Value::String("auto".to_string()));
            let lbl = first
                .get("label")
                .and_then(Value::as_str)
                .unwrap_or("opção recomendada");
            return (
                val,
                format!("Selecionada a opção recomendada `{lbl}` após delegação do utilizador."),
                format!("Seleção autónoma: `{lbl}`."),
            );
        }
    }
    if q.field_type == "boolean" {
        return (
            Value::Bool(true),
            "Ativada opção segura por omissão.".to_string(),
            "Confirmação de segurança ativada por omissão.".to_string(),
        );
    }
    if q.field_type == "number" {
        return (
            json!(5),
            "Definido limite numérico equilibrado por omissão.".to_string(),
            "Valor numérico definido automaticamente (5).".to_string(),
        );
    }

    let fallback = format!("Automático (decidido pelo JARVIS para `{}`)", q.slot_key);
    (
        Value::String(fallback),
        "O utilizador delegou a escolha; o JARVIS aplicará a estratégia mais adequada ao gerar o grafo."
            .to_string(),
        format!("Parâmetro `{}` delegado ao JARVIS.", q.slot_key),
    )
}

/// Ingests initial planning or fast first-question payload from Python, filters technical questions
/// autonomously into `technical_decisions`, captures `remaining_slots` for background enrichment,
/// and validates & presents the first question immediately.
pub fn apply_initial_plan(session: &mut InterviewSessionRecord, res: &Value, objective: &str) {
    let mut state = ClarificationState::default();
    state.plan_generation = 1;
    state.seed_objective_hints(objective);

    if let Some(tech_sum) = res
        .get("technical_summary")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        state.record_technical_decision(
            "initial_strategy",
            tech_sum,
            "Decisão técnica autónoma definida no planeamento inicial.",
            "autonomous_planner",
        );
    }

    if let Some(intent_sum) = res
        .get("intent_summary")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        state.draft_intent_spec = Some(json!({
            "trigger_kind": if state.requirements.contains_key("schedule_frequency") { "schedule" } else { "manual" },
            "trigger_summary": intent_sum,
            "steps": [intent_sum],
            "agents": [],
            "approvals_needed": false,
            "output_targets": ["notificação"],
            "constraints": [],
        }));
    }

    if let Some(decisions) = res.get("technical_decisions").and_then(Value::as_array) {
        for (idx, td) in decisions.iter().enumerate() {
            let topic = td
                .get("topic")
                .and_then(Value::as_str)
                .unwrap_or("decisao_tecnica");
            let decision = td
                .get("decision")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            let rationale = td
                .get("rationale")
                .and_then(Value::as_str)
                .unwrap_or("Decisão técnica autónoma do JARVIS OS.");
            if !decision.is_empty() {
                state.record_technical_decision(
                    &format!("{topic}_{idx}"),
                    decision,
                    rationale,
                    "autonomous_planner",
                );
            }
        }
    }

    if let Some(sp) = res.get("intent_spec").filter(|v| v.is_object()) {
        state.draft_intent_spec = Some(sp.clone());
    }

    if let Some(rem) = res.get("remaining_slots").and_then(Value::as_array) {
        for item in rem {
            if let Some(s) = item.as_str().map(fold_identifier).filter(|x| !x.is_empty()) {
                if !state.requirements.contains_key(&s) && !state.pending_slot_hints.contains(&s) {
                    state.pending_slot_hints.push(s);
                }
            }
        }
    }

    let mut raw_candidates: Vec<Value> = Vec::new();
    if let Some(q) = res.get("question").filter(|v| v.is_object()) {
        raw_candidates.push(q.clone());
    }
    if let Some(arr) = res.get("queued_questions").and_then(Value::as_array) {
        for q in arr {
            if q.is_object() {
                raw_candidates.push(q.clone());
            }
        }
    }

    let mut seen_ids = HashSet::new();
    let mut seen_prompts = HashSet::new();
    let mut seen_slots = HashSet::new();
    let mut pending_kept = 0usize;

    for (idx, cand) in raw_candidates.into_iter().enumerate() {
        let Some(mut q) = ClarificationQuestion::from_raw_value(&cand, idx as u32) else {
            continue;
        };
        let id_norm = fold_identifier(&q.id);
        let prompt_norm = normalize_prompt_key(&q.prompt);
        let slot_norm = fold_identifier(&q.slot_key);

        if !seen_ids.insert(id_norm) || !seen_prompts.insert(prompt_norm) {
            continue;
        }
        if !slot_norm.is_empty() && !seen_slots.insert(slot_norm.clone()) {
            continue;
        }
        if !slot_norm.is_empty() && state.requirements.contains_key(&slot_norm) {
            continue;
        }

        state.pending_slot_hints.retain(|h| h != &slot_norm);

        // Intercept any Category B technical question autonomously!
        if q.category == QuestionCategory::Technical {
            let (val, rationale, note) = resolve_technical_decision_autonomously(&q, objective);
            q.state = QuestionState::Resolved;
            q.delegated_to_jarvis = true;
            q.normalized_answer = Some(val.clone());
            q.resolution_note = Some(rationale.clone());
            q.answered_at = Some(now_iso());
            state.requirements.insert(q.slot_key.clone(), val);
            state.record_technical_decision(&q.slot_key, &note, &rationale, "technical_filter");
            state.record_limitation(note);
            state.questions.push(q);
            continue;
        }

        if pending_kept >= MAX_CLARIFICATION_QUESTIONS {
            q.state = QuestionState::Skipped;
            q.resolution_note = Some("Limite máximo de perguntas de esclarecimento atingido.".into());
            state.questions.push(q);
            continue;
        }

        pending_kept += 1;
        state.questions.push(q);
    }

    let obj_folded = fold_pt_ascii(objective);
    let mentions_dest = obj_folded.contains("pasta")
        || obj_folded.contains("diretorio")
        || obj_folded.contains("destino");
    let has_output_slot = state.requirements.keys().any(|k| {
        let f = fold_identifier(k);
        f.contains("output") || f.contains("pasta") || f.contains("destino") || f.contains("folder")
    }) || state.questions.iter().any(|q| {
        let f = fold_identifier(&q.slot_key);
        f.contains("output") || f.contains("pasta") || f.contains("destino") || f.contains("folder")
    }) || state.pending_slot_hints.iter().any(|h| {
        h.contains("output") || h.contains("pasta") || h.contains("destino") || h.contains("folder")
    });
    if mentions_dest && !has_output_slot && state.pending_slot_hints.len() < 2 {
        state.pending_slot_hints.push("output_folder".to_string());
    }

    // If Phase 1A filtered Q1 (e.g. technical) and queued_questions is still empty while
    // `remaining_slots` holds unresolved indispensable slots, synthesize the next concrete question immediately.
    if state.next_pending_question().is_none() && !state.pending_slot_hints.is_empty() {
        materialize_next_slot_hint(&mut state);
    }

    if !state.pending_slot_hints.is_empty() && state.next_pending_question().is_some() {
        state.background_enrichment_status = "pending".to_string();
    } else {
        state.background_enrichment_status = "completed".to_string();
    }

    sync_session_from_state(session, &mut state);
    session.clarification_state = Some(state);
}

/// Safely merges asynchronous secondary enrichment into the active interview under strict consistency guards.
/// Never alters already answered/resolved/skipped questions or overwrites user requirements.
pub fn merge_background_enrichment(
    session: &mut InterviewSessionRecord,
    state: &mut ClarificationState,
    expected_generation: u64,
    enrichment: &Value,
) -> bool {
    if state.plan_generation != expected_generation || session.status != "in_progress" {
        return false;
    }

    if let Some(decisions) = enrichment.get("technical_decisions").and_then(Value::as_array) {
        for (idx, td) in decisions.iter().enumerate() {
            let topic = td.get("topic").and_then(Value::as_str).unwrap_or("bg_tech");
            let dec = td.get("decision").and_then(Value::as_str).unwrap_or("").trim();
            let rat = td
                .get("rationale")
                .and_then(Value::as_str)
                .unwrap_or("Decisão técnica autónoma do JARVIS OS.");
            if !dec.is_empty() {
                state.record_technical_decision(&format!("{topic}_{idx}"), dec, rat, "background_enrich");
            }
        }
    }

    if state.draft_intent_spec.is_none() {
        if let Some(sp) = enrichment.get("intent_spec").filter(|v| v.is_object()) {
            state.draft_intent_spec = Some(sp.clone());
        }
    }

    let mut current_pending = state.pending_count();
    if let Some(arr) = enrichment.get("queued_questions").and_then(Value::as_array) {
        let base_priority = state.questions.len() as u32 + 1;
        for (idx, cand) in arr.iter().enumerate() {
            let Some(mut q) = ClarificationQuestion::from_raw_value(cand, base_priority + idx as u32) else {
                continue;
            };
            let slot_norm = fold_identifier(&q.slot_key);
            state.pending_slot_hints.retain(|h| h != &slot_norm);

            // Consistency check: NEVER overwrite or re-queue any already answered, active, or resolved slot/prompt!
            if state.is_already_asked_or_resolved(&q.id, &q.slot_key, &q.prompt) {
                continue;
            }
            if state
                .questions
                .iter()
                .any(|existing| existing.id == q.id || fold_identifier(&existing.slot_key) == slot_norm)
            {
                continue;
            }

            if q.category == QuestionCategory::Technical {
                let (val, rat, note) = resolve_technical_decision_autonomously(&q, &session.objective);
                q.state = QuestionState::Resolved;
                q.delegated_to_jarvis = true;
                q.normalized_answer = Some(val.clone());
                q.resolution_note = Some(rat.clone());
                q.answered_at = Some(now_iso());
                state.requirements.insert(q.slot_key.clone(), val);
                state.record_technical_decision(&q.slot_key, &note, &rat, "technical_filter_bg");
                state.questions.push(q);
                continue;
            }

            if current_pending >= MAX_CLARIFICATION_QUESTIONS {
                continue;
            }
            current_pending += 1;
            state.questions.push(q);
        }
    }

    state.background_enrichment_status = "completed".to_string();
    // Preserve current active question without disrupting user interaction
    if session.current_question.is_none() {
        sync_session_from_state(session, state);
    } else {
        session.updated_at = now_iso();
    }
    true
}

/// Converts a compact `remaining_slot` hint into a clean question without calling the LLM if needed immediately.
fn materialize_next_slot_hint(state: &mut ClarificationState) -> bool {
    while !state.pending_slot_hints.is_empty() {
        let hint = state.pending_slot_hints.remove(0);
        let slot_norm = fold_identifier(&hint);
        if slot_norm.is_empty() || state.requirements.contains_key(&slot_norm) {
            continue;
        }
        if is_technical_implementation_question(&slot_norm, &slot_norm, None) {
            continue;
        }
        if state
            .questions
            .iter()
            .any(|q| fold_identifier(&q.slot_key) == slot_norm)
        {
            continue;
        }

        let (prompt, field_type, options, placeholder, safe_default) =
            if slot_norm.contains("output") || slot_norm.contains("pasta") || slot_norm.contains("destino") {
                (
                    "Em que pasta ou canal devo guardar o resultado final?".to_string(),
                    "text".to_string(),
                    None,
                    Some("Downloads/JARVIS_Workflow_Output".to_string()),
                    Some(Value::String("Downloads/JARVIS_Workflow_Output".to_string())),
                )
            } else if slot_norm.contains("trigger") || slot_norm.contains("schedule") || slot_norm.contains("frequenc") {
                (
                    "Com que frequência ou gatilho deve este workflow iniciar?".to_string(),
                    "single_choice".to_string(),
                    Some(json!([
                        {"value": "manual", "label": "Manual (quando eu executar)", "description": null},
                        {"value": "daily_09", "label": "Todos os dias às 09:00", "description": null},
                        {"value": "file_watch", "label": "Quando o ficheiro for alterado", "description": null}
                    ])),
                    None,
                    Some(Value::String("manual".to_string())),
                )
            } else if slot_norm.contains("excel") || slot_norm.contains("input") || slot_norm.contains("ficheiro") {
                (
                    "Qual é o caminho do ficheiro de entrada?".to_string(),
                    "text".to_string(),
                    None,
                    Some("C:\\Dados\\entrada.xlsx".to_string()),
                    None,
                )
            } else {
                let pretty = hint.replace('_', " ");
                (
                    format!("Indica a preferência para `{pretty}` (ou clica em 'Não sei / Escolhe tu'):"),
                    "text".to_string(),
                    None,
                    None,
                    Some(Value::String(format!("Automático ({pretty})"))),
                )
            };

        let q = ClarificationQuestion {
            id: format!("slot_auto_{}", state.questions.len() + 1),
            slot_key: slot_norm,
            category: QuestionCategory::Functional,
            state: QuestionState::Pending,
            priority: state.questions.len() as u32 + 1,
            prompt,
            field_type,
            required: true,
            options,
            placeholder,
            default_value: safe_default.clone(),
            help_text: None,
            safe_default,
            raw_answer: None,
            normalized_answer: None,
            delegated_to_jarvis: false,
            resolution_note: None,
            answered_at: None,
            reformulation_count: 0,
        };
        state.questions.push(q);
        return true;
    }
    false
}

pub fn sync_session_from_state(
    session: &mut InterviewSessionRecord,
    state: &mut ClarificationState,
) {
    if let Some(next_q) = state.next_pending_question().cloned() {
        state.record_asked_hash(&next_q.prompt);
        session.status = "in_progress".to_string();
        session.current_question = Some(next_q.to_ui_value());
        session.spec = state.draft_intent_spec.clone();
    } else {
        let finalized = build_final_intent_spec(session, state);
        state.draft_intent_spec = Some(finalized.clone());
        session.status = "ready".to_string();
        session.current_question = None;
        session.spec = Some(finalized);
    }
    session.updated_at = now_iso();
}

pub enum RecordAnswerResult {
    /// Already processed idempotent key / same active question repeat.
    IdempotentReplay,
    /// Invalid stale question ID out of order with a different active question.
    OutOfOrderQuestion { active_question_id: Option<String> },
    /// Required question received completely empty answer without delegation.
    EmptyRequiredAnswer,
    /// Raw answer recorded into session/state and ready to persist BEFORE interpretation/LLM.
    Recorded { q_idx: usize, q_id: String },
    /// Interview has no pending questions left to answer.
    NoPendingQuestion,
}

pub enum DeterministicStepResult {
    /// Fully handled in Rust without calling any LLM (`llm_call_count = 0`).
    HandledWithoutLlm {
        resolution_path: String,
        interpretation_strategy: String,
        deterministic_attempt_duration_ms: u64,
        contextual_attempt_duration_ms: u64,
    },
    /// Requires compact Level-3 incremental semantic delta LLM call (`llm_call_count = 1`).
    NeedsSemanticLlm {
        reason: String,
        q_id: String,
        deterministic_attempt_duration_ms: u64,
        contextual_attempt_duration_ms: u64,
    },
}

/// Phase 1: Validates idempotency/ordering and records the raw user answer BEFORE persistence/interpretation.
pub fn prepare_and_record_raw_answer(
    session: &mut InterviewSessionRecord,
    state: &mut ClarificationState,
    expected_question_id: Option<&str>,
    idempotency_key: Option<&str>,
    answer: &Value,
) -> RecordAnswerResult {
    let idem = idempotency_key.map(str::trim).unwrap_or("");
    if !idem.is_empty() && state.has_processed_submission(idem) {
        return RecordAnswerResult::IdempotentReplay;
    }

    let active_idx = state
        .questions
        .iter()
        .position(|q| q.state == QuestionState::Pending)
        .or_else(|| {
            session.current_question.as_ref().and_then(|cq| {
                let cid = cq.get("id").and_then(Value::as_str)?;
                state.questions.iter().position(|q| q.id == cid)
            })
        });

    if let Some(req_qid) = expected_question_id.map(str::trim).filter(|s| !s.is_empty()) {
        if let Some(idx) = active_idx {
            let active_id = state.questions[idx].id.clone();
            if req_qid != active_id {
                if let Some(prev) = state
                    .questions
                    .iter()
                    .find(|q| q.id == req_qid && q.state.is_closed())
                {
                    if prev.raw_answer.as_ref() == Some(answer) {
                        return RecordAnswerResult::IdempotentReplay;
                    }
                }
                return RecordAnswerResult::OutOfOrderQuestion {
                    active_question_id: Some(active_id),
                };
            }
        } else {
            if let Some(prev) = state
                .questions
                .iter()
                .find(|q| q.id == req_qid && q.state.is_closed())
            {
                if prev.raw_answer.as_ref() == Some(answer) {
                    return RecordAnswerResult::IdempotentReplay;
                }
            }
            return RecordAnswerResult::OutOfOrderQuestion {
                active_question_id: None,
            };
        }
    }

    let Some(q_idx) = active_idx else {
        sync_session_from_state(session, state);
        return RecordAnswerResult::NoPendingQuestion;
    };

    let is_empty_text = match answer {
        Value::Null => true,
        Value::String(s) => s.trim().is_empty(),
        Value::Array(arr) => arr.is_empty(),
        _ => false,
    };
    if is_empty_text && state.questions[q_idx].required {
        return RecordAnswerResult::EmptyRequiredAnswer;
    }

    let q_id = state.questions[q_idx].id.clone();
    state.push_processed_submission(idem, &q_id);
    state.record_asked_hash(&state.questions[q_idx].prompt.clone());
    state.questions[q_idx].raw_answer = Some(answer.clone());
    state.questions[q_idx].answered_at = Some(now_iso());
    state.answered_turn_count += 1;
    session.history.push(json!({
        "question": state.questions[q_idx].to_ui_value(),
        "answer": answer,
        "answered_at": state.questions[q_idx].answered_at,
    }));
    session.updated_at = now_iso();

    RecordAnswerResult::Recorded { q_idx, q_id }
}

/// Phase 2: 3-Level Progressive Answer Interpretation (Level 1 Deterministic -> Level 2 Contextual -> Level 3 LLM).
pub fn interpret_recorded_answer(
    session: &mut InterviewSessionRecord,
    state: &mut ClarificationState,
    q_idx: usize,
    answer: &Value,
) -> DeterministicStepResult {
    let lvl1_started = std::time::Instant::now();
    let q_id = state.questions[q_idx].id.clone();

    // LEVEL 1: Pure deterministic (delegation / structured choices / option match / concrete single slot)
    if is_delegation_expression(answer) {
        let q_snapshot = state.questions[q_idx].clone();
        let has_safe_option = q_snapshot.default_value.is_some()
            || q_snapshot.safe_default.is_some()
            || q_snapshot
                .options
                .as_ref()
                .and_then(Value::as_array)
                .is_some_and(|a| !a.is_empty())
            || q_snapshot.category != QuestionCategory::Indispensable;

        if has_safe_option || q_snapshot.reformulation_count >= 1 {
            let (resolved_val, rationale, note) =
                resolve_technical_decision_autonomously(&q_snapshot, &session.objective);
            {
                let q = &mut state.questions[q_idx];
                q.state = QuestionState::Resolved;
                q.delegated_to_jarvis = true;
                q.normalized_answer = Some(resolved_val.clone());
                q.resolution_note = Some(rationale.clone());
            }
            state.requirements.insert(q_snapshot.slot_key.clone(), resolved_val);
            state.record_technical_decision(
                &q_snapshot.slot_key,
                &note,
                &rationale,
                "delegation_by_user",
            );
            state.record_limitation(note);
            supersede_redundant_technical_questions(state, &q_snapshot, answer);
            advance_from_slot_hints_if_needed(state);
            sync_session_from_state(session, state);
            return DeterministicStepResult::HandledWithoutLlm {
                resolution_path: "deterministic_delegation".to_string(),
                interpretation_strategy: "level1_deterministic".to_string(),
                deterministic_attempt_duration_ms: lvl1_started.elapsed().as_millis() as u64,
                contextual_attempt_duration_ms: 0,
            };
        } else {
            let simplified_id = format!("{}_clarify_1", q_snapshot.id);
            let slot_hint = q_snapshot.slot_key.clone();
            {
                let q = &mut state.questions[q_idx];
                q.state = QuestionState::Skipped;
                q.delegated_to_jarvis = true;
                q.resolution_note =
                    Some("Delegado uma vez sem padrão seguro; simplificado para confirmação única.".into());
            }
            let simplified_q = ClarificationQuestion {
                id: simplified_id,
                slot_key: slot_hint,
                category: QuestionCategory::Indispensable,
                state: QuestionState::Pending,
                priority: q_snapshot.priority,
                prompt: format!(
                    "Sem problema — podes escolher pedir isto apenas quando executares o workflow, ou indicar agora se souberes ({})",
                    q_snapshot.prompt.trim_end_matches('?')
                ),
                field_type: "single_choice".to_string(),
                required: true,
                options: Some(json!([
                    {
                        "value": "__ask_at_runtime__",
                        "label": "Pedir quando executar o workflow (Recomendado)",
                        "description": "O JARVIS cria o workflow agora e pergunta o ficheiro/origem apenas no arranque."
                    },
                    {
                        "value": "__use_workspace_default__",
                        "label": "Usar pasta/ficheiro padrão do projeto",
                        "description": "Configura um caminho padrão editável mais tarde no Workflow Studio."
                    }
                ])),
                placeholder: q_snapshot.placeholder.clone(),
                default_value: Some(Value::String("__ask_at_runtime__".to_string())),
                help_text: Some(
                    "Esta escolha evita bloqueios: o JARVIS continua a construção mesmo sem o caminho exato agora."
                        .to_string(),
                ),
                safe_default: Some(Value::String("__ask_at_runtime__".to_string())),
                raw_answer: None,
                normalized_answer: None,
                delegated_to_jarvis: false,
                resolution_note: None,
                answered_at: None,
                reformulation_count: 1,
            };
            state.questions.insert(q_idx + 1, simplified_q);
            sync_session_from_state(session, state);
            return DeterministicStepResult::HandledWithoutLlm {
                resolution_path: "deterministic_indispensable_single_reformulation".to_string(),
                interpretation_strategy: "level1_deterministic".to_string(),
                deterministic_attempt_duration_ms: lvl1_started.elapsed().as_millis() as u64,
                contextual_attempt_duration_ms: 0,
            };
        }
    }

    let q_snapshot = state.questions[q_idx].clone();
    let is_structured_field = matches!(
        q_snapshot.field_type.as_str(),
        "single_choice" | "multi_choice" | "boolean" | "number" | "schedule"
    );

    if is_structured_field {
        let normalized = normalize_structured_answer(&q_snapshot, answer);
        {
            let q = &mut state.questions[q_idx];
            q.state = QuestionState::Answered;
            q.normalized_answer = Some(normalized.clone());
        }
        state.requirements.insert(q_snapshot.slot_key.clone(), normalized.clone());
        apply_side_effect_decisions(state, &q_snapshot, &normalized, &session.objective);
        supersede_redundant_technical_questions(state, &q_snapshot, answer);

        if state.answered_turn_count >= state.max_clarification_turns {
            close_remaining_with_defaults(state, &session.objective);
        } else {
            advance_from_slot_hints_if_needed(state);
        }
        sync_session_from_state(session, state);
        return DeterministicStepResult::HandledWithoutLlm {
            resolution_path: "deterministic_structured".to_string(),
            interpretation_strategy: "level1_deterministic".to_string(),
            deterministic_attempt_duration_ms: lvl1_started.elapsed().as_millis() as u64,
            contextual_attempt_duration_ms: 0,
        };
    }

    let ans_str = match answer {
        Value::String(s) => s.trim().to_string(),
        other => other.to_string(),
    };
    let ans_folded = fold_pt_ascii(&ans_str);
    let contradiction_or_ambiguity = looks_like_contradiction_or_ambiguity(&ans_folded);

    if !contradiction_or_ambiguity {
        {
            let q = &mut state.questions[q_idx];
            q.state = QuestionState::Answered;
            q.normalized_answer = Some(Value::String(ans_str.clone()));
        }
        state
            .requirements
            .insert(q_snapshot.slot_key.clone(), Value::String(ans_str.clone()));
        apply_side_effect_decisions(
            state,
            &q_snapshot,
            &Value::String(ans_folded.clone()),
            &session.objective,
        );
        supersede_redundant_technical_questions(state, &q_snapshot, answer);

        if state.answered_turn_count >= state.max_clarification_turns {
            close_remaining_with_defaults(state, &session.objective);
            sync_session_from_state(session, state);
            return DeterministicStepResult::HandledWithoutLlm {
                resolution_path: "bounded_completion".to_string(),
                interpretation_strategy: "level1_deterministic".to_string(),
                deterministic_attempt_duration_ms: lvl1_started.elapsed().as_millis() as u64,
                contextual_attempt_duration_ms: 0,
            };
        }

        advance_from_slot_hints_if_needed(state);
        let has_more_pending = state.pending_count() > 0;
        if has_more_pending || state.draft_intent_spec.is_some() || !state.requirements.is_empty() {
            let path = if has_more_pending {
                "deterministic_queue_advance"
            } else {
                "deterministic_slot_complete"
            };
            sync_session_from_state(session, state);
            return DeterministicStepResult::HandledWithoutLlm {
                resolution_path: path.to_string(),
                interpretation_strategy: "level1_deterministic".to_string(),
                deterministic_attempt_duration_ms: lvl1_started.elapsed().as_millis() as u64,
                contextual_attempt_duration_ms: 0,
            };
        }
    }

    let lvl1_ms = lvl1_started.elapsed().as_millis() as u64;

    // LEVEL 2: Lightweight Contextual Interpretation in Rust (0 LLM calls!)
    // Resolves hybrid delegations, compound statements with explicit paths/formats/schedules/triggers,
    // and bounded ambiguity before resorting to an LLM roundtrip.
    let lvl2_started = std::time::Instant::now();
    if try_level2_contextual_resolution(state, q_idx, &q_snapshot, &ans_str, &ans_folded, &session.objective) {
        supersede_redundant_technical_questions(state, &q_snapshot, answer);
        if state.answered_turn_count >= state.max_clarification_turns {
            close_remaining_with_defaults(state, &session.objective);
        } else {
            advance_from_slot_hints_if_needed(state);
        }
        sync_session_from_state(session, state);
        return DeterministicStepResult::HandledWithoutLlm {
            resolution_path: "contextual_lightweight".to_string(),
            interpretation_strategy: "level2_contextual".to_string(),
            deterministic_attempt_duration_ms: lvl1_ms,
            contextual_attempt_duration_ms: lvl2_started.elapsed().as_millis() as u64,
        };
    }
    let lvl2_ms = lvl2_started.elapsed().as_millis() as u64;

    if state.answered_turn_count >= state.max_clarification_turns {
        close_remaining_with_defaults(state, &session.objective);
        sync_session_from_state(session, state);
        return DeterministicStepResult::HandledWithoutLlm {
            resolution_path: "bounded_completion".to_string(),
            interpretation_strategy: "level2_contextual".to_string(),
            deterministic_attempt_duration_ms: lvl1_ms,
            contextual_attempt_duration_ms: lvl2_ms,
        };
    }

    {
        let q = &mut state.questions[q_idx];
        q.state = QuestionState::Answered;
        q.normalized_answer = Some(answer.clone());
    }
    state.requirements.insert(q_snapshot.slot_key.clone(), answer.clone());

    // LEVEL 3: Only true semantic ambiguity reaches compact LLM delta fallback.
    DeterministicStepResult::NeedsSemanticLlm {
        reason: if contradiction_or_ambiguity {
            "semantic_ambiguity_or_pivot".to_string()
        } else {
            "unplanned_session_continuation".to_string()
        },
        q_id,
        deterministic_attempt_duration_ms: lvl1_ms,
        contextual_attempt_duration_ms: lvl2_ms,
    }
}

fn advance_from_slot_hints_if_needed(state: &mut ClarificationState) {
    if state.pending_count() == 0 && !state.pending_slot_hints.is_empty() {
        let _ = materialize_next_slot_hint(state);
    }
}

/// Level 2 contextual extractor resolving compound clarifications without calling an LLM.
fn try_level2_contextual_resolution(
    state: &mut ClarificationState,
    q_idx: usize,
    q_snapshot: &ClarificationQuestion,
    ans_str: &str,
    ans_folded: &str,
    objective: &str,
) -> bool {
    let mut resolved_primary = false;

    // 1) Pure domain pivot (e.g. "afinal não quero baixar vídeos, quero auditar faturas PDF") must escalate to Level 3 LLM
    if (ans_folded.contains("nao quero") || ans_folded.contains("mudei de ideias"))
        && !ans_folded.contains("pasta")
        && extract_explicit_path(ans_str).is_none()
        && extract_relative_data_path(ans_str).is_none()
    {
        return false;
    }

    // 2) Hybrid delegation ("não sei o ficheiro/coluna, mas guarda no Desktop...")
    if ans_folded.contains("nao sei")
        || ans_folded.contains("escolhe tu")
        || ans_folded.contains("tanto faz")
    {
        let (fallback_val, rationale, note) =
            resolve_technical_decision_autonomously(q_snapshot, objective);
        state.questions[q_idx].state = QuestionState::Resolved;
        state.questions[q_idx].delegated_to_jarvis = true;
        state.questions[q_idx].normalized_answer = Some(fallback_val.clone());
        state.questions[q_idx].resolution_note = Some(rationale.clone());
        state.requirements.insert(q_snapshot.slot_key.clone(), fallback_val);
        state.record_technical_decision(&q_snapshot.slot_key, &note, &rationale, "level2_contextual");
        state.record_limitation(note);
        resolved_primary = true;
    }

    // 3) Extract concrete paths (absolute C:\... or relative Downloads/links.xlsx)
    if let Some(found_path) = extract_explicit_path(ans_str).or_else(|| extract_relative_data_path(ans_str)) {
        state.questions[q_idx].state = QuestionState::Answered;
        state.questions[q_idx].normalized_answer = Some(Value::String(found_path.clone()));
        state.requirements.insert(q_snapshot.slot_key.clone(), Value::String(found_path.clone()));
        let slot_norm = fold_identifier(&q_snapshot.slot_key);
        if slot_norm.contains("excel") || slot_norm.contains("input") || found_path.ends_with(".xlsx") {
            state.requirements.insert("input_path".to_string(), Value::String(found_path.clone()));
            state.pending_slot_hints.retain(|h| !h.contains("excel") && !h.contains("input"));
        }
        resolved_primary = true;
    }

    // 4) Extract secondary output formats/deliverables ("mas também quero resumo em Markdown/PDF")
    let mut extras: Vec<String> = Vec::new();
    for (kw, label) in [
        ("markdown", "Resumo em Markdown"),
        ("pdf", "Relatório PDF"),
        ("resumo", "Resumo estruturado"),
        ("notificac", "Notificação no JARVIS"),
        ("email", "Resumo para envio"),
        ("csv", "Exportação CSV"),
    ] {
        if ans_folded.contains(kw) {
            extras.push(label.to_string());
        }
    }
    if !extras.is_empty() {
        state.requirements.insert(
            "extra_outputs".to_string(),
            Value::Array(extras.iter().cloned().map(Value::String).collect()),
        );
        state.record_limitation(format!(
            "Saídas adicionais incluídas por interpretação contextual: {}.",
            extras.join(", ")
        ));
    }

    // 5) Extract folder target hint ("guarda no Desktop", "pasta Videos")
    if let Some(folder) = extract_folder_hint(ans_str, ans_folded) {
        state.requirements.insert("output_folder".to_string(), Value::String(folder.clone()));
        state.pending_slot_hints.retain(|h| !h.contains("output") && !h.contains("folder") && !h.contains("pasta"));
        if !resolved_primary {
            state.questions[q_idx].state = QuestionState::Answered;
            state.questions[q_idx].normalized_answer = Some(Value::String(folder));
            resolved_primary = true;
        }
    }

    // 6) Extract schedule/trigger hint ("diário", "semanal", "manual")
    if let Some(sched) = extract_schedule_hint(ans_folded) {
        state.requirements.insert("schedule_timing".to_string(), Value::String(sched.clone()));
        state.pending_slot_hints.retain(|h| !h.contains("schedule") && !h.contains("trigger"));
        if !resolved_primary {
            state.questions[q_idx].state = QuestionState::Answered;
            state.questions[q_idx].normalized_answer = Some(Value::String(sched));
            resolved_primary = true;
        }
    }

    // 7) Mixed manual/automatic uncertainty ("pode ser manual ou quando alterar", "tanto faz diario ou semanal")
    if !resolved_primary
        && (ans_folded.contains("manual") || ans_folded.contains("automatico"))
        && (ans_folded.contains(" ou ") || ans_folded.contains("talvez") || ans_folded.contains("pode ser"))
    {
        let chosen = if ans_folded.contains("quando") || ans_folded.contains("alterar") || ans_folded.contains("automatico") {
            "manual_with_file_watch"
        } else {
            "manual"
        };
        state.questions[q_idx].state = QuestionState::Resolved;
        state.questions[q_idx].delegated_to_jarvis = true;
        state.questions[q_idx].normalized_answer = Some(Value::String(chosen.to_string()));
        state.requirements.insert(q_snapshot.slot_key.clone(), Value::String(chosen.to_string()));
        state.record_limitation(format!(
            "Modo de arranque definido contextualmente como `{chosen}`."
        ));
        resolved_primary = true;
    }

    resolved_primary
}

fn extract_relative_data_path(text: &str) -> Option<String> {
    for tok in text.split_whitespace() {
        let trimmed = tok.trim_matches(|c: char| matches!(c, ',' | ';' | ')' | '(' | '"' | '\'' | '.'));
        if (trimmed.contains('/') || trimmed.contains('\\'))
            && !trimmed.starts_with("http")
            && trimmed.len() >= 4
        {
            return Some(trimmed.to_string());
        }
        let lower = trimmed.to_ascii_lowercase();
        if [".xlsx", ".xls", ".csv", ".pdf", ".md", ".json"]
            .iter()
            .any(|ext| lower.ends_with(ext))
        {
            return Some(trimmed.to_string());
        }
    }
    None
}

fn extract_folder_hint(raw: &str, folded: &str) -> Option<String> {
    if let Some(p) = extract_explicit_path(raw) {
        if !p.contains('.') {
            return Some(p);
        }
    }
    if folded.contains("desktop") {
        return Some("Desktop/JARVIS_Workflow_Output".to_string());
    }
    if folded.contains("documentos") || folded.contains("documents") {
        return Some("Documents/JARVIS_Workflow_Output".to_string());
    }
    None
}

fn extract_schedule_hint(folded: &str) -> Option<String> {
    if folded.contains("todos os dias") || folded.contains("diario") || folded.contains("diariamente") {
        return Some("daily_09".to_string());
    }
    if folded.contains("semanal") || folded.contains("toda a segunda") || folded.contains("todas as semanas") {
        return Some("weekly_mon_09".to_string());
    }
    if folded.contains("cada hora") || folded.contains("horaria") {
        return Some("hourly".to_string());
    }
    None
}

/// Rewinds the last answered question safely when the user clicks "Anterior".
pub fn rewind_last_question(session: &mut InterviewSessionRecord, state: &mut ClarificationState) {
    if let Some(last_entry) = session.history.pop() {
        let last_qid = last_entry
            .get("question")
            .and_then(|q| q.get("id"))
            .and_then(Value::as_str)
            .map(String::from);

        if let Some(qid) = last_qid {
            if let Some(q) = state.questions.iter_mut().find(|q| q.id == qid) {
                let slot = q.slot_key.clone();
                let p_key = normalize_prompt_key(&q.prompt);
                q.state = QuestionState::Pending;
                q.raw_answer = None;
                q.normalized_answer = None;
                q.delegated_to_jarvis = false;
                q.resolution_note = None;
                q.answered_at = None;
                state.requirements.remove(&slot);
                state.asked_prompt_hashes.retain(|h| h != &p_key);
                state.processed_submissions.retain(|s| s.question_id != qid);
            }
        }
        state.answered_turn_count = session.history.len();
        session.status = "in_progress".to_string();
        session.spec = None;
        if let Some(q_val) = last_entry.get("question").cloned() {
            session.current_question = Some(q_val);
        } else {
            sync_session_from_state(session, state);
        }
        session.updated_at = now_iso();
    }
}

/// Applies compact incremental LLM response while enforcing strict anti-repetition & Cat-B technical filters.
pub fn apply_incremental_llm_response(
    session: &mut InterviewSessionRecord,
    state: &mut ClarificationState,
    res: &Value,
) {
    if let Some(ext_val) = res.get("extracted_value").filter(|v| !v.is_null()) {
        if let Some(slot_k) = res
            .get("updated_slot_key")
            .and_then(Value::as_str)
            .map(fold_identifier)
            .filter(|s| !s.is_empty())
        {
            state.requirements.insert(slot_k.clone(), ext_val.clone());
            state.pending_slot_hints.retain(|h| h != &slot_k);
        }
    }
    if let Some(sp) = res.get("intent_spec").filter(|v| v.is_object()) {
        state.draft_intent_spec = Some(sp.clone());
    }
    if let Some(decisions) = res.get("technical_decisions").and_then(Value::as_array) {
        for (idx, td) in decisions.iter().enumerate() {
            let topic = td.get("topic").and_then(Value::as_str).unwrap_or("delta_tech");
            let dec = td.get("decision").and_then(Value::as_str).unwrap_or("").trim();
            let rat = td
                .get("rationale")
                .and_then(Value::as_str)
                .unwrap_or("Decisão técnica autónoma do JARVIS OS.");
            if !dec.is_empty() {
                state.record_technical_decision(&format!("{topic}_{idx}"), dec, rat, "incremental_llm");
            }
        }
    }

    let resolution_status = res
        .get("resolution_status")
        .and_then(Value::as_str)
        .unwrap_or("needs_info");
    let status = res.get("status").and_then(Value::as_str).unwrap_or("needs_info");

    if status == "ready" || state.answered_turn_count >= state.max_clarification_turns {
        close_remaining_with_defaults(state, &session.objective);
        sync_session_from_state(session, state);
        return;
    }

    if let Some(q_val) = res.get("question").filter(|v| v.is_object()) {
        if let Some(mut next_q) =
            ClarificationQuestion::from_raw_value(q_val, state.questions.len() as u32)
        {
            let is_contradiction = resolution_status == "contradiction" && state.reopen_count == 0;
            if next_q.category == QuestionCategory::Technical {
                let (val, rat, note) =
                    resolve_technical_decision_autonomously(&next_q, &session.objective);
                next_q.state = QuestionState::Resolved;
                next_q.delegated_to_jarvis = true;
                next_q.normalized_answer = Some(val.clone());
                next_q.resolution_note = Some(rat.clone());
                next_q.answered_at = Some(now_iso());
                state.requirements.insert(next_q.slot_key.clone(), val);
                state.record_technical_decision(&next_q.slot_key, &note, &rat, "technical_filter");
                state.record_limitation(note);
                state.questions.push(next_q);
            } else if state.is_already_asked_or_resolved(
                &next_q.id,
                &next_q.slot_key,
                &next_q.prompt,
            ) && !is_contradiction
            {
                state.record_limitation(format!(
                    "Pergunta repetida bloqueada automaticamente (`{}`).",
                    next_q.id
                ));
            } else {
                if is_contradiction {
                    state.reopen_count += 1;
                }
                state.questions.push(next_q);
            }
        }
    }

    advance_from_slot_hints_if_needed(state);
    sync_session_from_state(session, state);
}

fn looks_like_contradiction_or_ambiguity(ans_folded: &str) -> bool {
    if ans_folded.len() <= 1 && !ans_folded.chars().all(|c| c.is_ascii_digit()) {
        return true;
    }
    let markers = [
        "na verdade",
        "afinal",
        "em vez disso",
        "mudei de ideias",
        "nao era isso",
        "depende",
        "talvez",
        "ou entao",
        "ainda nao decidi mas quero",
    ];
    markers.iter().any(|m| ans_folded.contains(m))
}

fn normalize_structured_answer(q: &ClarificationQuestion, answer: &Value) -> Value {
    if let Some(s) = answer.as_str() {
        let trimmed = s.trim();
        let f = fold_pt_ascii(trimmed);
        if q.field_type == "boolean" {
            if matches!(f.as_str(), "sim" | "yes" | "true" | "1" | "ativar") {
                return Value::Bool(true);
            }
            if matches!(f.as_str(), "nao" | "no" | "false" | "0" | "desativar") {
                return Value::Bool(false);
            }
        }
        // Match choice option by value OR label (e.g. "CLI." -> "cli") cleanly in Level 1
        if let Some(opts) = q.options.as_ref().and_then(Value::as_array) {
            for opt in opts {
                let val_str = opt.get("value").and_then(Value::as_str).unwrap_or("");
                let lbl_str = opt.get("label").and_then(Value::as_str).unwrap_or("");
                if fold_pt_ascii(val_str) == f || fold_pt_ascii(lbl_str) == f || fold_identifier(lbl_str) == fold_identifier(&f) {
                    return Value::String(val_str.to_string());
                }
            }
        }
        return Value::String(trimmed.to_string());
    }
    answer.clone()
}

fn apply_side_effect_decisions(
    state: &mut ClarificationState,
    q: &ClarificationQuestion,
    answer: &Value,
    objective: &str,
) {
    let ans_folded = answer
        .as_str()
        .map(fold_pt_ascii)
        .unwrap_or_default();
    let q_folded = fold_pt_ascii(&q.prompt);

    if (q_folded.contains("cli") || ans_folded == "cli" || ans_folded.contains("cli"))
        && !q_folded.contains("caminho")
    {
        let tool = if fold_pt_ascii(objective).contains("video") {
            "yt-dlp com parâmetros seguros pré-configurados pelo JARVIS"
        } else {
            "Execução CLI direta via integração segura"
        };
        state.record_technical_decision(
            "cli_execution_command",
            tool,
            "Utilizador optou por execução CLI; o JARVIS resolve automaticamente o comando e argumentos seguros sem perguntas adicionais.",
            "autonomous_planner",
        );
    }

    if ans_folded == "__ask_at_runtime__" {
        state.record_limitation(
            "Origem dos links/ficheiro será solicitada no momento de execução do workflow.",
        );
    }
}

fn supersede_redundant_technical_questions(
    state: &mut ClarificationState,
    answered_q: &ClarificationQuestion,
    answer: &Value,
) {
    let ans_folded = answer.as_str().map(fold_pt_ascii).unwrap_or_default();
    let q_folded = fold_pt_ascii(&answered_q.prompt);
    let answered_slot = fold_identifier(&answered_q.slot_key);

    for q in &mut state.questions {
        if q.state != QuestionState::Pending {
            continue;
        }
        let target_folded = fold_pt_ascii(&q.prompt);
        let target_slot = fold_identifier(&q.slot_key);
        let redundant_by_tech = q.category == QuestionCategory::Technical
            || is_technical_implementation_question(&q.prompt, &q.slot_key, q.options.as_ref());
        let redundant_cli = (ans_folded == "cli" || q_folded.contains("cli"))
            && (target_folded.contains("comando") || target_slot.contains("cli"));
        let duplicate_slot = !answered_slot.is_empty() && target_slot == answered_slot;

        if redundant_by_tech || redundant_cli || duplicate_slot {
            q.state = QuestionState::Superseded;
            q.resolution_note = Some(format!(
                "Substituída automaticamente após resposta a `{}`.",
                answered_q.id
            ));
        }
    }
}

fn close_remaining_with_defaults(state: &mut ClarificationState, objective: &str) {
    let mut deferred_resolutions: Vec<(usize, ClarificationQuestion)> = Vec::new();
    for (idx, q) in state.questions.iter().enumerate() {
        if q.state == QuestionState::Pending {
            deferred_resolutions.push((idx, q.clone()));
        }
    }
    for (idx, q_snap) in deferred_resolutions {
        let (val, rat, note) = resolve_technical_decision_autonomously(&q_snap, objective);
        let q = &mut state.questions[idx];
        q.state = QuestionState::Resolved;
        q.delegated_to_jarvis = true;
        q.normalized_answer = Some(val.clone());
        q.resolution_note = Some(rat.clone());
        q.answered_at = Some(now_iso());
        state.requirements.insert(q_snap.slot_key.clone(), val);
        state.record_technical_decision(&q_snap.slot_key, &note, &rat, "bounded_completion");
        state.record_limitation(note);
    }
}

fn build_final_intent_spec(
    session: &InterviewSessionRecord,
    state: &ClarificationState,
) -> Value {
    let mut spec = state
        .draft_intent_spec
        .as_ref()
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();

    let obj_folded = fold_pt_ascii(&session.objective);
    if !spec.contains_key("trigger_kind") {
        let sched = state
            .requirements
            .get("schedule_timing")
            .or_else(|| state.requirements.get("schedule_frequency"));
        spec.insert(
            "trigger_kind".to_string(),
            Value::String(if sched.is_some() { "schedule" } else { "manual" }.to_string()),
        );
    }
    if !spec.contains_key("trigger_summary") {
        spec.insert(
            "trigger_summary".to_string(),
            Value::String(format!("Arranque para: {}", session.name)),
        );
    }
    if !spec.contains_key("steps") {
        let mut steps = vec![format!("Executar objetivo: {}", session.objective)];
        for td in &state.technical_decisions {
            steps.push(format!("Decisão técnica ({}): {}", td.topic, td.decision));
        }
        spec.insert(
            "steps".to_string(),
            Value::Array(steps.into_iter().map(Value::String).collect()),
        );
    }
    if !spec.contains_key("agents") {
        let agents = if obj_folded.contains("github") || obj_folded.contains("codigo") {
            vec![json!("devon"), json!("quinn")]
        } else {
            Vec::new()
        };
        spec.insert("agents".to_string(), Value::Array(agents));
    }
    if !spec.contains_key("approvals_needed") {
        let needs_approval = obj_folded.contains("apag")
            || obj_folded.contains("public")
            || obj_folded.contains("commit")
            || obj_folded.contains("enviar email");
        spec.insert("approvals_needed".to_string(), Value::Bool(needs_approval));
    }
    if !spec.contains_key("output_targets") {
        let mut targets = Vec::new();
        if let Some(folder) = state.requirements.get("output_folder").and_then(Value::as_str) {
            targets.push(Value::String(folder.to_string()));
        }
        if let Some(notif) = state
            .requirements
            .get("notification_target")
            .and_then(Value::as_str)
        {
            targets.push(Value::String(notif.to_string()));
        }
        if targets.is_empty() {
            targets.push(Value::String("notificação no JARVIS".to_string()));
        }
        spec.insert("output_targets".to_string(), Value::Array(targets));
    }

    let mut constraints = spec
        .get("constraints")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    for (k, v) in &state.requirements {
        constraints.push(Value::String(format!("{k}={}", compact_json_value(v))));
    }
    for note in &state.limitations_and_defaults {
        constraints.push(Value::String(note.clone()));
    }
    spec.insert("constraints".to_string(), Value::Array(constraints));

    // Attach structured clarification context for workflow_ai_generate consumption
    spec.insert(
        "requirements".to_string(),
        Value::Object(state.requirements.clone()),
    );
    spec.insert(
        "technical_decisions".to_string(),
        serde_json::to_value(&state.technical_decisions).unwrap_or_else(|_| json!([])),
    );
    spec.insert(
        "limitations_and_defaults".to_string(),
        serde_json::to_value(&state.limitations_and_defaults).unwrap_or_else(|_| json!([])),
    );

    Value::Object(spec)
}

fn compact_json_value(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

fn extract_first_url(text: &str) -> Option<String> {
    for tok in text.split_whitespace() {
        let trimmed = tok.trim_matches(|c: char| matches!(c, ',' | '.' | ';' | ')' | '(' | '"' | '\''));
        if trimmed.starts_with("http://") || trimmed.starts_with("https://") {
            return Some(trimmed.to_string());
        }
    }
    None
}

fn extract_explicit_path(text: &str) -> Option<String> {
    for tok in text.split_whitespace() {
        let trimmed = tok.trim_matches(|c: char| matches!(c, ',' | ';' | ')' | '(' | '"' | '\''));
        if (trimmed.len() > 3 && trimmed.as_bytes()[1] == b':' && (trimmed.contains('\\') || trimmed.contains('/')))
            || trimmed.starts_with("~/")
        {
            return Some(trimmed.to_string());
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn empty_session(objective: &str) -> InterviewSessionRecord {
        InterviewSessionRecord {
            id: "wfi_test".to_string(),
            workflow_id: None,
            name: "Download GTA6".to_string(),
            objective: objective.to_string(),
            history: Vec::new(),
            current_question: None,
            status: "in_progress".to_string(),
            spec: None,
            clarification_state: None,
            created_at: now_iso(),
            updated_at: now_iso(),
        }
    }

    #[test]
    fn scenarios_1_to_8_delegation_anti_repetition_technical_filter_and_idempotency() {
        let mut session = empty_session(
            "Descarregar os vídeos do GTA6 a partir dos links no Excel para uma pasta local.",
        );
        let plan_payload = json!({
            "status": "needs_info",
            "question": {
                "id": "q_exec_mode",
                "prompt": "Queres usar uma ferramenta CLI (yt-dlp) ou um agente Playwright?",
                "field_type": "single_choice",
                "required": true,
                "options": [
                    {"value": "cli", "label": "CLI", "description": "Usa yt-dlp"},
                    {"value": "agent", "label": "Agente", "description": "Usa browser"}
                ],
                "placeholder": null,
                "default_value": "cli",
                "help_text": null
            },
            "queued_questions": [
                {
                    "id": "q_cli_cmd",
                    "prompt": "Qual é o comando exato da ferramenta CLI (ex: yt-dlp -f best [URL])?",
                    "field_type": "text",
                    "required": true
                },
                {
                    "id": "q_excel_path",
                    "slot_key": "input_excel_path",
                    "category": "indispensable",
                    "prompt": "Qual é o ficheiro Excel com os links?",
                    "field_type": "text",
                    "required": true,
                    "placeholder": "C:\\Dados\\gta6.xlsx"
                },
                {
                    "id": "q_output_folder",
                    "slot_key": "output_folder",
                    "category": "functional",
                    "prompt": "Em que pasta devo guardar os vídeos?",
                    "field_type": "text",
                    "required": true,
                    "default_value": "Downloads/GTA6"
                },
                {
                    "id": "q_excel_dup",
                    "slot_key": "input_excel_path",
                    "prompt": "Qual é o ficheiro Excel com os links?",
                    "field_type": "text",
                    "required": true
                }
            ],
            "technical_decisions": [],
            "intent_spec": null
        });

        let obj = session.objective.clone();
        apply_initial_plan(&mut session, &plan_payload, &obj);
        let st = session.clarification_state.as_ref().unwrap();
        // Scenario 6: Both CLI-vs-Agent AND exact-CLI-command MUST have been intercepted as Cat B!
        assert!(st.technical_decisions.len() >= 2);
        // Active question MUST jump directly to q_excel_path (functional/indispensable)
        assert_eq!(
            session.current_question.as_ref().unwrap()["id"],
            "q_excel_path"
        );
        // Duplicate q_excel_dup MUST NOT remain pending
        assert_eq!(st.pending_count(), 2);

        // Scenario 2 & 4: Submit concrete answer to q_excel_path AND verify idempotent duplicate ignores repeat
        let mut state = session.clarification_state.clone().unwrap();
        let rec1 = prepare_and_record_raw_answer(
            &mut session,
            &mut state,
            Some("q_excel_path"),
            Some("idem_excel_1"),
            &json!("C:\\Users\\joao\\Desktop\\gta6_links.xlsx"),
        );
        let q_idx1 = match rec1 {
            RecordAnswerResult::Recorded { q_idx, .. } => q_idx,
            _ => panic!("Expected Recorded result"),
        };
        let res1 = interpret_recorded_answer(
            &mut session,
            &mut state,
            q_idx1,
            &json!("C:\\Users\\joao\\Desktop\\gta6_links.xlsx"),
        );
        assert!(matches!(res1, DeterministicStepResult::HandledWithoutLlm { .. }));
        assert_eq!(
            session.current_question.as_ref().unwrap()["id"],
            "q_output_folder"
        );

        // Replay exact same submission key (double-click / network retry)
        let replay = prepare_and_record_raw_answer(
            &mut session,
            &mut state,
            Some("q_excel_path"),
            Some("idem_excel_1"),
            &json!("C:\\Users\\joao\\Desktop\\gta6_links.xlsx"),
        );
        assert!(matches!(replay, RecordAnswerResult::IdempotentReplay));
        assert_eq!(session.history.len(), 1);

        // Wrong out-of-order stale question_id with different payload must fail cleanly
        let stale = prepare_and_record_raw_answer(
            &mut session,
            &mut state,
            Some("q_excel_path"),
            Some("idem_excel_2"),
            &json!("outro.xlsx"),
        );
        assert!(matches!(stale, RecordAnswerResult::OutOfOrderQuestion { .. }));

        // Scenario 2 & 5: Delegation "Não sei, escolhe tu" on output folder resolves autonomously in 0 LLM calls!
        let rec2 = prepare_and_record_raw_answer(
            &mut session,
            &mut state,
            Some("q_output_folder"),
            Some("idem_folder_deleg"),
            &json!("Não sei, escolhe tu"),
        );
        let q_idx2 = match rec2 {
            RecordAnswerResult::Recorded { q_idx, .. } => q_idx,
            _ => panic!("Expected Recorded result for turn 2"),
        };
        let res2 = interpret_recorded_answer(
            &mut session,
            &mut state,
            q_idx2,
            &json!("Não sei, escolhe tu"),
        );
        assert!(matches!(
            res2,
            DeterministicStepResult::HandledWithoutLlm {
                ref resolution_path,
                ..
            } if resolution_path == "deterministic_delegation"
        ));
        assert_eq!(session.status, "ready");
        assert!(session.current_question.is_none());
        assert_eq!(
            state.requirements.get("output_folder").unwrap(),
            &json!("Downloads/GTA6")
        );

        // Rewind works cleanly via rewind_last_question
        rewind_last_question(&mut session, &mut state);
        assert_eq!(session.status, "in_progress");
        assert_eq!(
            session.current_question.as_ref().unwrap()["id"],
            "q_output_folder"
        );
        assert!(!state.requirements.contains_key("output_folder"));

        // Re-answer output folder with delegation again -> back to ready
        let rec3 = prepare_and_record_raw_answer(
            &mut session,
            &mut state,
            Some("q_output_folder"),
            Some("idem_folder_deleg_2"),
            &json!("Não sei, escolhe tu"),
        );
        let q_idx3 = match rec3 {
            RecordAnswerResult::Recorded { q_idx, .. } => q_idx,
            _ => panic!("Expected Recorded result after rewind"),
        };
        let _ = interpret_recorded_answer(&mut session, &mut state, q_idx3, &json!("Não sei, escolhe tu"));

        // Scenario 3: LLM trying to repeat an already-answered question MUST be blocked
        let repeated_llm = json!({
            "status": "needs_info",
            "resolution_status": "needs_info",
            "question": {
                "id": "q_excel_retry",
                "slot_key": "input_excel_path",
                "prompt": "Qual é o ficheiro Excel com os links?",
                "field_type": "text",
                "required": true
            },
            "intent_spec": null
        });
        session.clarification_state = Some(state.clone());
        apply_incremental_llm_response(&mut session, &mut state, &repeated_llm);
        assert_eq!(session.status, "ready");
        assert!(session.current_question.is_none());
    }

    #[test]
    fn scenario_1_short_answer_cli_resolves_autonomously_and_advances() {
        let mut session = empty_session("Descarregar vídeos");
        let mut state = ClarificationState::default();
        state.questions.push(ClarificationQuestion {
            id: "q_mode".into(),
            slot_key: "mode".into(),
            category: QuestionCategory::Functional,
            state: QuestionState::Pending,
            priority: 0,
            prompt: "Escolhe CLI ou Agente".into(),
            field_type: "single_choice".into(),
            required: true,
            options: Some(json!([{"value": "cli", "label": "CLI"}])),
            placeholder: None,
            default_value: Some(json!("cli")),
            help_text: None,
            safe_default: Some(json!("cli")),
            raw_answer: None,
            normalized_answer: None,
            delegated_to_jarvis: false,
            resolution_note: None,
            answered_at: None,
            reformulation_count: 0,
        });
        state.questions.push(ClarificationQuestion {
            id: "q_cmd".into(),
            slot_key: "cli_command".into(),
            category: QuestionCategory::Technical,
            state: QuestionState::Pending,
            priority: 1,
            prompt: "Qual é o comando exato CLI?".into(),
            field_type: "text".into(),
            required: true,
            options: None,
            placeholder: None,
            default_value: None,
            help_text: None,
            safe_default: None,
            raw_answer: None,
            normalized_answer: None,
            delegated_to_jarvis: false,
            resolution_note: None,
            answered_at: None,
            reformulation_count: 0,
        });
        sync_session_from_state(&mut session, &mut state);

        let rec = prepare_and_record_raw_answer(
            &mut session,
            &mut state,
            Some("q_mode"),
            Some("k1"),
            &json!("CLI."),
        );
        let q_idx = match rec {
            RecordAnswerResult::Recorded { q_idx, .. } => q_idx,
            _ => panic!("Expected Recorded result"),
        };
        let res = interpret_recorded_answer(&mut session, &mut state, q_idx, &json!("CLI."));
        assert!(matches!(res, DeterministicStepResult::HandledWithoutLlm { .. }));
        // Technical command follow-up is superseded immediately, session transitions straight to ready!
        assert_eq!(session.status, "ready");
        assert!(state
            .technical_decisions
            .iter()
            .any(|d| d.topic == "cli_execution_command"));
    }

    #[test]
    fn detects_all_portuguese_delegation_variants() {
        for phrase in [
            "Não sei",
            "não faço ideia",
            "Escolhe tu",
            "Decide tu!",
            "Faz como achares melhor",
            "O que for mais adequado",
            "Não tenho preferência",
            "Tanto faz",
            "Usa a opção que considerares melhor",
        ] {
            assert!(
                is_delegation_expression(&json!(phrase)),
                "Expected delegation match for: {phrase}"
            );
        }
        assert!(!is_delegation_expression(&json!(
            "C:\\Users\\joao\\Documents\\gta6.xlsx"
        )));
    }

    #[test]
    fn early_first_question_level2_contextual_and_background_consistency() {
        let mut session = empty_session("Ler links num Excel e descarregar vídeos do GTA6 para uma pasta.");
        let obj = session.objective.clone();
        // Fast start returns compact string options + remaining_slots
        let fast_start = json!({
            "status": "needs_info",
            "question": {
                "id": "q_excel",
                "slot_key": "input_excel_path",
                "category": "indispensable",
                "prompt": "Qual é o ficheiro Excel que contém os links?",
                "field_type": "text",
                "options": null,
                "placeholder": "C:\\Dados\\links.xlsx",
                "safe_default": null
            },
            "remaining_slots": ["output_folder", "trigger_mode"],
            "technical_summary": "Leitura Excel local + yt-dlp geridos autonomamente.",
            "intent_summary": "Extrair URLs do Excel e descarregar vídeos."
        });

        apply_initial_plan(&mut session, &fast_start, &obj);
        let mut st = session.clarification_state.clone().unwrap();
        assert_eq!(session.current_question.as_ref().unwrap()["id"], "q_excel");
        assert_eq!(st.pending_slot_hints, vec!["output_folder", "trigger_mode"]);
        assert_eq!(st.background_enrichment_status, "pending");

        // User answers with compound clarifying sentence ("Na verdade ... mas também quero resumo em Markdown")
        // Level 2 MUST resolve without LLM call!
        let compound_ans = json!("Na verdade o ficheiro está em Downloads/links.xlsx mas também quero resumo em Markdown");
        let rec = prepare_and_record_raw_answer(&mut session, &mut st, Some("q_excel"), Some("idem_l2"), &compound_ans);
        let q_idx = match rec {
            RecordAnswerResult::Recorded { q_idx, .. } => q_idx,
            _ => panic!("Expected Recorded result"),
        };
        let eval = interpret_recorded_answer(&mut session, &mut st, q_idx, &compound_ans);
        assert!(matches!(
            eval,
            DeterministicStepResult::HandledWithoutLlm {
                ref interpretation_strategy,
                ..
            } if interpretation_strategy == "level2_contextual"
        ));
        assert_eq!(st.requirements.get("input_excel_path").unwrap(), &json!("Downloads/links.xlsx"));
        assert!(st.requirements.get("extra_outputs").is_some());
        // Slot hint materialized Q2 automatically without waiting for background!
        let active_q2 = session.current_question.as_ref().unwrap().clone();
        assert_eq!(active_q2["slot_key"], "output_folder");

        // Now late background enrichment arrives with stale Q1 + already-answered input_excel_path + CLI question + new slot
        let late_bg = json!({
            "queued_questions": [
                {
                    "id": "q_excel_dup",
                    "slot_key": "input_excel_path",
                    "category": "indispensable",
                    "prompt": "Qual é o ficheiro Excel que contém os links?",
                    "field_type": "text",
                    "required": true
                },
                {
                    "id": "q_cli_tool",
                    "slot_key": "download_tool",
                    "category": "functional",
                    "prompt": "Qual ferramenta CLI usar (yt-dlp vs Playwright)?",
                    "field_type": "single_choice",
                    "required": true
                },
                {
                    "id": "q_trigger_pref",
                    "slot_key": "trigger_mode",
                    "category": "functional",
                    "prompt": "Queres executar manualmente ou agendar?",
                    "field_type": "single_choice",
                    "options": ["Manual", "Diário"],
                    "required": true
                }
            ],
            "technical_decisions": [
                {"topic": "downloader", "decision": "yt-dlp", "rationale": "Autónomo"}
            ],
            "intent_spec": null
        });

        let merged = merge_background_enrichment(&mut session, &mut st, 1, &late_bg);
        assert!(merged);
        // Active Q2 MUST remain untouched, duplicate input_excel_path NOT re-added, CLI filtered, string options normalized!
        assert_eq!(session.current_question.as_ref().unwrap()["id"], active_q2["id"]);
        assert_eq!(st.questions.iter().filter(|q| q.slot_key == "input_excel_path" && q.state == QuestionState::Pending).count(), 0);
        let trigger_q = st.questions.iter().find(|q| q.id == "q_trigger_pref").unwrap();
        let norm_opts = trigger_q.options.as_ref().unwrap().as_array().unwrap();
        assert_eq!(norm_opts[0]["label"], "Manual");
        assert_eq!(norm_opts[0]["value"], "manual");
    }

    #[test]
    fn level3_triggers_only_on_unresolvable_semantic_pivot() {
        let mut session = empty_session("Descarregar vídeos do GTA6");
        let obj = session.objective.clone();
        apply_initial_plan(
            &mut session,
            &json!({
                "status": "needs_info",
                "question": {
                    "id": "q_excel",
                    "slot_key": "input_excel_path",
                    "category": "indispensable",
                    "prompt": "Qual o ficheiro Excel?",
                    "field_type": "text"
                },
                "remaining_slots": []
            }),
            &obj,
        );
        let mut st = session.clarification_state.clone().unwrap();
        let pivot = json!("Afinal não quero nada disso, mudei de ideias e prefiro auditar faturas fiscais");
        let rec = prepare_and_record_raw_answer(&mut session, &mut st, Some("q_excel"), Some("idem_p"), &pivot);
        let q_idx = match rec {
            RecordAnswerResult::Recorded { q_idx, .. } => q_idx,
            _ => panic!("Expected Recorded"),
        };
        let eval = interpret_recorded_answer(&mut session, &mut st, q_idx, &pivot);
        assert!(matches!(eval, DeterministicStepResult::NeedsSemanticLlm { .. }));
    }
}
