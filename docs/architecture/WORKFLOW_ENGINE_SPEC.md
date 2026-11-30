# JARVIS OS — Workflow Studio & Workflow Engine Architectural Specification (Phase 1)

**Branch:** `feat/workflow-studio-engine`  
**Base Commit:** `origin/main` (`3ec7539` — post-merge PR #6 integrating `fix/eliminate-cmd-windows` at `4116dba`; zero diff between `4116dba` and `3ec7539`).  
**Preserved Branches & Local Data:** Local `main` (`7dcd5ff`) and `fix/eliminate-cmd-windows` (`4116dba`) remain untouched; all existing uncommitted study, obsidian, and checkpoint files in the working tree are preserved intact.

---

## 1. Architecture Audit & Integration Map

### 1.1 Integration Classification Matrix

| Capability Area | Observed Implementation | Status | Boundary / Adaptation Required |
| :--- | :--- | :--- | :--- |
| **Tauri 2 Shell & State** | `src-tauri/src/lib.rs`, `commands/media.rs` (`RuntimeServices`), `commands/dispatch.rs` (`dispatch_client_message`), `tauri.conf.json`, `capabilities/main-window.json` | **Reusable** | Register `WorkflowEngine` inside `RuntimeServices` and dispatch `"workflow_*"` routes via a Rust fast-path (`workflows::dispatch`) + typed Tauri commands where needed. |
| **SQLite Persistence** | `src-tauri/src/storage/sqlite.rs` (`SqliteDatabase` single-writer actor thread `"jarvis-sqlite-writer"`, `write_with`, WAL readers), `storage/migrations.rs` (`CURRENT_SCHEMA_VERSION = 1`), `workers/common/db_guard.py` | **Adapt (Additive Migration)** | Upgrade `CURRENT_SCHEMA_VERSION` from `1` to `2` in `migrations.rs`, adding Workflow tables (`workflows`, `workflow_versions`, `workflow_triggers`, `workflow_runs`, `workflow_step_runs`, `workflow_approvals`, `workflow_events`, `workflow_checkpoints`, `workflow_artifacts`, `workflow_notifications`, `custom_node_types`). Python remains forbidden from writing `database.db` (`JARVIS_DB_WRITE_OWNER=rust`). |
| **Workers & IPC** | `src-tauri/src/workers/supervisor.rs` (`WorkerPoolRole::{Ai, Study, Mission, Voice}`, `ensure_worker`, `call`, `start_streaming`), `process/job_object.rs`, `workers/common/domain_bridge.py` (`rpc_domain_dispatch`, `rpc_model_execute`) | **Reuse + Extend RPC** | Keep WorkerSupervisor as sole process manager (`CREATE_NO_WINDOW`, JobObject 4 GiB cap, secret env scrubbing). Add structured workflow RPC endpoints on `ai` worker (`workflow.ai_interview`, `workflow.ai_generate`, `workflow.ai_modify`, `workflow.ai_propose_node`, `workflow.agent_step`, `workflow.http_request`). |
| **Permissions & Confinement** | `src-tauri/src/permissions/gateway.rs` (`PermissionGateway`, 300s default TTL), `commands/permission_dispatch.rs`, `permissions/path_jail.rs`, `process/command_guard.rs`, `protocol/ssrf_guard.rs` | **Reuse + Persistent Bridge** | Wrap `PermissionGateway` + `.jarvis/permissions/requests/*.json` with SQLite `workflow_approvals` so workflow human gates are non-blocking, recover after restart, and surface cleanly in `PermissionApprovalModal` AND Workflow Studio. |
| **Missions & TaskGraph** | `workers/mission_worker.py`, `src-tauri/src/commands/mission_dispatch.rs` (read-only), `agents/mission_persistence.py` (Python writes `state.db` + `mission.json`), `agents/task_graph.py`, `agents/executors/__init__.py` (`CODING`, `PROJECT_BUILD` only) | **Reuse (Strict Ownership Split)** | Rust Workflow Engine NEVER writes per-mission `state.db`. `mission.*` nodes invoke `mission` worker (`mission_create`, `work_package_execute` / `mission_start`, `mission_get`, event wait). Respect that only `CODING` and `PROJECT_BUILD` WorkPackage executors are supported (`RESEARCH`/`DOCUMENT`/`EXPERIMENT`/`REVIEW`/`GENERIC` are disabled). |
| **Agents & Swarm** | `agents/agent_profiles.py` (`alex`, `clara`, `devon`, `quinn`), `agents/swarm_coordinator.py`, `agents/swarm_agents.py`, `backend/services/model_service.py`, `backend/model_harness/` | **Reuse** | Route explicit (`alex`/`clara`/`devon`/`quinn`) or auto-selected (`auto` via `AgentProfileRegistry` capabilities) workflow AI steps through `ai` worker with structured schemas & profile-scoped allowed tools. |
| **Knowledge / Study / Projects** | `src-tauri/src/knowledge/{vault,graph_engine,dispatch}.rs`, `storage/study_store.rs`, `commands/project_dispatch.rs`, `commands/projects.rs` | **Reuse Natively in Rust** | Filesystem & Obsidian vault workflow nodes call Rust `path_jail`, `atomic_fs`, `knowledge::vault`, and `command_guard` directly without spawning extra workers or shells. |
| **GitHub & External APIs** | Local git read-only via `command_guard.rs` (`status`, `diff`, `log`, `show`, `branch`, `rev-parse`); `httpx` (Python); `protocol/ssrf_guard.rs` (Rust). **Zero native GitHub REST/webhook server currently exists; `GITHUB_TOKEN` is scrubbed from worker env.** | **Honest Implementation / Greenfield** | Do NOT expose unimplemented GitHub write/webhook stubs. Implement: (1) `integration.git_local` (real Rust `command_guard`), (2) `integration.http_request` (Rust `ssrf_guard` pre-validation + redirect-disabled Python `httpx` execution under PermissionGateway), and (3) `integration.github` + `trigger.github_poll` (real read-only REST queries against `https://api.github.com` for public repos or explicit opt-in PAT header passed per-request without worker env leakage + ETag/cursor polling). |
| **Frontend UI & Canvas** | React `19.2.6`, Tailwind v4 (`#080c12`, `#0b111a`, `#0f1722`, `#38bdf8`), `ObsidianVaultView.tsx` SVG canvas pattern, `Modal.tsx`, `ResizableSplitPane.tsx`, `TauriTransportAdapter.ts`. Zero graph/DnD external npm deps. | **Extend Native Patterns** | Add top-level domain `'workflow'` (`Workflow Studio`) to `SpatialBoardDomain` (`boardBuilders.ts`), left navigation rail (`WorkspaceViewer.tsx`), and Standby HUD (`HologramCore.tsx`), keeping existing domains untouched. Build interactive pan/zoom/connect SVG+HTML Workflow Canvas without heavy React19-incompatible external libs. |

### 1.2 Architectural Constraints & Non-Negotiables

1. **Rust Ownership:** Workflow registry, versioning, triggers, cron/interval scheduler, event bus, DAG execution, condition engine, checkpointing, crash recovery, and SQLite state live 100% in `src-tauri/src/workflows/`.
2. **No Second Database:** Canonical `database.db` (managed exclusively by Rust `SqliteDatabase` writer actor) stores all workflow tables via `PRAGMA user_version = 2`.
3. **Immutable Running Versions:** Updating a workflow creates a new `workflow_versions` row (`version_number + 1`). Every `workflow_runs` row pins its `version_id` at start time and executes strictly against that immutable snapshot.
4. **Zero Arbitrary AI Code Execution:** AI outputs (interview turns, generated DAGs, NL change diffs, custom node proposals) MUST conform to Draft-07 JSON Schemas validated in `ModelHarness` AND re-validated structurally in Rust. Custom node types compose ONLY verified built-in execution primitives with validated schemas and permissions.
5. **Zero Console Windows on Windows:** All subprocess work continues through `command_guard` / `WorkerSupervisor` with `CREATE_NO_WINDOW`.
6. **Zero Unimplemented Stubs:** Every node listed in the Node Library has a verified, concrete Rust/Worker execution adapter. Any unconfigured external service stays gated clearly by required inputs/permissions rather than faking results.

---

## 2. Persistence Model (`database.db`, Schema Version 2)

Added transactionally inside `src-tauri/src/storage/migrations.rs` when `user_version < 2`:

1. `workflows`:
   - `id TEXT PRIMARY KEY` (UUID), `name TEXT NOT NULL`, `description TEXT NOT NULL DEFAULT ''`, `status TEXT NOT NULL DEFAULT 'draft'` (`draft | active | paused | disabled`), `active_version_id TEXT`, `current_draft_version_id TEXT`, `concurrency_limit INTEGER NOT NULL DEFAULT 1`, `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`, `archived_at TEXT`.
2. `workflow_versions`:
   - `id TEXT PRIMARY KEY`, `workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE`, `version_number INTEGER NOT NULL`, `definition_json TEXT NOT NULL` (canonical snapshot including nodes, edges, layout, interview metadata), `validation_status TEXT NOT NULL DEFAULT 'invalid'`, `validation_report_json TEXT`, `change_summary TEXT NOT NULL DEFAULT ''`, `created_by TEXT NOT NULL DEFAULT 'user'`, `created_at TEXT NOT NULL`, `UNIQUE(workflow_id, version_number)`.
3. `workflow_nodes` & `workflow_edges` (normalized relational index synchronized atomically when saving a version, referencing `version_id`):
   - `workflow_nodes (id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES workflow_versions(id) ON DELETE CASCADE, node_key TEXT NOT NULL, node_type TEXT NOT NULL, category TEXT NOT NULL, label TEXT NOT NULL, config_json TEXT NOT NULL, pos_x REAL NOT NULL, pos_y REAL NOT NULL, timeout_secs INTEGER, retry_max INTEGER NOT NULL DEFAULT 0, retry_backoff_ms INTEGER NOT NULL DEFAULT 1000, UNIQUE(version_id, node_key))`
   - `workflow_edges (id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES workflow_versions(id) ON DELETE CASCADE, source_node_key TEXT NOT NULL, source_port TEXT NOT NULL DEFAULT 'out', target_node_key TEXT NOT NULL, target_port TEXT NOT NULL DEFAULT 'in', condition_label TEXT, UNIQUE(version_id, source_node_key, source_port, target_node_key, target_port))`
4. `workflow_triggers`:
   - `id TEXT PRIMARY KEY`, `workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE`, `version_id TEXT NOT NULL REFERENCES workflow_versions(id) ON DELETE CASCADE`, `node_key TEXT NOT NULL`, `trigger_kind TEXT NOT NULL` (`manual | schedule | internal_event | file_watch | github_poll | webhook`), `config_json TEXT NOT NULL`, `enabled INTEGER NOT NULL DEFAULT 0`, `next_fire_at TEXT`, `last_fired_at TEXT`, `cursor_json TEXT` (e.g. GitHub ETag/last ID, file hashes), `updated_at TEXT NOT NULL`.
5. `workflow_runs`:
   - `id TEXT PRIMARY KEY`, `workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE`, `version_id TEXT NOT NULL REFERENCES workflow_versions(id)`, `trigger_id TEXT`, `trigger_kind TEXT NOT NULL`, `mode TEXT NOT NULL DEFAULT 'live'` (`live | test`), `idempotency_key TEXT UNIQUE`, `status TEXT NOT NULL` (`pending | running | waiting_approval | paused | completed | failed | cancelled`), `context_json TEXT NOT NULL DEFAULT '{}'`, `started_at TEXT`, `finished_at TEXT`, `error_summary TEXT`, `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`.
6. `workflow_step_runs`:
   - `id TEXT PRIMARY KEY`, `run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE`, `node_key TEXT NOT NULL`, `node_type TEXT NOT NULL`, `status TEXT NOT NULL` (`pending | running | waiting_approval | paused | completed | failed | skipped | cancelled`), `attempt INTEGER NOT NULL DEFAULT 1`, `input_json TEXT`, `output_json TEXT`, `error_message TEXT`, `logs_json TEXT NOT NULL DEFAULT '[]'`, `started_at TEXT`, `finished_at TEXT`, `duration_ms INTEGER`, `UNIQUE(run_id, node_key)`.
7. `workflow_events`:
   - `id TEXT PRIMARY KEY`, `event_type TEXT NOT NULL`, `source TEXT NOT NULL`, `dedup_key TEXT UNIQUE`, `payload_json TEXT NOT NULL`, `processed INTEGER NOT NULL DEFAULT 0`, `created_at TEXT NOT NULL`.
8. `workflow_approvals`:
   - `id TEXT PRIMARY KEY`, `run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE`, `step_run_id TEXT NOT NULL REFERENCES workflow_step_runs(id) ON DELETE CASCADE`, `permission_request_id TEXT NOT NULL`, `tool_name TEXT NOT NULL`, `operation TEXT NOT NULL`, `risk_level TEXT NOT NULL`, `reason TEXT NOT NULL`, `status TEXT NOT NULL` (`pending | approved | denied | expired | cancelled`), `decided_by TEXT`, `decision_note TEXT`, `expires_at TEXT`, `created_at TEXT NOT NULL`, `decided_at TEXT`.
9. `workflow_checkpoints`:
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`, `run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE`, `seq INTEGER NOT NULL`, `state_json TEXT NOT NULL` (completed/skipped/failed node keys, active outputs, branch decisions), `created_at TEXT NOT NULL`, `UNIQUE(run_id, seq)`.
10. `workflow_artifacts` & `workflow_notifications`:
   - `workflow_artifacts (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE, node_key TEXT NOT NULL, artifact_kind TEXT NOT NULL, title TEXT NOT NULL, content TEXT, file_path TEXT, created_at TEXT NOT NULL)`
   - `workflow_notifications (id TEXT PRIMARY KEY, run_id TEXT REFERENCES workflow_runs(id) ON DELETE SET NULL, title TEXT NOT NULL, body TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'info', read_flag INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)`
11. `custom_node_types`:
   - `type_id TEXT PRIMARY KEY`, `name TEXT NOT NULL`, `category TEXT NOT NULL`, `description TEXT NOT NULL`, `version INTEGER NOT NULL DEFAULT 1`, `contract_json TEXT NOT NULL`, `created_by TEXT NOT NULL DEFAULT 'jarvis_ai'`, `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`.
12. `workflow_interviews`:
   - `id TEXT PRIMARY KEY`, `workflow_id TEXT REFERENCES workflows(id) ON DELETE CASCADE`, `name TEXT NOT NULL`, `objective TEXT NOT NULL`, `history_json TEXT NOT NULL DEFAULT '[]'`, `current_question_json TEXT`, `status TEXT NOT NULL DEFAULT 'in_progress'` (`in_progress | ready | completed | cancelled`), `spec_json TEXT`, `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`.

---

## 3. Built-in Node Library Contracts (Verified Operations Only)

Every node exposes explicit `type_id`, `category`, `inputs`, `outputs` (`out`, or `true`/`false` for IF/ELSE, or `case_*`/`default` for Switch, or `approved`/`rejected` for Approval Gate), `config_schema`, `required_permissions`, and `supports_test_mode`:

1. **Triggers (`trigger`)**:
   - `trigger.manual`: Manual / on-demand / test run trigger. Outputs: `{ triggered_at, mode, payload }`.
   - `trigger.schedule`: Fixed interval (`every_seconds >= 10`) or 5-field Cron (`cron_expr`, e.g., `0 9 * * 1`). Outputs: `{ fired_at, schedule_kind, cron_expr }`.
   - `trigger.internal_event`: Subscribes to Rust internal event types (`workflow.completed`, `mission.completed`, `mission.failed`, `project.saved`, `study.synced`, `sentinel.incident`). Outputs: `{ event_type, payload, event_id }`.
   - `trigger.file_watch`: Watches confined path inside workspace or obsidian vault (`path`, `glob_suffix`). Outputs: `{ changed_files, event_kind }`.
   - `trigger.github_poll`: Polls `https://api.github.com` (`owner`, `repo`, `resource`: `pulls | issues | commits | events`) with ETag/cursor dedup. Safe network permission. Outputs: `{ repository, resource, items, new_count }`.
   - `trigger.webhook`: Registers an authenticated local loopback HTTP webhook path on `LoopbackHandle` (`/workflows/hooks/{hook_id}` with HMAC-SHA256 signature verification + `dedup_key`). Outputs: `{ headers, body, received_at }`.
2. **AI & Agents (`ai_agent`)**:
   - `agent.alex`: Runs Alex (`product_manager`) via `ai` worker using `AgentProfile("alex")` for requirements, scope, criteria, research synthesis.
   - `agent.clara`: Runs Clara (`product_designer`) via `ai` worker using `AgentProfile("clara")` for UI/UX flows and design specs.
   - `agent.devon`: Runs Devon (`software_engineer`) via `ai` worker using `AgentProfile("devon")` for code inspection & structured AST patch proposals (`CodingSessionService` when editing files).
   - `agent.quinn`: Runs Quinn (`quality_engineer`) via `ai` worker using `AgentProfile("quinn")` for QA review, security checks & test analysis.
   - `agent.auto`: Delegates agent selection to `AgentProfileRegistry.resolve(...)` based on step `task_kind` and objective.
3. **Missions (`mission`)**:
   - `mission.create`: Invokes `mission` worker (`mission_create`) inside a project workspace.
   - `mission.execute`: Executes a Mission or `CODING` / `PROJECT_BUILD` work package via `mission` worker.
   - `mission.status`: Reads current mission state cleanly via Rust `mission_dispatch` / worker query.
   - `mission.wait`: Non-blocking wait until mission reaches terminal state (`COMPLETED` / `FAILED` / `CANCELLED`) with timeout.
4. **Logic (`logic`)**:
   - `logic.if_else`: Evaluates structured boolean rule tree (`path`, `operator`, `value`, combinator `and`/`or`) safely in Rust. Dual output ports: `true`, `false`.
   - `logic.switch`: Multi-branch string/number match on `path`. Named case output ports + `default`.
   - `logic.compare`: Evaluates assertion / comparison producing `{ matched, left, right }`.
   - `logic.merge`: Barrier node joining upstream branches (`mode: wait_all | wait_first`) and merging upstream outputs cleanly.
   - `logic.delay`: Persisted non-blocking wait (`seconds`), surviving crash/restart via target wakeup timestamp.
5. **Integrations (`integration`)**:
   - `integration.filesystem`: Confined read / list / write (`op: read | list | write`, `root_subpath`, `relative_path`) via Rust `path_jail` & `atomic_fs` (`write` triggers PermissionGateway in live mode; simulated diff in test mode if unapproved).
   - `integration.obsidian`: Vault operations (`search | read | append | create_note`) via Rust `crate::knowledge::vault`.
   - `integration.git_local`: Shell-free local `git` read inspection (`status | diff | log | branch | show`) in workspace path via Rust `command_guard`.
   - `integration.test_runner`: Shell-free allowlisted test runner (`pytest | npm_test | cargo_test`) via Rust `command_guard` (requires confirmation for write/command execution if flagged high risk).
   - `integration.github`: Real GitHub REST API v3 read operations (`get_repo | list_pulls | list_issues | list_commits`) on `https://api.github.com` via `ssrf_guard` + Python `httpx` (public repos work out-of-the-box; optional token header passed per call without persisting secrets in workflow exports).
   - `integration.http_request`: General external JSON/HTTP GET/POST request validated fail-closed by Rust `ssrf_guard` (redirects off, private IPs blocked) + `PermissionGateway` approval gate + timeout cap.
6. **Data (`data`)**:
   - `data.query`: Safe allowlisted parameterized read queries on canonical SQLite (`sessions | messages | projects | compounding_memory | workflow_runs | workflow_artifacts`) or Study store.
   - `data.transform`: Pure Rust template interpolation (`{{steps.node.field}}`) & field projection/mapping.
   - `data.filter`: Pure Rust array filtering, sorting, and `limit`.
   - `data.store`: Writes JSON/text record cleanly into `workflow_artifacts` SQLite table.
7. **Human Approval (`approval`)**:
   - `approval.gate`: Pauses DAG branch in `WAITING_APPROVAL`, creates durable SQLite `workflow_approvals` + `PermissionGateway` request (surfaces in `PermissionApprovalModal` and Workflow Studio). Dual output ports: `approved`, `rejected` (or fails/cancels if configured `on_reject = "fail"`).
8. **Outputs (`output`)**:
   - `output.report`: Renders template Markdown/JSON report and stores it in `workflow_artifacts` (plus optional confined file export).
   - `output.save_file`: Writes validated artifact file via `path_jail` + `atomic_write_string` (subject to permission policy).
   - `output.notify`: Creates persistent `workflow_notifications` DB row and pushes real-time `jarvis:event` (`workflow_notification`).

---

## 4. Execution Semantics, Versioning, Recovery & AI Contracts

### 4.1 Execution Semantics
- **DAG Validation (`validator.rs`):** Iterative Kahn's algorithm validates acyclicity; checks single-entry trigger rule, required config fields, upstream edge existence, port-name validity (`out`, `true`, `false`, etc.), and max depth/node count (default cap `MAX_NODES = 100`, `MAX_RUN_STEPS = 250`). Errors block execution/activation; Warnings (e.g., dead-end optional notification branch) still permit run with visible diagnostics.
- **Test Mode vs Live Mode:** `test` runs bind to draft or active version, execute real read/AI/logic steps, and enforce `PermissionGateway` approval BEFORE any mutating (`filesystem write`, `mission.execute`, `test_runner`, `obsidian append/create`, `http POST`) step executes — never mutating files silently.
- **Immutability:** Editing nodes creates/updates draft version or saves a new `workflow_versions` snapshot; any currently `running`, `paused`, or `waiting_approval` run retains its `version_id` FK untouched until terminal completion.
- **Branch Skipping:** When `logic.if_else` chooses `true`, downstream nodes reachable ONLY from the `false` port transition deterministically to `skipped`, unblocking `logic.merge` barriers cleanly (`wait_all` waits for all non-skipped predecessors).
- **Concurrency & Idempotency:** Each workflow has `concurrency_limit` (default `1`). Active trigger dispatches acquire a slot and write `idempotency_key` (`{trigger_id}:{bucket_or_dedup_key}`) so duplicate ticks or restarted timers cannot double-fire.
- **Crash & Restart Recovery (`recovery.rs`):** On startup, `RecoveryManager` scans `workflow_runs WHERE status IN ('running', 'paused', 'waiting_approval', 'pending')`:
  - `waiting_approval` runs stay non-blockingly paused, expire approvals whose `expires_at < now` (marking step `failed`), and re-register still-valid pending approvals with `PermissionGateway`.
  - Runs caught mid-step (`running` when process crashed) load their latest `workflow_checkpoints` row: read-only / idempotent nodes retry if `attempt < retry_max`; otherwise the interrupted step transitions cleanly to `paused` (recoverable with explicit Resume) or `failed` with `"interrupted_by_shutdown"` diagnostic — never leaving orphaned zombie `running` locks!

### 4.2 Structured AI Contracts (`ai` Worker JSON Schemas)
All 4 AI workflows run via `ModelExecutionService` + `ExpectedOutput(format=OutputFormat.JSON_SCHEMA, additionalProperties=False)`:
1. **`workflow.ai_interview`:** Returns `{ status: "needs_info" | "ready", question?: { id, prompt, field_type: "text"|"single_choice"|"multi_choice"|"schedule"|"boolean"|"number", required, options?: [{value, label, description?}], placeholder?, default_value?, help_text? }, intent_spec?: { trigger, steps, agents, approvals, outputs, constraints } }`.
2. **`workflow.ai_generate`:** Receives `intent_spec` + built-in/custom Node Library summary -> returns `{ summary, nodes: [...], edges: [...] }`; Rust assigns cycle-free topological layered `(pos_x, pos_y)` coordinates avoiding edge crossings and runs `validator.rs` before persisting.
3. **`workflow.ai_modify`:** Receives current `WorkflowDefinition` + user NL instruction -> returns `{ change_summary, rationale, modified_nodes, modified_edges, added_node_keys, removed_node_keys }` PLUS Rust computes an exact structural diff `WorkflowDiffPreview` comparing active snapshot vs proposed snapshot so the user sees added/modified/removed nodes & edges, affected dependencies, and branch condition deltas before approving a new version!
4. **`workflow.ai_propose_node`:** Anti-redundancy contract returning `{ decision: "reuse_existing" | "configure_existing" | "propose_new", matched_type_id?, configuration_hint?, rationale, proposed_node?: { type_id, name, category, description, config_schema, input_ports, output_ports, required_permissions, primitive_pipeline: [...] } }`. Rust verifies no duplicate exists and ensures `primitive_pipeline` uses ONLY approved Rust primitives (`http_request`, `data.transform`, `data.filter`, `logic.if_else`, `integration.filesystem`, `integration.git_local`, `integration.obsidian`, `agent.auto`, `output.report`) — never executing AI code strings.
