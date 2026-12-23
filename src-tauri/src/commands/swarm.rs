//! Native Tauri IPC commands for Parallel Agent Swarms (`MultiModuleOrchestrator`).
//!
//! Routes all swarm planning, execution, inspection, and cancellation through the
//! authoritative Rust `ActionBus` and `PermissionGateway` without bypassing security checks.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::State;

use crate::commands::media::RuntimeServices;
use crate::error::AppError;
use crate::workers::action_bus::ActionState;

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SwarmLaunchPayload {
    pub goal: String,
    #[serde(default)]
    pub roles: Option<Vec<String>>,
    #[serde(default)]
    pub max_concurrency: Option<u64>,
    #[serde(default)]
    pub include_browser_qa: Option<bool>,
    #[serde(default)]
    pub include_document_synthesis: Option<bool>,
    #[serde(default)]
    pub auto_execute: Option<bool>,
    #[serde(default)]
    pub reasoning_mode: Option<String>,
    #[serde(default)]
    pub llm_provider: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SwarmLaunchResponse {
    pub run_id: String,
    pub status: String,
    pub operation_id: Option<String>,
    pub run: Value,
    pub execution_started: bool,
    pub awaiting_approval: bool,
}

#[tauri::command]
pub async fn swarm_launch(
    services: State<'_, RuntimeServices>,
    payload: SwarmLaunchPayload,
) -> Result<SwarmLaunchResponse, AppError> {
    let goal = payload.goal.trim().to_string();
    if goal.len() < 4 {
        return Err(AppError::new(
            "INVALID_SWARM_GOAL",
            "Descreve um objetivo com pelo menos 4 caracteres para lançar o Agent Swarm.",
        ));
    }

    let max_conc = payload.max_concurrency.unwrap_or(4).clamp(1, 6);
    let reasoning_mode = payload
        .reasoning_mode
        .as_deref()
        .map(str::trim)
        .filter(|s| matches!(*s, "auto" | "fast" | "deep" | "off"))
        .unwrap_or("auto")
        .to_string();
    let llm_provider = payload
        .llm_provider
        .as_deref()
        .map(str::trim)
        .filter(|s| matches!(*s, "auto" | "gemini" | "ollama"))
        .unwrap_or("auto")
        .to_string();
    let mut plan_params = json!({
        "goal": goal,
        "auto_decompose": true,
        "execution_mode": "parallel_swarm",
        "max_concurrency": max_conc,
        "include_browser_qa": payload.include_browser_qa.unwrap_or(true),
        "include_document_synthesis": payload.include_document_synthesis.unwrap_or(true),
        "reasoning_mode": reasoning_mode,
        "llm_provider": llm_provider,
    });
    if let Some(ref roles) = payload.roles {
        if !roles.is_empty() {
            plan_params["swarm_roles"] = json!(roles);
        }
    }

    let planned = services
        .action_bus
        .dispatch_from_ui("orchestration.plan", plan_params, None, None, false)
        .await;

    if planned.state != ActionState::Succeeded {
        let err = planned.error.as_ref();
        return Err(AppError::new(
            err.map(|e| e.code.as_str()).unwrap_or("SWARM_PLAN_FAILED"),
            err.map(|e| e.message.as_str())
                .unwrap_or("Falha ao decompor o objetivo em subagentes paralelos."),
        ));
    }

    let res_val = planned.result.unwrap_or_else(|| json!({}));
    let run_id = res_val
        .get("run_id")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let run_obj = res_val.get("run").cloned().unwrap_or_else(|| json!({}));

    let auto_execute = payload.auto_execute.unwrap_or(true);
    if !auto_execute || run_id.is_empty() {
        return Ok(SwarmLaunchResponse {
            run_id,
            status: run_obj
                .get("status")
                .and_then(Value::as_str)
                .unwrap_or("PLANNED")
                .to_string(),
            operation_id: planned.operation_id,
            run: run_obj,
            execution_started: false,
            awaiting_approval: false,
        });
    }

    // Verify whether all decomposed swarm steps are READ_ONLY before issuing a scoped UI launch grant.
    // Mutating steps still enforce full HITL approval inside Rust PermissionGateway.
    let all_read_only = run_obj
        .get("steps")
        .and_then(Value::as_array)
        .map(|steps| {
            !steps.is_empty()
                && steps.iter().all(|s| {
                    !s.get("mutating").and_then(Value::as_bool).unwrap_or(true)
                        && s.get("risk_level")
                            .and_then(Value::as_str)
                            .unwrap_or("HIGH_RISK_MUTATION")
                            == "READ_ONLY"
                })
        })
        .unwrap_or(false);

    let exec_params = json!({
        "run_id": run_id,
        "parallel_waves": true,
        "max_concurrency": max_conc,
        "reasoning_mode": reasoning_mode,
        "llm_provider": llm_provider,
    });

    if !all_read_only {
        let (req_rec, _) = services
            .permissions
            .create_scoped_request(
                "orchestration.execute",
                "execute_parallel_swarm",
                format!("Executar Agent Swarm com etapas mutáveis: {goal}"),
                "HIGH_RISK_MUTATION",
                vec![format!("swarm:{run_id}")],
                None,
                None,
                Some("ui".to_string()),
                Some("ui".to_string()),
                Some("orchestration.execute".to_string()),
                planned.operation_id.clone(),
                None,
                Some(&exec_params),
                None,
            )
            .await
            .map_err(|e| AppError::new("PERMISSION_REQUEST_FAILED", e))?;
        return Ok(SwarmLaunchResponse {
            run_id,
            status: "WAITING_APPROVAL".to_string(),
            operation_id: Some(req_rec.request_id),
            run: run_obj,
            execution_started: false,
            awaiting_approval: true,
        });
    }

    let (req_rec, _) = services
        .permissions
        .create_scoped_request(
            "orchestration.execute",
            "execute_read_only_swarm",
            format!("Execução paralela read-only iniciada pelo operador: {goal}"),
            "HIGH_RISK_MUTATION",
            vec![format!("swarm:{run_id}")],
            None,
            None,
            Some("ui".to_string()),
            Some("ui".to_string()),
            Some("orchestration.execute".to_string()),
            planned.operation_id.clone(),
            None,
            Some(&exec_params),
            None,
        )
        .await
        .map_err(|e| AppError::new("PERMISSION_REQUEST_FAILED", e))?;

    services
        .permissions
        .approve_request(
            &req_rec.request_id,
            "ui_operator_swarm_launch",
            "allow_once",
            None,
            None,
        )
        .await
        .map_err(|e| AppError::new("PERMISSION_APPROVE_FAILED", e))?;

    let exec_res = services
        .action_bus
        .dispatch_from_ui(
            "orchestration.execute",
            exec_params,
            Some(&req_rec.request_id),
            None,
            true,
        )
        .await;

    let started = matches!(
        exec_res.state,
        ActionState::Accepted | ActionState::Running | ActionState::Succeeded
    );
    Ok(SwarmLaunchResponse {
        run_id,
        status: if started {
            "RUNNING".to_string()
        } else {
            exec_res.state.as_str().to_string()
        },
        operation_id: exec_res.operation_id,
        run: run_obj,
        execution_started: started,
        awaiting_approval: exec_res.state == ActionState::WaitingApproval,
    })
}

#[tauri::command]
pub async fn swarm_list_runs(
    services: State<'_, RuntimeServices>,
    limit: Option<u64>,
) -> Result<Value, AppError> {
    let res = services
        .action_bus
        .dispatch_from_ui(
            "orchestration.query",
            json!({ "operation": "list", "limit": limit.unwrap_or(20).clamp(1, 50) }),
            None,
            None,
            false,
        )
        .await;
    if res.state != ActionState::Succeeded {
        let err = res.error.as_ref();
        return Err(AppError::new(
            err.map(|e| e.code.as_str()).unwrap_or("SWARM_LIST_FAILED"),
            err.map(|e| e.message.as_str())
                .unwrap_or("Falha ao listar execuções de Agent Swarms."),
        ));
    }
    Ok(res.result.unwrap_or_else(|| json!({ "runs": [], "count": 0 })))
}

#[tauri::command]
pub async fn swarm_get_run(
    services: State<'_, RuntimeServices>,
    run_id: String,
) -> Result<Value, AppError> {
    let res = services
        .action_bus
        .dispatch_from_ui(
            "orchestration.query",
            json!({ "operation": "get", "run_id": run_id }),
            None,
            None,
            false,
        )
        .await;
    if res.state != ActionState::Succeeded {
        let err = res.error.as_ref();
        return Err(AppError::new(
            err.map(|e| e.code.as_str()).unwrap_or("SWARM_GET_FAILED"),
            err.map(|e| e.message.as_str())
                .unwrap_or("Execução de Agent Swarm não encontrada."),
        ));
    }
    Ok(res.result.unwrap_or_else(|| json!({})))
}

#[tauri::command]
pub async fn swarm_cancel_run(
    services: State<'_, RuntimeServices>,
    run_id: String,
    step_id: Option<String>,
    reason: Option<String>,
) -> Result<Value, AppError> {
    let mut params = json!({
        "run_id": run_id,
        "reason": reason.unwrap_or_else(|| "Cancelado pelo utilizador na vista Agent Swarms.".to_string()),
    });
    if let Some(sid) = step_id.filter(|s| !s.trim().is_empty()) {
        params["step_id"] = json!(sid);
    }
    let res = services
        .action_bus
        .dispatch_from_ui("orchestration.cancel", params, None, None, false)
        .await;
    if res.state != ActionState::Succeeded {
        let err = res.error.as_ref();
        return Err(AppError::new(
            err.map(|e| e.code.as_str()).unwrap_or("SWARM_CANCEL_FAILED"),
            err.map(|e| e.message.as_str())
                .unwrap_or("Falha ao cancelar execução do Agent Swarm."),
        ));
    }
    Ok(res.result.unwrap_or_else(|| json!({ "ok": true })))
}

#[tauri::command]
pub async fn swarm_llm_status(
    services: State<'_, RuntimeServices>,
    reasoning_mode: Option<String>,
    llm_provider: Option<String>,
    max_concurrency: Option<u64>,
) -> Result<Value, AppError> {
    let mode = reasoning_mode
        .as_deref()
        .map(str::trim)
        .filter(|s| matches!(*s, "auto" | "fast" | "deep" | "off"))
        .unwrap_or("auto");
    let provider = llm_provider
        .as_deref()
        .map(str::trim)
        .filter(|s| matches!(*s, "auto" | "gemini" | "ollama"))
        .unwrap_or("auto");
    let conc = max_concurrency.unwrap_or(4).clamp(1, 4);

    let res = services
        .action_bus
        .dispatch_from_ui(
            "orchestration.query",
            json!({
                "operation": "llm_status",
                "reasoning_mode": mode,
                "llm_provider": provider,
                "max_concurrency": conc,
            }),
            None,
            None,
            false,
        )
        .await;
    if res.state == ActionState::Succeeded {
        if let Some(val) = res.result {
            return Ok(val);
        }
    }

    // Honest local fallback reading only non-secret presence from environment/.env
    let mut gemini_configured = std::env::var("GEMINI_API_KEY")
        .ok()
        .map(|v| !v.trim().is_empty())
        .unwrap_or(false);
    let mut gemini_model = std::env::var("GEMINI_SWARM_MODEL")
        .or_else(|_| std::env::var("GEMINI_CREW_MODEL"))
        .or_else(|_| std::env::var("GEMINI_MODEL"))
        .unwrap_or_else(|_| "gemini-2.5-flash".to_string())
        .replace("gemini/", "");
    let mut ollama_model =
        std::env::var("OLLAMA_MODEL").unwrap_or_else(|_| "qwen3.5:9b".to_string());
    let env_path = services.project_root.join(".env");
    if let Ok(raw) = std::fs::read_to_string(&env_path) {
        for line in raw.lines() {
            let trimmed = line.trim();
            if trimmed.is_empty() || trimmed.starts_with('#') {
                continue;
            }
            if let Some((k, v)) = trimmed.split_once('=') {
                let key = k.trim();
                let val = v.trim().trim_matches('"').trim_matches('\'');
                if key == "GEMINI_API_KEY" && !val.is_empty() {
                    gemini_configured = true;
                } else if (key == "GEMINI_SWARM_MODEL" || key == "GEMINI_CREW_MODEL")
                    && !val.is_empty()
                {
                    gemini_model = val.replace("gemini/", "");
                } else if key == "OLLAMA_MODEL" && !val.is_empty() {
                    ollama_model = val.to_string();
                }
            }
        }
    }
    let resolved_provider = if mode == "off" {
        "none"
    } else if provider == "gemini" || (provider == "auto" && gemini_configured) {
        "gemini"
    } else {
        "ollama"
    };
    let effective_mode = if mode == "auto" {
        if resolved_provider == "gemini" {
            "deep"
        } else {
            "fast"
        }
    } else {
        mode
    };
    Ok(json!({
        "requested_reasoning_mode": mode,
        "reasoning_mode": effective_mode,
        "requested_provider": provider,
        "resolved_provider": resolved_provider,
        "resolved_model": match resolved_provider {
            "gemini" => Value::String(gemini_model.clone()),
            "ollama" => Value::String(ollama_model.clone()),
            _ => Value::Null,
        },
        "llm_concurrency": match resolved_provider {
            "gemini" => conc,
            "ollama" => 1,
            _ => 0,
        },
        "vram_guard_active": resolved_provider == "ollama",
        "gemini_configured": gemini_configured,
        "gemini_model": gemini_model,
        "ollama_model": ollama_model,
    }))
}
