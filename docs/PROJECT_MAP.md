# JARVIS OS — Repository Project Map

An exhaustive architectural and structural guide to all physical directories, key modules, entry points, dependencies, and test suites across the JARVIS OS codebase.

---

## Directory Index

```
JARVIS OS (ai-company-orchestrator)
├── agents/                  # Multi-agent swarm (Clara, Alex, Devon, Quinn), mission executors, tools
├── backend/                 # Domain dispatcher, contracts, Model Harness, runtime_bridge, agents/ alias
├── config/                  # Global system configuration and runtime parameters
├── diagnostics/             # Historical model harness benchmark outputs
├── docs/                    # Architectural specifications, benchmark reports, assets, diagrams, and ADRs
│   ├── assets/              # Visual product screenshots linked in documentation
│   ├── decisions/           # Architecture Decision Records (ADR-001 to ADR-006)
│   └── diagrams/            # Standalone vector SVG architecture diagrams (01 to 10)
├── frontend/                # React 19 + Vite + Tailwind + Monaco Editor + JarvisTransport desktop HUD
├── intelligence/            # Coding Agent 2.0 (AST repair, repo graph, semantic resolver, build loop)
├── obsidian_vault/          # 240+ plain-text Markdown Knowledge Vault notes & Cornell study guides
├── persistence/             # Shared SQLite WAL database helpers
├── schemas/                 # 12 canonical JSON Schemas (Draft-07) for core data contracts
├── security/                # Security Sentinel baseline/models & runtime safety classifier
├── sentinel/                # Sentinel quarantine store and response history audit log
├── services/                # Specialized engines (StudyService, Lecture synthesizer, Parallel Agent Swarms, MCP bridge, Personal Memory, Computer Agent)
├── src-tauri/               # Tauri 2 + Rust Core native shell, SQLite v6 writer, Workflows, Sentinel, Knowledge, MCP Hub + OAuth PKCE, Proactive Tray daemon, Job supervisor
├── tests/                   # Automated pytest suites covering subsystems & stdio worker E2E
├── workers/                 # Role-isolated Python production sidecar workers (`ai`, `study`, `mission`, `voice`)
└── workspace/               # Isolated project code sandboxes and AST metadata (.jarvis/)
```

---

## Detailed Subsystem Breakdown

### 1. `agents/` — Multi-Agent Swarm &amp; Mission Execution
- **Purpose**: Autonomous coordination, specialized roles, tool execution, and mission state management.
- **Key Modules**:
  - `agent_profiles.py`: Persona definitions for **Clara** (Executive), **Alex** (Architecture), **Devon** (Coding), and **Quinn** (QA/Security).
  - `mission_state.py`: Deterministic state machines for `Mission`, `WorkPackage`, `Deliverable`, and `Criterion`.
  - `mission_executor.py`: Work package task runner with dependency DAG resolution and execution locks.
  - `mission_autonomy.py`: Autonomous execution loop coordinating agents across long-horizon goals.
  - `patch_engine.py`: Atomic code modification engine.
  - `tools.py` &amp; `tool_registry.py`: 30+ registered agent tools with schema validation.
  - `obsidian_tools.py`: Obsidian Knowledge Vault tools.
- **Test Suites**: `tests/test_mission_state.py`, `tests/test_mission_executor.py`, `tests/test_mission_autonomy.py`.

---

### 2. `backend/` & `workers/` — Domain Runtime, Dispatcher & Sidecar Workers
- **Purpose**: Domain dispatcher contracts, multi-provider Model Harness, `runtime_bridge`, canonical `agents/` alias loader, and stdio NDJSON JSON-RPC domain workers (`src-tauri/` hosts the Tauri 2 + Rust Core supervisor & native SQLite/loopback services).
- **Key Modules**:
  - `src-tauri/src/lib.rs` & `commands/dispatch.rs`: Tauri 2 native entry point, System Tray + `Alt+Space` global shortcut, `RuntimeServices`, and IPC router.
  - `src-tauri/src/workers/{supervisor,rpc_client,action_bus}.rs`: Win32 Job Object worker supervisor, JSON-RPC 2.0 pipe client, and cross-domain `ActionBus`.
  - `src-tauri/src/storage/{sqlite,migrations,study_store,atomic_fs}.rs`: Single-writer SQLite v6 engine (`proactive_briefings`, `personal_memories`, workflows), `StudyStore`, and atomic file storage.
  - `src-tauri/src/mcp/{registry,stdio_client,oauth}.rs` & `commands/{mcp,memory,proactive,swarm}.rs`: Native Rust MCP Hub (`stdio` + Streamable HTTP) with loopback OAuth 2.0 PKCE, local Personal Memory, Proactive System Tray daemon, and Parallel Agent Swarms commands.
  - `workers/worker_boot.py` & `workers/common/{stdio_rpc,domain_bridge}.py`: Stdio FD-isolated JSON-RPC 2.0 runtime for production workers (`ai`, `study`, `mission`, `voice`) — with `knowledge`, `sentinel`, `permissions`, `workflows`, `mcp`, `proactive`, and `memory` served natively in `src-tauri/`.
  - `services/{multi_module_orchestrator/,mcp_bridge/,mcp_chat_bridge.py,personal_memory.py}`: Parallel Agent Swarms wave orchestrator (hybrid Gemini/Ollama), MCP HTTP/OAuth & chat bridge, and local Personal Memory helper.
  - `backend/runtime_bridge.py`: Decoupled bridge connecting `agents/` and runtime callers without circular legacy `server.py` cycles (retired in Phase 7).
  - `backend/agents/__init__.py`: Dynamic alias finder/loader forwarding imports cleanly to canonical `agents/`.
  - `backend/websocket/{dispatcher,contracts}.py`: Message router and protocol contracts shared across Python workers and Rust IPC.
  - `backend/model_harness/{harness,router,validation,recovery}.py`: Multi-provider execution engine with profile routing and 7-stage validation.
- **Test Suites**: `tests/test_model_harness.py`, `tests/test_server_websocket_characterization.py`, `tests/test_worker_stdio_rpc.py`, `tests/test_domain_workers_phase3.py`, `tests/test_e2e_workers_all_roles.py`.

---

### 3. `intelligence/` — Coding Agent 2.0 Engine
- **Purpose**: Deep code comprehension, AST manipulation, cross-file type resolution, and self-repair.
- **Key Modules**:
  - `coding_session.py`: Interactive coding engine managing unified diff proposals and checkpoints.
  - `project_context.py`: AST parser extracting symbols, functions, classes, and language stacks.
  - `repository_graph.py`: Cross-repository dependency and monorepo structure graph.
  - `typed_semantic_resolver.py`: TypeScript and Python import path, interface, and type resolver.
  - `tsconfig_resolver.py`: TSConfig path mapping and alias resolution (`@/*`).
  - `cross_file_validator.py`: Multi-file contract alignment and signature verification.
  - `build_pipeline.py`: Compilation and linter verification (`py_compile`, `tsc`, `eslint`).
- **Test Suites**: `tests/test_project_context.py`, `tests/test_coding_session.py`, `tests/test_repository_graph.py`.

---

### 4. `security/` — Security Sentinel EDR &amp; Host Watchdog
- **Purpose**: Real-time Windows host monitoring, baseline drift analysis, containment, and reversible rollback.
- **Key Modules**:
  - `security/sentinel/watchdog.py`: Continuous background monitoring loop.
  - `security/sentinel/baseline.py`: Host baseline capture and drift measurement.
  - `security/sentinel/correlation.py`: Temporal correlation engine clustering events in 60s windows.
  - `security/sentinel/collectors/`: Windows collectors for processes, listening ports, tasks, and filesystem.
  - `security/sentinel/response/`: Containment actions (`TERMINATE_PROCESS`, `QUARANTINE_FILE`, `DISABLE_SCHEDULED_TASK`).
  - `security/safety_classifier.py`: Real-time intent classification for dangerous command refusal.
- **Test Suites**: `tests/test_sentinel_watchdog.py`, `tests/test_sentinel_response_actions.py`, `tests/test_sentinel_rollback.py`.

---

### 5. `frontend/` — React 19 + Vite + Tailwind + Tauri IPC Desktop HUD
- **Purpose**: User interface, Monaco code editor, Mission planner, Sentinel watchdog monitor, Study HUD, Cornell lecture player, Agent Swarms, Proactive Agents & Quick Hub, MCP Connectors, Generative UI widgets, Personal Memory, Computer Agent, and Workflow Studio.
- **Key Components**:
  - `src/transport/{JarvisTransport,TauriTransportAdapter}.ts`: Transport abstraction and pure Tauri IPC adapter (`jarvis:event` + native dialogs/drag-drop/media tickets).
  - `src/context/AppSessionContext.tsx`: React session context decoupling UI panels from transport implementation.
  - `src/features/workspace/WorkspaceViewer.tsx`: Main workspace HUD (Kanban, Code, Preview, Missions, Sentinel).
  - `src/features/workspace/CodeEditor.tsx`: Monaco Editor integration with file tree, diff, formatting, and delete modal.
  - `src/features/planner/MissionPlanner.tsx`: Interactive Kanban mission viewer and step runner.
  - `src/features/sentinel/SentinelDashboard.tsx`: Security Sentinel incident triage and approval UI.
  - `src/features/lectures/LecturesPanel.tsx`: Cornell study guide player and interactive quiz evaluator.
  - `src/features/swarm/AgentSwarmView.tsx`: Parallel Agent Swarms waves monitor and hybrid Gemini/Ollama runner.
  - `src/features/proactive/{ProactiveAgentsView,GlobalQuickHubModal}.tsx`: Proactive background agents dashboard, briefings inbox, and `Alt+Space` Global Quick Hub.
  - `src/features/mcp/ConnectorsMcpView.tsx`: MCP connector catalog, tool discovery, and 1-click OAuth 2.0 PKCE setup.
  - `src/features/genui/GenerativeWidgetRenderer.tsx`: Native React renderer for interactive in-chat Generative UI widgets.
  - `src/features/memory/PersonalMemoryDrawer.tsx`: Local SQLite Personal Memory browser, pinning, and cloud-context privacy toggle.
  - `src/features/computer/ComputerAgentView.tsx` & `src/features/workflows/WorkflowStudioView.tsx`: Assisted desktop control HUD and visual DAG Workflow Studio.

---

### 6. `obsidian_vault/` — Plain-Text Knowledge Substrate
- **Purpose**: 240+ interconnected markdown notes, Cornell study guides, and literature references.
- **Structure**:
  - `00 - MOC/`: Maps of Content for AI, Distributed Systems, Software Engineering.
  - `01 - Fleeting Notes/`: Quick conceptual captures and ideas.
  - `02 - Literature Notes/`: Academic paper summaries with arXiv citations.
  - `10 - Lectures/`: Cornell notes from recorded audio sessions with cues, summaries, and quizzes.

---

### 7. `schemas/` — Canonical JSON Schemas
- **Purpose**: Formal JSON Schema (Draft-07) specifications ensuring zero contract drift across all domains.
- **Index**: See [`schemas/README.md`](../schemas/README.md).
