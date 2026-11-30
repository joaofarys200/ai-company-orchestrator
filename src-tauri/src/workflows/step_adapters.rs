//! Concrete step execution adapters and trait abstraction for the Workflow DAG Executor.
//!
//! Covers all built-in node types: Triggers, Logic, Data, Approvals, Outputs,
//! confined Rust Integrations (Filesystem, Obsidian, Git Local, Test Runner),
//! Worker-delegated AI Agents & SSRF-guarded HTTP/GitHub REST, Mission steps,
//! and validated Custom Node primitive pipelines.

use std::collections::HashMap;
use std::future::Future;
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::sync::{Arc, Weak};
use std::time::Duration;

use rusqlite::params;
use serde_json::{json, Value};

use crate::knowledge::vault::{
    ensure_path_outside_configured_vault, ensure_vault_writable_for_project, list_notes,
    read_note_payload, resolve_vault_root, resolve_vault_root_for_write, save_note_events,
};
use crate::permissions::path_jail::{is_blocked_system_path, resolve_confined_path};
use crate::process::command_guard::{execute_guarded_command, validate_command_argv};
use crate::protocol::ssrf_guard::validate_and_resolve_remote_url;
use crate::storage::atomic_fs::atomic_write_string;
use crate::storage::study_store::StudyStore;
use crate::workers::supervisor::{WorkerPoolRole, WorkerSupervisor};
use crate::workflows::approval_manager::PendingApprovalSpec;
use crate::workflows::condition_engine::{
    evaluate_node_condition, render_json_templates, render_template, resolve_value_or_length,
};
use crate::workflows::monitor::WorkflowMonitor;
use crate::workflows::persistence::WorkflowPersistence;
use crate::workflows::registry::NodeRegistry;
use crate::workflows::types::{NodeTypeContract, WorkflowNodeDef};

#[derive(Debug, Clone)]
pub struct StepExecutionContext {
    pub run_id: String,
    pub workflow_id: String,
    pub version_id: String,
    pub mode: String, // "live" | "test"
    pub node: WorkflowNodeDef,
    pub upstream_outputs: HashMap<String, Value>,
    pub run_context: Value,
    pub approval_override: Option<ApprovalDecisionInfo>,
    pub action_bus: Option<Weak<crate::workers::action_bus::ActionBus>>,
    pub cancel_rx: tokio::sync::watch::Receiver<bool>,
}

#[derive(Debug, Clone)]
pub struct ApprovalDecisionInfo {
    pub approved: bool,
    pub decided_by: String,
    pub note: Option<String>,
    pub permission_request_id: Option<String>,
}

#[derive(Debug, Clone)]
pub enum StepOutcome {
    Completed {
        output: Value,
        active_ports: Option<Vec<String>>,
        logs: Vec<String>,
    },
    WaitingApproval {
        approval: PendingApprovalSpec,
        logs: Vec<String>,
    },
    Failed {
        error: String,
        retryable: bool,
        logs: Vec<String>,
    },
}

pub type StepFuture<'a> = Pin<Box<dyn Future<Output = StepOutcome> + Send + 'a>>;

pub trait StepExecutor: Send + Sync {
    fn execute<'a>(&'a self, ctx: StepExecutionContext) -> StepFuture<'a>;
}

/// Production step executor wired to Rust native subsystems and `WorkerSupervisor`.
#[derive(Clone)]
pub struct DefaultStepExecutor {
    pub project_root: PathBuf,
    pub persistence: WorkflowPersistence,
    pub monitor: WorkflowMonitor,
    pub workers: Option<Arc<WorkerSupervisor>>,
    pub study_store: Option<Arc<StudyStore>>,
    pub registry: NodeRegistry,
}

impl StepExecutor for DefaultStepExecutor {
    fn execute<'a>(&'a self, ctx: StepExecutionContext) -> StepFuture<'a> {
        Box::pin(async move { self.execute_inner(ctx, 0).await })
    }
}

impl DefaultStepExecutor {
    fn execute_inner<'a>(
        &'a self,
        ctx: StepExecutionContext,
        custom_depth: usize,
    ) -> Pin<Box<dyn Future<Output = StepOutcome> + Send + 'a>> {
        Box::pin(async move {
            let ntype = ctx.node.node_type.as_str();
            let config = &ctx.node.config;
            let eval_ctx = build_eval_context(&ctx);

            if ntype.starts_with("trigger.") {
                return StepOutcome::Completed {
                    output: json!({
                        "trigger_kind": ntype,
                        "mode": ctx.mode,
                        "payload": eval_ctx.get("trigger").cloned().unwrap_or(json!({})),
                    }),
                    active_ports: None,
                    logs: vec![format!("Trigger `{}` ativado.", ctx.node.label)],
                };
            }

            if ntype.starts_with("custom.") {
                if custom_depth >= 1 {
                    return StepOutcome::Failed {
                        error: "Nested custom primitive recursion blocked".to_string(),
                        retryable: false,
                        logs: Vec::new(),
                    };
                }
                return self.execute_custom_node(ctx, eval_ctx).await;
            }

            match ntype {
                // ── LOGIC ─────────────────────────────────────────────────────
                "logic.if_else" => self.exec_if_else(&ctx.node, &eval_ctx),
                "logic.switch" => self.exec_switch(&ctx.node, &eval_ctx),
                "logic.compare" => self.exec_compare(&ctx.node, &eval_ctx),
                "logic.merge" => self.exec_merge(&ctx),
                "logic.delay" => self.exec_delay(&ctx).await,

                // ── DATA ──────────────────────────────────────────────────────
                "data.query" => self.exec_data_query(config, &eval_ctx).await,
                "data.transform" => {
                    let mapping = config.get("mapping").cloned().unwrap_or(json!({}));
                    let rendered = render_json_templates(&mapping, &eval_ctx);
                    StepOutcome::Completed {
                        output: rendered,
                        active_ports: None,
                        logs: vec!["Transformação de dados concluída.".to_string()],
                    }
                }
                "data.filter" => self.exec_data_filter(config, &eval_ctx),
                "data.store" => self.exec_data_store(&ctx, config, &eval_ctx).await,

                // ── HUMAN APPROVAL ────────────────────────────────────────────
                "approval.gate" => self.exec_approval_gate(&ctx, config, &eval_ctx),

                // ── OUTPUTS ───────────────────────────────────────────────────
                "output.report" => self.exec_output_report(&ctx, config, &eval_ctx).await,
                "output.save_file" => self.exec_output_save_file(&ctx, config, &eval_ctx),
                "output.notify" => self.exec_output_notify(&ctx, config, &eval_ctx).await,

                // ── INTEGRATIONS ──────────────────────────────────────────────
                "integration.filesystem" => self.exec_filesystem(&ctx, config, &eval_ctx),
                "integration.obsidian" => self.exec_obsidian(&ctx, config, &eval_ctx),
                "integration.git_local" => self.exec_git_local(config, &eval_ctx).await,
                "integration.test_runner" => self.exec_test_runner(&ctx, config, &eval_ctx).await,
                "integration.github" => self.exec_github_rest(config, &eval_ctx).await,
                "integration.http_request" => self.exec_http_request(&ctx, config, &eval_ctx).await,
                "action.dispatch" => self.exec_action_dispatch(&ctx, config, &eval_ctx).await,

                // ── AI & AGENTS ───────────────────────────────────────────────
                "agent.alex" | "agent.clara" | "agent.devon" | "agent.quinn" | "agent.auto" => {
                    self.exec_ai_agent(&ctx, config, &eval_ctx).await
                }

                // ── MISSIONS ──────────────────────────────────────────────────
                "mission.create" | "mission.execute" | "mission.status" | "mission.wait" => {
                    self.exec_mission_step(&ctx, config, &eval_ctx).await
                }

                unknown => StepOutcome::Failed {
                    error: format!("Tipo de nó não suportado pelo motor Rust: `{unknown}`"),
                    retryable: false,
                    logs: Vec::new(),
                },
            }
        })
    }

    async fn execute_custom_node(
        &self,
        ctx: StepExecutionContext,
        mut eval_ctx: Value,
    ) -> StepOutcome {
        let custom_list = self
            .persistence
            .list_custom_node_types()
            .await
            .unwrap_or_default();
        let Some(contract) = custom_list
            .into_iter()
            .find(|c| c.type_id == ctx.node.node_type)
        else {
            return StepOutcome::Failed {
                error: format!("Nó personalizado não encontrado: `{}`", ctx.node.node_type),
                retryable: false,
                logs: Vec::new(),
            };
        };

        if let Err(err) = self.registry.validate_custom_node_contract(&contract) {
            return StepOutcome::Failed {
                error: format!("Contrato de nó personalizado inválido: {err}"),
                retryable: false,
                logs: Vec::new(),
            };
        }

        let pipeline = contract.primitive_pipeline.unwrap_or_default();
        let mut logs = vec![format!("A executar nó personalizado `{}` ({} passos)", contract.name, pipeline.len())];
        let mut last_output = Value::Null;

        for (idx, prim) in pipeline.iter().enumerate() {
            // Merge node params + previous step output into evaluation scope for pipeline templates
            let mut merged_scope = eval_ctx.as_object().cloned().unwrap_or_default();
            merged_scope.insert("params".to_string(), ctx.node.config.clone());
            merged_scope.insert("prev_step_output".to_string(), last_output.clone());
            let scope_val = Value::Object(merged_scope);

            let rendered_cfg = render_json_templates(&prim.config_template, &scope_val);
            let sub_node = WorkflowNodeDef {
                node_key: format!("{}_p{}", ctx.node.node_key, idx),
                node_type: prim.primitive_type.clone(),
                category: "custom".to_string(),
                label: format!("{} [{}]", ctx.node.label, idx + 1),
                description: String::new(),
                config: rendered_cfg,
                pos_x: 0.0,
                pos_y: 0.0,
                timeout_secs: ctx.node.timeout_secs,
                retry_max: 0,
                retry_backoff_ms: 500,
            };
            let sub_ctx = StepExecutionContext {
                node: sub_node,
                approval_override: ctx.approval_override.clone(),
                ..ctx.clone()
            };
            match self.execute_inner(sub_ctx, 1).await {
                StepOutcome::Completed {
                    output,
                    logs: sub_logs,
                    ..
                } => {
                    logs.extend(sub_logs);
                    last_output = output.clone();
                    if let Some(obj) = eval_ctx.as_object_mut() {
                        obj.insert("prev_step_output".to_string(), output);
                    }
                }
                other => return other,
            }
        }

        StepOutcome::Completed {
            output: last_output,
            active_ports: None,
            logs,
        }
    }

    fn exec_if_else(&self, node: &WorkflowNodeDef, eval_ctx: &Value) -> StepOutcome {
        match evaluate_node_condition(&node.config, eval_ctx) {
            Ok(matched) => {
                let port = if matched { "true" } else { "false" }.to_string();
                StepOutcome::Completed {
                    output: json!({ "matched": matched, "branch": port }),
                    active_ports: Some(vec![port.clone()]),
                    logs: vec![format!("IF/ELSE avaliou para `{port}`")],
                }
            }
            Err(err) => StepOutcome::Failed {
                error: err,
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    fn exec_switch(&self, node: &WorkflowNodeDef, eval_ctx: &Value) -> StepOutcome {
        let path = node
            .config
            .get("path")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim();
        let val = resolve_value_or_length(eval_ctx, path);
        let mut matched_port = "default".to_string();

        if let Some(cases) = node.config.get("cases").and_then(Value::as_object) {
            for (port, expected) in cases {
                if &val == expected || val.to_string().trim_matches('"') == expected.to_string().trim_matches('"') {
                    matched_port = port.clone();
                    break;
                }
            }
        }

        StepOutcome::Completed {
            output: json!({ "value": val, "selected_port": matched_port }),
            active_ports: Some(vec![matched_port.clone()]),
            logs: vec![format!("Switch encaminhou para `{matched_port}`")],
        }
    }

    fn exec_compare(&self, node: &WorkflowNodeDef, eval_ctx: &Value) -> StepOutcome {
        match evaluate_node_condition(&node.config, eval_ctx) {
            Ok(matched) => StepOutcome::Completed {
                output: json!({ "matched": matched }),
                active_ports: None,
                logs: vec![format!("Comparação resultou em `{matched}`")],
            },
            Err(err) => StepOutcome::Failed {
                error: err,
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    fn exec_merge(&self, ctx: &StepExecutionContext) -> StepOutcome {
        let merged = Value::Object(
            ctx.upstream_outputs
                .iter()
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect(),
        );
        StepOutcome::Completed {
            output: json!({
                "upstream_count": ctx.upstream_outputs.len(),
                "merged": merged,
            }),
            active_ports: None,
            logs: vec![format!(
                "Merge concluído com {} ramos.",
                ctx.upstream_outputs.len()
            )],
        }
    }

    async fn exec_delay(&self, ctx: &StepExecutionContext) -> StepOutcome {
        let secs = ctx
            .node
            .config
            .get("seconds")
            .and_then(Value::as_u64)
            .unwrap_or(1)
            .clamp(0, 86_400);
        if secs == 0 {
            return StepOutcome::Completed {
                output: json!({ "waited_seconds": 0 }),
                active_ports: None,
                logs: vec!["Delay de 0s concluído.".to_string()],
            };
        }
        let mut cancel_rx = ctx.cancel_rx.clone();
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(secs)) => {
                StepOutcome::Completed {
                    output: json!({ "waited_seconds": secs }),
                    active_ports: None,
                    logs: vec![format!("Delay de {secs}s concluído.")],
                }
            }
            _ = cancel_rx.changed() => {
                StepOutcome::Failed {
                    error: "Delay cancelado cooperativamente".to_string(),
                    retryable: false,
                    logs: Vec::new(),
                }
            }
        }
    }

    async fn exec_data_query(&self, config: &Value, eval_ctx: &Value) -> StepOutcome {
        let dataset = config
            .get("dataset")
            .and_then(Value::as_str)
            .unwrap_or("workflow_runs")
            .trim();
        let limit = config
            .get("limit")
            .and_then(Value::as_i64)
            .unwrap_or(25)
            .clamp(1, 100);
        let filter = config
            .get("filter_key")
            .and_then(Value::as_str)
            .map(|s| render_template(s, eval_ctx))
            .unwrap_or_default();

        if dataset == "study_documents" {
            if let Some(ref study) = self.study_store {
                let docs = study.list_documents().await;
                let trimmed = docs
                    .into_iter()
                    .take(limit as usize)
                    .collect::<Vec<_>>();
                return StepOutcome::Completed {
                    output: json!({ "dataset": dataset, "items": trimmed }),
                    active_ports: None,
                    logs: vec!["Consulta ao catálogo Study concluída.".to_string()],
                };
            }
        }

        let dataset_owned = dataset.to_string();
        let filter_like = format!("%{}%", filter.trim());
        let rows_res = self
            .persistence
            .db()
            .read_with(move |conn| {
                let items: Vec<Value> = match dataset_owned.as_str() {
                    "sessions" => {
                        let mut stmt = conn
                            .prepare("SELECT id, name, status, created_at FROM sessions ORDER BY id DESC LIMIT ?1")
                            .map_err(|e| e.to_string())?;
                        let rows = stmt
                            .query_map(params![limit], |r| {
                                Ok(json!({"id": r.get::<_, i64>(0)?, "name": r.get::<_, String>(1)?, "status": r.get::<_, String>(2)?, "created_at": r.get::<_, String>(3)?}))
                            })
                            .map_err(|e| e.to_string())?
                            .collect::<Result<Vec<_>, _>>()
                            .map_err(|e| e.to_string())?;
                        rows
                    }
                    "messages" => {
                        let mut stmt = conn
                            .prepare("SELECT id, session_id, sender, content, timestamp FROM messages WHERE content LIKE ?1 ORDER BY id DESC LIMIT ?2")
                            .map_err(|e| e.to_string())?;
                        let rows = stmt
                            .query_map(params![filter_like, limit], |r| {
                                Ok(json!({"id": r.get::<_, i64>(0)?, "session_id": r.get::<_, i64>(1)?, "sender": r.get::<_, String>(2)?, "content": r.get::<_, String>(3)?, "timestamp": r.get::<_, String>(4)?}))
                            })
                            .map_err(|e| e.to_string())?
                            .collect::<Result<Vec<_>, _>>()
                            .map_err(|e| e.to_string())?;
                        rows
                    }
                    "projects" => {
                        let mut stmt = conn
                            .prepare("SELECT id, session_id, name, description, created_at FROM projects ORDER BY id DESC LIMIT ?1")
                            .map_err(|e| e.to_string())?;
                        let rows = stmt
                            .query_map(params![limit], |r| {
                                Ok(json!({"id": r.get::<_, i64>(0)?, "session_id": r.get::<_, i64>(1)?, "name": r.get::<_, String>(2)?, "description": r.get::<_, Option<String>>(3)?, "created_at": r.get::<_, String>(4)?}))
                            })
                            .map_err(|e| e.to_string())?
                            .collect::<Result<Vec<_>, _>>()
                            .map_err(|e| e.to_string())?;
                        rows
                    }
                    "compounding_memory" => {
                        let mut stmt = conn
                            .prepare("SELECT rule_key, description, correction, created_at FROM compounding_memory ORDER BY id DESC LIMIT ?1")
                            .map_err(|e| e.to_string())?;
                        let rows = stmt
                            .query_map(params![limit], |r| {
                                Ok(json!({"rule_key": r.get::<_, Option<String>>(0)?, "description": r.get::<_, Option<String>>(1)?, "correction": r.get::<_, Option<String>>(2)?, "created_at": r.get::<_, String>(3)?}))
                            })
                            .map_err(|e| e.to_string())?
                            .collect::<Result<Vec<_>, _>>()
                            .map_err(|e| e.to_string())?;
                        rows
                    }
                    "workflow_artifacts" => {
                        let mut stmt = conn
                            .prepare("SELECT id, run_id, node_key, artifact_kind, title, created_at FROM workflow_artifacts ORDER BY created_at DESC LIMIT ?1")
                            .map_err(|e| e.to_string())?;
                        let rows = stmt
                            .query_map(params![limit], |r| {
                                Ok(json!({"id": r.get::<_, String>(0)?, "run_id": r.get::<_, String>(1)?, "node_key": r.get::<_, String>(2)?, "artifact_kind": r.get::<_, String>(3)?, "title": r.get::<_, String>(4)?, "created_at": r.get::<_, String>(5)?}))
                            })
                            .map_err(|e| e.to_string())?
                            .collect::<Result<Vec<_>, _>>()
                            .map_err(|e| e.to_string())?;
                        rows
                    }
                    _ => {
                        let mut stmt = conn
                            .prepare("SELECT id, workflow_id, status, mode, created_at FROM workflow_runs ORDER BY created_at DESC LIMIT ?1")
                            .map_err(|e| e.to_string())?;
                        let rows = stmt
                            .query_map(params![limit], |r| {
                                Ok(json!({"id": r.get::<_, String>(0)?, "workflow_id": r.get::<_, String>(1)?, "status": r.get::<_, String>(2)?, "mode": r.get::<_, String>(3)?, "created_at": r.get::<_, String>(4)?}))
                            })
                            .map_err(|e| e.to_string())?
                            .collect::<Result<Vec<_>, _>>()
                            .map_err(|e| e.to_string())?;
                        rows
                    }
                };
                Ok(items)
            })
            .await;

        match rows_res {
            Ok(items) => StepOutcome::Completed {
                output: json!({ "dataset": dataset, "count": items.len(), "items": items }),
                active_ports: None,
                logs: vec![format!("Consulta `{dataset}` retornou {} registos.", items.len())],
            },
            Err(err) => StepOutcome::Failed {
                error: err,
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    fn exec_data_filter(&self, config: &Value, eval_ctx: &Value) -> StepOutcome {
        let items_path = config.get("items_path").and_then(Value::as_str).unwrap_or("");
        let arr_val = resolve_value_or_length(eval_ctx, items_path);
        let Some(items) = arr_val.as_array() else {
            return StepOutcome::Failed {
                error: format!("Caminho `{items_path}` não devolveu uma lista JSON"),
                retryable: false,
                logs: Vec::new(),
            };
        };
        let limit = config
            .get("limit")
            .and_then(Value::as_u64)
            .unwrap_or(50) as usize;
        let mut out = Vec::new();
        for item in items {
            let item_scope = json!({
                "item": item,
                "steps": eval_ctx.get("steps").cloned().unwrap_or(json!({})),
            });
            // Support direct field path relative to item as well
            let field_path = config.get("path").and_then(Value::as_str).unwrap_or("");
            let op_cfg = json!({
                "path": if field_path.starts_with("item.") { field_path.to_string() } else { format!("item.{field_path}") },
                "operator": config.get("operator").cloned().unwrap_or(json!("not_empty")),
                "value": config.get("value").cloned().unwrap_or(Value::Null),
            });
            let merged_item_ctx = if let Value::Object(obj) = item {
                let mut m = obj.clone();
                m.insert("item".to_string(), item.clone());
                Value::Object(m)
            } else {
                item_scope
            };
            if evaluate_node_condition(&op_cfg, &merged_item_ctx).unwrap_or(false) {
                out.push(item.clone());
                if out.len() >= limit {
                    break;
                }
            }
        }
        StepOutcome::Completed {
            output: json!({ "count": out.len(), "items": out }),
            active_ports: None,
            logs: vec![format!("Filtro devolveu {} itens.", out.len())],
        }
    }

    async fn exec_data_store(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let title = render_template(
            config.get("title").and_then(Value::as_str).unwrap_or("Workflow Data"),
            eval_ctx,
        );
        let kind = config
            .get("artifact_kind")
            .and_then(Value::as_str)
            .unwrap_or("dataset");
        let content = render_template(
            config
                .get("content_template")
                .and_then(Value::as_str)
                .unwrap_or(""),
            eval_ctx,
        );
        match self
            .persistence
            .insert_artifact(&ctx.run_id, &ctx.node.node_key, kind, &title, Some(content.clone()), None)
            .await
        {
            Ok(art) => StepOutcome::Completed {
                output: json!({ "artifact_id": art.id, "title": art.title }),
                active_ports: None,
                logs: vec![format!("Artifact `{}` guardado em SQLite.", art.title)],
            },
            Err(err) => StepOutcome::Failed {
                error: err,
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    fn exec_approval_gate(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        if let Some(ref dec) = ctx.approval_override {
            if dec.approved {
                return StepOutcome::Completed {
                    output: json!({
                        "approved": true,
                        "decided_by": dec.decided_by,
                        "note": dec.note,
                    }),
                    active_ports: Some(vec!["approved".to_string()]),
                    logs: vec![format!("Aprovação concedida por {}.", dec.decided_by)],
                };
            }
            let on_reject = config
                .get("on_reject")
                .and_then(Value::as_str)
                .unwrap_or("route_rejected");
            if on_reject == "fail_workflow" {
                return StepOutcome::Failed {
                    error: format!(
                        "Workflow rejeitado na porta `{}` por {}",
                        ctx.node.label, dec.decided_by
                    ),
                    retryable: false,
                    logs: vec![format!("Operação rejeitada por {}.", dec.decided_by)],
                };
            }
            return StepOutcome::Completed {
                output: json!({
                    "approved": false,
                    "decided_by": dec.decided_by,
                    "note": dec.note,
                }),
                active_ports: Some(vec!["rejected".to_string()]),
                logs: vec![format!("Rejeitado por {}; a seguir ramo `rejected`.", dec.decided_by)],
            };
        }

        let title = render_template(
            config.get("title").and_then(Value::as_str).unwrap_or(&ctx.node.label),
            eval_ctx,
        );
        let reason = render_template(
            config.get("reason").and_then(Value::as_str).unwrap_or("Autorização necessária para continuar o workflow."),
            eval_ctx,
        );
        let risk = config
            .get("risk_level")
            .and_then(Value::as_str)
            .unwrap_or("HIGH_RISK_MUTATION")
            .to_string();
        let ttl = config.get("ttl_seconds").and_then(Value::as_u64);

        StepOutcome::WaitingApproval {
            approval: PendingApprovalSpec {
                tool_name: "workflow.approval".to_string(),
                operation: format!("{title} ({})", ctx.node.node_key),
                reason,
                risk_level: risk,
                affected_resources: vec![ctx.workflow_id.clone(), ctx.node.node_key.clone()],
                ttl_seconds: ttl,
                scoped_caller_role: None,
                scoped_bound_action: None,
                scoped_action_params: None,
            },
            logs: vec!["A aguardar aprovação humana.".to_string()],
        }
    }

    async fn exec_output_report(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let title = render_template(
            config.get("title").and_then(Value::as_str).unwrap_or("Relatório"),
            eval_ctx,
        );
        let format = config
            .get("format")
            .and_then(Value::as_str)
            .unwrap_or("markdown");
        let rendered = render_template(
            config.get("template").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        );

        let save_subpath = config
            .get("save_subpath")
            .and_then(Value::as_str)
            .map(|s| render_template(s, eval_ctx))
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty());

        let mut saved_path_str = None;
        if let Some(ref rel) = save_subpath {
            if ctx.approval_override.as_ref().map(|a| a.approved) != Some(true)
                && ctx.mode == "test"
            {
                // In Test Mode require explicit confirmation before persisting files externally.
                return StepOutcome::WaitingApproval {
                    approval: PendingApprovalSpec {
                        tool_name: "fs.write".into(),
                        operation: format!("Gravar relatório de teste em `{rel}`"),
                        reason: "Modo de teste requer autorização antes de escrever ficheiros em disco.".into(),
                        risk_level: "LOW_RISK_MUTATION".into(),
                        affected_resources: vec![rel.clone()],
                        ttl_seconds: Some(300),
                        scoped_caller_role: None,
                        scoped_bound_action: None,
                        scoped_action_params: None,
                    },
                    logs: vec!["Modo de teste aguarda autorização de escrita em ficheiro.".to_string()],
                };
            }
            if let Some(ref dec) = ctx.approval_override {
                if !dec.approved {
                    return StepOutcome::Failed {
                        error: "Gravação do relatório negada pelo utilizador".into(),
                        retryable: false,
                        logs: Vec::new(),
                    };
                }
            }
            let write_res = self.write_confined_output_path("workspace", rel, &rendered);
            match write_res {
                Ok(p) => saved_path_str = Some(p),
                Err(err) => {
                    return StepOutcome::Failed {
                        error: err,
                        retryable: false,
                        logs: Vec::new(),
                    };
                }
            }
        }

        match self
            .persistence
            .insert_artifact(
                &ctx.run_id,
                &ctx.node.node_key,
                &format!("report_{format}"),
                &title,
                Some(rendered.clone()),
                saved_path_str.clone(),
            )
            .await
        {
            Ok(art) => StepOutcome::Completed {
                output: json!({
                    "artifact_id": art.id,
                    "title": title,
                    "format": format,
                    "content": rendered,
                    "file_path": saved_path_str,
                }),
                active_ports: None,
                logs: vec![format!("Relatório `{title}` gerado.")],
            },
            Err(err) => StepOutcome::Failed {
                error: err,
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    fn exec_output_save_file(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let root_subpath = config
            .get("root_subpath")
            .and_then(Value::as_str)
            .unwrap_or("workspace");
        let rel = render_template(
            config.get("relative_path").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        );
        if let Some(gate) = check_write_gate(ctx, "fs.write", &format!("Guardar `{rel}`"), &rel) {
            return gate;
        }
        let content = render_template(
            config.get("content_template").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        );
        match self.write_confined_output_path(root_subpath, &rel, &content) {
            Ok(saved) => StepOutcome::Completed {
                output: json!({ "written_path": saved, "bytes": content.len() }),
                active_ports: None,
                logs: vec![format!("Ficheiro guardado em `{saved}`.")],
            },
            Err(err) => StepOutcome::Failed {
                error: err,
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    async fn exec_output_notify(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let title = render_template(
            config.get("title").and_then(Value::as_str).unwrap_or("Workflow"),
            eval_ctx,
        );
        let body = render_template(
            config.get("body_template").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        );
        let severity = config
            .get("severity")
            .and_then(Value::as_str)
            .unwrap_or("info");

        match self
            .persistence
            .insert_notification(Some(&ctx.run_id), &title, &body, severity)
            .await
        {
            Ok(note) => {
                self.monitor.emit_notification(&note);
                StepOutcome::Completed {
                    output: json!({
                        "notification_id": note.id,
                        "title": note.title,
                        "body": note.body,
                        "severity": note.severity,
                    }),
                    active_ports: None,
                    logs: vec![format!("Notificação emitida: `{title}`.")],
                }
            }
            Err(err) => StepOutcome::Failed {
                error: err,
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    fn exec_filesystem(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let op = config
            .get("operation")
            .and_then(Value::as_str)
            .unwrap_or("read");
        let root_subpath = config
            .get("root_subpath")
            .and_then(Value::as_str)
            .unwrap_or("workspace");
        let rel = render_template(
            config.get("relative_path").and_then(Value::as_str).unwrap_or("."),
            eval_ctx,
        );
        let Ok(base) = self.resolve_allowed_root_subpath(root_subpath) else {
            return StepOutcome::Failed {
                error: format!("Pasta raiz `{root_subpath}` não autorizada"),
                retryable: false,
                logs: Vec::new(),
            };
        };

        match op {
            "read" => {
                let target = match resolve_confined_path(&base, Path::new(&rel)) {
                    Ok(t) => t,
                    Err(e) => {
                        return StepOutcome::Failed {
                            error: e.message,
                            retryable: false,
                            logs: Vec::new(),
                        }
                    }
                };
                match std::fs::read_to_string(&target) {
                    Ok(text) => StepOutcome::Completed {
                        output: json!({ "path": rel, "content": text, "bytes": text.len() }),
                        active_ports: None,
                        logs: vec![format!("Leitura concluída: `{rel}`")],
                    },
                    Err(err) => StepOutcome::Failed {
                        error: format!("Erro ao ler `{rel}`: {err}"),
                        retryable: false,
                        logs: Vec::new(),
                    },
                }
            }
            "list" => {
                let target = match resolve_confined_path(&base, Path::new(&rel)) {
                    Ok(t) => t,
                    Err(e) => {
                        return StepOutcome::Failed {
                            error: e.message,
                            retryable: false,
                            logs: Vec::new(),
                        }
                    }
                };
                let entries = match std::fs::read_dir(&target) {
                    Ok(rd) => rd
                        .filter_map(|e| e.ok())
                        .take(200)
                        .map(|e| {
                            let is_dir = e.file_type().map(|t| t.is_dir()).unwrap_or(false);
                            json!({
                                "name": e.file_name().to_string_lossy(),
                                "is_dir": is_dir,
                            })
                        })
                        .collect::<Vec<_>>(),
                    Err(err) => {
                        return StepOutcome::Failed {
                            error: format!("Erro ao listar `{rel}`: {err}"),
                            retryable: false,
                            logs: Vec::new(),
                        }
                    }
                };
                StepOutcome::Completed {
                    output: json!({ "path": rel, "entries": entries }),
                    active_ports: None,
                    logs: vec![format!("Diretório `{rel}` listado.")],
                }
            }
            "write" => {
                if let Some(gate) = check_write_gate(ctx, "fs.write", &format!("Escrever `{rel}`"), &rel) {
                    return gate;
                }
                let content = render_template(
                    config.get("content").and_then(Value::as_str).unwrap_or(""),
                    eval_ctx,
                );
                match self.write_confined_output_path(root_subpath, &rel, &content) {
                    Ok(written) => StepOutcome::Completed {
                        output: json!({ "path": written, "bytes": content.len() }),
                        active_ports: None,
                        logs: vec![format!("Ficheiro escrito em `{written}`.")],
                    },
                    Err(err) => StepOutcome::Failed {
                        error: err,
                        retryable: false,
                        logs: Vec::new(),
                    },
                }
            }
            other => StepOutcome::Failed {
                error: format!("Operação filesystem desconhecida: `{other}`"),
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    fn exec_obsidian(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let op = config.get("operation").and_then(Value::as_str).unwrap_or("search");
        if matches!(op, "create_note" | "append") {
            if let Err(err) = ensure_vault_writable_for_project(&self.project_root, op) {
                return StepOutcome::Failed {
                    error: format!("[{}] {}", err.code, err.message),
                    retryable: false,
                    logs: vec![format!("Operação Obsidian `{op}` bloqueada ({}).", err.code)],
                };
            }
        }
        let Ok(vault_root) = resolve_vault_root(&self.project_root) else {
            return StepOutcome::Failed {
                error: "Obsidian vault indisponível".into(),
                retryable: false,
                logs: Vec::new(),
            };
        };
        match op {
            "search" => {
                let query = render_template(
                    config.get("query").and_then(Value::as_str).unwrap_or(""),
                    eval_ctx,
                )
                .to_ascii_lowercase();
                let notes = list_notes(&vault_root).unwrap_or_default();
                let matched: Vec<String> = notes
                    .into_iter()
                    .filter(|n| query.is_empty() || n.to_ascii_lowercase().contains(&query))
                    .take(50)
                    .collect();
                StepOutcome::Completed {
                    output: json!({ "notes": matched, "count": matched.len() }),
                    active_ports: None,
                    logs: vec![format!("Pesquisa Obsidian encontrou {} notas.", matched.len())],
                }
            }
            "read" => {
                let name = render_template(
                    config.get("note_name").and_then(Value::as_str).unwrap_or(""),
                    eval_ctx,
                );
                let payload = read_note_payload(&vault_root, Some(&name));
                StepOutcome::Completed {
                    output: payload,
                    active_ports: None,
                    logs: vec![format!("Nota `{name}` lida.")],
                }
            }
            "create_note" | "append" => {
                if let Err(err) = ensure_vault_writable_for_project(&self.project_root, op) {
                    return StepOutcome::Failed {
                        error: format!("[{}] {}", err.code, err.message),
                        retryable: false,
                        logs: vec![format!("Operação Obsidian `{op}` bloqueada ({}).", err.code)],
                    };
                }
                let Ok(write_vault_root) = resolve_vault_root_for_write(&self.project_root, op)
                else {
                    return StepOutcome::Failed {
                        error: "Obsidian vault indisponível".into(),
                        retryable: false,
                        logs: Vec::new(),
                    };
                };
                let name = render_template(
                    config.get("note_name").and_then(Value::as_str).unwrap_or(""),
                    eval_ctx,
                );
                if let Some(gate) = check_write_gate(ctx, "fs.write", &format!("Obsidian {op}: `{name}`"), &name) {
                    return gate;
                }
                let raw_content = render_template(
                    config.get("content").and_then(Value::as_str).unwrap_or(""),
                    eval_ctx,
                );
                let final_content = if op == "append" {
                    let existing = read_note_payload(&write_vault_root, Some(&name))
                        .get("content")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string();
                    if existing.is_empty() {
                        raw_content
                    } else {
                        format!("{existing}\n\n{raw_content}")
                    }
                } else {
                    raw_content
                };
                let events = save_note_events(&write_vault_root, Some(&name), Some(&final_content));
                let result_msg = events
                    .last()
                    .and_then(|e| e.get("result"))
                    .and_then(Value::as_str)
                    .unwrap_or("Nota guardada");
                StepOutcome::Completed {
                    output: json!({ "note_name": name, "result": result_msg }),
                    active_ports: None,
                    logs: vec![result_msg.to_string()],
                }
            }
            other => StepOutcome::Failed {
                error: format!("Operação Obsidian não suportada: `{other}`"),
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    async fn exec_git_local(&self, config: &Value, eval_ctx: &Value) -> StepOutcome {
        let op = config
            .get("operation")
            .and_then(Value::as_str)
            .unwrap_or("status");
        let subpath = render_template(
            config
                .get("repo_subpath")
                .and_then(Value::as_str)
                .unwrap_or("."),
            eval_ctx,
        );
        let ref_arg = config
            .get("ref_arg")
            .and_then(Value::as_str)
            .map(|s| render_template(s, eval_ctx))
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty());
        let max_count = config
            .get("max_count")
            .and_then(Value::as_u64)
            .unwrap_or(10)
            .clamp(1, 50);

        let mut argv = vec!["git".to_string()];
        match op {
            "status" => {
                argv.push("status".into());
                argv.push("--short".into());
            }
            "diff" => {
                argv.push("diff".into());
                argv.push("--stat".into());
                if let Some(r) = ref_arg {
                    argv.push(r);
                }
            }
            "log" => {
                argv.push("log".into());
                argv.push(format!("-n{max_count}"));
                argv.push("--oneline".into());
            }
            "branch" => {
                argv.push("branch".into());
            }
            "show" => {
                argv.push("show".into());
                argv.push("--stat".into());
                argv.push(ref_arg.unwrap_or_else(|| "HEAD".into()));
            }
            other => {
                return StepOutcome::Failed {
                    error: format!("Operação Git não permitida: `{other}`"),
                    retryable: false,
                    logs: Vec::new(),
                };
            }
        }

        let rel_cwd = Path::new(&subpath);
        let validated = match validate_command_argv(&argv, &self.project_root, Some(rel_cwd)) {
            Ok(v) => v,
            Err(err) => {
                return StepOutcome::Failed {
                    error: err,
                    retryable: false,
                    logs: Vec::new(),
                }
            }
        };

        match execute_guarded_command(&validated, Duration::from_secs(30)).await {
            Ok(out) => {
                if out.exit_code == Some(0) && !out.timed_out {
                    StepOutcome::Completed {
                        output: json!({ "operation": op, "stdout": out.stdout, "exit_code": 0 }),
                        active_ports: None,
                        logs: vec![format!("Git `{op}` executado com sucesso.")],
                    }
                } else {
                    StepOutcome::Failed {
                        error: format!("Git `{op}` falhou (exit {:?}): {}", out.exit_code, out.stderr),
                        retryable: false,
                        logs: vec![out.stdout, out.stderr],
                    }
                }
            }
            Err(err) => StepOutcome::Failed {
                error: err,
                retryable: false,
                logs: Vec::new(),
            },
        }
    }

    async fn exec_test_runner(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let runner = config
            .get("runner")
            .and_then(Value::as_str)
            .unwrap_or("pytest");
        let subpath = render_template(
            config
                .get("working_subpath")
                .and_then(Value::as_str)
                .unwrap_or("."),
            eval_ctx,
        );
        let filter = config
            .get("filter_arg")
            .and_then(Value::as_str)
            .map(|s| render_template(s, eval_ctx))
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty());

        if let Some(gate) = check_write_gate(
            ctx,
            "process.exec",
            &format!("Executar suite `{runner}` em `{subpath}`"),
            &subpath,
        ) {
            if ctx.mode == "test" {
                return gate;
            }
        }

        let mut argv = match runner {
            "pytest" => {
                let mut a = vec!["pytest".to_string(), "-q".to_string()];
                if let Some(f) = filter {
                    a.push(f);
                }
                a
            }
            "npm_test" => {
                let mut a = vec!["npm".to_string(), "test".to_string()];
                if let Some(f) = filter {
                    a.push("--".into());
                    a.push(f);
                }
                a
            }
            "cargo_test" => {
                let mut a = vec!["cargo".to_string(), "test".to_string(), "--locked".to_string()];
                if let Some(f) = filter {
                    a.push(f);
                }
                a
            }
            other => {
                return StepOutcome::Failed {
                    error: format!("Test runner não suportado: `{other}`"),
                    retryable: false,
                    logs: Vec::new(),
                };
            }
        };

        // Ensure tokens contain no shell operators
        let validated = match validate_command_argv(&argv, &self.project_root, Some(Path::new(&subpath))) {
            Ok(v) => v,
            Err(err) => {
                return StepOutcome::Failed {
                    error: err,
                    retryable: false,
                    logs: Vec::new(),
                }
            }
        };

        let _ = &mut argv;
        match execute_guarded_command(&validated, Duration::from_secs(120)).await {
            Ok(out) => StepOutcome::Completed {
                output: json!({
                    "runner": runner,
                    "passed": out.exit_code == Some(0) && !out.timed_out,
                    "exit_code": out.exit_code,
                    "timed_out": out.timed_out,
                    "stdout": out.stdout,
                    "stderr": out.stderr,
                }),
                active_ports: None,
                logs: vec![format!("Test runner `{runner}` terminou com código {:?}.", out.exit_code)],
            },
            Err(err) => StepOutcome::Failed {
                error: err,
                retryable: true,
                logs: Vec::new(),
            },
        }
    }

    async fn exec_github_rest(&self, config: &Value, eval_ctx: &Value) -> StepOutcome {
        let owner = render_template(
            config.get("owner").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        )
        .trim()
        .to_string();
        let repo = render_template(
            config.get("repo").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        )
        .trim()
        .to_string();
        let op = config
            .get("operation")
            .and_then(Value::as_str)
            .unwrap_or("list_pulls");
        let state = config.get("state").and_then(Value::as_str).unwrap_or("open");
        let limit = config
            .get("limit")
            .and_then(Value::as_u64)
            .unwrap_or(20)
            .clamp(1, 50);

        if !is_valid_github_slug(&owner) || !is_valid_github_slug(&repo) {
            return StepOutcome::Failed {
                error: "SECURITY_VIOLATION: Owner e Repo GitHub inválidos (caracteres permitidos: [A-Za-z0-9._-], sem `..` ou `/`).".into(),
                retryable: false,
                logs: Vec::new(),
            };
        }
        if !matches!(state, "open" | "closed" | "all") {
            return StepOutcome::Failed {
                error: format!("SECURITY_VIOLATION: estado GitHub inválido `{state}`"),
                retryable: false,
                logs: Vec::new(),
            };
        }

        let endpoint = match op {
            "get_repo" => format!("https://api.github.com/repos/{owner}/{repo}"),
            "list_pulls" => format!("https://api.github.com/repos/{owner}/{repo}/pulls?state={state}&per_page={limit}"),
            "list_issues" => format!("https://api.github.com/repos/{owner}/{repo}/issues?state={state}&per_page={limit}"),
            "list_commits" => format!("https://api.github.com/repos/{owner}/{repo}/commits?per_page={limit}"),
            other => {
                return StepOutcome::Failed {
                    error: format!("Operação GitHub não suportada: `{other}`"),
                    retryable: false,
                    logs: Vec::new(),
                };
            }
        };

        let mut headers = json!({
            "Accept": "application/vnd.github+json",
            "User-Agent": "JARVIS-OS-WorkflowEngine/1.0",
        });
        if let Ok(token) = std::env::var("GITHUB_TOKEN") {
            let trimmed = token.trim();
            if !trimmed.is_empty() {
                headers["Authorization"] = json!(format!("Bearer {trimmed}"));
            }
        }

        self.perform_ssrf_guarded_http(&endpoint, "GET", &headers, None, true)
            .await
    }

    async fn exec_http_request(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let url = render_template(
            config.get("url").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        );
        let method = config
            .get("method")
            .and_then(Value::as_str)
            .unwrap_or("GET")
            .to_ascii_uppercase();
        if method != "GET" && method != "POST" {
            return StepOutcome::Failed {
                error: format!("Método HTTP não suportado: `{method}`"),
                retryable: false,
                logs: Vec::new(),
            };
        }

        // Validate SSRF policy & DNS BEFORE requesting interactive write approval so blocked URLs fail immediately.
        let validated = match validate_and_resolve_remote_url(&url).await {
            Ok(v) => v,
            Err(err) => {
                return StepOutcome::Failed {
                    error: err,
                    retryable: false,
                    logs: Vec::new(),
                }
            }
        };

        if method == "POST" {
            if let Some(gate) = check_write_gate(ctx, "network.http", &format!("HTTP POST `{url}`"), &url) {
                return gate;
            }
        }

        let headers = render_json_templates(
            &config.get("headers").cloned().unwrap_or(json!({})),
            eval_ctx,
        );
        let body = config
            .get("body")
            .map(|b| render_json_templates(b, eval_ctx));
        self.perform_ssrf_guarded_http_validated(validated, &method, &headers, body, false)
            .await
    }

    async fn perform_ssrf_guarded_http(
        &self,
        raw_url: &str,
        method: &str,
        headers: &Value,
        body: Option<Value>,
        normalize_github: bool,
    ) -> StepOutcome {
        let validated = match validate_and_resolve_remote_url(raw_url).await {
            Ok(v) => v,
            Err(err) => {
                return StepOutcome::Failed {
                    error: err,
                    retryable: false,
                    logs: Vec::new(),
                }
            }
        };
        self.perform_ssrf_guarded_http_validated(validated, method, headers, body, normalize_github)
            .await
    }

    async fn perform_ssrf_guarded_http_validated(
        &self,
        validated: crate::protocol::ssrf_guard::ValidatedRemoteUrl,
        method: &str,
        headers: &Value,
        body: Option<Value>,
        normalize_github: bool,
    ) -> StepOutcome {
        let Some(ref workers) = self.workers else {
            return StepOutcome::Failed {
                error: "WorkerSupervisor indisponível para pedido HTTP externo.".into(),
                retryable: false,
                logs: Vec::new(),
            };
        };

        let params = json!({
            "url": validated.normalized_url,
            "method": method,
            "headers": headers,
            "body": body,
            "pinned_ips": validated.resolved_addrs.iter().map(|a| a.ip().to_string()).collect::<Vec<_>>(),
            "normalize_github": normalize_github,
            "timeout_seconds": 20.0,
        });

        match workers
            .call(WorkerPoolRole::Ai, "workflow.http_request", params, Duration::from_secs(30))
            .await
        {
            Ok(res) => {
                let status_code = res.get("status_code").and_then(Value::as_u64).unwrap_or(0);
                if (200..300).contains(&status_code) {
                    StepOutcome::Completed {
                        output: res,
                        active_ports: None,
                        logs: vec![format!("HTTP {method} `{}` -> {status_code}", validated.host)],
                    }
                } else if (300..400).contains(&status_code) {
                    StepOutcome::Failed {
                        error: format!(
                            "SECURITY_VIOLATION: redirecionamento HTTP ({status_code}) bloqueado pela política SSRF em `{}`.",
                            validated.host
                        ),
                        retryable: false,
                        logs: vec![res.to_string()],
                    }
                } else {
                    StepOutcome::Failed {
                        error: format!("HTTP {method} `{}` falhou com código {status_code}", validated.host),
                        retryable: status_code >= 500 || status_code == 429,
                        logs: vec![res.to_string()],
                    }
                }
            }
            Err(err) => StepOutcome::Failed {
                error: format!("Erro RPC HTTP: {err}"),
                retryable: true,
                logs: Vec::new(),
            },
        }
    }

    async fn exec_ai_agent(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let Some(ref workers) = self.workers else {
            return StepOutcome::Failed {
                error: "WorkerSupervisor indisponível para execução de Agente IA.".into(),
                retryable: false,
                logs: Vec::new(),
            };
        };

        let agent_id = match ctx.node.node_type.as_str() {
            "agent.alex" => "alex",
            "agent.clara" => "clara",
            "agent.devon" => "devon",
            "agent.quinn" => "quinn",
            _ => "auto",
        };
        let prompt = render_template(
            config.get("prompt").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        );
        let params = json!({
            "agent_id": agent_id,
            "task_kind": config.get("task_kind").and_then(Value::as_str).unwrap_or("CODING"),
            "project_id": config.get("project_id").and_then(Value::as_str),
            "output_format": config.get("output_format").and_then(Value::as_str).unwrap_or("json"),
            "prompt": prompt,
            "upstream": ctx.upstream_outputs,
        });

        match workers
            .call(WorkerPoolRole::Ai, "workflow.agent_step", params, Duration::from_secs(120))
            .await
        {
            Ok(res) => StepOutcome::Completed {
                output: res,
                active_ports: None,
                logs: vec![format!("Agente `{agent_id}` concluiu análise.")],
            },
            Err(err) => StepOutcome::Failed {
                error: format!("Falha ao executar agente `{agent_id}`: {err}"),
                retryable: true,
                logs: Vec::new(),
            },
        }
    }

    async fn exec_mission_step(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let Some(ref workers) = self.workers else {
            return StepOutcome::Failed {
                error: "WorkerSupervisor indisponível para Missões.".into(),
                retryable: false,
                logs: Vec::new(),
            };
        };

        let project_id = render_template(
            config.get("project_id").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        );
        let mission_id = render_template(
            config.get("mission_id").and_then(Value::as_str).unwrap_or(""),
            eval_ctx,
        );

        let client_msg = match ctx.node.node_type.as_str() {
            "mission.create" => json!({
                "type": "mission_create",
                "project_id": project_id,
                "title": render_template(config.get("title").and_then(Value::as_str).unwrap_or("Mission Workflow"), eval_ctx),
                "objective": render_template(config.get("objective").and_then(Value::as_str).unwrap_or(""), eval_ctx),
            }),
            "mission.execute" => {
                if let Some(gate) = check_write_gate(
                    ctx,
                    "mission.execute",
                    &format!("Executar Mission `{mission_id}` em `{project_id}`"),
                    &mission_id,
                ) {
                    if ctx.mode == "test" {
                        return gate;
                    }
                }
                if let Some(wp) = config.get("work_package_id").and_then(Value::as_str).filter(|s| !s.trim().is_empty()) {
                    json!({
                        "type": "work_package_execute",
                        "project_id": project_id,
                        "mission_id": mission_id,
                        "work_package_id": render_template(wp, eval_ctx),
                    })
                } else {
                    json!({
                        "type": "mission_start",
                        "project_id": project_id,
                        "mission_id": mission_id,
                    })
                }
            }
            "mission.status" => {
                if mission_id.trim().is_empty() {
                    json!({ "type": "mission_list", "project_id": project_id })
                } else {
                    json!({ "type": "mission_get", "project_id": project_id, "mission_id": mission_id })
                }
            }
            "mission.wait" => json!({
                "type": "mission_get",
                "project_id": project_id,
                "mission_id": mission_id,
            }),
            _ => unreachable!(),
        };

        if ctx.node.node_type == "mission.wait" {
            let max_secs = config.get("timeout_secs").and_then(Value::as_u64).unwrap_or(300).clamp(5, 3600);
            let deadline = tokio::time::Instant::now() + Duration::from_secs(max_secs);
            let mut cancel_rx = ctx.cancel_rx.clone();
            loop {
                match workers
                    .call(
                        WorkerPoolRole::Mission,
                        "domain.dispatch",
                        json!({ "message": client_msg, "validate": false }),
                        Duration::from_secs(20),
                    )
                    .await
                {
                    Ok(res) => {
                        let status = extract_mission_status(&res);
                        if matches!(status.as_deref(), Some("COMPLETED" | "FAILED" | "CANCELLED")) {
                            return StepOutcome::Completed {
                                output: json!({ "mission_id": mission_id, "status": status, "snapshot": res }),
                                active_ports: None,
                                logs: vec![format!("Mission `{mission_id}` atingiu estado `{}`.", status.unwrap_or_default())],
                            };
                        }
                    }
                    Err(err) => {
                        return StepOutcome::Failed {
                            error: format!("Erro ao consultar Mission `{mission_id}`: {err}"),
                            retryable: true,
                            logs: Vec::new(),
                        };
                    }
                }
                if tokio::time::Instant::now() >= deadline {
                    return StepOutcome::Failed {
                        error: format!("Timeout após {max_secs}s à espera da Mission `{mission_id}`"),
                        retryable: true,
                        logs: Vec::new(),
                    };
                }
                tokio::select! {
                    _ = tokio::time::sleep(Duration::from_secs(2)) => {}
                    _ = cancel_rx.changed() => {
                        return StepOutcome::Failed {
                            error: "Espera pela Mission cancelada".into(),
                            retryable: false,
                            logs: Vec::new(),
                        };
                    }
                }
            }
        }

        let is_mutating_mission = matches!(ctx.node.node_type.as_str(), "mission.create" | "mission.execute");
        match workers
            .call(
                WorkerPoolRole::Mission,
                "domain.dispatch",
                json!({ "message": client_msg, "validate": false }),
                Duration::from_secs(120),
            )
            .await
        {
            Ok(res) => StepOutcome::Completed {
                output: res,
                active_ports: None,
                logs: vec![format!("Operação `{}` executada no MissionWorker.", ctx.node.node_type)],
            },
            Err(err) => StepOutcome::Failed {
                error: format!("Falha no MissionWorker: {err}"),
                retryable: !is_mutating_mission,
                logs: Vec::new(),
            },
        }
    }

    async fn exec_action_dispatch(
        &self,
        ctx: &StepExecutionContext,
        config: &Value,
        eval_ctx: &Value,
    ) -> StepOutcome {
        let action_name = config
            .get("action")
            .and_then(Value::as_str)
            .map(str::trim)
            .unwrap_or("");
        if action_name.is_empty() {
            return StepOutcome::Failed {
                error: "O nó `action.dispatch` exige o parâmetro `action`.".into(),
                retryable: false,
                logs: Vec::new(),
            };
        }
        if matches!(action_name, "workflow.create" | "workflow.execute") {
            return StepOutcome::Failed {
                error: format!(
                    "Execução recursiva de `{action_name}` dentro de um passo de workflow é bloqueada por segurança."
                ),
                retryable: false,
                logs: Vec::new(),
            };
        }

        if let Some(ref dec) = ctx.approval_override {
            if !dec.approved {
                return StepOutcome::Failed {
                    error: format!("Ação `{action_name}` rejeitada por {}.", dec.decided_by),
                    retryable: false,
                    logs: vec![format!("Rejeitado por {}.", dec.decided_by)],
                };
            }
        }

        let Some(bus) = ctx.action_bus.as_ref().and_then(Weak::upgrade) else {
            return StepOutcome::Failed {
                error: "ActionBus indisponível para executar ação do workflow.".into(),
                retryable: false,
                logs: Vec::new(),
            };
        };

        let raw_params = config.get("params").cloned().unwrap_or_else(|| json!({}));
        let rendered_params = render_json_templates(&raw_params, eval_ctx);
        if !rendered_params.is_object() {
            return StepOutcome::Failed {
                error: "O parâmetro `params` de `action.dispatch` tem de ser um objeto JSON.".into(),
                retryable: false,
                logs: Vec::new(),
            };
        }

        let explicit_perm = ctx
            .approval_override
            .as_ref()
            .and_then(|d| d.permission_request_id.clone())
            .or_else(|| {
                config
                    .get("permission_request_id")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .map(ToOwned::to_owned)
            });

        let origin_request_id = ctx
            .run_context
            .get("trigger")
            .and_then(|t| t.get("origin_request_id"))
            .and_then(Value::as_str)
            .map(ToOwned::to_owned);

        let timeout_ms = ctx.node.timeout_secs.map(|s| s.saturating_mul(1000));
        let res = bus
            .dispatch_from_workflow_step(
                action_name,
                rendered_params.clone(),
                explicit_perm.as_deref(),
                origin_request_id.as_deref(),
                timeout_ms,
            )
            .await;

        use crate::workers::action_bus::ActionState;
        match res.state {
            ActionState::Succeeded => StepOutcome::Completed {
                output: res.result.unwrap_or_else(|| json!({ "ok": true })),
                active_ports: None,
                logs: vec![format!(
                    "Ação `{action_name}` executada via ActionBus (op={}).",
                    res.operation_id.as_deref().unwrap_or("n/a")
                )],
            },
            ActionState::WaitingApproval => StepOutcome::WaitingApproval {
                approval: PendingApprovalSpec {
                    tool_name: action_name.to_string(),
                    operation: format!(
                        "Workflow `{}` passo `{}` -> `{action_name}`",
                        ctx.workflow_id, ctx.node.node_key
                    ),
                    reason: res
                        .error
                        .as_ref()
                        .map(|e| e.message.clone())
                        .unwrap_or_else(|| format!("Ação `{action_name}` requer aprovação explícita.")),
                    risk_level: crate::permissions::policy::authoritative_floor_risk(
                        action_name,
                        Some(&rendered_params),
                    )
                    .as_str()
                    .to_string(),
                    affected_resources: vec![
                        ctx.workflow_id.clone(),
                        ctx.node.node_key.clone(),
                        action_name.to_string(),
                    ],
                    ttl_seconds: Some(300),
                    scoped_caller_role: Some("workflow".to_string()),
                    scoped_bound_action: Some(action_name.to_string()),
                    scoped_action_params: Some(rendered_params),
                },
                logs: vec![format!(
                    "Passo `{}` aguarda aprovação humana para `{action_name}`.",
                    ctx.node.node_key
                )],
            },
            ActionState::Rejected => {
                let err_code = res
                    .error
                    .as_ref()
                    .map(|e| e.code.as_str())
                    .unwrap_or("REJECTED");
                let err_msg = res
                    .error
                    .as_ref()
                    .map(|e| e.message.clone())
                    .unwrap_or_else(|| format!("Ação `{action_name}` rejeitada pelo ActionBus."));
                if matches!(err_code, "PERMISSION_REQUIRED" | "PERMISSION_NOT_APPROVED")
                    && explicit_perm.is_none()
                    && ctx.approval_override.is_none()
                {
                    return StepOutcome::WaitingApproval {
                        approval: PendingApprovalSpec {
                            tool_name: action_name.to_string(),
                            operation: format!(
                                "Workflow `{}` passo `{}` -> `{action_name}`",
                                ctx.workflow_id, ctx.node.node_key
                            ),
                            reason: err_msg,
                            risk_level: crate::permissions::policy::authoritative_floor_risk(
                                action_name,
                                Some(&rendered_params),
                            )
                            .as_str()
                            .to_string(),
                            affected_resources: vec![
                                ctx.workflow_id.clone(),
                                ctx.node.node_key.clone(),
                                action_name.to_string(),
                            ],
                            ttl_seconds: Some(300),
                            scoped_caller_role: Some("workflow".to_string()),
                            scoped_bound_action: Some(action_name.to_string()),
                            scoped_action_params: Some(rendered_params),
                        },
                        logs: vec![format!(
                            "PermissionGateway exige aprovação humana antes de executar `{action_name}`."
                        )],
                    };
                }
                StepOutcome::Failed {
                    error: format!("[{err_code}] {err_msg}"),
                    retryable: false,
                    logs: Vec::new(),
                }
            }
            other => {
                let err_code = res
                    .error
                    .as_ref()
                    .map(|e| e.code.as_str())
                    .unwrap_or(other.as_str());
                let err_msg = res
                    .error
                    .as_ref()
                    .map(|e| e.message.clone())
                    .unwrap_or_else(|| format!("Ação `{action_name}` terminou em estado `{}`.", other.as_str()));
                StepOutcome::Failed {
                    error: format!("[{err_code}] {err_msg}"),
                    retryable: false,
                    logs: Vec::new(),
                }
            }
        }
    }

    fn resolve_allowed_root_subpath(&self, root_subpath: &str) -> Result<PathBuf, String> {
        let cleaned = root_subpath.trim().replace('\\', "/");
        let chosen = match cleaned.as_str() {
            "" | "." => self.project_root.clone(),
            "workspace" | "obsidian_vault" | "data" => {
                resolve_confined_path(&self.project_root, Path::new(&cleaned))
                    .map_err(|e| e.message)?
            }
            other if !other.contains("..") && !Path::new(other).is_absolute() => {
                resolve_confined_path(&self.project_root, Path::new(other)).map_err(|e| e.message)?
            }
            _ => return Err(format!("Caminho raiz não permitido: `{root_subpath}`")),
        };
        if is_blocked_system_path(&chosen) {
            return Err("Caminho de sistema bloqueado".into());
        }
        Ok(chosen)
    }

    fn write_confined_output_path(
        &self,
        root_subpath: &str,
        relative_path: &str,
        content: &str,
    ) -> Result<String, String> {
        let base = self.resolve_allowed_root_subpath(root_subpath)?;
        let rel = Path::new(relative_path);
        if rel.is_absolute()
            || rel
                .components()
                .any(|c| matches!(c, std::path::Component::ParentDir | std::path::Component::Prefix(_)))
        {
            return Err(format!("Caminho relativo inválido para escrita: `{relative_path}`"));
        }
        ensure_path_outside_configured_vault(&self.project_root, &base, root_subpath)
            .map_err(|e| format!("[{}] {}", e.code, e.message))?;
        ensure_path_outside_configured_vault(&self.project_root, &base.join(rel), root_subpath)
            .map_err(|e| format!("[{}] {}", e.code, e.message))?;
        std::fs::create_dir_all(&base).map_err(|e| e.to_string())?;
        let target = resolve_confined_path(&base, rel).map_err(|e| e.message)?;
        ensure_path_outside_configured_vault(&self.project_root, &target, root_subpath)
            .map_err(|e| format!("[{}] {}", e.code, e.message))?;
        atomic_write_string(&base, &target, content).map_err(|e| e.message)?;
        Ok(target.to_string_lossy().into_owned())
    }
}

fn check_write_gate(
    ctx: &StepExecutionContext,
    tool_name: &str,
    operation: &str,
    resource: &str,
) -> Option<StepOutcome> {
    if let Some(ref dec) = ctx.approval_override {
        if dec.approved {
            return None;
        }
        return Some(StepOutcome::Failed {
            error: format!("Operação `{operation}` rejeitada por {}", dec.decided_by),
            retryable: false,
            logs: Vec::new(),
        });
    }
    let is_action_bus_origin = ctx
        .run_context
        .get("trigger")
        .and_then(|t| t.get("kind"))
        .and_then(Value::as_str)
        == Some("action_bus");
    if ctx.mode == "test" || is_action_bus_origin {
        return Some(StepOutcome::WaitingApproval {
            approval: PendingApprovalSpec {
                tool_name: tool_name.into(),
                operation: operation.into(),
                reason: "Operação com efeitos externos/mutação requer autorização explícita.".into(),
                risk_level: "HIGH_RISK_MUTATION".into(),
                affected_resources: vec![resource.into()],
                ttl_seconds: Some(300),
                scoped_caller_role: None,
                scoped_bound_action: None,
                scoped_action_params: None,
            },
            logs: vec![format!("Workflow solicita permissão para `{operation}`.")],
        });
    }
    None
}

fn build_eval_context(ctx: &StepExecutionContext) -> Value {
    let mut obj = ctx.run_context.as_object().cloned().unwrap_or_default();
    let mut steps_map = obj
        .get("steps")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();

    for (k, out) in &ctx.upstream_outputs {
        steps_map.insert(k.clone(), json!({ "output": out }));
    }
    obj.insert("steps".to_string(), Value::Object(steps_map));
    Value::Object(obj)
}

fn extract_mission_status(res: &Value) -> Option<String> {
    let events = res.get("events")?.as_array()?;
    for ev in events.iter().rev() {
        if let Some(status) = ev
            .get("mission")
            .and_then(|m| m.get("status"))
            .and_then(Value::as_str)
        {
            return Some(status.to_string());
        }
        if let Some(status) = ev.get("status").and_then(Value::as_str) {
            return Some(status.to_string());
        }
    }
    None
}

// Keep unused Contract import silenced cleanly if checked from tests.
#[allow(dead_code)]
fn _contract_marker(_c: &NodeTypeContract) {}

fn is_valid_github_slug(raw: &str) -> bool {
    !raw.is_empty()
        && raw != "."
        && raw != ".."
        && !raw.contains("..")
        && raw
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::permissions::gateway::{DEFAULT_PERMISSION_TTL, PermissionGateway};
    use crate::storage::sqlite::SqliteDatabase;
    use crate::workflows::approval_manager::WorkflowApprovalManager;
    use crate::workflows::dag_executor::DagExecutor;
    use crate::workflows::event_bus::WorkflowEventBus;
    use crate::workflows::types::{
        NodeCategory, NodeParamField, NodePortSpec, PrimitivePipelineStep, RunStatus,
        StepStatus, WorkflowDefinition, WorkflowEdgeDef, WorkflowNodeDef, WorkflowStatus,
    };
    use crate::workflows::validator::validate_definition;
    use tempfile::tempdir;

    struct TestHarness {
        _dir: tempfile::TempDir,
        root: PathBuf,
        persistence: WorkflowPersistence,
        approvals: WorkflowApprovalManager,
        dag: DagExecutor,
    }

    fn setup_harness(db_name: &str) -> TestHarness {
        let dir = tempdir().unwrap();
        let root = dunce::canonicalize(dir.path()).unwrap();
        let db = Arc::new(SqliteDatabase::open(root.join(db_name)).unwrap());
        let persistence = WorkflowPersistence::new(db);
        let perm = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let approvals = WorkflowApprovalManager::new(root.clone(), persistence.clone(), perm);
        let bus = WorkflowEventBus::new(persistence.clone());
        let monitor = WorkflowMonitor::new(persistence.clone());
        let exec = Arc::new(DefaultStepExecutor {
            project_root: root.clone(),
            persistence: persistence.clone(),
            monitor: monitor.clone(),
            workers: None,
            study_store: None,
            registry: NodeRegistry::new(),
        });
        let dag = DagExecutor::new(persistence.clone(), approvals.clone(), bus, monitor, exec);
        TestHarness {
            _dir: dir,
            root,
            persistence,
            approvals,
            dag,
        }
    }

    fn mk_node(key: &str, node_type: &str, category: &str, config: Value) -> WorkflowNodeDef {
        WorkflowNodeDef {
            node_key: key.to_string(),
            node_type: node_type.to_string(),
            category: category.to_string(),
            label: key.to_string(),
            description: String::new(),
            config,
            pos_x: 0.0,
            pos_y: 0.0,
            timeout_secs: None,
            retry_max: 0,
            retry_backoff_ms: 100,
        }
    }

    fn mk_edge(src: &str, port: &str, dst: &str) -> WorkflowEdgeDef {
        WorkflowEdgeDef {
            source_node_key: src.to_string(),
            source_port: port.to_string(),
            target_node_key: dst.to_string(),
            target_port: "in".to_string(),
            condition_label: None,
        }
    }

    #[tokio::test]
    async fn e2e_filesystem_read_write_test_mode_pauses_then_completes_after_approval() {
        let h = setup_harness("fs_e2e.db");
        let ws = h.root.join("workspace");
        std::fs::create_dir_all(&ws).unwrap();
        std::fs::write(ws.join("input.txt"), "hello-jarvis").unwrap();

        let def = WorkflowDefinition {
            nodes: vec![
                mk_node("trig", "trigger.manual", "trigger", json!({})),
                mk_node(
                    "fs_read",
                    "integration.filesystem",
                    "integration",
                    json!({"operation": "read", "root_subpath": "workspace", "relative_path": "input.txt"}),
                ),
                mk_node(
                    "fs_write",
                    "integration.filesystem",
                    "integration",
                    json!({
                        "operation": "write",
                        "root_subpath": "workspace",
                        "relative_path": "output.txt",
                        "content": "WRITTEN:{{steps.fs_read.output.content}}"
                    }),
                ),
                mk_node(
                    "done",
                    "output.notify",
                    "output",
                    json!({"title": "FS Done", "body_template": "Path={{steps.fs_write.output.bytes}}"}),
                ),
            ],
            edges: vec![
                mk_edge("trig", "out", "fs_read"),
                mk_edge("fs_read", "out", "fs_write"),
                mk_edge("fs_write", "out", "done"),
            ],
            variables: json!({}),
            interview_summary: None,
        };

        let rep = validate_definition(&def, &NodeRegistry::new(), &[]);
        assert!(rep.valid, "errors: {:?}", rep.errors);
        let wf = h
            .persistence
            .create_workflow("FS E2E".into(), "".into(), Some(def), Some(rep), "test".into())
            .await
            .unwrap();
        let ver_id = wf.current_version.unwrap().id;
        let run = h
            .persistence
            .create_run(&wf.workflow.id, &ver_id, None, "manual", "test", None, json!({}))
            .await
            .unwrap();

        let st1 = h.dag.execute_run(&run.id, None).await.unwrap();
        assert_eq!(st1, RunStatus::WaitingApproval);
        assert!(!ws.join("output.txt").exists(), "write must be gated before approval in test mode");

        let pending = h.persistence.list_pending_approvals().await.unwrap();
        assert_eq!(pending.len(), 1);
        assert_eq!(pending[0].tool_name, "fs.write");

        h.approvals
            .resolve(&pending[0].id, true, "reviewer", Some("ok".into()))
            .await
            .unwrap();
        let st2 = h
            .dag
            .execute_run(
                &run.id,
                Some((
                    pending[0].node_key.clone(),
                    ApprovalDecisionInfo {
                        approved: true,
                        decided_by: "reviewer".into(),
                        note: None,
                        permission_request_id: None,
                    },
                )),
            )
            .await
            .unwrap();
        assert_eq!(st2, RunStatus::Completed);
        assert_eq!(std::fs::read_to_string(ws.join("output.txt")).unwrap(), "WRITTEN:hello-jarvis");
        assert_eq!(h.persistence.list_notifications(10).await.unwrap().len(), 1);
    }

    #[tokio::test]
    async fn e2e_obsidian_note_lifecycle_and_git_local_command_guard() {
        let h = setup_harness("obs_git_e2e.db");
        let git_repo = h.root.join("repo");
        std::fs::create_dir_all(&git_repo).unwrap();
        let git_init = std::process::Command::new("git")
            .args(["init"])
            .current_dir(&git_repo)
            .output()
            .expect("git available for local integration test");
        assert!(git_init.status.success());

        let def = WorkflowDefinition {
            nodes: vec![
                mk_node("trig", "trigger.manual", "trigger", json!({})),
                mk_node(
                    "obs_create",
                    "integration.obsidian",
                    "integration",
                    json!({
                        "operation": "create_note",
                        "note_name": "jarvis_e2e_note",
                        "content": "# Note\nHello from E2E"
                    }),
                ),
                mk_node(
                    "obs_search",
                    "integration.obsidian",
                    "integration",
                    json!({"operation": "search", "query": "jarvis_e2e_note"}),
                ),
                mk_node(
                    "git_stat",
                    "integration.git_local",
                    "integration",
                    json!({"operation": "status", "repo_subpath": "repo"}),
                ),
            ],
            edges: vec![
                mk_edge("trig", "out", "obs_create"),
                mk_edge("obs_create", "out", "obs_search"),
                mk_edge("obs_search", "out", "git_stat"),
            ],
            variables: json!({}),
            interview_summary: None,
        };

        let rep = validate_definition(&def, &NodeRegistry::new(), &[]);
        assert!(rep.valid, "errors: {:?}", rep.errors);
        let wf = h
            .persistence
            .create_workflow("Obsidian & Git".into(), "".into(), Some(def), Some(rep), "test".into())
            .await
            .unwrap();
        h.persistence
            .set_workflow_status(&wf.workflow.id, WorkflowStatus::Active, None)
            .await
            .unwrap();
        let active_ver = h.persistence.get_workflow_detail(&wf.workflow.id).await.unwrap().unwrap().workflow.active_version_id.unwrap();
        let run = h
            .persistence
            .create_run(&wf.workflow.id, &active_ver, None, "manual", "live", None, json!({}))
            .await
            .unwrap();

        let status = h.dag.execute_run(&run.id, None).await.unwrap();
        assert_eq!(status, RunStatus::Completed);

        let detail = h.persistence.get_run_detail(&run.id).await.unwrap().unwrap();
        let search_step = detail.steps.iter().find(|s| s.node_key == "obs_search").unwrap();
        assert!(search_step.output.as_ref().unwrap()["count"].as_u64().unwrap() >= 1);
        let git_step = detail.steps.iter().find(|s| s.node_key == "git_stat").unwrap();
        assert_eq!(git_step.output.as_ref().unwrap()["exit_code"], 0);

        // Verify git_local rejects path traversal cleanly
        let exec = DefaultStepExecutor {
            project_root: h.root.clone(),
            persistence: h.persistence.clone(),
            monitor: WorkflowMonitor::new(h.persistence.clone()),
            workers: None,
            study_store: None,
            registry: NodeRegistry::new(),
        };
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let bad = exec
            .execute(StepExecutionContext {
                run_id: "r1".into(),
                workflow_id: "w1".into(),
                version_id: "v1".into(),
                mode: "live".into(),
                node: mk_node("bad", "integration.git_local", "integration", json!({"operation": "status", "repo_subpath": "../outside"})),
                upstream_outputs: HashMap::new(),
                run_context: json!({}),
                approval_override: None,
                action_bus: None,
                cancel_rx: rx,
            })
            .await;
        assert!(matches!(bad, StepOutcome::Failed { .. }));
    }

    #[tokio::test]
    async fn e2e_data_pipeline_logic_branching_merge_and_output_report() {
        let h = setup_harness("data_logic_e2e.db");

        // Seed 2 runs so data.query(workflow_runs) finds real records
        let seed_def = WorkflowDefinition {
            nodes: vec![mk_node("t", "trigger.manual", "trigger", json!({}))],
            edges: vec![],
            variables: json!({}),
            interview_summary: None,
        };
        let seed_rep = validate_definition(&seed_def, &NodeRegistry::new(), &[]);
        let seed_wf = h
            .persistence
            .create_workflow("Seed WF".into(), "".into(), Some(seed_def), Some(seed_rep), "test".into())
            .await
            .unwrap();
        let seed_ver = seed_wf.current_version.unwrap().id;
        let r1 = h.persistence.create_run(&seed_wf.workflow.id, &seed_ver, None, "manual", "test", None, json!({})).await.unwrap();
        h.persistence.update_run_status(&r1.id, RunStatus::Completed, None, None).await.unwrap();
        let r2 = h.persistence.create_run(&seed_wf.workflow.id, &seed_ver, None, "manual", "live", None, json!({})).await.unwrap();
        h.persistence.update_run_status(&r2.id, RunStatus::Completed, None, None).await.unwrap();

        let def = WorkflowDefinition {
            nodes: vec![
                mk_node("trig", "trigger.manual", "trigger", json!({})),
                mk_node("q", "data.query", "data", json!({"dataset": "workflow_runs", "limit": 10})),
                mk_node(
                    "filt",
                    "data.filter",
                    "data",
                    json!({"items_path": "steps.q.output.items", "path": "mode", "operator": "equals", "value": "test", "limit": 5}),
                ),
                mk_node(
                    "xform",
                    "data.transform",
                    "data",
                    json!({"mapping": {"filtered_count": "{{steps.filt.output.count}}", "env": "prod"}}),
                ),
                mk_node(
                    "cond",
                    "logic.if_else",
                    "logic",
                    json!({"path": "steps.filt.output.count", "operator": "gt", "value": 0}),
                ),
                mk_node(
                    "sw",
                    "logic.switch",
                    "logic",
                    json!({"path": "steps.xform.output.env", "cases": {"case_1": "prod", "case_2": "dev"}}),
                ),
                mk_node("fast_store", "data.store", "data", json!({"title": "FastDataset", "content_template": "n={{steps.xform.output.filtered_count}}"})),
                mk_node("skip_store", "data.store", "data", json!({"title": "SkipDataset", "content_template": "never"})),
                mk_node("merge_all", "logic.merge", "logic", json!({})),
                mk_node(
                    "rep",
                    "output.report",
                    "output",
                    json!({
                        "title": "Pipeline Summary",
                        "format": "markdown",
                        "template": "# Runs\nFiltered={{steps.xform.output.filtered_count}}",
                        "save_subpath": "reports/summary.md"
                    }),
                ),
            ],
            edges: vec![
                mk_edge("trig", "out", "q"),
                mk_edge("q", "out", "filt"),
                mk_edge("filt", "out", "xform"),
                mk_edge("xform", "out", "cond"),
                mk_edge("cond", "true", "sw"),
                mk_edge("cond", "false", "skip_store"),
                mk_edge("sw", "case_1", "fast_store"),
                mk_edge("sw", "case_2", "skip_store"),
                mk_edge("fast_store", "out", "merge_all"),
                mk_edge("skip_store", "out", "merge_all"),
                mk_edge("merge_all", "out", "rep"),
            ],
            variables: json!({}),
            interview_summary: None,
        };

        let rep = validate_definition(&def, &NodeRegistry::new(), &[]);
        assert!(rep.valid, "errors: {:?}", rep.errors);
        let wf = h
            .persistence
            .create_workflow("Data Logic E2E".into(), "".into(), Some(def), Some(rep), "test".into())
            .await
            .unwrap();
        let ver_id = wf.current_version.unwrap().id;
        let run = h
            .persistence
            .create_run(&wf.workflow.id, &ver_id, None, "manual", "live", None, json!({}))
            .await
            .unwrap();

        let status = h.dag.execute_run(&run.id, None).await.unwrap();
        assert_eq!(status, RunStatus::Completed);

        let detail = h.persistence.get_run_detail(&run.id).await.unwrap().unwrap();
        let skipped = detail.steps.iter().find(|s| s.node_key == "skip_store").unwrap();
        assert_eq!(skipped.status, StepStatus::Skipped);
        let merge = detail.steps.iter().find(|s| s.node_key == "merge_all").unwrap();
        assert_eq!(merge.status, StepStatus::Completed);
        assert!(detail.artifacts.iter().any(|a| a.title == "FastDataset"));
        assert!(detail.artifacts.iter().any(|a| a.title == "Pipeline Summary"));
        assert_eq!(
            std::fs::read_to_string(h.root.join("workspace").join("reports").join("summary.md")).unwrap(),
            "# Runs\nFiltered=1"
        );
    }

    #[tokio::test]
    async fn e2e_custom_primitive_pipeline_renders_and_stores_artifact() {
        let h = setup_harness("custom_e2e.db");
        let contract = NodeTypeContract {
            type_id: "custom.tag_and_store".into(),
            name: "Tag And Store".into(),
            category: NodeCategory::Custom,
            description: "Transforms text and stores an artifact".into(),
            version: 1,
            input_ports: vec![NodePortSpec {
                name: "in".into(),
                label: "In".into(),
                schema_type: "json".into(),
                required: false,
            }],
            output_ports: vec![NodePortSpec {
                name: "out".into(),
                label: "Out".into(),
                schema_type: "json".into(),
                required: false,
            }],
            params: vec![NodeParamField {
                key: "tag".into(),
                label: "Tag".into(),
                field_type: "text".into(),
                required: true,
                default_value: Some(json!("v1")),
                options: vec![],
                help_text: "".into(),
            }],
            required_permissions: vec![],
            supports_test_mode: true,
            is_builtin: false,
            capabilities: vec!["transform".into(), "store".into()],
            primitive_pipeline: Some(vec![
                PrimitivePipelineStep {
                    primitive_type: "data.transform".into(),
                    config_template: json!({"mapping": {"stamped": "TAG:{{params.tag}}"}}),
                },
                PrimitivePipelineStep {
                    primitive_type: "data.store".into(),
                    config_template: json!({
                        "title": "CustomResult",
                        "artifact_kind": "custom_output",
                        "content_template": "{{prev_step_output.stamped}}"
                    }),
                },
            ]),
        };

        h.persistence
            .upsert_custom_node_type(contract.clone(), "tester")
            .await
            .unwrap();
        let custom_list = h.persistence.list_custom_node_types().await.unwrap();
        assert_eq!(custom_list.len(), 1);

        let def = WorkflowDefinition {
            nodes: vec![
                mk_node("trig", "trigger.manual", "trigger", json!({})),
                mk_node("cust", "custom.tag_and_store", "custom", json!({"tag": "release-9"})),
            ],
            edges: vec![mk_edge("trig", "out", "cust")],
            variables: json!({}),
            interview_summary: None,
        };

        let rep = validate_definition(&def, &NodeRegistry::new(), &custom_list);
        assert!(rep.valid, "errors: {:?}", rep.errors);
        let wf = h
            .persistence
            .create_workflow("Custom Node E2E".into(), "".into(), Some(def), Some(rep), "test".into())
            .await
            .unwrap();
        let ver_id = wf.current_version.unwrap().id;
        let run = h
            .persistence
            .create_run(&wf.workflow.id, &ver_id, None, "manual", "live", None, json!({}))
            .await
            .unwrap();

        let status = h.dag.execute_run(&run.id, None).await.unwrap();
        assert_eq!(status, RunStatus::Completed);
        let detail = h.persistence.get_run_detail(&run.id).await.unwrap().unwrap();
        let cust_art = detail.artifacts.iter().find(|a| a.title == "CustomResult").unwrap();
        assert_eq!(cust_art.content.as_deref(), Some("TAG:release-9"));
    }

    #[tokio::test]
    async fn runtime_http_blocks_dynamic_ssrf_post_before_permission_gate_and_rejects_bad_github_slug() {
        let h = setup_harness("runtime_ssrf_e2e.db");
        let def = WorkflowDefinition {
            nodes: vec![
                mk_node("trig", "trigger.manual", "trigger", json!({})),
                mk_node(
                    "seed",
                    "data.transform",
                    "data",
                    json!({"mapping": {"target": "http://169.254.169.254/latest/meta-data/"}}),
                ),
                mk_node(
                    "http_dyn",
                    "integration.http_request",
                    "integration",
                    json!({
                        "url": "{{steps.seed.output.target}}",
                        "method": "POST",
                        "body": {"k": "v"}
                    }),
                ),
            ],
            edges: vec![
                mk_edge("trig", "out", "seed"),
                mk_edge("seed", "out", "http_dyn"),
            ],
            variables: json!({}),
            interview_summary: None,
        };
        let rep = validate_definition(&def, &NodeRegistry::new(), &[]);
        assert!(rep.valid, "Dynamic template URL must pass static validation: {rep:?}");
        assert!(rep.warnings.iter().any(|w| w.code == "HTTP_DYNAMIC_URL_TEMPLATE"));

        let wf = h
            .persistence
            .create_workflow("Dynamic SSRF Block".into(), "".into(), Some(def), Some(rep), "test".into())
            .await
            .unwrap();
        let ver_id = wf.current_version.unwrap().id;
        let run = h
            .persistence
            .create_run(&wf.workflow.id, &ver_id, None, "manual", "live", None, json!({}))
            .await
            .unwrap();

        let status = h.dag.execute_run(&run.id, None).await.unwrap();
        assert_eq!(status, RunStatus::Failed, "Dynamic SSRF target must fail without waiting approval");
        let detail = h.persistence.get_run_detail(&run.id).await.unwrap().unwrap();
        let step = detail.steps.iter().find(|s| s.node_key == "http_dyn").unwrap();
        assert!(
            step.error_message
                .as_deref()
                .unwrap_or("")
                .contains("SECURITY_VIOLATION"),
            "Expected SECURITY_VIOLATION, got {:?}",
            step.error_message
        );
        assert!(detail.approvals.is_empty(), "SSRF-blocked POST must never create an approval gate");

        let direct_exec = DefaultStepExecutor {
            project_root: h.root.clone(),
            persistence: h.persistence.clone(),
            monitor: WorkflowMonitor::new(h.persistence.clone()),
            workers: None,
            study_store: None,
            registry: NodeRegistry::new(),
        };
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let gh_out = direct_exec
            .execute(StepExecutionContext {
                run_id: "r_gh".into(),
                workflow_id: "wf_gh".into(),
                version_id: "v_gh".into(),
                mode: "live".into(),
                node: mk_node(
                    "gh_inj",
                    "integration.github",
                    "integration",
                    json!({"owner": "octocat/evil?x=1", "repo": "hello", "operation": "list_pulls"}),
                ),
                upstream_outputs: HashMap::new(),
                run_context: json!({}),
                approval_override: None,
                action_bus: None,
                cancel_rx: rx,
            })
            .await;
        match gh_out {
            StepOutcome::Failed { error, .. } => assert!(error.contains("SECURITY_VIOLATION")),
            other => panic!("Expected bad GitHub slug failure, got {other:?}"),
        }
    }
}
