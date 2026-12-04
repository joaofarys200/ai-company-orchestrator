# Gemini Live Migration State — Phase 4

**Branch:** `fix/workflow-interview-engine`
**Status:** Phase 4 Implemented (`GeminiToolHub` + Conversational Workflows via `WorkflowEngine` & `ActionBus`)

## Completed Across Phases 1–4

1. **Phase 1 — Gemini Live Unified Voice Engine:** Single continuous conversational duplex audio session (`gemini_live.py`), barge-in, transcriptions, and session resumption.
2. **Phase 2 — Rust ActionBus & Reverse-RPC:** Typed `action.dispatch` / `action.status` / `action.cancel` lifecycle, allowlisted schemas, hop/cycle protection, and `ActionBusClient` bindings.
3. **Phase 3 — Unified `PermissionGateway` & Guardrails:** Authoritative Rust `PermissionGateway` fail-closed gate in `ActionBus`, single-use scoped grants, anti-downgrade policy floors, and voice truthfulness enforcement.
4. **Phase 4 — `GeminiToolHub` & Conversational Workflows:**
   - Added `services/gemini_tool_hub.py` (`GeminiToolHub`) exposing only real domain tools across System, AI, Missions, Study Engine, and Workflows with canonical status translation (`OK`, `RUNNING`, `WAITING_APPROVAL`, `DENIED`, `ERROR`).
   - Replaced `NotImplemented` workflow stubs in `src-tauri/src/workers/action_bus.rs` with real native `WorkflowEngine` routing for `workflow.query`, `workflow.create`, and `workflow.execute`.
   - Added `action.dispatch` built-in node contract and `DefaultStepExecutor::exec_action_dispatch` in `src-tauri/src/workflows/` so workflow steps execute through `ActionBus` + `PermissionGateway` with no bypass and zero automatic retries on mutating nodes.
   - Wired `GeminiLiveService` (`gemini_live.py`) and `VoiceDirectiveService` (`backend/services/voice_runtime.py`) to `GeminiToolHub` while keeping Phase 1–3 read-only safety intact.

## Explicitly Deferred to Phases 5–7

- Frontend visual navigation/forms/module synchronization (Phase 5)
- Cross-module orchestration beyond workflows/ActionBus (Phase 6)
- Removal of Local Voice / `sounddevice` legacy modules (Phase 7)
