# JARVIS OS — Estado de Migração Autónoma & Roadmap Consolidado

- **Última Atualização (UTC):** `2026-12-19`
- **Repositório:** `joaofarys200/ai-company-orchestrator`
- **Branch Canónica (`origin/main`):** `main` (`1dffd8568d3ac0a6315aaff9b52609e1afef5998`, Run #46 concluído com `success`)
- **Branch de Evolução Ativa Local:** `feat/apple-ui-evolution` (baseada em `main`, contendo evolução Apple UI, visão multimodal `qwen3.5:9b`, Computer Agent governado por voz/chat, busca UIA direcionada, CDP loopback, ruído/eco Gemini Live, telemetria SRE real e eliminação da dualidade residual de permissões Python)
- **Estado Global:** **Fases 1–7 do Roadmap Gemini Live / ActionBus, Workflow Studio, Trilhos Core e endurecimento final integrados em `main`; evoluções pós-migração em validação E2E completa na branch `feat/apple-ui-evolution`.**

---

## 1. Progresso das Fases 1–7 do Roadmap Consolidado Gemini Live

| Fase | Descrição | Estado | Registo / Ficheiros-Chave |
| :--- | :--- | :--- | :--- |
| **Fase 1** | Gemini Live como motor contínuo de voz duplex | **IMPLEMENTADA (`main`)** | `gemini_live.py`, `tests/test_gemini_live_phase1.py` |
| **Fase 2** | `ActionBus` Rust & Reverse-RPC tipado | **IMPLEMENTADA (`main`)** | `src-tauri/src/workers/action_bus.rs`, `src-tauri/src/workers/reverse_rpc.rs`, `workers/common/action_bus.py`, `workers/common/domain_bridge.py`, `tests/test_phase2_action_bus_and_voice_truth.py` |
| **Fase 3** | Unificação `PermissionGateway` & Guardrails Conversacionais | **IMPLEMENTADA (`main`)** | `src-tauri/src/permissions/{policy,gateway}.rs`, `workers/common/permission_client.py`, `security/permission_gateway/`, `backend/services/chat_mission_bridge.py`, `tests/test_phase3_permissions_and_guardrails.py` |
| **Fase 4** | `GeminiToolHub` & Workflows Conversacionais | **IMPLEMENTADA (`main`)** | `services/gemini_tool_hub.py`, `action.dispatch` em `src-tauri/src/workflows/` e `src-tauri/src/workers/action_bus.rs`, `tests/test_phase4_gemini_tool_hub_and_workflows.py` |
| **Fase 5** | Sincronização Visual React, Navegação & Formulários | **IMPLEMENTADA (`main`)** | `frontend/src/features/sync/{operationSyncStore,phase5Guards}.ts`, `frontend/src/transport/TauriTransportAdapter.ts`, `frontend/src/context/WebSocketContext.tsx`, `frontend/src/transport/__tests__/phase5SyncAndForms.test.ts` |
| **Fase 6** | Orquestração Multi-Módulo Avançada & `ComputerAgent` | **IMPLEMENTADA (`main`)** | `services/computer_agent/`, `services/multi_module_orchestrator/`, `MultiModuleOrchestrationPanel.tsx`, `tests/test_phase6_orchestration_and_computer_agent.py`, `frontend/src/transport/__tests__/phase6OrchestrationSync.test.ts` |
| **Fase 7** | Remoção de Local Voice / WS / Worker Morto & Auditoria E2E | **IMPLEMENTADA (`main`)** | Removidos `voice_service.py`, `services/voice_tts.py`, `backend/services/voice_service.py`, `server.py`, `backend/websocket/registry.py`, `workers/knowledge_worker.py` e `WebSocketGateway` (`gateway.py`); preservados `sounddevice`/`webrtcvad`/`faster-whisper`/`imageio-ffmpeg` para Gemini Live, Study, Lectures, Video e Obsidian RAG; ver `tests/test_phase7_local_voice_cleanup_e2e.py` e Secção 9 de `POST_CLEANUP_AUDIT.md`. |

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
  - `bundle_sha256`: `7f62568cd7250ae3c5de02516010e3d19bc8c3e9860ca7d29b5f9a58ecd1abbb`
  - `bundle_size_bytes`: `189506789` (`playwright` e `pytest` excluídos de `ALLOWED_SITE_PACKAGE_PREFIXES`; `CdpBrowserBackend` suporta fallback leve loopback-only quando um browser local expõe CDP, e `ComputerAgent` falha fechado com `BROWSER_BACKEND_UNAVAILABLE` + fallback `["windows_uia", "desktop_win32"]` quando ambos estão ausentes)
  - `python_version`: `3.14.7`
  - `app_files_count`: `805` | `python_files_count`: `3529` | `site_packages_count`: `127`
  - `app_root_modules`: `["THIRD_PARTY_LICENSES.md", "database.py", "gemini_live.py", "sandbox.py", "websocket_schema.py", "workspace_policy.py"]`
- **Workers Ativos em Produção (`WorkerPoolRole::production_roles()`):** Estritamente **4** roles (`ai`, `study`, `mission`, `voice`). O worker `knowledge` foi totalmente aposentado (17 rotas nativas em `src-tauri/src/knowledge/dispatch.rs` + 4 rotas `obsidian_rag_*` no worker `ai`), e o worker `voice` executa exclusivamente Gemini Live + diretivas `ActionBus` (sem `voice_service.py` nem duplicação `LectureWebSocketHandler`).
- **Contrato de Mensagens WebSocket/IPC:** **`300`** `CLIENT_MESSAGE_TYPES` / `EXPECTED_MESSAGE_TYPES` e **`352`** `SERVER_MESSAGE_TYPES` sincronizados entre `websocket_schema.py`, `backend/websocket/contracts.py`, handlers Python e `frontend/src/protocol/websocket.ts`.
- **Endurecimento Pré-PR Pós-`869070b` (2026-12-03):**
  - Eliminado o falso sucesso em `workers/common/domain_bridge.py` (`_specialist_runner`) e `services/multi_module_orchestrator/orchestrator.py` (`_run_specialist_fallback` / `_execute_single_step`), garantindo `FAILED` / `ok: False` explícitos quando serviços/executores falham ou estão ausentes.
  - Removidas métricas/checks/aprovações simuladas em `ProductionOperationsPanel.tsx`, `MissionDiagnosticsView.tsx` e `ReliabilityIntelligencePanel.tsx`, ligando `get_worker_health`, `system_ping` e `operationSyncStore` via Tauri IPC e expondo `UNAVAILABLE` / `NOT_IMPLEMENTED` quando não há fonte backend real.
  - Corrigidos em `services/computer_agent/`: `_enum_visible_windows()` (assinatura real `get_window_titles_observation()`), `WindowsUiaBackend._run_ps_uia()` (`CREATE_NO_WINDOW` + `SW_HIDE`), guarda `input_available` em `chosen_method == "windows_uia"`, e falha determinística `BROWSER_BACKEND_UNAVAILABLE` no runtime empacotado sem `playwright`.
  - Cobertura adicionada: teste Rust round-trip real `ActionBus -> workers (ai/mission)` (`phase6_action_bus_real_worker_roundtrip_computer_and_orchestration`), cobertura Win32/UIA + bundle isolado em `tests/test_phase6_orchestration_and_computer_agent.py`, e `frontend/src/transport/__tests__/diagnosticsHonesty.test.ts`.
  - Reforço Workflow Studio & Vault read-only: detecção exata de ciclos via SCC de Tarjan em `src-tauri/src/workflows/validator.rs` (`find_cycle_member_nodes`, excluindo nós apenas a jusante), ciclo automático de reparação topológica (`EDGE_INTO_TRIGGER`, `DAG_CYCLE_DETECTED`, `OBSIDIAN_VAULT_READ_ONLY`) em `backend/services/workflow_ai_service.py` e `src-tauri/src/workflows/dispatch.rs` (`workflow_ai_modify_preview`), aviso preflight `OBSIDIAN_VAULT_READ_ONLY` + `repo_context.obsidian_vault_read_only` (mantendo bloqueio fail-closed em execução) e orientação na UI (`NlModifyModal.tsx`, `WorkflowStudioView.tsx`, `phase5Guards.ts`).
- **Pipeline GitHub Actions ([`.github/workflows/tauri-windows-validation.yml`](../../.github/workflows/tauri-windows-validation.yml)):**
  - Dispara em `push` para `main`, `stage2.1/**`, `migration/**`, `fix/**`, `feat/**` e `pull_request` para `main`.
  - Valida frontend (`test` + `build`), instalação Playwright Chromium + 3 passes Python (incluindo Fase 7 E2E + UI WebView2/Chromium + Study/Lectures/Video/Fases 1–6), `cargo check --locked --all-targets`, `cargo test --locked`, build MSI/NSIS, smoke E2E em máquina limpa e upload de artefactos (`ci-logs/**` + instaladores `.msi` / `*-setup.exe` quando `success()`).
  - **Últimas validações CI em `main`:** Run #44 (`46514931072` em `a1580f9`), Run #45 ([`46537414294`](https://github.com/joaofarys200/ai-company-orchestrator/actions/runs/46537414294) em `869070b`) e Run #46 ([`47329868723`](https://github.com/joaofarys200/ai-company-orchestrator/actions/runs/47329868723) em `1dffd85`) concluídos com `success`.
- **Evoluções em `feat/apple-ui-evolution` (2026-12-14):**
  - **Voz Gemini Live & `computer.run_task`:** Gate de ruído ambiente com pré-roll (`VOICE_NOISE_GATE_*`) e cooldown de eco 450 ms em `gemini_live.py` preservando barge-in; ponte Reverse-RPC cross-loop em `workers/common/stdio_rpc.py`; fluxo bloqueante HITL em `src-tauri/src/permissions/gateway.rs` + `workers/common/permission_client.py`; ação governada `computer.run_task` em `src-tauri/src/workers/action_bus.rs`, `src-tauri/src/permissions/policy.rs`, `services/gemini_tool_hub.py` e `workers/common/domain_bridge.py`.
  - **Computer Agent (UIA & CDP):** Busca Windows UIA direcionada por `query_terms` (compatível com PowerShell 5.1, BFS alargado e priorização de alvos relevantes), ações Win32 (`focus_window`, `hotkey`, `scroll`, fallback de clique) e `CdpBrowserBackend` leve estritamente loopback-only (com proteção anti-SSRF `CDP_NON_LOOPBACK_BLOCKED` e contrato fail-closed `BROWSER_BACKEND_UNAVAILABLE`).
  - **UI & Telemetria SRE Real:** Palco Set-of-Mark com proporção exata (`aspectRatio`) e barra anti-espelho de foco rápido em `ComputerAgentView.tsx`; alternador `Hands-Free / PTT` e atalho `Alt+Space` em `HologramCore.tsx`; substituição de todos os blocos `NOT_IMPLEMENTED` em `MissionDiagnosticsView.tsx`, `ProductionOperationsPanel.tsx` e `ReliabilityIntelligencePanel.tsx` por telemetria real (`sqlite_list_event_logs`, `get_worker_health`, latência `system_ping`, `operationSyncStore` e `sentinelStatus`).
  - **Eliminação da Dualidade Residual de Permissões Python:** `backend/websocket/handlers/permissions.py`, `agents/mission_orchestrator.py`, `agents/orchestrator/project_builder.py`, `backend/services/voice_runtime.py` e `workers/common/domain_bridge.py` delegam exclusivamente ao Rust `PermissionGateway` via `PermissionBridgeClient` em modo Reverse-RPC ativo, falhando fechados sem fallback para estado local Python.
