//! Idempotent SQLite WAL configuration and `PRAGMA user_version` schema migrations.
//!
//! Targets `PROJECT_ROOT/database.db` (or disposable temp copies in tests). Preserves all
//! existing rows and any non-core tables (for example legacy RHO tables during transition).

use rusqlite::{Connection, TransactionBehavior};

pub const CURRENT_SCHEMA_VERSION: i64 = 6;

/// Applies WAL durability and concurrency pragmas on the single exclusive writer connection.
pub fn configure_writer_connection(conn: &Connection) -> Result<(), String> {
    conn.execute_batch(
        "
        PRAGMA journal_mode = WAL;
        PRAGMA synchronous = NORMAL;
        PRAGMA busy_timeout = 10000;
        PRAGMA foreign_keys = ON;
        PRAGMA temp_store = MEMORY;
        ",
    )
    .map_err(|e| format!("Failed to configure SQLite writer pragmas: {e}"))
}

/// Applies safe read-only pragmas for concurrent reader connections in WAL mode.
pub fn configure_reader_connection(conn: &Connection) -> Result<(), String> {
    conn.execute_batch(
        "
        PRAGMA query_only = ON;
        PRAGMA busy_timeout = 10000;
        PRAGMA foreign_keys = ON;
        PRAGMA temp_store = MEMORY;
        ",
    )
    .map_err(|e| format!("Failed to configure SQLite reader pragmas: {e}"))
}

/// Migrates the core JARVIS OS schema up to `CURRENT_SCHEMA_VERSION` without dropping
/// existing rows or unrecognized tables.
pub fn apply_migrations(conn: &mut Connection) -> Result<i64, String> {
    let current_version: i64 = conn
        .query_row("PRAGMA user_version", [], |row| row.get(0))
        .map_err(|e| format!("Failed to read SQLite user_version: {e}"))?;

    if current_version > CURRENT_SCHEMA_VERSION {
        return Err(format!(
            "Database schema version {current_version} is newer than supported version {CURRENT_SCHEMA_VERSION}"
        ));
    }

    if current_version < 1 {
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|e| format!("Failed to begin migration transaction: {e}"))?;

        tx.execute_batch(
            "
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                status TEXT DEFAULT 'idle',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                sender TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions (id)
            );

            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                description TEXT,
                html_content TEXT,
                css_content TEXT,
                js_content TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions (id)
            );

            CREATE TABLE IF NOT EXISTS compounding_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rule_key TEXT UNIQUE,
                description TEXT,
                correction TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS architecture_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                module TEXT NOT NULL UNIQUE,
                purpose TEXT,
                dependencies TEXT,
                constraints TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS engineering_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                decision TEXT NOT NULL,
                reason TEXT NOT NULL,
                impact TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS strategic_goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                goal TEXT NOT NULL,
                criteria TEXT,
                status TEXT DEFAULT 'active',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS event_sourcing_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                details TEXT,
                timestamp TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_messages_session_id
            ON messages (session_id, id);

            CREATE INDEX IF NOT EXISTS idx_projects_session_id
            ON projects (session_id, id DESC);

            CREATE INDEX IF NOT EXISTS idx_event_sourcing_ts
            ON event_sourcing_log (id DESC);

            UPDATE messages
            SET sender = 'JARVIS'
            WHERE UPPER(sender) IN ('OPENCLAW', 'OPEN_CLAW');

            PRAGMA user_version = 1;
            ",
        )
        .map_err(|e| format!("Failed to apply v1 core schema migration: {e}"))?;

        tx.commit()
            .map_err(|e| format!("Failed to commit v1 schema migration: {e}"))?;
    }

    let post_v1_version: i64 = conn
        .query_row("PRAGMA user_version", [], |row| row.get(0))
        .map_err(|e| format!("Failed to read SQLite user_version after v1: {e}"))?;

    if post_v1_version < 2 {
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|e| format!("Failed to begin v2 workflow migration transaction: {e}"))?;

        tx.execute_batch(
            "
            CREATE TABLE IF NOT EXISTS workflows (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'draft',
                active_version_id TEXT,
                current_draft_version_id TEXT,
                concurrency_limit INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                archived_at TEXT
            );

            CREATE TABLE IF NOT EXISTS workflow_versions (
                id TEXT PRIMARY KEY,
                workflow_id TEXT NOT NULL,
                version_number INTEGER NOT NULL,
                definition_json TEXT NOT NULL,
                validation_status TEXT NOT NULL DEFAULT 'invalid',
                validation_report_json TEXT,
                change_summary TEXT NOT NULL DEFAULT '',
                created_by TEXT NOT NULL DEFAULT 'user',
                created_at TEXT NOT NULL,
                FOREIGN KEY (workflow_id) REFERENCES workflows (id) ON DELETE CASCADE,
                UNIQUE (workflow_id, version_number)
            );

            CREATE TABLE IF NOT EXISTS workflow_nodes (
                id TEXT PRIMARY KEY,
                version_id TEXT NOT NULL,
                node_key TEXT NOT NULL,
                node_type TEXT NOT NULL,
                category TEXT NOT NULL,
                label TEXT NOT NULL,
                config_json TEXT NOT NULL DEFAULT '{}',
                pos_x REAL NOT NULL DEFAULT 0.0,
                pos_y REAL NOT NULL DEFAULT 0.0,
                timeout_secs INTEGER,
                retry_max INTEGER NOT NULL DEFAULT 0,
                retry_backoff_ms INTEGER NOT NULL DEFAULT 1000,
                FOREIGN KEY (version_id) REFERENCES workflow_versions (id) ON DELETE CASCADE,
                UNIQUE (version_id, node_key)
            );

            CREATE TABLE IF NOT EXISTS workflow_edges (
                id TEXT PRIMARY KEY,
                version_id TEXT NOT NULL,
                source_node_key TEXT NOT NULL,
                source_port TEXT NOT NULL DEFAULT 'out',
                target_node_key TEXT NOT NULL,
                target_port TEXT NOT NULL DEFAULT 'in',
                condition_label TEXT,
                FOREIGN KEY (version_id) REFERENCES workflow_versions (id) ON DELETE CASCADE,
                UNIQUE (version_id, source_node_key, source_port, target_node_key, target_port)
            );

            CREATE TABLE IF NOT EXISTS workflow_triggers (
                id TEXT PRIMARY KEY,
                workflow_id TEXT NOT NULL,
                version_id TEXT NOT NULL,
                node_key TEXT NOT NULL,
                trigger_kind TEXT NOT NULL,
                config_json TEXT NOT NULL DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 0,
                next_fire_at TEXT,
                last_fired_at TEXT,
                cursor_json TEXT,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (workflow_id) REFERENCES workflows (id) ON DELETE CASCADE,
                FOREIGN KEY (version_id) REFERENCES workflow_versions (id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS workflow_runs (
                id TEXT PRIMARY KEY,
                workflow_id TEXT NOT NULL,
                version_id TEXT NOT NULL,
                trigger_id TEXT,
                trigger_kind TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'live',
                idempotency_key TEXT UNIQUE,
                status TEXT NOT NULL,
                context_json TEXT NOT NULL DEFAULT '{}',
                started_at TEXT,
                finished_at TEXT,
                error_summary TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (workflow_id) REFERENCES workflows (id) ON DELETE CASCADE,
                FOREIGN KEY (version_id) REFERENCES workflow_versions (id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS workflow_step_runs (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                node_key TEXT NOT NULL,
                node_type TEXT NOT NULL,
                status TEXT NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 1,
                input_json TEXT,
                output_json TEXT,
                error_message TEXT,
                logs_json TEXT NOT NULL DEFAULT '[]',
                started_at TEXT,
                finished_at TEXT,
                duration_ms INTEGER,
                FOREIGN KEY (run_id) REFERENCES workflow_runs (id) ON DELETE CASCADE,
                UNIQUE (run_id, node_key)
            );

            CREATE TABLE IF NOT EXISTS workflow_events (
                id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                source TEXT NOT NULL,
                dedup_key TEXT UNIQUE,
                payload_json TEXT NOT NULL DEFAULT '{}',
                processed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS workflow_approvals (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                step_run_id TEXT NOT NULL,
                permission_request_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                operation TEXT NOT NULL,
                risk_level TEXT NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL,
                decided_by TEXT,
                decision_note TEXT,
                expires_at TEXT,
                created_at TEXT NOT NULL,
                decided_at TEXT,
                FOREIGN KEY (run_id) REFERENCES workflow_runs (id) ON DELETE CASCADE,
                FOREIGN KEY (step_run_id) REFERENCES workflow_step_runs (id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS workflow_checkpoints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                state_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (run_id) REFERENCES workflow_runs (id) ON DELETE CASCADE,
                UNIQUE (run_id, seq)
            );

            CREATE TABLE IF NOT EXISTS workflow_artifacts (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                node_key TEXT NOT NULL,
                artifact_kind TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT,
                file_path TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (run_id) REFERENCES workflow_runs (id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS workflow_notifications (
                id TEXT PRIMARY KEY,
                run_id TEXT,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'info',
                read_flag INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (run_id) REFERENCES workflow_runs (id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS custom_node_types (
                type_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                contract_json TEXT NOT NULL,
                created_by TEXT NOT NULL DEFAULT 'jarvis_ai',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS workflow_interviews (
                id TEXT PRIMARY KEY,
                workflow_id TEXT,
                name TEXT NOT NULL,
                objective TEXT NOT NULL,
                history_json TEXT NOT NULL DEFAULT '[]',
                current_question_json TEXT,
                status TEXT NOT NULL DEFAULT 'in_progress',
                spec_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (workflow_id) REFERENCES workflows (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_workflow_versions_wf
            ON workflow_versions (workflow_id, version_number DESC);

            CREATE INDEX IF NOT EXISTS idx_workflow_triggers_sched
            ON workflow_triggers (enabled, trigger_kind, next_fire_at);

            CREATE INDEX IF NOT EXISTS idx_workflow_runs_wf_created
            ON workflow_runs (workflow_id, created_at DESC);

            CREATE INDEX IF NOT EXISTS idx_workflow_runs_status
            ON workflow_runs (status, updated_at);

            CREATE INDEX IF NOT EXISTS idx_workflow_step_runs_run
            ON workflow_step_runs (run_id, status);

            CREATE INDEX IF NOT EXISTS idx_workflow_approvals_status
            ON workflow_approvals (status, permission_request_id);

            CREATE INDEX IF NOT EXISTS idx_workflow_events_type
            ON workflow_events (event_type, processed, created_at DESC);

            CREATE INDEX IF NOT EXISTS idx_workflow_notifications_unread
            ON workflow_notifications (read_flag, created_at DESC);

            PRAGMA user_version = 2;
            ",
        )
        .map_err(|e| format!("Failed to apply v2 workflow schema migration: {e}"))?;

        tx.commit()
            .map_err(|e| format!("Failed to commit v2 workflow migration: {e}"))?;
    }

    if current_version < 3 {
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|e| format!("Failed to begin v3 clarification migration transaction: {e}"))?;

        let mut has_clarification_col = false;
        {
            let mut stmt = tx
                .prepare("PRAGMA table_info(workflow_interviews)")
                .map_err(|e| format!("Failed to inspect workflow_interviews schema: {e}"))?;
            let cols = stmt
                .query_map([], |row| row.get::<_, String>(1))
                .map_err(|e| format!("Failed to iterate workflow_interviews columns: {e}"))?;
            for col in cols {
                if col.map_err(|e| e.to_string())? == "clarification_json" {
                    has_clarification_col = true;
                    break;
                }
            }
        }
        if !has_clarification_col {
            tx.execute(
                "ALTER TABLE workflow_interviews ADD COLUMN clarification_json TEXT",
                [],
            )
            .map_err(|e| format!("Failed to add clarification_json column: {e}"))?;
        }

        tx.execute_batch(
            "
            CREATE INDEX IF NOT EXISTS idx_workflow_interviews_status_updated
            ON workflow_interviews (status, updated_at DESC);

            PRAGMA user_version = 3;
            ",
        )
        .map_err(|e| format!("Failed to apply v3 workflow interview migration: {e}"))?;

        tx.commit()
            .map_err(|e| format!("Failed to commit v3 workflow migration: {e}"))?;
    }

    let post_v3_version: i64 = conn
        .query_row("PRAGMA user_version", [], |row| row.get(0))
        .map_err(|e| format!("Failed to read SQLite user_version after v3: {e}"))?;

    if post_v3_version < 4 {
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|e| format!("Failed to begin v4 settings migration transaction: {e}"))?;

        tx.execute_batch(
            "
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            PRAGMA user_version = 4;
            ",
        )
        .map_err(|e| format!("Failed to apply v4 app_settings migration: {e}"))?;

        tx.commit()
            .map_err(|e| format!("Failed to commit v4 app_settings migration: {e}"))?;
    }

    let post_v4_version: i64 = conn
        .query_row("PRAGMA user_version", [], |row| row.get(0))
        .map_err(|e| format!("Failed to read SQLite user_version after v4: {e}"))?;

    if post_v4_version < 5 {
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|e| format!("Failed to begin v5 proactive_briefings migration transaction: {e}"))?;

        tx.execute_batch(
            "
            CREATE TABLE IF NOT EXISTS proactive_briefings (
                id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}',
                severity TEXT NOT NULL DEFAULT 'info',
                read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_proactive_briefings_read_created
            ON proactive_briefings (read, created_at DESC);

            CREATE INDEX IF NOT EXISTS idx_proactive_briefings_agent_created
            ON proactive_briefings (agent_id, created_at DESC);

            PRAGMA user_version = 5;
            ",
        )
        .map_err(|e| format!("Failed to apply v5 proactive_briefings migration: {e}"))?;

        tx.commit()
            .map_err(|e| format!("Failed to commit v5 proactive_briefings migration: {e}"))?;
    }

    let post_v5_version: i64 = conn
        .query_row("PRAGMA user_version", [], |row| row.get(0))
        .map_err(|e| format!("Failed to read SQLite user_version after v5: {e}"))?;

    if post_v5_version < 6 {
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|e| format!("Failed to begin v6 personal_memories migration transaction: {e}"))?;

        tx.execute_batch(
            "
            CREATE TABLE IF NOT EXISTS personal_memories (
                id TEXT PRIMARY KEY,
                category TEXT NOT NULL DEFAULT 'fact',
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                tags_json TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'manual',
                importance INTEGER NOT NULL DEFAULT 3,
                pinned INTEGER NOT NULL DEFAULT 0,
                recall_count INTEGER NOT NULL DEFAULT 0,
                last_recalled_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_personal_memories_pinned_updated
            ON personal_memories (pinned DESC, importance DESC, updated_at DESC);

            CREATE INDEX IF NOT EXISTS idx_personal_memories_category
            ON personal_memories (category, updated_at DESC);

            PRAGMA user_version = 6;
            ",
        )
        .map_err(|e| format!("Failed to apply v6 personal_memories migration: {e}"))?;

        tx.commit()
            .map_err(|e| format!("Failed to commit v6 personal_memories migration: {e}"))?;
    }

    let final_version: i64 = conn
        .query_row("PRAGMA user_version", [], |row| row.get(0))
        .map_err(|e| format!("Failed to verify final SQLite user_version: {e}"))?;

    Ok(final_version)
}
