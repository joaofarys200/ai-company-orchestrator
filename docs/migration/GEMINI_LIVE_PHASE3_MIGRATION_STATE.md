# Estado de Migração — Arquitetura Gemini Live & Action Bus (Pós-Fase 3)

- **Repositório:** `joaofarys200/ai-company-orchestrator`
- **Branch de trabalho:** `fix/workflow-interview-engine`
- **Baseline commit:** `3ec75390e0d439c3b3548b438527394d3b9b6019` (`main` preservada intacta no mesmo commit)
- **Última fase concluída:** **Fase 3 — Unificação de Permissões (`PermissionGateway`) e Guardrails Conversacionais**

## Progresso Global do Plano Consolidado

| Fase | Descrição | Estado | Notas |
| :--- | :--- | :--- | :--- |
| **Fase 1** | Gemini Live como motor único de voz | **CONCLUÍDA** | Sessão contínua, transcrições, barge-in, retoma e loopback real validados. |
| **Fase 2** | Action Bus Rust e Reverse-RPC | **CONCLUÍDA** | `ActionBus` central, `hop_count <= 2`, bloqueio `Voice` como alvo, operações assíncronas e `settings.*`/`ui.emit_event`. |
| **Fase 3** | Unificação `PermissionGateway` & Guardrails Conversacionais | **CONCLUÍDA** | Política autoritativa única em Rust, Reverse-RPC `permission.*`, integração obrigatória no `ActionBus`, ponte Python (`PermissionBridgeClient`), e guardrails anti-bypass em Voz e Chat. |
| **Fase 4** | Workflows Conversacionais & `GeminiToolHub` | **NÃO INICIADA** | `workflow.create` e `workflow.execute` permanecem explicitamente em `NOT_IMPLEMENTED`. |
| **Fase 5** | Sincronização Visual / Navegação React & Formulários | **NÃO INICIADA** | Frontend e identidade visual preservados sem alterações funcionais/visuais. |
| **Fase 6** | Orquestração Multi-Módulo Avançada | **NÃO INICIADA** | Aguardando conclusão das fases anteriores. |
| **Fase 7** | Remoção controlada de componentes Local Voice legados | **NÃO INICIADA** | Local Voice, `sounddevice`, Study/Aulas e transcrição de vídeo preservados integralmente. |

## Garantias de Fronteira (Fase 3)
- Sem novos servidores, portas ou canais IPC paralelos: toda a coordenação Python <-> Rust usa o pipe stdio JSON-RPC existente (`permission.*` + `action.*`).
- Sem antecipação das Fases 4–7.
- Regras preservadas sem regressão: `VAULT_READ_ONLY`, single-writer SQLite em Rust, `command_guard`, `path_jail`, allowlist de aplicações locais, Study Engine, Missions e Obsidian.
