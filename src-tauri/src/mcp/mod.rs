//! Native Model Context Protocol (MCP) Hub, Connector Catalog & Security Guardrails.
//!
//! Provides:
//! - Curated connector catalog (Canva, GitHub, Notion, Google Workspace, Figma, Local Filesystem, Custom).
//! - Native Rust `stdio` JSON-RPC 2.0 MCP client (`stdio_client`).
//! - Streamable HTTP MCP orchestration validated strictly via `ssrf_guard`.
//! - Persistent connector & redacted secret registry (`registry`) backed by SQLite `app_settings`.
//! - Fail-closed tool risk classification integrated with Rust `PermissionGateway`.

pub mod oauth;
pub mod registry;
pub mod stdio_client;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::error::AppError;
use crate::permissions::policy::PermissionRiskLevel;
use crate::protocol::ssrf_guard::validate_and_resolve_remote_url;

pub const MCP_PROTOCOL_VERSION: &str = "2024-11-05";

/// Allowlisted executables permitted for MCP `stdio` servers (blocks arbitrary shells & binaries).
pub const ALLOWED_STDIO_MCP_EXECUTABLES: &[&str] = &[
    "npx",
    "npx.cmd",
    "node",
    "node.exe",
    "uvx",
    "uvx.exe",
    "uv",
    "uv.exe",
    "python",
    "python.exe",
    "python3",
    "py",
    "py.exe",
    "canva",
    "canva.exe",
    "gh",
    "gh.exe",
    "docker",
    "docker.exe",
];

const FORBIDDEN_ARG_TOKENS: &[&str] = &[
    "&&", "||", ";", "|", "`", "$(", ">", "<", "\r", "\n", "\0",
];

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum McpTransportKind {
    Stdio,
    Http,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpCatalogPreset {
    pub id: String,
    pub name: String,
    pub category: String,
    pub tagline: String,
    pub description: String,
    pub transport: McpTransportKind,
    pub default_url: Option<String>,
    pub default_command: Option<String>,
    pub default_args: Vec<String>,
    pub auth_header_name: Option<String>,
    pub auth_hint: String,
    pub docs_url: String,
    pub example_prompts: Vec<String>,
    pub supports_generative_cards: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpDiscoveredTool {
    pub name: String,
    pub description: String,
    pub input_schema: Value,
    pub risk_level: String,
    pub read_only: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpDiscoveredResource {
    pub uri: String,
    pub name: String,
    pub description: Option<String>,
    pub mime_type: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpDiscoveryResult {
    pub protocol_version: String,
    pub server_name: Option<String>,
    pub server_version: Option<String>,
    pub tools: Vec<McpDiscoveredTool>,
    pub resources: Vec<McpDiscoveredResource>,
    pub latency_ms: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpToolCallResult {
    pub ok: bool,
    pub is_error: bool,
    pub content: Vec<Value>,
    pub structured_content: Option<Value>,
    pub latency_ms: u64,
}

pub fn default_connector_catalog() -> Vec<McpCatalogPreset> {
    vec![
        McpCatalogPreset {
            id: "canva".to_string(),
            name: "Canva".to_string(),
            category: "Design & Media".to_string(),
            tagline: "Cria apresentações, flyers, posts e exporta designs a partir das tuas notas".to_string(),
            description: "Liga o JARVIS OS ao servidor MCP oficial do Canva para gerar designs editáveis, pesquisar os teus templates de marca, aplicar autofill e exportar PDFs/PNGs com pré-visualização interativa.".to_string(),
            transport: McpTransportKind::Http,
            default_url: Some("https://mcp.canva.com/mcp".to_string()),
            default_command: None,
            default_args: Vec::new(),
            auth_header_name: Some("Authorization".to_string()),
            auth_hint: "Token Bearer OAuth do Canva MCP (ou liga via gateway local Canva CLI).".to_string(),
            docs_url: "https://www.canva.dev/docs/connect/".to_string(),
            example_prompts: vec![
                "Cria um flyer no Canva com os pontos-chave das minhas notas de estudo".to_string(),
                "Lista os meus designs recentes no Canva e exporta o último em PDF".to_string(),
            ],
            supports_generative_cards: true,
        },
        McpCatalogPreset {
            id: "github".to_string(),
            name: "GitHub".to_string(),
            category: "Código & Dev".to_string(),
            tagline: "Rever PRs, triar issues, acompanhar GitHub Actions e inspecionar código".to_string(),
            description: "Conecta repositórios GitHub ao JARVIS OS para consultar Pull Requests, diagnosticar falhas de workflows CI, pesquisar código e gerir issues sob aprovação HITL.".to_string(),
            transport: McpTransportKind::Http,
            default_url: Some("https://api.githubcopilot.com/mcp/".to_string()),
            default_command: None,
            default_args: Vec::new(),
            auth_header_name: Some("Authorization".to_string()),
            auth_hint: "Personal Access Token (PAT) do GitHub (prefixo Bearer adicionado automaticamente).".to_string(),
            docs_url: "https://github.com/github/github-mcp-server".to_string(),
            example_prompts: vec![
                "Lista os últimos runs de GitHub Actions e resume eventuais falhas".to_string(),
                "Mostra as Pull Requests abertas num quadro comparativo interativo".to_string(),
            ],
            supports_generative_cards: true,
        },
        McpCatalogPreset {
            id: "notion".to_string(),
            name: "Notion".to_string(),
            category: "Produtividade".to_string(),
            tagline: "Pesquisa páginas, sincroniza trackers e cria especificações no Notion".to_string(),
            description: "Integra o teu workspace Notion via MCP oficial para pesquisar documentação, atualizar bases de dados e cruzar notas do Notion com o Obsidian e Estudos.".to_string(),
            transport: McpTransportKind::Http,
            default_url: Some("https://mcp.notion.com/mcp".to_string()),
            default_command: None,
            default_args: Vec::new(),
            auth_header_name: Some("Authorization".to_string()),
            auth_hint: "Token de integração Notion (OAuth ou Internal Integration Secret).".to_string(),
            docs_url: "https://developers.notion.com/docs/mcp".to_string(),
            example_prompts: vec![
                "Pesquisa as páginas sobre o projeto atual no Notion".to_string(),
                "Cria uma checklist de lançamento numa nova página do Notion".to_string(),
            ],
            supports_generative_cards: true,
        },
        McpCatalogPreset {
            id: "figma".to_string(),
            name: "Figma".to_string(),
            category: "Design & Media".to_string(),
            tagline: "Inspeciona frames, design tokens e transforma mockups em código".to_string(),
            description: "Conecta o Figma MCP ao workspace de Código do JARVIS para ler componentes, cores, tipografia e transformar designs em React + Tailwind.".to_string(),
            transport: McpTransportKind::Http,
            default_url: Some("https://mcp.figma.com/mcp".to_string()),
            default_command: None,
            default_args: Vec::new(),
            auth_header_name: Some("Authorization".to_string()),
            auth_hint: "Figma Personal Access Token ou OAuth Bearer.".to_string(),
            docs_url: "https://help.figma.com/hc/en-us".to_string(),
            example_prompts: vec![
                "Extrai a paleta de cores e estrutura do frame principal no Figma".to_string(),
            ],
            supports_generative_cards: true,
        },
        McpCatalogPreset {
            id: "google_workspace".to_string(),
            name: "Google Workspace".to_string(),
            category: "Google Workspace".to_string(),
            tagline: "Docs, Drive, Calendar e Gmail integrados com briefings e estudos".to_string(),
            description: "Servidor MCP local (`stdio`) para consultar documentos do Google Docs/Drive, agenda do Google Calendar e resumos de e-mail com controlo local.".to_string(),
            transport: McpTransportKind::Stdio,
            default_url: None,
            default_command: Some("npx".to_string()),
            default_args: vec![
                "-y".to_string(),
                "@modelcontextprotocol/server-gdrive".to_string(),
            ],
            auth_header_name: None,
            auth_hint: "Configura as variáveis de ambiente OAuth locais do Google Drive/Workspace.".to_string(),
            docs_url: "https://modelcontextprotocol.io/examples".to_string(),
            example_prompts: vec![
                "Procura os slides mais recentes no Google Drive e envia para Estudos".to_string(),
            ],
            supports_generative_cards: true,
        },
        McpCatalogPreset {
            id: "local_filesystem".to_string(),
            name: "MCP Filesystem Local".to_string(),
            category: "Local".to_string(),
            tagline: "Expõe uma pasta local autorizada via protocolo MCP stdio padrão".to_string(),
            description: "Servidor MCP oficial em `stdio` (`@modelcontextprotocol/server-filesystem`) para testar imediatamente a descoberta e chamada de ferramentas MCP no teu PC.".to_string(),
            transport: McpTransportKind::Stdio,
            default_url: None,
            default_command: Some("npx".to_string()),
            default_args: vec![
                "-y".to_string(),
                "@modelcontextprotocol/server-filesystem".to_string(),
                "workspace".to_string(),
            ],
            auth_header_name: None,
            auth_hint: "Sem chave necessária — requer apenas Node.js (`npx`) instalado.".to_string(),
            docs_url: "https://github.com/modelcontextprotocol/servers".to_string(),
            example_prompts: vec![
                "Lista os ficheiros disponíveis na pasta autorizada pelo servidor MCP".to_string(),
            ],
            supports_generative_cards: false,
        },
    ]
}

/// Validates a `stdio` MCP executable and arguments against shell injection & arbitrary binary execution.
pub fn validate_stdio_command(command: &str, args: &[String]) -> Result<(), AppError> {
    let trimmed = command.trim();
    if trimmed.is_empty() || trimmed.len() > 260 {
        return Err(AppError::new(
            "MCP_INVALID_COMMAND",
            "O comando do servidor MCP stdio não pode estar vazio.",
        ));
    }
    for bad in FORBIDDEN_ARG_TOKENS {
        if trimmed.contains(bad) {
            return Err(AppError::new(
                "MCP_SECURITY_VIOLATION",
                format!("Comando MCP rejeitado: contém metacaracter proibido `{bad}`."),
            ));
        }
    }
    let exe_name = std::path::Path::new(trimmed)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or(trimmed)
        .to_ascii_lowercase();
    if !ALLOWED_STDIO_MCP_EXECUTABLES.contains(&exe_name.as_str()) {
        return Err(AppError::new(
            "MCP_COMMAND_NOT_ALLOWLISTED",
            format!(
                "Executável `{exe_name}` não permitido para servidores MCP stdio. Permitidos: npx, node, uvx, python, canva, gh, docker."
            ),
        ));
    }
    if args.len() > 32 {
        return Err(AppError::new(
            "MCP_TOO_MANY_ARGS",
            "Um servidor MCP stdio aceita no máximo 32 argumentos.",
        ));
    }
    for arg in args {
        if arg.len() > 1024 {
            return Err(AppError::new(
                "MCP_ARG_TOO_LONG",
                "Argumento demasiado longo na configuração do servidor MCP.",
            ));
        }
        for bad in FORBIDDEN_ARG_TOKENS {
            if arg.contains(bad) {
                return Err(AppError::new(
                    "MCP_SECURITY_VIOLATION",
                    format!("Argumento MCP rejeitado: contém sequência proibida `{bad}`."),
                ));
            }
        }
    }
    Ok(())
}

/// Validates an HTTP/HTTPS MCP endpoint via SSRF guard (or explicit loopback opt-in).
pub async fn validate_mcp_http_url(
    raw_url: &str,
    allow_local_loopback: bool,
) -> Result<String, AppError> {
    let trimmed = raw_url.trim();
    if trimmed.is_empty() || trimmed.len() > 1024 {
        return Err(AppError::new(
            "MCP_INVALID_URL",
            "O URL do servidor MCP HTTP é obrigatório.",
        ));
    }
    let parsed = url::Url::parse(trimmed).map_err(|e| {
        AppError::new("MCP_INVALID_URL", format!("URL MCP inválido: {e}"))
    })?;
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(AppError::new(
            "MCP_SECURITY_VIOLATION",
            "URLs MCP com credenciais embutidas são bloqueados; usa o campo de Token Bearer.",
        ));
    }

    let host = parsed
        .host_str()
        .unwrap_or("")
        .trim_start_matches('[')
        .trim_end_matches(']')
        .to_ascii_lowercase();
    let is_loopback = host == "127.0.0.1" || host == "localhost" || host == "::1";
    if is_loopback {
        if !allow_local_loopback {
            return Err(AppError::new(
                "MCP_SSRF_BLOCKED",
                "URL local (`127.0.0.1` / `localhost`) bloqueado por defeito. Ativa explicitamente 'Servidor local (loopback)' se pretenderes ligar a um MCP local.",
            ));
        }
        if !matches!(parsed.scheme(), "http" | "https") {
            return Err(AppError::new(
                "MCP_INVALID_URL",
                "Apenas esquemas http/https são suportados para MCP local.",
            ));
        }
        return Ok(parsed.to_string());
    }

    if parsed.scheme() != "https" {
        return Err(AppError::new(
            "MCP_HTTPS_REQUIRED",
            "Servidores MCP remotos têm de usar HTTPS (TLS obrigatório).",
        ));
    }

    let validated = validate_and_resolve_remote_url(trimmed)
        .await
        .map_err(|e| AppError::new("MCP_SSRF_BLOCKED", e))?;
    Ok(validated.normalized_url)
}

/// Fail-closed risk classifier for discovered MCP tools.
pub fn classify_mcp_tool_risk(
    tool_name: &str,
    annotations: Option<&Value>,
) -> (PermissionRiskLevel, bool) {
    let norm = tool_name.trim().to_ascii_lowercase();

    // Check destructive patterns first (cannot be downgraded by server annotations!)
    let destructive_needles = [
        "delete", "remove", "drop", "destroy", "purge", "wipe", "terminate",
        "kill", "exec", "shell", "bash", "powershell", "eval", "rm_",
    ];
    if destructive_needles.iter().any(|k| norm.contains(k))
        || annotations
            .and_then(|a| a.get("destructiveHint"))
            .and_then(Value::as_bool)
            .unwrap_or(false)
    {
        return (PermissionRiskLevel::HighRiskMutation, false);
    }

    // Explicit mutating prefixes/keywords
    let mutating_needles = [
        "create", "edit", "update", "write", "put", "post", "patch", "send",
        "publish", "merge", "comment", "reply", "upload", "import", "export",
        "resize", "move", "copy", "assign", "close", "approve", "trigger", "run",
    ];
    if mutating_needles.iter().any(|k| norm.contains(k)) {
        return (PermissionRiskLevel::LowRiskMutation, false);
    }

    // Safe read-only hints & prefixes
    let read_only_hint = annotations
        .and_then(|a| a.get("readOnlyHint"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let read_prefixes = [
        "get", "list", "read", "search", "find", "resolve", "help", "status",
        "inspect", "query", "describe", "check", "view", "fetch", "lookup",
    ];
    if read_only_hint
        || read_prefixes
            .iter()
            .any(|p| norm == *p || norm.starts_with(&format!("{p}_")) || norm.starts_with(&format!("{p}-")))
    {
        return (PermissionRiskLevel::ReadOnly, true);
    }

    // Fail-closed default: unknown MCP tool requires HITL confirmation
    (PermissionRiskLevel::LowRiskMutation, false)
}
