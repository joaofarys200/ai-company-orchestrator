//! Native Rust Model Context Protocol (MCP) JSON-RPC 2.0 `stdio` client.
//!
//! Spawns allowlisted local MCP server subprocesses with zero console popup on Windows,
//! executes the official `initialize` -> `notifications/initialized` handshake, discovers
//! `tools/list` + `resources/list`, and calls `tools/call` under strict timeouts.

use std::collections::BTreeMap;
use std::process::Stdio;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::Command;

use crate::error::AppError;
use crate::mcp::{
    classify_mcp_tool_risk, validate_stdio_command, McpDiscoveredResource, McpDiscoveredTool,
    McpDiscoveryResult, McpToolCallResult, MCP_PROTOCOL_VERSION,
};
use crate::process::job_object::WORKER_CREATION_FLAGS;

const STDIO_HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(25);
const STDIO_CALL_TIMEOUT: Duration = Duration::from_secs(35);

struct StdioMcpSession {
    child: tokio::process::Child,
    stdin: tokio::process::ChildStdin,
    stdout: BufReader<tokio::process::ChildStdout>,
    next_id: u64,
}

impl StdioMcpSession {
    async fn spawn(
        command: &str,
        args: &[String],
        env_vars: &BTreeMap<String, String>,
    ) -> Result<Self, AppError> {
        validate_stdio_command(command, args)?;

        let mut cmd = Command::new(command.trim());
        cmd.args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        for (k, v) in env_vars {
            let key = k.trim();
            if !key.is_empty() {
                cmd.env(key, v);
            }
        }
        #[cfg(windows)]
        {
            cmd.creation_flags(WORKER_CREATION_FLAGS);
        }

        let mut child = cmd.spawn().map_err(|e| {
            AppError::new(
                "MCP_STDIO_SPAWN_FAILED",
                format!("Não foi possível iniciar o servidor MCP `{command}`: {e}"),
            )
        })?;

        let stdin = child.stdin.take().ok_or_else(|| {
            AppError::new("MCP_STDIO_PIPE_ERROR", "Falha ao abrir stdin do servidor MCP.")
        })?;
        let stdout = child.stdout.take().ok_or_else(|| {
            AppError::new("MCP_STDIO_PIPE_ERROR", "Falha ao abrir stdout do servidor MCP.")
        })?;

        Ok(Self {
            child,
            stdin,
            stdout: BufReader::new(stdout),
            next_id: 1,
        })
    }

    async fn write_message(&mut self, msg: &Value) -> Result<(), AppError> {
        let mut line = serde_json::to_string(msg)
            .map_err(|e| AppError::new("MCP_SERIALIZE_ERROR", e.to_string()))?;
        line.push('\n');
        self.stdin
            .write_all(line.as_bytes())
            .await
            .map_err(|e| AppError::new("MCP_STDIO_WRITE_FAILED", format!("Erro ao enviar JSON-RPC MCP: {e}")))?;
        self.stdin
            .flush()
            .await
            .map_err(|e| AppError::new("MCP_STDIO_WRITE_FAILED", format!("Erro ao fazer flush MCP: {e}")))?;
        Ok(())
    }

    async fn request(
        &mut self,
        method: &str,
        params: Value,
        timeout: Duration,
    ) -> Result<Value, AppError> {
        let req_id = self.next_id;
        self.next_id += 1;

        let payload = json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params,
        });
        self.write_message(&payload).await?;

        let read_fut = async {
            let mut line = String::new();
            loop {
                line.clear();
                let n = self.stdout.read_line(&mut line).await.map_err(|e| {
                    AppError::new("MCP_STDIO_READ_FAILED", format!("Erro ao ler stdout MCP: {e}"))
                })?;
                if n == 0 {
                    return Err(AppError::new(
                        "MCP_STDIO_EOF",
                        format!("Servidor MCP terminou antes de responder a `{method}`."),
                    ));
                }
                let trimmed = line.trim();
                if trimmed.is_empty() || !trimmed.starts_with('{') {
                    continue;
                }
                let Ok(parsed) = serde_json::from_str::<Value>(trimmed) else {
                    continue;
                };
                if parsed.get("id").and_then(Value::as_u64) != Some(req_id) {
                    // Ignore unsolicited notifications or unrelated IDs
                    continue;
                }
                if let Some(err) = parsed.get("error").filter(|v| !v.is_null()) {
                    let msg = err
                        .get("message")
                        .and_then(Value::as_str)
                        .unwrap_or("Erro JSON-RPC desconhecido");
                    return Err(AppError::new(
                        "MCP_RPC_ERROR",
                        format!("Servidor MCP devolveu erro em `{method}`: {msg}"),
                    ));
                }
                return Ok(parsed.get("result").cloned().unwrap_or_else(|| json!({})));
            }
        };

        tokio::time::timeout(timeout, read_fut)
            .await
            .map_err(|_| {
                AppError::new(
                    "MCP_TIMEOUT",
                    format!("Timeout após {}s ao aguardar resposta MCP para `{method}`.", timeout.as_secs()),
                )
            })?
    }

    async fn initialize(&mut self) -> Result<Value, AppError> {
        let init_res = self
            .request(
                "initialize",
                json!({
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": { "roots": { "listChanged": false } },
                    "clientInfo": { "name": "jarvis-os", "version": "0.1.0" },
                }),
                STDIO_HANDSHAKE_TIMEOUT,
            )
            .await?;
        let _ = self
            .write_message(&json!({
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            }))
            .await;
        Ok(init_res)
    }

    async fn shutdown(mut self) {
        let _ = self.stdin.shutdown().await;
        let _ = self.child.kill().await;
        let _ = self.child.wait().await;
    }
}

pub fn parse_discovered_tools(raw_tools: &[Value]) -> Vec<McpDiscoveredTool> {
    raw_tools
        .iter()
        .filter_map(|t| {
            let name = t.get("name").and_then(Value::as_str)?.trim().to_string();
            if name.is_empty() {
                return None;
            }
            let description = t
                .get("description")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let input_schema = t
                .get("inputSchema")
                .or_else(|| t.get("input_schema"))
                .cloned()
                .unwrap_or_else(|| json!({ "type": "object", "properties": {} }));
            let (risk, read_only) = classify_mcp_tool_risk(&name, t.get("annotations"));
            Some(McpDiscoveredTool {
                name,
                description,
                input_schema,
                risk_level: risk.as_str().to_string(),
                read_only,
            })
        })
        .collect()
}

pub fn parse_discovered_resources(raw_resources: &[Value]) -> Vec<McpDiscoveredResource> {
    raw_resources
        .iter()
        .filter_map(|r| {
            let uri = r.get("uri").and_then(Value::as_str)?.trim().to_string();
            if uri.is_empty() {
                return None;
            }
            let name = r
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or(&uri)
                .trim()
                .to_string();
            Some(McpDiscoveredResource {
                uri,
                name,
                description: r.get("description").and_then(Value::as_str).map(String::from),
                mime_type: r.get("mimeType").and_then(Value::as_str).map(String::from),
            })
        })
        .collect()
}

pub async fn discover_stdio_server(
    command: &str,
    args: &[String],
    env_vars: &BTreeMap<String, String>,
) -> Result<McpDiscoveryResult, AppError> {
    let t0 = Instant::now();
    let mut session = StdioMcpSession::spawn(command, args, env_vars).await?;

    let result = async {
        let init_res = session.initialize().await?;
        let protocol_version = init_res
            .get("protocolVersion")
            .and_then(Value::as_str)
            .unwrap_or(MCP_PROTOCOL_VERSION)
            .to_string();
        let server_info = init_res.get("serverInfo");
        let server_name = server_info
            .and_then(|s| s.get("name"))
            .and_then(Value::as_str)
            .map(String::from);
        let server_version = server_info
            .and_then(|s| s.get("version"))
            .and_then(Value::as_str)
            .map(String::from);

        let tools_res = session
            .request("tools/list", json!({}), STDIO_HANDSHAKE_TIMEOUT)
            .await?;
        let raw_tools = tools_res
            .get("tools")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let tools = parse_discovered_tools(&raw_tools);

        let resources = match session
            .request("resources/list", json!({}), Duration::from_secs(8))
            .await
        {
            Ok(res_val) => {
                let arr = res_val
                    .get("resources")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                parse_discovered_resources(&arr)
            }
            Err(_) => Vec::new(),
        };

        Ok::<McpDiscoveryResult, AppError>(McpDiscoveryResult {
            protocol_version,
            server_name,
            server_version,
            tools,
            resources,
            latency_ms: t0.elapsed().as_millis() as u64,
        })
    }
    .await;

    session.shutdown().await;
    result
}

pub async fn call_stdio_tool(
    command: &str,
    args: &[String],
    env_vars: &BTreeMap<String, String>,
    tool_name: &str,
    arguments: Value,
) -> Result<McpToolCallResult, AppError> {
    let t0 = Instant::now();
    let mut session = StdioMcpSession::spawn(command, args, env_vars).await?;

    let result = async {
        let _ = session.initialize().await?;
        let call_res = session
            .request(
                "tools/call",
                json!({
                    "name": tool_name,
                    "arguments": if arguments.is_object() { arguments } else { json!({}) },
                }),
                STDIO_CALL_TIMEOUT,
            )
            .await?;
        let is_error = call_res
            .get("isError")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let content = call_res
            .get("content")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let structured_content = call_res.get("structuredContent").cloned();

        Ok::<McpToolCallResult, AppError>(McpToolCallResult {
            ok: !is_error,
            is_error,
            content,
            structured_content,
            latency_ms: t0.elapsed().as_millis() as u64,
        })
    }
    .await;

    session.shutdown().await;
    result
}
