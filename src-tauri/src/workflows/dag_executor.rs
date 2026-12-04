//! Bounded asynchronous DAG Executor with parallel branches, conditional skips,
//! join barriers, retries, timeouts, cooperative cancellation, non-blocking HITL pauses,
//! and incremental SQLite checkpointing.

use std::collections::HashMap;
use std::sync::{Arc, OnceLock, Weak};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tokio::sync::{Mutex, Semaphore};
use tokio::task::JoinSet;

use crate::workers::action_bus::ActionBus;
use crate::workflows::approval_manager::WorkflowApprovalManager;
use crate::workflows::event_bus::WorkflowEventBus;
use crate::workflows::monitor::WorkflowMonitor;
use crate::workflows::persistence::{now_iso, WorkflowPersistence};
use crate::workflows::step_adapters::{ApprovalDecisionInfo, StepExecutionContext, StepExecutor, StepOutcome};
use crate::workflows::types::{
    RunStatus, StepStatus, WorkflowDefinition, WorkflowEdgeDef, WorkflowNodeDef, MAX_RUN_STEPS,
};

const MAX_PARALLEL_NODES: usize = 4;

#[derive(Clone)]
pub struct DagExecutor {
    persistence: WorkflowPersistence,
    approvals: WorkflowApprovalManager,
    event_bus: WorkflowEventBus,
    monitor: WorkflowMonitor,
    executor: Arc<dyn StepExecutor>,
    active_cancellations: Arc<Mutex<HashMap<String, tokio::sync::watch::Sender<bool>>>>,
    action_bus_slot: Arc<OnceLock<Weak<ActionBus>>>,
}

impl DagExecutor {
    pub fn new(
        persistence: WorkflowPersistence,
        approvals: WorkflowApprovalManager,
        event_bus: WorkflowEventBus,
        monitor: WorkflowMonitor,
        executor: Arc<dyn StepExecutor>,
    ) -> Self {
        Self {
            persistence,
            approvals,
            event_bus,
            monitor,
            executor,
            active_cancellations: Arc::new(Mutex::new(HashMap::new())),
            action_bus_slot: Arc::new(OnceLock::new()),
        }
    }

    pub fn set_action_bus(&self, bus: &Arc<ActionBus>) {
        let _ = self.action_bus_slot.set(Arc::downgrade(bus));
    }

    pub async fn cancel_run(&self, run_id: &str) -> Result<(), String> {
        {
            let guard = self.active_cancellations.lock().await;
            if let Some(tx) = guard.get(run_id) {
                let _ = tx.send(true);
            }
        }
        self.persistence
            .update_run_status(run_id, RunStatus::Cancelled, Some("Cancelado pelo utilizador".into()), None)
            .await?;
        if let Some(run) = self.persistence.get_run(run_id).await? {
            self.monitor.emit_run_update(&run);
        }
        Ok(())
    }

    pub async fn pause_run(&self, run_id: &str) -> Result<(), String> {
        {
            let guard = self.active_cancellations.lock().await;
            if let Some(tx) = guard.get(run_id) {
                let _ = tx.send(true);
            }
        }
        self.persistence
            .update_run_status(run_id, RunStatus::Paused, None, None)
            .await?;
        if let Some(run) = self.persistence.get_run(run_id).await? {
            self.monitor.emit_run_update(&run);
        }
        Ok(())
    }

    /// Executes (or resumes from SQLite checkpoint) a pinned workflow run until it completes,
    /// fails, cancels, pauses, or stops non-blockingly in `WaitingApproval`.
    pub async fn execute_run(
        &self,
        run_id: &str,
        approval_override_for_node: Option<(String, ApprovalDecisionInfo)>,
    ) -> Result<RunStatus, String> {
        let Some(run) = self.persistence.get_run(run_id).await? else {
            return Err(format!("Execução `{run_id}` não encontrada."));
        };
        if run.status.is_terminal() {
            return Ok(run.status);
        }
        let Some(ver) = self.persistence.get_version(&run.version_id).await? else {
            return Err(format!("Versão `{}` não encontrada.", run.version_id));
        };

        let def = ver.definition;
        let (cancel_tx, cancel_rx) = tokio::sync::watch::channel(false);
        {
            self.active_cancellations
                .lock()
                .await
                .insert(run_id.to_string(), cancel_tx.clone());
        }

        self.persistence
            .update_run_status(run_id, RunStatus::Running, None, None)
            .await?;
        if let Some(r) = self.persistence.get_run(run_id).await? {
            self.monitor.emit_run_update(&r);
        }

        let outcome = self
            .drive_dag(run_id, &run.workflow_id, &run.version_id, &run.mode, run.context, &def, approval_override_for_node, cancel_rx)
            .await;

        self.active_cancellations.lock().await.remove(run_id);
        outcome
    }

    #[allow(clippy::too_many_arguments)]
    async fn drive_dag(
        &self,
        run_id: &str,
        workflow_id: &str,
        version_id: &str,
        mode: &str,
        initial_context: Value,
        def: &WorkflowDefinition,
        mut approval_override: Option<(String, ApprovalDecisionInfo)>,
        cancel_rx: tokio::sync::watch::Receiver<bool>,
    ) -> Result<RunStatus, String> {
        let nodes_by_key: HashMap<String, WorkflowNodeDef> = def
            .nodes
            .iter()
            .map(|n| (n.node_key.clone(), n.clone()))
            .collect();

        let mut incoming: HashMap<String, Vec<WorkflowEdgeDef>> = HashMap::new();
        let mut outgoing: HashMap<String, Vec<WorkflowEdgeDef>> = HashMap::new();
        for k in nodes_by_key.keys() {
            incoming.insert(k.clone(), Vec::new());
            outgoing.insert(k.clone(), Vec::new());
        }
        for e in &def.edges {
            incoming
                .entry(e.target_node_key.clone())
                .or_default()
                .push(e.clone());
            outgoing
                .entry(e.source_node_key.clone())
                .or_default()
                .push(e.clone());
        }

        // Load existing step statuses & outputs from SQLite (for resume/recovery)
        let mut step_status: HashMap<String, StepStatus> = HashMap::new();
        let mut step_outputs: HashMap<String, Value> = HashMap::new();
        let mut active_ports_map: HashMap<String, Vec<String>> = HashMap::new();

        for k in nodes_by_key.keys() {
            step_status.insert(k.clone(), StepStatus::Pending);
        }

        if let Some(detail) = self.persistence.get_run_detail(run_id).await? {
            for s in detail.steps {
                step_status.insert(s.node_key.clone(), s.status);
                if let Some(out) = s.output {
                    step_outputs.insert(s.node_key.clone(), out);
                }
            }
        }

        if let Some(cp) = self.persistence.load_latest_checkpoint(run_id).await? {
            if let Some(ap) = cp.state.get("active_ports").and_then(Value::as_object) {
                for (k, v) in ap {
                    if let Some(arr) = v.as_array() {
                        let ports: Vec<String> = arr
                            .iter()
                            .filter_map(Value::as_str)
                            .map(|s| s.to_string())
                            .collect();
                        active_ports_map.insert(k.clone(), ports);
                    }
                }
            }
            if let Some(outs) = cp.state.get("step_outputs").and_then(Value::as_object) {
                for (k, v) in outs {
                    step_outputs.entry(k.clone()).or_insert_with(|| v.clone());
                }
            }
        }

        // If resuming with an explicit approval decision for a WaitingApproval node, reset that node
        // to Pending so it runs immediately with the injected `approval_override`.
        if let Some((ref target_key, _)) = approval_override {
            if step_status.get(target_key) == Some(&StepStatus::WaitingApproval) {
                step_status.insert(target_key.clone(), StepStatus::Pending);
            }
        }

        let sem = Arc::new(Semaphore::new(MAX_PARALLEL_NODES));
        let mut executed_steps = 0usize;

        loop {
            if *cancel_rx.borrow() {
                let current_run = self.persistence.get_run(run_id).await?;
                if matches!(current_run.as_ref().map(|r| r.status), Some(RunStatus::Paused)) {
                    self.flush_checkpoint(run_id, &step_status, &step_outputs, &active_ports_map)
                        .await?;
                    return Ok(RunStatus::Paused);
                }
                self.persistence
                    .update_run_status(run_id, RunStatus::Cancelled, Some("Execução cancelada".into()), None)
                    .await?;
                self.flush_checkpoint(run_id, &step_status, &step_outputs, &active_ports_map)
                    .await?;
                return Ok(RunStatus::Cancelled);
            }

            // Propagate conditional skips deterministically until stable
            propagate_skips(
                &nodes_by_key,
                &incoming,
                &mut step_status,
                &active_ports_map,
            );

            // Check completion / pause / failure / ready frontier
            let mut ready_nodes = Vec::new();
            let mut any_waiting_approval = false;
            let mut any_failed = false;

            for (key, node) in &nodes_by_key {
                match step_status.get(key).copied().unwrap_or(StepStatus::Pending) {
                    StepStatus::WaitingApproval => any_waiting_approval = true,
                    StepStatus::Failed => any_failed = true,
                    StepStatus::Pending | StepStatus::Paused => {
                        if is_node_ready(
                            key,
                            node,
                            &incoming,
                            &step_status,
                            &active_ports_map,
                        ) {
                            ready_nodes.push(key.clone());
                        }
                    }
                    _ => {}
                }
            }

            ready_nodes.sort();

            if any_failed {
                let err_msg = "Uma ou mais etapas falharam".to_string();
                self.flush_checkpoint(run_id, &step_status, &step_outputs, &active_ports_map)
                    .await?;
                self.persistence
                    .update_run_status(run_id, RunStatus::Failed, Some(err_msg), None)
                    .await?;
                if let Some(r) = self.persistence.get_run(run_id).await? {
                    self.monitor.emit_run_update(&r);
                }
                return Ok(RunStatus::Failed);
            }

            if any_waiting_approval && ready_nodes.is_empty() {
                self.flush_checkpoint(run_id, &step_status, &step_outputs, &active_ports_map)
                    .await?;
                self.persistence
                    .update_run_status(run_id, RunStatus::WaitingApproval, None, None)
                    .await?;
                if let Some(r) = self.persistence.get_run(run_id).await? {
                    self.monitor.emit_run_update(&r);
                }
                return Ok(RunStatus::WaitingApproval);
            }

            if ready_nodes.is_empty() {
                // Save skipped steps to DB cleanly before completing
                for (k, st) in &step_status {
                    if *st == StepStatus::Skipped {
                        if let Some(nd) = nodes_by_key.get(k) {
                            let _ = self
                                .persistence
                                .upsert_step_run(
                                    run_id,
                                    k,
                                    &nd.node_type,
                                    StepStatus::Skipped,
                                    1,
                                    None,
                                    None,
                                    None,
                                    &["Ignorado por ramificação condicional".to_string()],
                                    None,
                                    Some(&now_iso()),
                                    Some(0),
                                )
                                .await;
                        }
                    }
                }

                let mut final_ctx = initial_context.as_object().cloned().unwrap_or_default();
                let steps_val: serde_json::Map<String, Value> = step_outputs
                    .iter()
                    .map(|(k, v)| (k.clone(), json!({ "output": v })))
                    .collect();
                final_ctx.insert("steps".to_string(), Value::Object(steps_val));

                self.flush_checkpoint(run_id, &step_status, &step_outputs, &active_ports_map)
                    .await?;
                self.persistence
                    .update_run_status(run_id, RunStatus::Completed, None, Some(Value::Object(final_ctx.clone())))
                    .await?;
                if let Some(r) = self.persistence.get_run(run_id).await? {
                    self.monitor.emit_run_update(&r);
                }
                let _ = self
                    .event_bus
                    .publish(
                        "workflow.completed",
                        workflow_id,
                        Some(format!("wf_done:{run_id}")),
                        json!({ "workflow_id": workflow_id, "run_id": run_id, "mode": mode }),
                    )
                    .await;
                return Ok(RunStatus::Completed);
            }

            // Execute all currently ready nodes concurrently (bounded by MAX_PARALLEL_NODES + MAX_RUN_STEPS)
            let mut join_set = JoinSet::new();
            for node_key in ready_nodes {
                executed_steps += 1;
                if executed_steps > MAX_RUN_STEPS {
                    let msg = format!("Limite de segurança de passos por execução atingido ({MAX_RUN_STEPS})");
                    self.persistence
                        .update_run_status(run_id, RunStatus::Failed, Some(msg), None)
                        .await?;
                    return Ok(RunStatus::Failed);
                }

                let node = nodes_by_key[&node_key].clone();
                let mut upstream_outputs = HashMap::new();
                if let Some(inc_edges) = incoming.get(&node_key) {
                    for e in inc_edges {
                        if let Some(out) = step_outputs.get(&e.source_node_key) {
                            upstream_outputs.insert(e.source_node_key.clone(), out.clone());
                        }
                    }
                }

                let node_override = approval_override
                    .as_ref()
                    .and_then(|(target_k, info)| {
                        if target_k == &node_key {
                            Some(info.clone())
                        } else {
                            None
                        }
                    });
                if node_override.is_some() {
                    approval_override = None;
                }

                step_status.insert(node_key.clone(), StepStatus::Running);
                let run_ctx_snapshot = build_run_context_snapshot(&initial_context, &step_outputs);
                let permit = sem.clone().acquire_owned().await.map_err(|e| e.to_string())?;
                let exec = Arc::clone(&self.executor);
                let pers = self.persistence.clone();
                let mon = self.monitor.clone();
                let app_mgr = self.approvals.clone();
                let run_id_s = run_id.to_string();
                let wf_id_s = workflow_id.to_string();
                let ver_id_s = version_id.to_string();
                let mode_s = mode.to_string();
                let cancel_rx_node = cancel_rx.clone();
                let action_bus_opt = self.action_bus_slot.get().cloned();

                join_set.spawn(async move {
                    let _permit = permit;
                    let step_started = now_iso();
                    let t0 = Instant::now();
                    let _ = pers
                        .upsert_step_run(
                            &run_id_s,
                            &node.node_key,
                            &node.node_type,
                            StepStatus::Running,
                            1,
                            Some(&json!({ "upstream": upstream_outputs })),
                            None,
                            None,
                            &[],
                            Some(&step_started),
                            None,
                            None,
                        )
                        .await;
                    mon.emit_step_update(&run_id_s, &node.node_key, "running", json!({}));

                    // Mutating operations must never be retried automatically to avoid duplicate side effects.
                    let max_attempts = if is_mutating_workflow_node(&node) {
                        1
                    } else {
                        node.retry_max.saturating_add(1).min(6)
                    };
                    let mut final_outcome = StepOutcome::Failed {
                        error: "Não executado".into(),
                        retryable: false,
                        logs: Vec::new(),
                    };
                    let mut used_attempt = 1u32;

                    for attempt in 1..=max_attempts {
                        used_attempt = attempt;
                        let step_ctx = StepExecutionContext {
                            run_id: run_id_s.clone(),
                            workflow_id: wf_id_s.clone(),
                            version_id: ver_id_s.clone(),
                            mode: mode_s.clone(),
                            node: node.clone(),
                            upstream_outputs: upstream_outputs.clone(),
                            run_context: run_ctx_snapshot.clone(),
                            approval_override: node_override.clone(),
                            action_bus: action_bus_opt.clone(),
                            cancel_rx: cancel_rx_node.clone(),
                        };

                        let fut = exec.execute(step_ctx);
                        let outcome = if let Some(timeout_s) = node.timeout_secs.filter(|&s| s > 0) {
                            match tokio::time::timeout(Duration::from_secs(timeout_s), fut).await {
                                Ok(o) => o,
                                Err(_) => StepOutcome::Failed {
                                    error: format!("Timeout após {timeout_s}s"),
                                    retryable: true,
                                    logs: vec![format!("Tentativa {attempt}: timeout ({timeout_s}s)")],
                                },
                            }
                        } else {
                            fut.await
                        };

                        match outcome {
                            StepOutcome::Failed { retryable: true, .. } if attempt < max_attempts => {
                                final_outcome = outcome;
                                let delay_ms = (node.retry_backoff_ms.max(100))
                                    .saturating_mul(1u64 << (attempt - 1).min(4));
                                tokio::time::sleep(Duration::from_millis(delay_ms)).await;
                                continue;
                            }
                            other => {
                                final_outcome = other;
                                break;
                            }
                        }
                    }

                    let elapsed_ms = t0.elapsed().as_millis() as i64;
                    let step_finished = now_iso();

                    match &final_outcome {
                        StepOutcome::Completed { output, logs, .. } => {
                            let _ = pers
                                .upsert_step_run(
                                    &run_id_s,
                                    &node.node_key,
                                    &node.node_type,
                                    StepStatus::Completed,
                                    used_attempt,
                                    None,
                                    Some(output),
                                    None,
                                    logs,
                                    Some(&step_started),
                                    Some(&step_finished),
                                    Some(elapsed_ms),
                                )
                                .await;
                            mon.emit_step_update(&run_id_s, &node.node_key, "completed", json!({ "output": output, "duration_ms": elapsed_ms }));
                        }
                        StepOutcome::WaitingApproval { approval, logs } => {
                            let step_id = pers
                                .upsert_step_run(
                                    &run_id_s,
                                    &node.node_key,
                                    &node.node_type,
                                    StepStatus::WaitingApproval,
                                    used_attempt,
                                    None,
                                    None,
                                    None,
                                    logs,
                                    Some(&step_started),
                                    None,
                                    Some(elapsed_ms),
                                )
                                .await
                                .unwrap_or_default();
                            match app_mgr.request_approval(&run_id_s, &step_id, approval.clone()).await {
                                Ok(rec) => {
                                    mon.emit_step_update(&run_id_s, &node.node_key, "waiting_approval", json!({ "approval": rec }));
                                }
                                Err(err) => {
                                    // Policy permanently blocked (or gateway failure) -> fail cleanly
                                    let _ = pers
                                        .upsert_step_run(
                                            &run_id_s,
                                            &node.node_key,
                                            &node.node_type,
                                            StepStatus::Failed,
                                            used_attempt,
                                            None,
                                            None,
                                            Some(&err),
                                            logs,
                                            Some(&step_started),
                                            Some(&step_finished),
                                            Some(elapsed_ms),
                                        )
                                        .await;
                                    mon.emit_step_update(&run_id_s, &node.node_key, "failed", json!({ "error": err }));
                                    return (
                                        node.node_key,
                                        StepOutcome::Failed {
                                            error: err,
                                            retryable: false,
                                            logs: logs.clone(),
                                        },
                                    );
                                }
                            }
                        }
                        StepOutcome::Failed { error, logs, .. } => {
                            let _ = pers
                                .upsert_step_run(
                                    &run_id_s,
                                    &node.node_key,
                                    &node.node_type,
                                    StepStatus::Failed,
                                    used_attempt,
                                    None,
                                    None,
                                    Some(error),
                                    logs,
                                    Some(&step_started),
                                    Some(&step_finished),
                                    Some(elapsed_ms),
                                )
                                .await;
                            mon.emit_step_update(&run_id_s, &node.node_key, "failed", json!({ "error": error }));
                        }
                    }

                    (node.node_key, final_outcome)
                });
            }

            while let Some(joined) = join_set.join_next().await {
                let (node_key, step_res) = joined.map_err(|e| format!("Workflow step task panicked: {e}"))?;
                match step_res {
                    StepOutcome::Completed {
                        output,
                        active_ports,
                        ..
                    } => {
                        step_status.insert(node_key.clone(), StepStatus::Completed);
                        step_outputs.insert(node_key.clone(), output);
                        if let Some(ports) = active_ports {
                            active_ports_map.insert(node_key, ports);
                        }
                    }
                    StepOutcome::WaitingApproval { .. } => {
                        step_status.insert(node_key, StepStatus::WaitingApproval);
                    }
                    StepOutcome::Failed { .. } => {
                        step_status.insert(node_key, StepStatus::Failed);
                    }
                }
            }

            self.flush_checkpoint(run_id, &step_status, &step_outputs, &active_ports_map)
                .await?;
        }
    }

    async fn flush_checkpoint(
        &self,
        run_id: &str,
        step_status: &HashMap<String, StepStatus>,
        step_outputs: &HashMap<String, Value>,
        active_ports: &HashMap<String, Vec<String>>,
    ) -> Result<(), String> {
        let status_json: serde_json::Map<String, Value> = step_status
            .iter()
            .map(|(k, s)| (k.clone(), json!(s.as_str())))
            .collect();
        let state = json!({
            "step_statuses": Value::Object(status_json),
            "step_outputs": step_outputs,
            "active_ports": active_ports,
        });
        let _ = self.persistence.save_checkpoint(run_id, state).await?;
        Ok(())
    }
}

fn is_mutating_workflow_node(node: &WorkflowNodeDef) -> bool {
    match node.node_type.as_str() {
        "mission.create" | "mission.execute" | "output.save_file" | "integration.test_runner" => true,
        "integration.filesystem" | "integration.obsidian" => matches!(
            node.config
                .get("operation")
                .and_then(Value::as_str)
                .map(|s| s.trim().to_ascii_lowercase())
                .as_deref(),
            Some("write" | "append" | "create_note" | "write_note" | "delete")
        ),
        "integration.http_request" => matches!(
            node.config
                .get("method")
                .and_then(Value::as_str)
                .map(|s| s.trim().to_ascii_uppercase())
                .as_deref(),
            Some("POST" | "PUT" | "PATCH" | "DELETE")
        ),
        "action.dispatch" => {
            let act = node
                .config
                .get("action")
                .and_then(Value::as_str)
                .map(str::trim)
                .unwrap_or("");
            if act == "mission.query" {
                false
            } else if act == "study.execute" {
                let tool = node
                    .config
                    .get("params")
                    .and_then(|p| p.get("tool_name"))
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .unwrap_or("");
                !crate::permissions::policy::READ_ONLY_STUDY_TOOLS.contains(&tool)
            } else {
                true
            }
        }
        _ => false,
    }
}

fn edge_is_active(
    edge: &WorkflowEdgeDef,
    step_status: &HashMap<String, StepStatus>,
    active_ports_map: &HashMap<String, Vec<String>>,
) -> Option<bool> {
    let src_status = step_status.get(&edge.source_node_key).copied().unwrap_or(StepStatus::Pending);
    match src_status {
        StepStatus::Completed => {
            if let Some(active_ports) = active_ports_map.get(&edge.source_node_key) {
                Some(active_ports.iter().any(|p| p == &edge.source_port))
            } else {
                Some(true)
            }
        }
        StepStatus::Skipped | StepStatus::Cancelled | StepStatus::Failed => Some(false),
        StepStatus::Pending | StepStatus::Running | StepStatus::WaitingApproval | StepStatus::Paused => None,
    }
}

fn propagate_skips(
    nodes_by_key: &HashMap<String, WorkflowNodeDef>,
    incoming: &HashMap<String, Vec<WorkflowEdgeDef>>,
    step_status: &mut HashMap<String, StepStatus>,
    active_ports_map: &HashMap<String, Vec<String>>,
) {
    let mut keys: Vec<String> = nodes_by_key.keys().cloned().collect();
    keys.sort();
    let mut changed = true;
    while changed {
        changed = false;
        for key in &keys {
            if step_status.get(key) != Some(&StepStatus::Pending) {
                continue;
            }
            let inc = incoming.get(key).map(|v| v.as_slice()).unwrap_or(&[]);
            if inc.is_empty() {
                continue;
            }
            let all_resolved = inc
                .iter()
                .all(|e| edge_is_active(e, step_status, active_ports_map).is_some());
            if all_resolved {
                let any_active = inc
                    .iter()
                    .any(|e| edge_is_active(e, step_status, active_ports_map) == Some(true));
                if !any_active {
                    step_status.insert(key.clone(), StepStatus::Skipped);
                    changed = true;
                }
            }
        }
    }
}

fn is_node_ready(
    _key: &str,
    node: &WorkflowNodeDef,
    incoming: &HashMap<String, Vec<WorkflowEdgeDef>>,
    step_status: &HashMap<String, StepStatus>,
    active_ports_map: &HashMap<String, Vec<String>>,
) -> bool {
    let inc = incoming
        .get(&node.node_key)
        .map(|v| v.as_slice())
        .unwrap_or(&[]);
    if inc.is_empty() {
        return true;
    }

    let is_wait_first = node.node_type == "logic.merge"
        && node
            .config
            .get("mode")
            .and_then(Value::as_str)
            .unwrap_or("wait_all")
            == "wait_first";

    if is_wait_first {
        return inc
            .iter()
            .any(|e| edge_is_active(e, step_status, active_ports_map) == Some(true));
    }

    let mut has_at_least_one_active = false;
    for e in inc {
        match edge_is_active(e, step_status, active_ports_map) {
            None => return false,
            Some(true) => has_at_least_one_active = true,
            Some(false) => {}
        }
    }
    has_at_least_one_active
}

fn build_run_context_snapshot(initial: &Value, outputs: &HashMap<String, Value>) -> Value {
    let mut m = initial.as_object().cloned().unwrap_or_default();
    let steps_obj: serde_json::Map<String, Value> = outputs
        .iter()
        .map(|(k, v)| (k.clone(), json!({ "output": v })))
        .collect();
    m.insert("steps".to_string(), Value::Object(steps_obj));
    Value::Object(m)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use tempfile::tempdir;
    use crate::permissions::gateway::{DEFAULT_PERMISSION_TTL, PermissionGateway};
    use crate::storage::sqlite::SqliteDatabase;
    use crate::workflows::approval_manager::PendingApprovalSpec;
    use crate::workflows::registry::NodeRegistry;
    use crate::workflows::step_adapters::StepFuture;
    use crate::workflows::types::{WorkflowEdgeDef, WorkflowNodeDef};
    use crate::workflows::validator::validate_definition;

    struct MockStepExec {
        counter: AtomicUsize,
        fail_first_for_retry: AtomicUsize,
    }

    impl StepExecutor for MockStepExec {
        fn execute<'a>(&'a self, ctx: StepExecutionContext) -> StepFuture<'a> {
            Box::pin(async move {
                self.counter.fetch_add(1, Ordering::SeqCst);
                match ctx.node.node_key.as_str() {
                    "trig" => StepOutcome::Completed {
                        output: json!({"items": [1, 2], "count": 2}),
                        active_ports: None,
                        logs: vec!["triggered".into()],
                    },
                    "branch" => {
                        let c = ctx
                            .upstream_outputs
                            .get("trig")
                            .and_then(|v| v.get("count"))
                            .and_then(Value::as_i64)
                            .unwrap_or(0);
                        let port = if c > 0 { "true" } else { "false" }.to_string();
                        StepOutcome::Completed {
                            output: json!({"matched": c > 0}),
                            active_ports: Some(vec![port]),
                            logs: vec![],
                        }
                    }
                    "par_a" => StepOutcome::Completed {
                        output: json!({"a": 10}),
                        active_ports: None,
                        logs: vec![],
                    },
                    "par_b" => {
                        if self.fail_first_for_retry.fetch_add(1, Ordering::SeqCst) == 0 {
                            return StepOutcome::Failed {
                                error: "transient error".into(),
                                retryable: true,
                                logs: vec![],
                            };
                        }
                        StepOutcome::Completed {
                            output: json!({"b": 20}),
                            active_ports: None,
                            logs: vec![],
                        }
                    }
                    "gate" => {
                        if let Some(dec) = ctx.approval_override {
                            let port = if dec.approved { "approved" } else { "rejected" }.to_string();
                            StepOutcome::Completed {
                                output: json!({"approved": dec.approved}),
                                active_ports: Some(vec![port]),
                                logs: vec![],
                            }
                        } else {
                            StepOutcome::WaitingApproval {
                                approval: PendingApprovalSpec {
                                    tool_name: "approval.gate".into(),
                                    operation: "Approve Deploy".into(),
                                    reason: "Need operator sign-off".into(),
                                    risk_level: "HIGH_RISK_MUTATION".into(),
                                    affected_resources: vec![],
                                    ttl_seconds: Some(300),
                                    scoped_caller_role: None,
                                    scoped_bound_action: None,
                                    scoped_action_params: None,
                                },
                                logs: vec![],
                            }
                        }
                    }
                    _ => StepOutcome::Completed {
                        output: json!({"done": true}),
                        active_ports: None,
                        logs: vec![],
                    },
                }
            })
        }
    }

    fn mk_node(key: &str, ntype: &str, retry_max: u32) -> WorkflowNodeDef {
        WorkflowNodeDef {
            node_key: key.into(),
            node_type: ntype.into(),
            category: "test".into(),
            label: key.into(),
            description: "".into(),
            config: json!({ "path": "steps.trig.output.count", "operator": "gt", "value": 0, "mode": "wait_all", "title": "T", "reason": "R", "body_template": "B", "risk_level": "HIGH_RISK_MUTATION" }),
            pos_x: 0.0,
            pos_y: 0.0,
            timeout_secs: None,
            retry_max,
            retry_backoff_ms: 10,
        }
    }

    fn mk_edge(s: &str, sp: &str, t: &str) -> WorkflowEdgeDef {
        WorkflowEdgeDef {
            source_node_key: s.into(),
            source_port: sp.into(),
            target_node_key: t.into(),
            target_port: "in".into(),
            condition_label: None,
        }
    }

    #[tokio::test]
    async fn executes_parallel_branching_retries_skipping_and_resumable_approval() {
        let dir = tempdir().unwrap();
        let db = Arc::new(SqliteDatabase::open(dir.path().join("dag_test.db")).unwrap());
        let persistence = WorkflowPersistence::new(db);
        let perm = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let approvals = WorkflowApprovalManager::new(dir.path().to_path_buf(), persistence.clone(), perm);
        let bus = WorkflowEventBus::new(persistence.clone());
        let monitor = WorkflowMonitor::new(persistence.clone());
        let mock = Arc::new(MockStepExec {
            counter: AtomicUsize::new(0),
            fail_first_for_retry: AtomicUsize::new(0),
        });
        let exec = DagExecutor::new(persistence.clone(), approvals.clone(), bus, monitor, mock.clone());

        let def = WorkflowDefinition {
            nodes: vec![
                mk_node("trig", "trigger.manual", 0),
                mk_node("branch", "logic.if_else", 0),
                mk_node("skip_branch", "output.notify", 0),
                mk_node("par_a", "data.transform", 0),
                mk_node("par_b", "data.transform", 1), // retries once and succeeds!
                mk_node("join", "logic.merge", 0),
                mk_node("gate", "approval.gate", 0),
                mk_node("after_ok", "output.notify", 0),
            ],
            edges: vec![
                mk_edge("trig", "out", "branch"),
                mk_edge("branch", "false", "skip_branch"),
                mk_edge("branch", "true", "par_a"),
                mk_edge("branch", "true", "par_b"),
                mk_edge("par_a", "out", "join"),
                mk_edge("par_b", "out", "join"),
                mk_edge("join", "out", "gate"),
                mk_edge("gate", "approved", "after_ok"),
            ],
            variables: json!({}),
            interview_summary: None,
        };

        let rep = validate_definition(&def, &NodeRegistry::new(), &[]);
        let wf = persistence
            .create_workflow("DAG E2E".into(), "".into(), Some(def), Some(rep), "test".into())
            .await
            .unwrap();
        let ver_id = wf.current_version.unwrap().id;
        let run = persistence
            .create_run(&wf.workflow.id, &ver_id, None, "manual", "live", None, json!({}))
            .await
            .unwrap();

        let status_before = exec.execute_run(&run.id, None).await.unwrap();
        assert_eq!(status_before, RunStatus::WaitingApproval);

        let detail_paused = persistence.get_run_detail(&run.id).await.unwrap().unwrap();
        let skipped = detail_paused.steps.iter().find(|s| s.node_key == "skip_branch");
        assert!(skipped.is_none() || skipped.unwrap().status == StepStatus::Skipped);
        assert_eq!(detail_paused.approvals.len(), 1);
        assert_eq!(detail_paused.approvals[0].status, "pending");

        // Resolve approval and resume
        let perm_id = detail_paused.approvals[0].permission_request_id.clone();
        approvals.resolve(&perm_id, true, "operator", Some("Ship it".into())).await.unwrap();

        let status_after = exec
            .execute_run(
                &run.id,
                Some((
                    "gate".into(),
                    ApprovalDecisionInfo {
                        approved: true,
                        decided_by: "operator".into(),
                        note: Some("Ship it".into()),
                        permission_request_id: None,
                    },
                )),
            )
            .await
            .unwrap();
        assert_eq!(status_after, RunStatus::Completed);

        let detail_final = persistence.get_run_detail(&run.id).await.unwrap().unwrap();
        let skip_step = detail_final.steps.iter().find(|s| s.node_key == "skip_branch").unwrap();
        assert_eq!(skip_step.status, StepStatus::Skipped);
        let par_b_step = detail_final.steps.iter().find(|s| s.node_key == "par_b").unwrap();
        assert_eq!(par_b_step.status, StepStatus::Completed);
        assert_eq!(par_b_step.attempt, 2);
        let after_ok_step = detail_final.steps.iter().find(|s| s.node_key == "after_ok").unwrap();
        assert_eq!(after_ok_step.status, StepStatus::Completed);
    }
}
