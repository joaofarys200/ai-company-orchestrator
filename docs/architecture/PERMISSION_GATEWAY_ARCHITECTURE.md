# JARVIS OS — Arquitetura Unificada do `PermissionGateway` (Fase 3)

**Estado:** Implementado e validado na branch `fix/workflow-interview-engine` (Fase 3).  
**Autoridade Canónica:** `src-tauri/src/permissions/` (Rust) como fonte única de política, estado de autorização, consumo single-use e auditoria.

---

## 1. Modelo Único de Autorização

### 1.1 Política Autoritativa (`src-tauri/src/permissions/policy.rs`)
- **Níveis de Risco (`PermissionRiskLevel`):** `READ_ONLY`, `LOW_RISK_MUTATION`, `HIGH_RISK_MUTATION`, `CRITICAL_MUTATION`.
- **Piso Autoritativo (`authoritative_floor_risk`):** Um worker Python nunca pode fazer *downgrade* de ações protegidas (`app.open_local`, `ai.orchestrate`, `mission.execute`, `fs.write`, `fs.delete`, `process.exec`, ferramentas `study.execute` mutantes) para `READ_ONLY`.
- **Política Destrutiva Fail-Closed (`is_destructive_operation` & `evaluate_action_policy`):**
  - Bloqueia incondicionalmente padrões destrutivos, *pipe-to-shell*, exfiltração de credenciais e alvos administrativos/shell (`powershell`, `pwsh`, `cmd.exe`, `terminal`, `regedit`, `diskpart`) em `app.open_local`.
  - Ações não registadas no catálogo retornam `BlockedByPolicy`.
- **Espelho Sincronizado Python (`security/permission_gateway/policy_engine.py`):**
  - Alinha `AUTHORIZED_HIGH_RISK_TOOLS`, `READ_ONLY_STUDY_TOOLS`, `authoritative_floor_risk`, `evaluate` e `evaluate_action` com o catálogo Rust para avaliação em processos isolados/testes unitários, mantendo o Gateway Rust como decisor final via Reverse-RPC.

### 1.2 Gateway Autoritativo e Canal Reverse-RPC (`src-tauri/src/permissions/gateway.rs`)
- **Identidade Server-Bound:** Todas as chamadas `permission.*` em Reverse-RPC estampam `req.caller_role` diretamente do pipe stdio supervisionado pelo Rust — `agent_name` ou campos do payload JSON Python nunca definem identidade nem privilégios.
- **Endpoints `permission.*` no Reverse-RPC existente:**
  - `permission.evaluate` — avalia risco e elegibilidade contra a política Rust.
  - `permission.create_request` — cria `PermissionRequestRecord` vinculado a `caller_role`, `bound_action`, `operation_id`, `confirmation_id`, `project_id`, `mission_id` e TTL limitado.
  - `permission.request_approval` — solicitação HITL bloqueante com expiração fail-closed.
  - `permission.approve` — exige correspondência estrita de escopo (`project_id`, `mission_id`), `expected_action`, `expected_operation_id`, confirmação explícita para `app.open_local`, e impede auto-aprovação de `HIGH_RISK_MUTATION` fora de UI/relay autorizada (`via_ui_gateway: true` apenas do worker `mission` ou IPC nativo Tauri).
  - `permission.deny` / `permission.cancel` — cancela pedidos ativos/pendentes imediatamente, desbloqueando waiters como `denied` (`grant_type: "cancelled"`).
  - `permission.get_pending`, `permission.get_status`, `permission.audit_log`.
- **Consumo Single-Use (`consumed = true`, `status = EXECUTED`):** Um grant aprovado só pode autorizar uma única execução; tentativas subsequentes falham com `PERMISSION_REUSED`.

---

## 2. Integração Obrigatória no `ActionBus` (`src-tauri/src/workers/action_bus.rs`)

1. Validação de `caller_role` server-bound, allowlist de ação, schema estrito de `params`, bloqueio de `WorkerPoolRole::Voice` como alvo, anti-self-call, deteção de ciclos e limite `hop_count <= 2`.
2. **Passo 9 Obrigatório (`PermissionGateway` Gate):**
   - Gateway ausente (`None`) -> `ActionState::Unavailable` (`PERMISSION_GATEWAY_UNAVAILABLE`).
   - Ações `READ_ONLY` (`mission.query`, ferramentas de inspeção `study_list_documents`, etc.) -> validadas contra padrões destrutivos e auditadas (`AUTO_PERMITTED_READ_ONLY`).
   - Ações protegidas (`app.open_local`, `ai.orchestrate`, `mission.execute`, `study.execute` mutante) -> exigem campo topo `permission_request_id` válido, não expirado, não consumido, com correspondência exata de `caller_role`, `bound_action`, `project_id`/`mission_id` e recurso; caso contrário falham fechadas com `ActionState::Rejected` (`PERMISSION_REQUIRED`, `PERMISSION_NOT_FOUND`, `PERMISSION_NOT_APPROVED`, `PERMISSION_DENIED`, `PERMISSION_EXPIRED`, `PERMISSION_REUSED`, `PERMISSION_CALLER_MISMATCH`, `PERMISSION_ACTION_MISMATCH`, `PERMISSION_SCOPE_MISMATCH`, `PERMISSION_BLOCKED_BY_POLICY`).

---

## 3. Guardrails Conversacionais (Voz & Chat)

- **Separação entre Intenção e Autorização:** Nenhuma resposta afirmativa (`"sim"`, `"ok"`, `"yes"`, `"confirmo"`, `"aprovo"`) dispara ação ou herda histórico sem operação pendente verificável vinculada (`operation_id`, `request_id`, `confirmation_id`, TTL e hash de integridade).
- **Voz (`backend/services/voice_runtime.py` & `gemini_live.py`):**
  - `is_read_only_request` exige segurança validada e ausência total de termos mutantes/destrutivos ou pedidos de aplicações locais (impedindo bypass via palavras como `"pesquisa e apaga tudo"`).
  - Confirmações inválidas, ambíguas, expiradas (`DIRECTIVE_EXPIRED`), canceladas (`DIRECTIVE_CANCELLED`), alteradas (`DIRECTIVE_MODIFIED`), com ID divergente (`OPERATION_MISMATCH`) ou reutilizadas (`CONFIRMATION_ALREADY_USED`) são rejeitadas de forma explícita e fail-closed.
  - Ferramentas de voz com `allow_tools=True` (`execute_command`, `write_file`, `obsidian_write_note`, `composio_execute_action`) exigem validação no `PermissionGateway`.
- **Chat (`backend/services/chat_mission_bridge.py` & `security/delivery_governance/decision_model.py`):**
  - Bloqueio explícito de `"sim"` / `"confirmo"` / `"aprovo"` isolado sem operação pendente.
  - `LOCAL_ACTION` (`app.open_local`) em Chat requer criação de pedido no `PermissionGateway` e confirmação explícita vinculada ao `request_id`.
  - Múltiplos pedidos pendentes rejeitam confirmação ambígua (`AMBIGUOUS_CONFIRMATION`) em vez de aprovar o último item às cegas.
  - Invariantes preservadas: `VAULT_READ_ONLY`, isolamento SQLite em Rust (`SqliteDatabase`), `command_guard`, `path_jail`, `settings.get/set` allowlist, `ui.emit_event` state-only e `sounddevice` (Aulas/Study).
