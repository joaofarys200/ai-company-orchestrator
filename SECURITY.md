# Security Policy &amp; Architecture

JARVIS OS is designed from the ground up with defensive, fail-safe cybersecurity invariants to ensure that autonomous agent execution cannot compromise the host operating system or leak private user data.

---

## 1. Security Architecture &amp; Defensive Layers

### A. Security Sentinel EDR Watchdog (`security/sentinel/`)
JARVIS OS includes an integrated host monitoring engine that continuously observes:
1. **Process Tree Activity**: Identifies newly spawned subprocesses, anomalous shell invocations, and unauthorized execution chains.
2. **Network Listening Ports**: Monitors active TCP/UDP listening sockets and alerts if an untrusted process opens a public port.
3. **Persistence Mechanisms**: Audits Windows Task Scheduler and Registry startup keys for unauthorized modifications.
4. **Filesystem Integrity**: Tracks writes to critical system paths and prevents arbitrary file mutations outside approved workspace sandboxes.

### B. Mandatory Human Approval Gate
No destructive, high-risk, or mutating remediation action (`TERMINATE_PROCESS`, `QUARANTINE_FILE`, `DISABLE_SCHEDULED_TASK`) is ever executed without explicit confirmation by the human operator via the Workspace HUD.

### C. Reversible Actions &amp; One-Click Rollback
All containment actions capture full pre-state snapshots. If an action is marked as a false positive, the user can restore quarantined files or re-enable tasks with a single click.

### D. Workspace Isolation Boundary
Agent file read and write operations are strictly jailed to `workspace/projects/<project_id>/` and `obsidian_vault/`. The path resolver rejects directory traversal sequences (e.g. `../../Windows/`) with explicit `ProjectContextError` exceptions.

---

## 2. Secrets &amp; Environment Management

- **Zero Hardcoded Secrets**: All API keys (`OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `FIRECRAWL_API_KEY`) must be configured exclusively via `.env`.
- **Git Ignore Enforcement**: `.env`, `.env.*`, `database.db`, `workspace/projects/*` (except public templates), and `.jarvis/` metadata are strictly ignored in `.gitignore`.
- **Local Private Mode**: When running with local Ollama (`qwen3.5:9b`), zero prompt tokens or project files leave the local machine.

---

## 3. Reporting a Vulnerability

We take the security and integrity of JARVIS OS seriously. If you discover a security vulnerability, potential bypass, or sandbox escape:

1. **Do NOT file a public issue.**
2. Send a detailed report describing the vulnerability, proof of concept, and affected versions to the repository maintainer.
3. Please allow a reasonable disclosure window for triage, reproduction, and patching before public disclosure.

---

## 4. Supported Versions

| Version | Supported | Security Maintenance |
|---|---|---|
| 2.0.0-tauri (Current `main`) | :white_check_mark: | Active Rust Sentinel, Tauri IPC &amp; Bundle Integrity Security Updates |
| 1.0.x | :x: | Legacy Electron/WebSocket runtime (Retired) |
| &lt; 1.0.0 | :x: | Deprecated |

---

## Tauri 2 Native Shell & Rust Core Security Boundaries

Starting in the **Tauri 2 + Rust IPC** runtime (`src-tauri/`):

- **Least-Privilege Capabilities & Strict CSP**: `src-tauri/tauri.conf.json` enforces a strict Content Security Policy without `unsafe-inline` scripts and restricts loopback connections exclusively to `127.0.0.1` ephemeral ports; permissions are scoped via `src-tauri/capabilities/main-window.json` and `preview-sandbox.json`.
- **Path Confinement (`PathJail`)**: `src-tauri/src/permissions/path_jail.rs` canonicalizes paths and blocks directory traversal, symlink escapes, and sensitive system paths before native read/write/media operations execute.
- **Command & SSRF Guards**: `src-tauri/src/process/command_guard.rs` enforces command allowlists without shell interpolation, and `src-tauri/src/protocol/ssrf_guard.rs` + `services/url_ssrf_guard.py` block private/loopback/metadata SSRF targets.
- **Authenticated Ephemeral Loopback Media (`127.0.0.1:0`)**: `src-tauri/src/protocol/loopback.rs` binds only to `127.0.0.1`, validates `Host`/`Origin`/`Sec-Fetch-Site` headers against DNS rebinding, and enforces `OsRng` bearer tokens and short-lived HMAC tickets scoped by `doc_id`.
- **Process Lifecycle Containment**: On Windows, `src-tauri/src/process/job_object.rs` attaches Python domain workers to RAII Win32 Job Objects with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` so no orphan workers survive shell exit.
- **HITL Reverse-RPC Permission Gateway**: Sensitive actions triggered inside Python workers invoke `permission.request_approval` back to Rust `PermissionGateway` (`src-tauri/src/permissions/gateway.rs`) and require explicit operator sign-off.
- **Native MCP Hub & Loopback OAuth 2.0 PKCE**: `src-tauri/src/mcp/{registry,oauth}.rs` and `services/mcp_bridge/oauth_client.py` enforce HTTPS + SSRF validation (`validate_mcp_http_url`), fail-closed `PermissionGateway` HITL approval for every non-read-only MCP tool, redacted connector secrets, and loopback-only (`127.0.0.1`) OAuth 2.0 PKCE callbacks without logging access tokens or client secrets.
- **Personal Memory Privacy Boundary**: `src-tauri/src/commands/memory.rs` and `services/personal_memory.py` persist user memories locally in SQLite v6 (`personal_memories`) with `allow_cloud_context` disabled by default so personal context is never forwarded to cloud models unless explicitly enabled.
