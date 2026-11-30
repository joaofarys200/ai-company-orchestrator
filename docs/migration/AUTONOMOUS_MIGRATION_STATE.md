# JARVIS OS — Estado de Migração Autónoma & Roadmap Consolidado

- **Última Atualização (UTC):** `2026-11-30`
- **Repositório:** `joaofarys200/ai-company-orchestrator`
- **Branch de Trabalho:** `fix/workflow-interview-engine`
- **Baseline `main` (Preservada Intacta):** `3ec75390e0d439c3b3548b438527394d3b9b6019`
- **Estado Global:** **Fases 1–7 do Roadmap Gemini Live / ActionBus, Workflow Studio e Trilhos Core concluídos e validados na branch (`READY FOR PR` — Run #44 `46514931072` `success` em `a1580f9`).**

---

## 1. Progresso das Fases 1–7 do Roadmap Consolidado Gemini Live

| Fase | Descrição | Estado | Registo / Ficheiros-Chave |
| :--- | :--- | :--- | :--- |
| **Fase 1** | Gemini Live como motor contínuo de voz duplex | **IMPLEMENTADA (Branch)** | `gemini_live.py`, `tests/test_gemini_live_phase1.py` |
| **Fase 2** | `ActionBus` Rust & Reverse-RPC tipado | **IMPLEMENTADA (Branch)** | `src-tauri/src/workers/action_bus.rs`, `src-tauri/src/workers/reverse_rpc.rs`, `workers/common/action_bus.py`, `workers/common/domain_bridge.py`, `tests/test_phase2_action_bus_and_voice_truth.py` |
| **Fase 3** | Unificação `PermissionGateway` & Guardrails Conversacionais | **IMPLEMENTADA (Branch)** | `src-tauri/src/permissions/{policy,gateway}.rs`, `workers/common/permission_client.py`, `security/permission_gateway/`, `backend/services/chat_mission_bridge.py`, `tests/test_phase3_permissions_and_guardrails.py` |
| **Fase 4** | `GeminiToolHub` & Workflows Conversacionais | **IMPLEMENTADA (Branch)** | `services/gemini_tool_hub.py`, `action.dispatch` em `src-tauri/src/workflows/` e `src-tauri/src/workers/action_bus.rs`, `tests/test_phase4_gemini_tool_hub_and_workflows.py` |
| **Fase 5** | Sincronização Visual React, Navegação & Formulários | **IMPLEMENTADA (Branch)** | `frontend/src/features/sync/{operationSyncStore,phase5Guards}.ts`, `frontend/src/transport/TauriTransportAdapter.ts`, `frontend/src/context/WebSocketContext.tsx`, `frontend/src/transport/__tests__/phase5SyncAndForms.test.ts` |
| **Fase 6** | Orquestração Multi-Módulo Avançada & `ComputerAgent` | **IMPLEMENTADA (Branch)** | `services/computer_agent/`, `services/multi_module_orchestrator/`, `MultiModuleOrchestrationPanel.tsx`, `tests/test_phase6_orchestration_and_computer_agent.py`, `frontend/src/transport/__tests__/phase6OrchestrationSync.test.ts` |
| **Fase 7** | Remoção de Local Voice / WS / Worker Morto & Auditoria E2E | **IMPLEMENTADA (Branch)** | Removidos `voice_service.py`, `services/voice_tts.py`, `backend/services/voice_service.py`, `server.py`, `backend/websocket/registry.py`, `workers/knowledge_worker.py` e `WebSocketGateway` (`gateway.py`); preservados `sounddevice`/`webrtcvad`/`faster-whisper`/`imageio-ffmpeg` para Gemini Live, Study, Lectures, Video e Obsidian RAG; ver `tests/test_phase7_local_voice_cleanup_e2e.py` e Secção 9 de `POST_CLEANUP_AUDIT.md`. |

Documentos históricos de fase mantidos como referência complementar em [GEMINI_LIVE_PHASE3_MIGRATION_STATE.md](./GEMINI_LIVE_PHASE3_MIGRATION_STATE.md), [GEMINI_LIVE_PHASE4_MIGRATION_STATE.md](./GEMINI_LIVE_PHASE4_MIGRATION_STATE.md) e [POST_CLEANUP_AUDIT.md](./POST_CLEANUP_AUDIT.md).

---

## 2. Capacidades Adicionais na Branch (Separadas de Fases 1–6)

1. **Workflow Studio Engine (`feat(workflows)`):** Engine DAG nativo em `src-tauri/src/workflows/` (`approval_manager`, `clarification`, `condition_engine`, `cron`, `dag_executor`, `dispatch`, `event_bus`, `monitor`, `persistence`, `recovery`, `registry`, `step_adapters`, `trigger_manager`, `types`, `validator`), serviço de entrevista/geração IA (`backend/services/workflow_ai_service.py`) e UI completa (`frontend/src/features/workflows/` + `workflowStudio.test.ts`).
2. **Obsidian External Vault Picker, RAG Fase 3A & Web Intelligence Fase 3B:** Picker read-only em `src-tauri/src/commands/vault.rs` e `src-tauri/src/knowledge/`, motor FTS5/vetorial em `services/obsidian_rag_service.py`, pipeline Web seguro contra SSRF em `services/web_intelligence_service.py`, cartões Chat (`ChatVaultSourcesCard.tsx`, `ChatWebSourcesCard.tsx`) e política `VAULT_READ_ONLY`.
3. **Study Engine, Gravação de Aulas, Video Intelligence & Ollama Onboarding:** `services/lecture_recorder.py`, `services/lecture_synthesizer.py`, `services/video_intelligence_service.py`, `src-tauri/src/commands/study_import.rs`, `src-tauri/src/process/ollama_manager.rs` e `frontend/src/features/ollama/`.
4. **Unified Shell & UI Hygiene:** `UnifiedDashboardView.tsx`, `UnifiedAssistantPanel.tsx`, `workspaceNavStore.ts`, `unifiedNavigation.ts` e remoção de views mortas / legado Electron residual.

---

## 3. Consistência Técnica de Build, Contrato e CI

- **Runtime Bundle (`src-tauri/py-runtime/manifest.json`):**
  - `bundle_filename`: `runtime-bundle.zip`
  - `bundle_sha256`: `d42eda2b0edca690cf226d4d217a166a51ba3865263f92eac223a8abd5210ba5`
  - `bundle_size_bytes`: `189447880` (`-1 323 443` bytes face aos `190 771 323` bytes pré-Fase 7)
  - `python_version`: `3.14.7`
  - `app_files_count`: `804` | `python_files_count`: `3529` | `site_packages_count`: `127`
  - `app_root_modules`: `["THIRD_PARTY_LICENSES.md", "database.py", "gemini_live.py", "sandbox.py", "websocket_schema.py", "workspace_policy.py"]`
- **Workers Ativos em Produção (`WorkerPoolRole::production_roles()`):** Estritamente **4** roles (`ai`, `study`, `mission`, `voice`). O worker `knowledge` foi totalmente aposentado (17 rotas nativas em `src-tauri/src/knowledge/dispatch.rs` + 4 rotas `obsidian_rag_*` no worker `ai`), e o worker `voice` executa exclusivamente Gemini Live + diretivas `ActionBus` (sem `voice_service.py` nem duplicação `LectureWebSocketHandler`).
- **Contrato de Mensagens WebSocket/IPC:** **`300`** `CLIENT_MESSAGE_TYPES` / `EXPECTED_MESSAGE_TYPES` e **`352`** `SERVER_MESSAGE_TYPES` sincronizados entre `websocket_schema.py`, `backend/websocket/contracts.py`, handlers Python e `frontend/src/protocol/websocket.ts`.
- **Pipeline GitHub Actions ([`.github/workflows/tauri-windows-validation.yml`](../../.github/workflows/tauri-windows-validation.yml)):**
  - Dispara em `push` para `main`, `stage2.1/**`, `migration/**`, `fix/**`, `feat/**` e `pull_request` para `main`.
  - Valida frontend (`test` + `build`), instalação Playwright Chromium + 3 passes Python (incluindo Fase 7 E2E + UI WebView2/Chromium + Study/Lectures/Video/Fases 1–6), `cargo check --locked --all-targets`, `cargo test --locked`, build MSI/NSIS, smoke E2E em máquina limpa e upload de artefactos (`ci-logs/**` + instaladores `.msi` / `*-setup.exe` quando `success()`).
  - **Validação CI concluída em `a1580f9`:** Run #44 ([`46514931072`](https://github.com/joaofarys200/ai-company-orchestrator/actions/runs/46514931072)) aprovado (`conclusion=success` em todos os passos do job Windows Tauri 2 + Rust + Frontend Build).
