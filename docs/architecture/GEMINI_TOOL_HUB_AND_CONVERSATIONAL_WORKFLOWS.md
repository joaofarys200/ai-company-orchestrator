# GeminiToolHub & Conversational Workflows Architecture (Phase 4)

## Overview

Phase 4 establishes the single, schema-validated, fail-closed integration layer connecting conversational interactions (Gemini Live & Voice Directives) to real capabilities inside JARVIS OS through the **Rust ActionBus** and **PermissionGateway**.

```text
Gemini Live / VoiceDirectiveService
          │
          ▼
   GeminiToolHub (services/gemini_tool_hub.py)
     - Real capabilities only (system, ai, missions, study, workflows)
     - Strict JSON Schema & privilege-field sanitization
     - Canonical states: OK | RUNNING | WAITING_APPROVAL | DENIED | ERROR
          │
          ▼ (Reverse-RPC)
   ActionBus (src-tauri/src/workers/action_bus.rs)
     - Caller ACL, cycle check, MAX_ACTION_HOPS = 2
     - PermissionGateway fail-closed gate (authorize_action_dispatch)
     - Tracks sync/async operation_id + workflow_run_id
          │
          ├─► WorkerSupervisor (app.open_local, ai.orchestrate, study.execute, mission.*)
          └─► WorkflowEngine (workflow.query, workflow.create, workflow.execute)
                    │
                    └─► DagExecutor + WorkflowApprovalManager
                          └─► action.dispatch steps route back through ActionBus
```

## Real Domain Catalog in `GeminiToolHub`

Only verified, implemented domain operations are exposed:
- **System:** `system_open_local_app` -> `app.open_local` (`HIGH_RISK_MUTATION`, HITL required)
- **AI:** `ai_orchestrate_task` -> `ai.orchestrate` (`LOW_RISK_MUTATION`)
- **Missions:** `missions_list`, `missions_get` -> `mission.query` (`READ_ONLY`); `missions_create_execute` -> `mission.execute` (`LOW_RISK_MUTATION`)
- **Study Engine:** `study_list_documents`, `study_get_document_status`, `study_get_learning_progress` (`READ_ONLY`); `study_explain_topic`, `study_generate_flashcards`, `study_generate_cornell_notes`, `study_handle_directive` -> `study.execute` (`LOW_RISK_MUTATION`)
- **Workflows:** `workflows_list`, `workflows_get`, `workflow_run_status`, `workflow_approvals_pending` -> `workflow.query` (`READ_ONLY`); `workflow_create` -> `workflow.create` (`LOW_RISK_MUTATION`); `workflow_execute`, `workflow_cancel` -> `workflow.execute` / `action.cancel` (`HIGH_RISK_MUTATION` for execution)

- **Computer Agent & Multi-Module Orchestration (Phase 6):** `computer_perceive` -> `computer.perceive` (`READ_ONLY`); `computer_interact` / `computer_run_task` -> `computer.interact` / `computer.run_task` (`HIGH_RISK_MUTATION`, HITL required via Rust `PermissionGateway` + anti-prompt-injection guards); `orchestration_plan`, `orchestration_execute`, `orchestration_query` -> `orchestration.*`.

No unverified placeholder tools exist in `GeminiToolHub`; every exposed capability routes deterministically through the Rust `ActionBus` and `PermissionGateway`.

## Conversational Workflows & Fail-Closed Security Guarantees

1. **No Stubs:** `workflow.create` and `workflow.execute` in `ActionBus` now compile, validate, persist, execute, pause for HITL approval, resume, and cancel real DAGs in `WorkflowEngine`. Bare ambiguous prompts without structured `steps` or `definition` are rejected with `INVALID_ACTION_PARAMS`.
2. **Non-Bypassable Governance:**
   - `workflow.execute` has an authoritative policy floor of `HIGH_RISK_MUTATION` (`requires_human_approval = true`) in both Rust `policy.rs` and Python `policy_engine.py`, immune to model risk-downgrade claims.
   - Single-use grants (`allow_once`) are atomically consumed by `PermissionGateway::authorize_action_dispatch`.
   - Workflow steps of type `action.dispatch` route back through `ActionBus::dispatch_from_workflow_step`, preserving trace lineage, `MAX_ACTION_HOPS = 2`, cycle blocking (workflows cannot invoke `workflow.create` or `workflow.execute`), and scoped `PermissionGateway` grants.
   - Mutating nodes inside `DagExecutor` disable automatic retries (`is_mutating_workflow_node` clamps `max_attempts = 1`).
   - Duplicate concurrent active executions and replayed `idempotency_key` launches are rejected with `DUPLICATE_WORKFLOW_RUN`.
