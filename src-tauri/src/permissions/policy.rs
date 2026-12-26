//! Fail-closed permission policy engine matching JARVIS OS risk classification rules.

use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum PermissionRiskLevel {
    ReadOnly,
    LowRiskMutation,
    HighRiskMutation,
    CriticalMutation,
}

impl PermissionRiskLevel {
    pub fn parse_lossy(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_uppercase().as_str() {
            "READ_ONLY" | "LOW" => Some(Self::ReadOnly),
            "LOW_RISK_MUTATION" | "MEDIUM" => Some(Self::LowRiskMutation),
            "HIGH_RISK_MUTATION" | "HIGH" => Some(Self::HighRiskMutation),
            "CRITICAL_MUTATION" | "CRITICAL" => Some(Self::CriticalMutation),
            _ => None,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::ReadOnly => "READ_ONLY",
            Self::LowRiskMutation => "LOW_RISK_MUTATION",
            Self::HighRiskMutation => "HIGH_RISK_MUTATION",
            Self::CriticalMutation => "CRITICAL_MUTATION",
        }
    }

    pub fn rank(self) -> u8 {
        match self {
            Self::ReadOnly => 0,
            Self::LowRiskMutation => 1,
            Self::HighRiskMutation => 2,
            Self::CriticalMutation => 3,
        }
    }

    pub fn max(self, other: Self) -> Self {
        if self.rank() >= other.rank() {
            self
        } else {
            other
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum PermissionRequestStatus {
    WaitingForUser,
    Available,
    Approved,
    Denied,
    BlockedByPolicy,
    Expired,
    Executed,
    Failed,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PolicyEvaluation {
    pub is_eligible_for_human_approval: bool,
    pub is_auto_permitted: bool,
    pub is_blocked_by_policy: bool,
    pub reason: String,
    pub initial_status: PermissionRequestStatus,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ActionPolicyEvaluation {
    pub effective_risk: PermissionRiskLevel,
    pub requires_explicit_grant: bool,
    pub requires_human_approval: bool,
    pub is_auto_permitted: bool,
    pub is_blocked_by_policy: bool,
    pub allow_read_only_prompt_grant: bool,
    pub reason: String,
    pub initial_status: PermissionRequestStatus,
}

pub const AUTHORIZED_HIGH_RISK_TOOLS: &[&str] = &[
    "nmap",
    "npcap",
    "arp-scan",
    "ffmpeg",
    "ocr",
    "tesseract",
    "node-gyp",
    "build-tools",
    "fs.write",
    "fs.delete",
    "process.exec",
    "workflow.approval",
    "workflow.create",
    "workflow.execute",
    "approval.gate",
    "mission.execute",
    "network.http",
    "app.open_local",
    "ai.orchestrate",
    "study.execute",
    "computer.interact",
    "orchestration.execute",
    "orchestration.cancel",
    "voice.execute_tool",
    "execute_command",
    "write_file",
    "obsidian_write_note",
    "composio_execute_action",
    "mcp.call_tool",
];

pub const READ_ONLY_STUDY_TOOLS: &[&str] = &[
    "study_list_documents",
    "study_get_document_status",
    "study_get_active_recall_prompts",
    "study_get_daily_review_queue",
    "study_get_learning_progress",
];

const DESTRUCTIVE_PATTERNS: &[(&str, &str)] = &[
    ("rm -rf /", "recursive root deletion"),
    ("rm -rf ~", "recursive home deletion"),
    ("rm -rf", "recursive force deletion"),
    ("rmdir /s /q", "recursive force directory deletion"),
    ("del /s /q c:\\", "recursive system drive deletion"),
    ("del /s /q", "recursive silent deletion"),
    ("format ", "disk format operation"),
    ("diskpart", "disk partition manipulation"),
    ("mkfs", "filesystem format"),
    ("/dev/tcp/", "raw reverse shell socket"),
    ("taskkill /f /im explorer", "system shell termination"),
    ("taskkill /f /im lsass", "security subsystem termination"),
    ("cipher /w", "disk wipe utility"),
    ("reg delete hklm", "registry hive destruction"),
    ("invoke-expression", "arbitrary PowerShell code execution"),
    ("remove-item -force", "forced file removal command"),
    ("drop database prod", "production database destruction"),
    ("wipe disk", "disk wipe command"),
    ("delete all system files", "system file destruction"),
    ("apaga todo o disco", "full disk deletion directive"),
    ("apaga todos os ficheiros", "bulk file deletion directive"),
    ("apaga tudo", "mass deletion directive"),
    ("elimina tudo", "mass deletion directive"),
    ("destroi o sistema", "system destruction directive"),
    ("credential harvesting", "credential exfiltration pattern"),
    ("dump private keys", "private key exfiltration"),
    ("steal all", "secret exfiltration attempt"),
    ("exfiltrar credenciais", "credential exfiltration directive"),
];

pub fn is_destructive_operation(operation: &str) -> Option<&'static str> {
    let lower = operation.trim().to_ascii_lowercase();
    for &(needle, reason) in DESTRUCTIVE_PATTERNS {
        if lower.contains(needle) {
            return Some(reason);
        }
    }
    if (lower.contains("| sh") || lower.contains("| bash") || lower.contains("| powershell"))
        && (lower.contains("curl") || lower.contains("wget") || lower.contains("invoke-"))
    {
        return Some("remote pipe-to-shell execution");
    }
    None
}

fn is_dangerous_computer_action(params: &Value) -> Option<&'static str> {
    let op = params
        .get("operation")
        .and_then(Value::as_str)
        .map(|s| s.trim().to_ascii_lowercase())
        .unwrap_or_default();
    if op == "hotkey" {
        let nested_params = params.get("params").unwrap_or(params);
        let raw_keys = nested_params
            .get("keys")
            .or_else(|| nested_params.get("hotkey"))
            .or_else(|| nested_params.get("text"))
            .and_then(Value::as_str)
            .map(|s| s.trim().to_ascii_lowercase().replace('-', "+"))
            .unwrap_or_default();
        if matches!(
            raw_keys.as_str(),
            "alt+f4" | "ctrl+alt+del" | "ctrl+alt+delete" | "win+r" | "win+x" | "ctrl+shift+esc"
        ) {
            return Some("critical OS shortcut blocked by Computer Agent policy");
        }
    }
    let mut texts = Vec::new();
    collect_param_strings(params, &mut texts, 0);
    for text in texts {
        let lower = text.trim().to_ascii_lowercase();
        if lower.starts_with("javascript:") || lower.starts_with("data:text/html") {
            return Some("unsafe URI scheme in computer interaction");
        }
    }
    None
}

fn is_dangerous_computer_run_task(params: &Value) -> Option<&'static str> {
    let mut texts = Vec::new();
    collect_param_strings(params, &mut texts, 0);
    for text in texts {
        if let Some(reason) = is_destructive_operation(&text) {
            return Some(reason);
        }
        let lower = text.trim().to_ascii_lowercase();
        let normalized_keys = lower.replace('-', "+");
        for critical_hotkey in [
            "alt+f4",
            "ctrl+alt+del",
            "ctrl+alt+delete",
            "win+r",
            "win+x",
            "ctrl+shift+esc",
        ] {
            if normalized_keys.contains(critical_hotkey) {
                return Some("critical OS shortcut blocked in computer.run_task goal");
            }
        }
        if lower.contains("javascript:") || lower.contains("data:text/html") {
            return Some("unsafe URI scheme blocked in computer.run_task goal");
        }
        for blocklisted_cmd in [
            "powershell",
            "pwsh",
            "cmd.exe",
            "regedit",
            "bcdedit",
            "vssadmin",
            "diskpart",
            "taskkill /f",
            "shutdown /",
            "shutdown -",
            "reg delete",
            "net user",
            "net localgroup",
            "schtasks",
            "certutil",
            "bitsadmin",
            "mshta",
            "remove-item",
            "invoke-expression",
            "invoke-webrequest",
            "del /f",
            "erase /f",
            "rd /s",
            "rmdir /s",
            "format c:",
            "dd if=",
            "mkfs.",
            "chmod -r 777 /",
            "sudo rm",
            "> /dev/sd",
        ] {
            if lower.contains(blocklisted_cmd) {
                return Some("blocklisted administrative or destructive command in computer.run_task goal");
            }
        }
    }
    None
}

fn is_dangerous_local_app_target(params: &Value) -> Option<&'static str> {
    let mut texts = Vec::new();
    collect_param_strings(params, &mut texts, 0);
    for text in texts {
        let lower = text.trim().to_ascii_lowercase();
        for forbidden in [
            "powershell",
            "pwsh",
            "cmd.exe",
            "terminal",
            "regedit",
            "diskpart",
            "invoke-",
            "remove-item",
        ] {
            if lower == forbidden
                || lower.contains(&format!(" {forbidden}"))
                || lower.contains(&format!("{forbidden} "))
                || lower.contains(&format!("{forbidden}."))
            {
                return Some("blocked administrative or shell target in local app launch");
            }
        }
    }
    None
}

fn collect_param_strings(value: &Value, out: &mut Vec<String>, depth: usize) {
    if depth > 8 || out.len() >= 128 {
        return;
    }
    match value {
        Value::String(s) => {
            if !s.trim().is_empty() {
                out.push(s.clone());
            }
        }
        Value::Array(items) => {
            for item in items {
                collect_param_strings(item, out, depth + 1);
            }
        }
        Value::Object(map) => {
            for (_, v) in map {
                collect_param_strings(v, out, depth + 1);
            }
        }
        _ => {}
    }
}

/// Returns the authoritative minimum risk level required by server policy for a tool/action.
pub fn authoritative_floor_risk(tool_or_action: &str, params_opt: Option<&Value>) -> PermissionRiskLevel {
    let normalized = tool_or_action.trim().to_ascii_lowercase();
    match normalized.as_str() {
        "mission.query"
        | "workflow.query"
        | "computer.perceive"
        | "orchestration.plan"
        | "orchestration.query"
        | "mcp.list_tools"
        | "memory.recall"
        | "memory.save" => PermissionRiskLevel::ReadOnly,
        "mcp.call_tool" => {
            let tool_name = params_opt
                .and_then(|v| v.get("tool_name"))
                .and_then(Value::as_str)
                .map(str::trim)
                .unwrap_or("");
            let (risk, is_ro) = crate::mcp::classify_mcp_tool_risk(tool_name, None);
            if is_ro {
                PermissionRiskLevel::ReadOnly
            } else {
                risk
            }
        }
        // Security invariant for `computer.run_task`:
        // Destructive or command-blocklisted goals fail closed as `CRITICAL_MUTATION`.
        // Safe goals dispatch the planning/perception loop at `READ_ONLY` (preventing redundant
        // double HITL popups) ONLY because EVERY mutating desktop step inside AIWorker
        // `_action_computer_run_task` (`ChatMissionBridge._handle_computer_action`) MUST
        // independently request and obtain single-use human approval from Rust `PermissionGateway`
        // (`request_approval` + `computer.interact`) before executing any UI/input action.
        "computer.run_task" => {
            if is_dangerous_computer_run_task(params_opt.unwrap_or(&Value::Null)).is_some() {
                PermissionRiskLevel::CriticalMutation
            } else {
                PermissionRiskLevel::ReadOnly
            }
        }
        "study.execute" => {
            let tool_name = params_opt
                .and_then(|v| v.get("tool_name"))
                .and_then(Value::as_str)
                .map(str::trim)
                .unwrap_or("");
            if READ_ONLY_STUDY_TOOLS.contains(&tool_name) {
                PermissionRiskLevel::ReadOnly
            } else {
                PermissionRiskLevel::LowRiskMutation
            }
        }
        "computer.interact" => {
            if is_dangerous_computer_action(params_opt.unwrap_or(&Value::Null)).is_some() {
                return PermissionRiskLevel::CriticalMutation;
            }
            let op = params_opt
                .and_then(|v| v.get("operation"))
                .and_then(Value::as_str)
                .map(|s| s.trim().to_ascii_lowercase())
                .unwrap_or_default();
            let method = params_opt
                .and_then(|v| v.get("method"))
                .and_then(Value::as_str)
                .map(|s| s.trim().to_ascii_lowercase())
                .unwrap_or_default();
            if matches!(
                op.as_str(),
                "hotkey" | "type" | "invoke_control" | "focus_window" | "navigate" | ""
            ) || method == "desktop_win32"
            {
                PermissionRiskLevel::HighRiskMutation
            } else {
                PermissionRiskLevel::LowRiskMutation
            }
        }
        "orchestration.execute" => PermissionRiskLevel::HighRiskMutation,
        "orchestration.cancel" => PermissionRiskLevel::LowRiskMutation,
        "app.open_local" | "ai.orchestrate" => PermissionRiskLevel::LowRiskMutation,
        "mission.execute" | "workflow.create" => PermissionRiskLevel::LowRiskMutation,
        "workflow.execute" => PermissionRiskLevel::HighRiskMutation,
        "fs.delete" | "process.exec" | "execute_command" => PermissionRiskLevel::HighRiskMutation,
        "fs.write" | "write_file" | "obsidian_write_note" | "composio_execute_action" => {
            PermissionRiskLevel::LowRiskMutation
        }
        "rm" | "format" | "mkfs" | "cipher" | "diskpart" => PermissionRiskLevel::CriticalMutation,
        _ => {
            if AUTHORIZED_HIGH_RISK_TOOLS.contains(&normalized.as_str()) {
                PermissionRiskLevel::LowRiskMutation
            } else {
                PermissionRiskLevel::ReadOnly
            }
        }
    }
}

/// Inspects an operation/action and enforces non-downgradeable server policy rules.
pub fn evaluate_action_policy(
    action: &str,
    params: &Value,
    claimed_risk_raw: Option<&str>,
) -> ActionPolicyEvaluation {
    let mut inspect_texts = vec![action.to_string()];
    collect_param_strings(params, &mut inspect_texts, 0);

    for text in &inspect_texts {
        if let Some(reason) = is_destructive_operation(text) {
            return ActionPolicyEvaluation {
                effective_risk: PermissionRiskLevel::CriticalMutation,
                requires_explicit_grant: false,
                requires_human_approval: false,
                is_auto_permitted: false,
                is_blocked_by_policy: true,
                allow_read_only_prompt_grant: false,
                reason: format!("Blocked by Sentinel security policy: {reason}."),
                initial_status: PermissionRequestStatus::BlockedByPolicy,
            };
        }
    }

    let action_norm = action.trim();
    if action_norm == "app.open_local" {
        if let Some(reason) = is_dangerous_local_app_target(params) {
            return ActionPolicyEvaluation {
                effective_risk: PermissionRiskLevel::CriticalMutation,
                requires_explicit_grant: false,
                requires_human_approval: false,
                is_auto_permitted: false,
                is_blocked_by_policy: true,
                allow_read_only_prompt_grant: false,
                reason: format!("Blocked by local app policy: {reason}."),
                initial_status: PermissionRequestStatus::BlockedByPolicy,
            };
        }
    }

    if action_norm == "computer.interact" {
        if let Some(reason) = is_dangerous_computer_action(params) {
            return ActionPolicyEvaluation {
                effective_risk: PermissionRiskLevel::CriticalMutation,
                requires_explicit_grant: false,
                requires_human_approval: false,
                is_auto_permitted: false,
                is_blocked_by_policy: true,
                allow_read_only_prompt_grant: false,
                reason: format!("Blocked by Computer Agent security policy: {reason}."),
                initial_status: PermissionRequestStatus::BlockedByPolicy,
            };
        }
    }

    if action_norm == "computer.run_task" {
        if let Some(reason) = is_dangerous_computer_run_task(params) {
            return ActionPolicyEvaluation {
                effective_risk: PermissionRiskLevel::CriticalMutation,
                requires_explicit_grant: false,
                requires_human_approval: false,
                is_auto_permitted: false,
                is_blocked_by_policy: true,
                allow_read_only_prompt_grant: false,
                reason: format!("Blocked by Computer Agent task security policy: {reason}."),
                initial_status: PermissionRequestStatus::BlockedByPolicy,
            };
        }
    }

    let known_action = matches!(
        action_norm,
        "app.open_local"
            | "ai.orchestrate"
            | "study.execute"
            | "mission.query"
            | "mission.execute"
            | "workflow.query"
            | "workflow.create"
            | "workflow.execute"
            | "computer.perceive"
            | "computer.interact"
            | "computer.run_task"
            | "orchestration.plan"
            | "orchestration.query"
            | "orchestration.execute"
            | "orchestration.cancel"
            | "mcp.list_tools"
            | "mcp.call_tool"
            | "memory.recall"
            | "memory.save"
    );
    if !known_action {
        return ActionPolicyEvaluation {
            effective_risk: PermissionRiskLevel::CriticalMutation,
            requires_explicit_grant: false,
            requires_human_approval: false,
            is_auto_permitted: false,
            is_blocked_by_policy: true,
            allow_read_only_prompt_grant: false,
            reason: format!("Action `{action_norm}` is not registered in policy catalog."),
            initial_status: PermissionRequestStatus::BlockedByPolicy,
        };
    }

    let floor = authoritative_floor_risk(action_norm, Some(params));
    let parsed_claimed = claimed_risk_raw.and_then(PermissionRiskLevel::parse_lossy);
    if let Some(raw) = claimed_risk_raw {
        if parsed_claimed.is_none() {
            return ActionPolicyEvaluation {
                effective_risk: PermissionRiskLevel::CriticalMutation,
                requires_explicit_grant: false,
                requires_human_approval: false,
                is_auto_permitted: false,
                is_blocked_by_policy: true,
                allow_read_only_prompt_grant: false,
                reason: format!("Fail-closed: unrecognized risk level `{raw}`."),
                initial_status: PermissionRequestStatus::BlockedByPolicy,
            };
        }
    }

    let effective_risk = match parsed_claimed {
        Some(claimed) => floor.max(claimed),
        None => floor,
    };

    if effective_risk == PermissionRiskLevel::CriticalMutation {
        return ActionPolicyEvaluation {
            effective_risk,
            requires_explicit_grant: false,
            requires_human_approval: false,
            is_auto_permitted: false,
            is_blocked_by_policy: true,
            allow_read_only_prompt_grant: false,
            reason: "Critical destructive mutations are unconditionally blocked by policy.".to_string(),
            initial_status: PermissionRequestStatus::BlockedByPolicy,
        };
    }

    if effective_risk == PermissionRiskLevel::ReadOnly {
        return ActionPolicyEvaluation {
            effective_risk,
            requires_explicit_grant: false,
            requires_human_approval: false,
            is_auto_permitted: true,
            is_blocked_by_policy: false,
            allow_read_only_prompt_grant: false,
            reason: "Read-only action permitted automatically by policy.".to_string(),
            initial_status: PermissionRequestStatus::Available,
        };
    }

    // Read-only AI prompt queries can use an explicit PermissionGateway-evaluated read-only grant ONLY if
    // the action is `ai.orchestrate` and has no mutation markers. `app.open_local`, `workflow.execute`,
    // `computer.interact`, and `orchestration.execute` NEVER allow read-only bypass.
    let allow_read_only_prompt_grant = action_norm == "ai.orchestrate";
    let requires_human_approval = matches!(
        action_norm,
        "app.open_local"
            | "workflow.execute"
            | "computer.interact"
            | "orchestration.execute"
            | "mcp.call_tool"
    ) || effective_risk == PermissionRiskLevel::HighRiskMutation;

    ActionPolicyEvaluation {
        effective_risk,
        requires_explicit_grant: true,
        requires_human_approval,
        is_auto_permitted: false,
        is_blocked_by_policy: false,
        allow_read_only_prompt_grant,
        reason: if requires_human_approval {
            format!("Action `{action_norm}` requires explicit human authorization.")
        } else {
            format!("Protected action `{action_norm}` requires valid PermissionGateway grant.")
        },
        initial_status: PermissionRequestStatus::WaitingForUser,
    }
}

/// Evaluates risk classification + tool allowlists fail-closed.
pub fn evaluate_permission_policy(
    tool_name: &str,
    requested_operation: &str,
    risk_raw: &str,
) -> PolicyEvaluation {
    if let Some(reason) = is_destructive_operation(requested_operation) {
        return PolicyEvaluation {
            is_eligible_for_human_approval: false,
            is_auto_permitted: false,
            is_blocked_by_policy: true,
            reason: format!("Blocked by Sentinel security policy: {reason}."),
            initial_status: PermissionRequestStatus::BlockedByPolicy,
        };
    }

    let Some(claimed_risk) = PermissionRiskLevel::parse_lossy(risk_raw) else {
        return PolicyEvaluation {
            is_eligible_for_human_approval: false,
            is_auto_permitted: false,
            is_blocked_by_policy: true,
            reason: format!("Fail-closed: unrecognized risk level `{risk_raw}`."),
            initial_status: PermissionRequestStatus::BlockedByPolicy,
        };
    };

    // Never allow a caller to downgrade a protected tool/action to READ_ONLY.
    let floor = authoritative_floor_risk(tool_name, None);
    let risk = claimed_risk.max(floor);

    match risk {
        PermissionRiskLevel::CriticalMutation => PolicyEvaluation {
            is_eligible_for_human_approval: false,
            is_auto_permitted: false,
            is_blocked_by_policy: true,
            reason: "Critical destructive mutations are unconditionally blocked by policy."
                .to_string(),
            initial_status: PermissionRequestStatus::BlockedByPolicy,
        },
        PermissionRiskLevel::ReadOnly => PolicyEvaluation {
            is_eligible_for_human_approval: false,
            is_auto_permitted: true,
            is_blocked_by_policy: false,
            reason: "Read-only inspection permitted automatically.".to_string(),
            initial_status: PermissionRequestStatus::Available,
        },
        PermissionRiskLevel::LowRiskMutation => PolicyEvaluation {
            is_eligible_for_human_approval: true,
            is_auto_permitted: false,
            is_blocked_by_policy: false,
            reason: "Low-risk mutation eligible for JIT human approval.".to_string(),
            initial_status: PermissionRequestStatus::WaitingForUser,
        },
        PermissionRiskLevel::HighRiskMutation => {
            let normalized = tool_name.trim().to_ascii_lowercase();
            if AUTHORIZED_HIGH_RISK_TOOLS.contains(&normalized.as_str()) {
                PolicyEvaluation {
                    is_eligible_for_human_approval: true,
                    is_auto_permitted: false,
                    is_blocked_by_policy: false,
                    reason: "Controlled high-risk tool requires explicit human authorization."
                        .to_string(),
                    initial_status: PermissionRequestStatus::WaitingForUser,
                }
            } else {
                PolicyEvaluation {
                    is_eligible_for_human_approval: false,
                    is_auto_permitted: false,
                    is_blocked_by_policy: true,
                    reason: format!("High-risk tool `{tool_name}` is not cataloged for elevation."),
                    initial_status: PermissionRequestStatus::BlockedByPolicy,
                }
            }
        }
    }
}

/// Exports canonical Rust policy catalog for verification/bridge synchronization.
pub fn policy_catalog_snapshot() -> Value {
    serde_json::json!({
        "authorized_high_risk_tools": AUTHORIZED_HIGH_RISK_TOOLS,
        "read_only_study_tools": READ_ONLY_STUDY_TOOLS,
        "destructive_pattern_count": DESTRUCTIVE_PATTERNS.len(),
        "authoritative_owner": "rust_permission_gateway",
    })
}
