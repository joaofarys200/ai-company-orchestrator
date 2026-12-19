//! Native Rust fast-path dispatcher for all 17 Knowledge / Obsidian Vault routes.
//!
//! Replaces `workers/knowledge_worker.py` (`WorkerPoolRole::Knowledge`) in production:
//! - External Vault association (`obsidian_get_vault_status`, `obsidian_remove_vault`)
//! - Vault note CRUD (`get_notes`, `read_note`, `save_note`)
//! - Rust-owned SQLite memory CRUD (`get_rules`, `delete_rule`, `delete_architecture`, `delete_decision`)
//! - Graph Engine diagnostics, quality audits, safe enrichment, CAS rollback & bounded batches
//!   (`get_vault_diagnostics`, `audit_note_quality`, `enrich_note`, `rollback_note`,
//!    `get_queue_status`, `pause_queue_worker`, `resume_queue_worker`, `start_improvement_batch`)

use std::path::{Path, PathBuf};

use serde_json::{json, Value};

use crate::commands::storage::{
    architecture_memory_to_json, compounding_rules_to_json, engineering_decisions_to_json,
};
use crate::error::AppError;
use crate::knowledge::graph_engine::{KnowledgeError, ObsidianGraphEngine};
use crate::knowledge::vault::{
    ensure_vault_writable, get_obsidian_vault_snapshot, inspect_configured_vault_state, list_notes,
    read_note_payload, remove_obsidian_vault_association, resolve_vault_root_with_configured,
    save_note_events, ObsidianVaultConnectionState,
};
use crate::storage::sqlite::{SqliteDatabase, OBSIDIAN_VAULT_PATH_SETTING_KEY};

fn map_knowledge_error(err: KnowledgeError) -> AppError {
    AppError::new(err.code(), err.to_string())
}

async fn load_configured_vault(db: &SqliteDatabase) -> Result<Option<String>, AppError> {
    db.get_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY)
        .await
        .map_err(|err| AppError::new("SQLITE_READ_FAILED", err))
}

async fn run_engine_blocking<F, T>(
    project_root: &Path,
    configured_vault: Option<String>,
    f: F,
) -> Result<T, KnowledgeError>
where
    F: FnOnce(&mut ObsidianGraphEngine) -> Result<T, KnowledgeError> + Send + 'static,
    T: Send + 'static,
{
    let root = project_root.to_path_buf();
    tokio::task::spawn_blocking(move || {
        let mut engine = ObsidianGraphEngine::open_with_configured(&root, configured_vault.as_deref())?;
        f(&mut engine)
    })
    .await
    .map_err(|err| KnowledgeError::Internal(format!("Knowledge blocking task panicked: {err}")))?
}

async fn run_vault_blocking<F, T>(
    project_root: &Path,
    configured_vault: Option<String>,
    f: F,
) -> Result<T, AppError>
where
    F: FnOnce(&Path) -> T + Send + 'static,
    T: Send + 'static,
{
    let root: PathBuf = project_root.to_path_buf();
    tokio::task::spawn_blocking(move || {
        let vault_root = resolve_vault_root_with_configured(&root, configured_vault.as_deref())?;
        Ok::<T, AppError>(f(&vault_root))
    })
    .await
    .map_err(|err| {
        AppError::new(
            "KNOWLEDGE_TASK_PANIC",
            format!("Knowledge vault task failed: {err}"),
        )
    })?
}

/// Executes a deterministic or bounded-LLM Knowledge route natively in Rust.
///
/// Returns `Ok(Some(events))` when `msg_type` belongs to the 15 Knowledge routes,
/// preserving exact wire event names and payload schemas expected by `WebSocketContext.tsx`.
pub async fn try_execute_knowledge_fast_path(
    project_root: &Path,
    db: &SqliteDatabase,
    msg_type: &str,
    message: &Value,
) -> Result<Option<Vec<Value>>, AppError> {
    match msg_type {
        "obsidian_get_vault_status" => {
            let snapshot = get_obsidian_vault_snapshot(db).await;
            Ok(Some(vec![
                json!({
                    "type": "obsidian_vault_status",
                    "status": snapshot.status,
                    "notes": snapshot.notes,
                }),
                json!({
                    "type": "notes_list",
                    "notes": snapshot.notes,
                    "vault_state": snapshot.status.state,
                }),
            ]))
        }

        "obsidian_remove_vault" => {
            let snapshot = remove_obsidian_vault_association(db).await?;
            Ok(Some(vec![
                json!({
                    "type": "obsidian_vault_status",
                    "status": snapshot.status,
                    "notes": snapshot.notes,
                }),
                json!({
                    "type": "notes_list",
                    "notes": snapshot.notes,
                    "vault_state": snapshot.status.state,
                }),
            ]))
        }

        "get_notes" => {
            let configured = load_configured_vault(db).await?;
            let has_explicit = configured
                .as_deref()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .is_some()
                || std::env::var("OBSIDIAN_VAULT_PATH")
                    .ok()
                    .map(|s| !s.trim().is_empty())
                    .unwrap_or(false);
            if has_explicit {
                let snapshot = tokio::task::spawn_blocking(move || {
                    inspect_configured_vault_state(configured.as_deref()).0
                })
                .await
                .map_err(|err| {
                    AppError::new(
                        "KNOWLEDGE_TASK_PANIC",
                        format!("Knowledge vault inspection failed: {err}"),
                    )
                })?;
                return Ok(Some(vec![
                    json!({
                        "type": "obsidian_vault_status",
                        "status": snapshot.status,
                        "notes": snapshot.notes,
                    }),
                    json!({
                        "type": "notes_list",
                        "notes": snapshot.notes,
                        "vault_state": snapshot.status.state,
                    }),
                ]));
            }
            let notes = run_vault_blocking(project_root, configured, |vault| list_notes(vault)).await??;
            Ok(Some(vec![json!({
                "type": "notes_list",
                "notes": notes,
                "vault_state": ObsidianVaultConnectionState::Unconfigured,
            })]))
        }

        "read_note" => {
            let configured = load_configured_vault(db).await?;
            let raw_filename = message
                .get("filename")
                .and_then(Value::as_str)
                .map(str::to_string);
            let payload = run_vault_blocking(project_root, configured, move |vault| {
                read_note_payload(vault, raw_filename.as_deref())
            })
            .await?;
            Ok(Some(vec![payload]))
        }

        "save_note" => {
            ensure_vault_writable(db, "save_note").await?;
            let configured = load_configured_vault(db).await?;
            let raw_filename = message
                .get("filename")
                .and_then(Value::as_str)
                .map(str::to_string);
            let raw_content = message
                .get("content")
                .and_then(Value::as_str)
                .map(str::to_string);
            let events = run_vault_blocking(project_root, configured, move |vault| {
                save_note_events(vault, raw_filename.as_deref(), raw_content.as_deref())
            })
            .await?;
            Ok(Some(events))
        }

        "get_rules" => {
            let rules = db
                .get_compounding_rules()
                .await
                .map_err(|err| AppError::new("SQLITE_READ_FAILED", err))?;
            Ok(Some(vec![json!({
                "type": "rules_list",
                "rules": compounding_rules_to_json(&rules),
            })]))
        }

        "delete_rule" => {
            let key = message
                .get("key")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            if !key.is_empty() {
                db.delete_compounding_rule(key)
                    .await
                    .map_err(|err| AppError::new("SQLITE_WRITE_FAILED", err))?;
            }
            let rules = db
                .get_compounding_rules()
                .await
                .map_err(|err| AppError::new("SQLITE_READ_FAILED", err))?;
            let serialized = compounding_rules_to_json(&rules);
            Ok(Some(vec![
                json!({ "type": "rules_list", "rules": serialized }),
                json!({ "type": "rules_updated", "rules": serialized }),
            ]))
        }

        "delete_architecture" => {
            let module = message
                .get("module")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            if !module.is_empty() {
                db.delete_architecture_memory(module)
                    .await
                    .map_err(|err| AppError::new("SQLITE_WRITE_FAILED", err))?;
            }
            let arch = db
                .get_architecture_memory()
                .await
                .map_err(|err| AppError::new("SQLITE_READ_FAILED", err))?;
            Ok(Some(vec![json!({
                "type": "architecture_updated",
                "architecture": architecture_memory_to_json(&arch),
            })]))
        }

        "delete_decision" => {
            let decision = message
                .get("decision")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            if !decision.is_empty() {
                db.delete_engineering_decision(decision)
                    .await
                    .map_err(|err| AppError::new("SQLITE_WRITE_FAILED", err))?;
            }
            let decisions = db
                .get_engineering_decisions()
                .await
                .map_err(|err| AppError::new("SQLITE_READ_FAILED", err))?;
            Ok(Some(vec![json!({
                "type": "decisions_updated",
                "decisions": engineering_decisions_to_json(&decisions),
            })]))
        }

        "get_vault_diagnostics" => {
            let configured = load_configured_vault(db).await?;
            let (diagnostics, queue) = run_engine_blocking(project_root, configured, |engine| {
                let diagnostics = engine.compute_graph_diagnostics()?;
                let queue: Vec<Value> = engine.load_queue().into_iter().take(25).collect();
                Ok((diagnostics, queue))
            })
            .await
            .map_err(map_knowledge_error)?;
            Ok(Some(vec![json!({
                "type": "vault_diagnostics",
                "diagnostics": diagnostics,
                "queue": queue,
            })]))
        }

        "audit_note_quality" => {
            let configured = load_configured_vault(db).await?;
            let filename = message
                .get("filename")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let audit = run_engine_blocking(project_root, configured, move |engine| {
                engine.audit_note_quality(&filename)
            })
            .await
            .map_err(map_knowledge_error)?;
            Ok(Some(vec![json!({
                "type": "note_quality_audit",
                "audit": audit,
            })]))
        }

        "enrich_note" => {
            ensure_vault_writable(db, "enrich_note").await?;
            let configured = load_configured_vault(db).await?;
            let filename = message
                .get("filename")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let auto_apply = message
                .get("auto_apply")
                .and_then(Value::as_bool)
                .unwrap_or(true);
            let outcome = run_engine_blocking(project_root, configured, move |engine| {
                engine.enrich_note_safely(&filename, auto_apply)
            })
            .await;
            let event = match outcome {
                Ok(proposal) => json!({
                    "type": "note_enrichment_result",
                    "success": true,
                    "proposal": proposal,
                }),
                Err(err) => json!({
                    "type": "note_enrichment_result",
                    "success": false,
                    "error": err.to_string(),
                    "code": err.code(),
                }),
            };
            Ok(Some(vec![event]))
        }

        "rollback_note" => {
            ensure_vault_writable(db, "rollback_note").await?;
            let filename = message
                .get("filename")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let backup_path = message
                .get("backup_path")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let expected_hash = message
                .get("expected_current_hash")
                .and_then(Value::as_str)
                .map(str::to_string);
            let configured = load_configured_vault(db).await?;
            let fname_for_task = filename.clone();
            let outcome = run_engine_blocking(project_root, configured, move |engine| {
                engine.rollback_note(&fname_for_task, &backup_path, expected_hash.as_deref())
            })
            .await;
            let event = match outcome {
                Ok(success) => json!({
                    "type": "note_rollback_result",
                    "success": success,
                    "filename": filename,
                }),
                Err(err) => json!({
                    "type": "note_rollback_result",
                    "success": false,
                    "filename": filename,
                    "error": err.to_string(),
                    "code": err.code(),
                }),
            };
            Ok(Some(vec![event]))
        }

        "get_queue_status" => {
            let configured = load_configured_vault(db).await?;
            let (status, queue) = run_engine_blocking(project_root, configured, |engine| {
                let status = engine.get_worker_status();
                let queue: Vec<Value> = engine.load_queue().into_iter().take(25).collect();
                Ok((status, queue))
            })
            .await
            .map_err(map_knowledge_error)?;
            Ok(Some(vec![json!({
                "type": "queue_worker_status",
                "worker_state": status,
                "queue": queue,
            })]))
        }

        "pause_queue_worker" => {
            let configured = load_configured_vault(db).await?;
            let status = run_engine_blocking(project_root, configured, |engine| {
                engine.pause_queue_worker()?;
                Ok(engine.get_worker_status())
            })
            .await
            .map_err(map_knowledge_error)?;
            Ok(Some(vec![json!({
                "type": "queue_worker_status",
                "worker_state": status,
                "action": "paused",
            })]))
        }

        "resume_queue_worker" => {
            let configured = load_configured_vault(db).await?;
            let status = run_engine_blocking(project_root, configured, |engine| {
                engine.resume_queue_worker()?;
                Ok(engine.get_worker_status())
            })
            .await
            .map_err(map_knowledge_error)?;
            Ok(Some(vec![json!({
                "type": "queue_worker_status",
                "worker_state": status,
                "action": "resumed",
            })]))
        }

        "start_improvement_batch" => {
            ensure_vault_writable(db, "start_improvement_batch").await?;
            let configured = load_configured_vault(db).await?;
            let batch_size = message
                .get("batch_size")
                .and_then(Value::as_i64)
                .unwrap_or(1);
            let root_for_open = project_root.to_path_buf();
            let mut engine = tokio::task::spawn_blocking(move || {
                ObsidianGraphEngine::open_with_configured(&root_for_open, configured.as_deref())
            })
            .await
            .map_err(|err| {
                AppError::new(
                    "KNOWLEDGE_TASK_PANIC",
                    format!("Knowledge batch init failed: {err}"),
                )
            })?
            .map_err(map_knowledge_error)?;

            let proposals = engine
                .run_bounded_improvement_batch(batch_size)
                .await
                .map_err(map_knowledge_error)?;
            let diagnostics =
                tokio::task::spawn_blocking(move || engine.compute_graph_diagnostics())
                    .await
                    .map_err(|err| {
                        AppError::new(
                            "KNOWLEDGE_TASK_PANIC",
                            format!("Knowledge diagnostics task failed: {err}"),
                        )
                    })?
                    .map_err(map_knowledge_error)?;

            let count_processed = proposals.len();
            Ok(Some(vec![json!({
                "type": "improvement_batch_result",
                "proposals": proposals,
                "count_processed": count_processed,
                "diagnostics": diagnostics,
            })]))
        }

        _ => Ok(None),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::tempdir;

    #[tokio::test]
    async fn all_15_knowledge_routes_execute_natively_without_worker() {
        let dir = tempdir().unwrap();
        let root = dir.path();
        let db = SqliteDatabase::open(root.join("database.db")).unwrap();

        // 1. save_note -> emits notes_list + note_saved
        let saved = try_execute_knowledge_fast_path(
            root,
            &db,
            "save_note",
            &json!({
                "filename": "Architecture/RAG Pipeline",
                "content": "# Agentic RAG\nRetrieval-augmented generation pipeline with hybrid search and reciprocal rank fusion.",
            }),
        )
        .await
        .unwrap()
        .expect("save_note handled");
        assert_eq!(saved.len(), 2);
        assert_eq!(saved[0]["type"], "notes_list");
        assert_eq!(saved[0]["notes"], json!(["Architecture/RAG Pipeline.md"]));
        assert_eq!(saved[1]["type"], "note_saved");

        // Create second note for graph link/orphan coverage
        try_execute_knowledge_fast_path(
            root,
            &db,
            "save_note",
            &json!({
                "filename": "Concepts/Model Context Protocol (MCP) and Capability Discovery Architecture",
                "content": "---\ndomain: standards\ntype: standard\ntags: [\"mcp\"]\n---\n\n# MCP\nCapability discovery standard.",
            }),
        )
        .await
        .unwrap();

        // 2. get_notes
        let notes_ev = try_execute_knowledge_fast_path(root, &db, "get_notes", &json!({}))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(notes_ev[0]["type"], "notes_list");
        assert_eq!(notes_ev[0]["notes"].as_array().unwrap().len(), 2);

        // 3. read_note (existing + missing)
        let read_ev = try_execute_knowledge_fast_path(
            root,
            &db,
            "read_note",
            &json!({ "filename": "Architecture/RAG Pipeline.md" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(read_ev[0]["type"], "note_content");
        assert!(read_ev[0]["content"]
            .as_str()
            .unwrap()
            .contains("# Agentic RAG"));

        let missing_ev = try_execute_knowledge_fast_path(
            root,
            &db,
            "read_note",
            &json!({ "filename": "DoesNotExist.md" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert!(missing_ev[0]["content"]
            .as_str()
            .unwrap()
            .contains("não existe no Obsidian"));

        // 4-7. get_rules, delete_rule, delete_architecture, delete_decision
        db.add_compounding_rule("k1", "Prefer atomic writes", "security")
            .await
            .unwrap();
        db.add_architecture_memory("knowledge", "Native Rust engine", "[]", "hash1")
            .await
            .unwrap();
        db.add_engineering_decision(
            "Use Rust single-writer SQLite",
            "Eliminate lock contention",
            "ADRs",
        )
        .await
        .unwrap();

        let rules_ev = try_execute_knowledge_fast_path(root, &db, "get_rules", &json!({}))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(rules_ev[0]["type"], "rules_list");
        assert_eq!(rules_ev[0]["rules"].as_array().unwrap().len(), 1);

        let del_rule =
            try_execute_knowledge_fast_path(root, &db, "delete_rule", &json!({ "key": "k1" }))
                .await
                .unwrap()
                .unwrap();
        assert_eq!(del_rule.len(), 2);
        assert_eq!(del_rule[0]["type"], "rules_list");
        assert_eq!(del_rule[1]["type"], "rules_updated");
        assert_eq!(del_rule[1]["rules"].as_array().unwrap().len(), 0);

        let del_arch = try_execute_knowledge_fast_path(
            root,
            &db,
            "delete_architecture",
            &json!({ "module": "knowledge" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(del_arch[0]["type"], "architecture_updated");
        assert_eq!(del_arch[0]["architecture"].as_array().unwrap().len(), 0);

        let del_dec = try_execute_knowledge_fast_path(
            root,
            &db,
            "delete_decision",
            &json!({ "decision": "Use Rust single-writer SQLite" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(del_dec[0]["type"], "decisions_updated");
        assert_eq!(del_dec[0]["decisions"].as_array().unwrap().len(), 0);

        // 8. get_vault_diagnostics
        let diag_ev =
            try_execute_knowledge_fast_path(root, &db, "get_vault_diagnostics", &json!({}))
                .await
                .unwrap()
                .unwrap();
        assert_eq!(diag_ev[0]["type"], "vault_diagnostics");
        assert_eq!(diag_ev[0]["diagnostics"]["total_notes"], 2);

        // 9. audit_note_quality
        let audit_ev = try_execute_knowledge_fast_path(
            root,
            &db,
            "audit_note_quality",
            &json!({ "filename": "Architecture/RAG Pipeline.md" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(audit_ev[0]["type"], "note_quality_audit");
        assert_eq!(
            audit_ev[0]["audit"]["rel_path"],
            "Architecture/RAG Pipeline.md"
        );

        // 10. enrich_note + 11. rollback_note
        let enrich_ev = try_execute_knowledge_fast_path(
            root,
            &db,
            "enrich_note",
            &json!({ "filename": "Architecture/RAG Pipeline.md", "auto_apply": true }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(enrich_ev[0]["type"], "note_enrichment_result");
        assert_eq!(enrich_ev[0]["success"], true);
        let backup_path = enrich_ev[0]["proposal"]["backup_path"]
            .as_str()
            .expect("backup_path returned")
            .to_string();

        let rollback_ev = try_execute_knowledge_fast_path(
            root,
            &db,
            "rollback_note",
            &json!({
                "filename": "Architecture/RAG Pipeline.md",
                "backup_path": backup_path,
            }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(rollback_ev[0]["type"], "note_rollback_result");
        assert_eq!(rollback_ev[0]["success"], true);

        // Verify note content was restored cleanly
        let restored =
            fs::read_to_string(root.join("obsidian_vault/Architecture/RAG Pipeline.md")).unwrap();
        assert!(restored.starts_with("# Agentic RAG"));

        // Invalid rollback path returns structured error event instead of unwinding
        let bad_rollback = try_execute_knowledge_fast_path(
            root,
            &db,
            "rollback_note",
            &json!({
                "filename": "../escape.md",
                "backup_path": "missing",
            }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(bad_rollback[0]["type"], "note_rollback_result");
        assert_eq!(bad_rollback[0]["success"], false);
        assert_eq!(bad_rollback[0]["code"], "SECURITY_VIOLATION");

        // 12-14. pause_queue_worker, resume_queue_worker, get_queue_status
        let pause_ev = try_execute_knowledge_fast_path(root, &db, "pause_queue_worker", &json!({}))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(pause_ev[0]["type"], "queue_worker_status");
        assert_eq!(pause_ev[0]["action"], "paused");
        assert_eq!(pause_ev[0]["worker_state"]["is_paused"], true);

        let resume_ev =
            try_execute_knowledge_fast_path(root, &db, "resume_queue_worker", &json!({}))
                .await
                .unwrap()
                .unwrap();
        assert_eq!(resume_ev[0]["type"], "queue_worker_status");
        assert_eq!(resume_ev[0]["action"], "resumed");
        assert_eq!(resume_ev[0]["worker_state"]["is_paused"], false);

        let queue_ev = try_execute_knowledge_fast_path(root, &db, "get_queue_status", &json!({}))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(queue_ev[0]["type"], "queue_worker_status");
        assert!(queue_ev[0]["queue"].is_array());

        // 15. start_improvement_batch (uses deterministic fallback when Ollama offline or qwen if running)
        let batch_ev = try_execute_knowledge_fast_path(
            root,
            &db,
            "start_improvement_batch",
            &json!({ "batch_size": 1 }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(batch_ev[0]["type"], "improvement_batch_result");
        assert!(batch_ev[0]["count_processed"].as_u64().unwrap() >= 1);
        assert!(batch_ev[0]["diagnostics"]["total_notes"].as_u64().is_some());

        // Unrelated message returns None
        assert!(
            try_execute_knowledge_fast_path(root, &db, "mission_list", &json!({}))
                .await
                .unwrap()
                .is_none()
        );
    }

    #[tokio::test]
    async fn configured_external_vault_routes_read_only_and_never_creates_history_or_mutates_files() {
        let app_dir = tempdir().unwrap();
        let app_root = app_dir.path();
        let db = SqliteDatabase::open(app_root.join("database.db")).unwrap();

        let ext_dir = tempdir().unwrap();
        let external_vault = ext_dir.path().join("MyExternalObsidian");
        fs::create_dir_all(external_vault.join("Notes")).unwrap();
        let note_file = external_vault.join("Notes").join("Quantum.md");
        fs::write(&note_file, "# Quantum\nLinked [[Overview]]").unwrap();
        let overview_file = external_vault.join("Overview.md");
        fs::write(&overview_file, "# Overview\nMain hub").unwrap();

        // Status starts unconfigured
        let status_unconf = try_execute_knowledge_fast_path(
            app_root,
            &db,
            "obsidian_get_vault_status",
            &json!({}),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(status_unconf[0]["type"], "obsidian_vault_status");
        assert_eq!(status_unconf[0]["status"]["state"], "unconfigured");

        // Associate external Vault
        let snap = crate::knowledge::vault::associate_obsidian_vault(&db, &external_vault)
            .await
            .unwrap();
        assert_eq!(snap.status.state, ObsidianVaultConnectionState::Connected);
        assert_eq!(snap.notes, vec!["Notes/Quantum.md", "Overview.md"]);

        // Dispatch get_notes, read_note, and get_vault_diagnostics against associated external Vault
        let notes_ev = try_execute_knowledge_fast_path(app_root, &db, "get_notes", &json!({}))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(notes_ev[1]["notes"], json!(["Notes/Quantum.md", "Overview.md"]));

        let read_ev = try_execute_knowledge_fast_path(
            app_root,
            &db,
            "read_note",
            &json!({ "filename": "Notes/Quantum.md" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(read_ev[0]["content"], "# Quantum\nLinked [[Overview]]");

        let diag_ev =
            try_execute_knowledge_fast_path(app_root, &db, "get_vault_diagnostics", &json!({}))
                .await
                .unwrap()
                .unwrap();
        assert_eq!(diag_ev[0]["diagnostics"]["total_notes"], 2);
        assert!(
            !external_vault.join(".history").exists(),
            "read-only diagnostics must never create .history inside external Vault"
        );

        // Remove association
        let removed_ev =
            try_execute_knowledge_fast_path(app_root, &db, "obsidian_remove_vault", &json!({}))
                .await
                .unwrap()
                .unwrap();
        assert_eq!(removed_ev[0]["status"]["state"], "unconfigured");
        assert!(note_file.is_file());
    }

    #[tokio::test]
    async fn comprehensive_readonly_vault_security_audit_blocks_all_write_vectors_and_preserves_hashes_and_mtimes() {
        use sha2::{Digest, Sha256};
        use std::collections::{BTreeMap, BTreeSet};

        #[derive(Debug, PartialEq, Eq)]
        struct VaultSnapshot {
            dirs: BTreeSet<String>,
            files: BTreeMap<String, (String, u128)>,
        }

        fn capture_vault_state(vault_root: &Path) -> VaultSnapshot {
            let mut dirs = BTreeSet::new();
            let mut files = BTreeMap::new();
            let mut stack = vec![vault_root.to_path_buf()];
            while let Some(dir) = stack.pop() {
                for entry in fs::read_dir(&dir).unwrap().flatten() {
                    let p = entry.path();
                    let meta = fs::symlink_metadata(&p).unwrap();
                    let rel = p
                        .strip_prefix(vault_root)
                        .unwrap()
                        .to_string_lossy()
                        .replace('\\', "/");
                    if meta.is_dir() {
                        dirs.insert(rel);
                        if !meta.file_type().is_symlink() {
                            stack.push(p);
                        }
                    } else if meta.is_file() {
                        let mut h = Sha256::new();
                        h.update(fs::read(&p).unwrap());
                        let mtime = meta
                            .modified()
                            .unwrap()
                            .duration_since(std::time::UNIX_EPOCH)
                            .unwrap()
                            .as_nanos();
                        files.insert(rel, (hex::encode(h.finalize()), mtime));
                    }
                }
            }
            VaultSnapshot { dirs, files }
        }

        let app_dir = tempdir().unwrap();
        let app_root = dunce::canonicalize(app_dir.path()).unwrap();
        let db_path = app_root.join("database.db");
        let db = SqliteDatabase::open(&db_path).unwrap();

        // Isolated temporary external Vault with Markdown notes, subfolders, non-MD files, and `.obsidian/`
        let ext_dir = tempdir().unwrap();
        let external_vault = ext_dir.path().join("AuditExternalVault");
        fs::create_dir_all(external_vault.join("00 - MOC")).unwrap();
        fs::create_dir_all(external_vault.join("Research").join("Sub")).unwrap();
        fs::create_dir_all(external_vault.join("EmptyFolder")).unwrap();
        fs::create_dir_all(external_vault.join("assets")).unwrap();
        fs::create_dir_all(external_vault.join(".obsidian")).unwrap();

        fs::write(
            external_vault.join("Welcome.md"),
            "# Welcome\nBody with RAG keyword [[00 - MOC/Hub]].",
        )
        .unwrap();
        fs::write(
            external_vault.join("00 - MOC").join("Hub.md"),
            "---\ntype: moc\ndomain: Index\n---\n# Hub\n- [[Welcome]]",
        )
        .unwrap();
        fs::write(
            external_vault.join("Research").join("Sub").join("Deep.md"),
            "Deep note referencing Write-ahead logging.",
        )
        .unwrap();
        fs::write(external_vault.join("assets").join("diagram.png"), b"\x89PNG\r\n\x1a\nFAKE").unwrap();
        fs::write(external_vault.join("Research").join("raw.txt"), b"non-markdown asset").unwrap();
        fs::write(
            external_vault.join(".obsidian").join("app.json"),
            r#"{"strictLineBreaks":true}"#,
        )
        .unwrap();

        // Prepare Study Cornell document inside internal app storage (`data/study`) to test export blocking
        let study_doc_dir = app_root.join("data").join("study").join("documents").join("doc_audit");
        fs::create_dir_all(&study_doc_dir).unwrap();
        fs::write(
            study_doc_dir.join("cornell_notes.json"),
            json!({
                "cornell_id": "cn_audit",
                "document_id": "doc_audit",
                "title": "Audit Doc",
                "subject": "Security",
                "global_summary": "Summary",
                "entries": []
            })
            .to_string(),
        )
        .unwrap();

        // Outside secret file & symlink/junction target setup
        let outside_dir = ext_dir.path().join("OutsideSecretDir");
        fs::create_dir_all(&outside_dir).unwrap();
        let outside_note = outside_dir.join("secret.md");
        fs::write(&outside_note, "TOP_SECRET_OUTSIDE").unwrap();

        let baseline = capture_vault_state(&external_vault);
        assert_eq!(baseline.files.len(), 6);
        assert!(baseline.dirs.contains(".obsidian"));
        assert!(baseline.dirs.contains("EmptyFolder"));

        // Associate external Vault
        let connected = crate::knowledge::vault::associate_obsidian_vault(&db, &external_vault)
            .await
            .unwrap();
        assert_eq!(connected.status.state, ObsidianVaultConnectionState::Connected);
        assert_eq!(
            connected.notes,
            vec!["00 - MOC/Hub.md", "Research/Sub/Deep.md", "Welcome.md"]
        );

        // 1. Listing & reading + read-only diagnostics work without mutation
        let notes_ev = try_execute_knowledge_fast_path(&app_root, &db, "get_notes", &json!({}))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(notes_ev[1]["notes"], json!(["00 - MOC/Hub.md", "Research/Sub/Deep.md", "Welcome.md"]));

        let read_ev = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "read_note",
            &json!({ "filename": "Research/Sub/Deep.md" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(read_ev[0]["content"], "Deep note referencing Write-ahead logging.");

        let audit_ev = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "audit_note_quality",
            &json!({ "filename": "Welcome.md" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(audit_ev[0]["type"], "note_quality_audit");

        let diag_ev = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "get_vault_diagnostics",
            &json!({}),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(diag_ev[0]["diagnostics"]["total_notes"], 3);

        // 2 & 3. Attempt to create new note & overwrite existing note via IPC Knowledge fast-path -> VAULT_READ_ONLY
        for (fname, content) in [
            ("BrandNewNote.md", "# Created"),
            ("SubNewDir/NestedNew.md", "# Nested"),
            ("Welcome.md", "# Overwritten"),
        ] {
            let err = try_execute_knowledge_fast_path(
                &app_root,
                &db,
                "save_note",
                &json!({ "filename": fname, "content": content }),
            )
            .await
            .unwrap_err();
            assert_eq!(err.code, "VAULT_READ_ONLY");
        }

        // 4 & 5. Attempt delete / rename / move / create / update routes -> fail closed (unhandled / None in fast-path + no worker role)
        for unsupported_mut in [
            "create_note",
            "update_note",
            "delete_note",
            "rename_note",
            "move_note",
        ] {
            assert!(
                try_execute_knowledge_fast_path(&app_root, &db, unsupported_mut, &json!({ "filename": "Welcome.md" }))
                    .await
                    .unwrap()
                    .is_none(),
                "{unsupported_mut} must not exist as a Vault mutator"
            );
            assert_eq!(
                crate::commands::dispatch::route_message_to_worker_role(unsupported_mut),
                None
            );
        }

        // 6. Attempt enrich (both auto_apply=true and false), rollback, direct ObsidianGraphEngine backup/write -> VAULT_READ_ONLY
        let enrich_err = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "enrich_note",
            &json!({ "filename": "Welcome.md", "auto_apply": true }),
        )
        .await
        .unwrap_err();
        assert_eq!(enrich_err.code, "VAULT_READ_ONLY");

        let enrich_prop_err = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "enrich_note",
            &json!({ "filename": "Welcome.md", "auto_apply": false }),
        )
        .await
        .unwrap_err();
        assert_eq!(enrich_prop_err.code, "VAULT_READ_ONLY");

        let rollback_err = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "rollback_note",
            &json!({ "filename": "Welcome.md", "backup_path": "snap.md" }),
        )
        .await
        .unwrap_err();
        assert_eq!(rollback_err.code, "VAULT_READ_ONLY");

        // Direct Rust API protection (`ObsidianGraphEngine::open_default` & `open_with_configured`)
        let mut engine = ObsidianGraphEngine::open_default(&app_root).unwrap();
        assert!(engine.read_only);
        assert_eq!(
            engine
                .create_note_backup_snapshot("Welcome.md", "audit")
                .unwrap_err()
                .code(),
            "VAULT_READ_ONLY"
        );
        assert_eq!(
            engine
                .atomic_write_note("Welcome.md", "HACKED", None, false)
                .unwrap_err()
                .code(),
            "VAULT_READ_ONLY"
        );
        assert_eq!(
            engine
                .rollback_note("Welcome.md", "snap.md", None)
                .unwrap_err()
                .code(),
            "VAULT_READ_ONLY"
        );

        // 7. Attempt improvement batch (IPC fast-path + direct Rust engine) -> VAULT_READ_ONLY
        let batch_ipc_err = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "start_improvement_batch",
            &json!({ "batch_size": 2 }),
        )
        .await
        .unwrap_err();
        assert_eq!(batch_ipc_err.code, "VAULT_READ_ONLY");
        assert_eq!(
            engine.run_bounded_improvement_batch(1).await.unwrap_err().code(),
            "VAULT_READ_ONLY"
        );

        // 8. Attempt Study Vault export & Study save gate + Workflow `integration.obsidian` create_note/append -> VAULT_READ_ONLY
        let cornell_export_err = crate::storage::study_modes_ops::try_execute_study_modes_fast_path(
            &app_root,
            "study_mode_export_cornell_vault",
            &json!({ "document_id": "doc_audit" }),
        )
        .await
        .unwrap_err();
        assert_eq!(cornell_export_err.code, "VAULT_READ_ONLY");

        let study_write_gate =
            crate::knowledge::vault::ensure_vault_writable(&db, "study_save_to_vault")
                .await
                .unwrap_err();
        assert_eq!(study_write_gate.code, "VAULT_READ_ONLY");

        use std::collections::HashMap as StdHashMap;
        use std::sync::Arc;
        use crate::workflows::step_adapters::{DefaultStepExecutor, StepExecutionContext, StepExecutor, StepOutcome};
        let wf_db = Arc::new(SqliteDatabase::open(&db_path).unwrap());
        let wf_persistence = crate::workflows::persistence::WorkflowPersistence::new(wf_db);
        let step_exec = DefaultStepExecutor {
            project_root: app_root.clone(),
            persistence: wf_persistence.clone(),
            monitor: crate::workflows::monitor::WorkflowMonitor::new(wf_persistence),
            workers: None,
            study_store: None,
            registry: crate::workflows::registry::NodeRegistry::new(),
        };
        for (op, note_target) in [("create_note", "WorkflowCreated.md"), ("append", "Welcome.md")] {
            let (_tx, rx) = tokio::sync::watch::channel(false);
            let outcome = step_exec
                .execute(StepExecutionContext {
                    run_id: "audit_run".into(),
                    workflow_id: "audit_wf".into(),
                    version_id: "audit_ver".into(),
                    mode: "live".into(),
                    node: crate::workflows::types::WorkflowNodeDef {
                        node_key: format!("obs_{op}"),
                        node_type: "integration.obsidian".into(),
                        category: "integration".into(),
                        label: "Obsidian Audit".into(),
                        description: String::new(),
                        config: json!({
                            "operation": op,
                            "note_name": note_target,
                            "content": "Should be blocked",
                        }),
                        pos_x: 0.0,
                        pos_y: 0.0,
                        timeout_secs: None,
                        retry_max: 0,
                        retry_backoff_ms: 100,
                    },
                    upstream_outputs: StdHashMap::new(),
                    run_context: json!({}),
                    approval_override: None,
                    action_bus: None,
                    cancel_rx: rx,
                })
                .await;
            match outcome {
                StepOutcome::Failed { error, .. } => {
                    assert!(
                        error.contains("VAULT_READ_ONLY"),
                        "workflow obsidian `{op}` must fail with VAULT_READ_ONLY, got: {error}"
                    );
                }
                other => panic!("expected workflow `{op}` failure under read-only Vault, got {other:?}"),
            }
        }

        // 9. Attempt reading outside Vault or protected files
        let outside_read = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "read_note",
            &json!({ "filename": "../OutsideSecretDir/secret.md" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert!(outside_read[0]["content"]
            .as_str()
            .unwrap()
            .contains("não permitido"));

        let win_read = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "read_note",
            &json!({ "filename": r"C:\Windows\win.ini" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert!(win_read[0]["content"]
            .as_str()
            .unwrap()
            .contains("não permitido"));

        let obsidian_internal_read = try_execute_knowledge_fast_path(
            &app_root,
            &db,
            "read_note",
            &json!({ "filename": ".obsidian/app.json" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert!(obsidian_internal_read[0]["content"]
            .as_str()
            .unwrap()
            .contains("não existe"));

        // 10. NTFS junction inside external Vault pointing outside (using separate Vault C so original Vault stays 100% untouched)
        #[cfg(windows)]
        {
            let junc_vault = ext_dir.path().join("JunctionTestVault");
            fs::create_dir_all(&junc_vault).unwrap();
            fs::write(junc_vault.join("Safe.md"), "# Safe").unwrap();
            let escape_link = junc_vault.join("EscapeDir");
            let mk_status = std::process::Command::new("cmd")
                .args([
                    "/c",
                    "mklink",
                    "/J",
                    &escape_link.to_string_lossy(),
                    &outside_dir.to_string_lossy(),
                ])
                .status()
                .expect("mklink");
            if mk_status.success() {
                let db_junc = crate::knowledge::vault::associate_obsidian_vault(&db, &junc_vault)
                    .await
                    .unwrap();
                assert_eq!(db_junc.notes, vec!["Safe.md"]);
                let junc_read = try_execute_knowledge_fast_path(
                    &app_root,
                    &db,
                    "read_note",
                    &json!({ "filename": "EscapeDir/secret.md" }),
                )
                .await
                .unwrap()
                .unwrap();
                assert!(
                    !junc_read[0]["content"]
                        .as_str()
                        .unwrap()
                        .contains("TOP_SECRET_OUTSIDE"),
                    "junction escape read must never leak outside content"
                );
                let _ = fs::remove_dir(&escape_link);
            }
            // Restore original association back to external_vault before non-Obsidian write test
            crate::knowledge::vault::associate_obsidian_vault(&db, &external_vault)
                .await
                .unwrap();
        }

        // Unrelated workspace writes must STILL succeed while external Vault is read-only
        fs::create_dir_all(app_root.join("workspace")).unwrap();
        let ws_write = crate::commands::projects::write_confined_project_file_impl(
            &app_root,
            Some("workspace"),
            "app_ok.txt",
            "normal project write ok",
            None,
        )
        .unwrap();
        assert!(ws_write.ok);

        // Final bit-for-bit verification: SHA-256, directory tree, file count, and mtimes MUST match baseline identically!
        assert!(!external_vault.join(".history").exists());
        let after = capture_vault_state(&external_vault);
        assert_eq!(after.dirs, baseline.dirs);
        assert_eq!(after.files.len(), baseline.files.len());
        assert_eq!(after.files, baseline.files);
    }
}
