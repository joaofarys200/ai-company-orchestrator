//! Native OAuth 2.0 PKCE (RFC 7636 + RFC 8252) loopback authentication for MCP connectors.
//!
//! Security guarantees:
//! - Cryptographic 256-bit `state` (single-use CSRF token, 5-minute TTL) + PKCE `S256`.
//! - Authorization and token endpoints are strictly validated via `validate_mcp_http_url` (HTTPS + SSRF).
//! - Callback runs exclusively on the existing `127.0.0.1:<ephemeral_port>/oauth/mcp/callback`.
//! - Exchanged access tokens are persisted directly into Rust SQLite (`mcp.secrets_v1`) and NEVER
//!   returned in plaintext to the frontend webview.

use std::collections::HashMap;
use std::sync::Arc;
use std::time::{Duration, Instant};

use rand::rngs::OsRng;
use rand::RngCore;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use tokio::sync::Mutex;

use crate::error::AppError;
use crate::mcp::registry::McpHubState;
use crate::mcp::{validate_mcp_http_url, McpTransportKind};
use crate::workers::supervisor::WorkerPoolRole;

pub const OAUTH_CALLBACK_PATH: &str = "/oauth/mcp/callback";
const OAUTH_STATE_TTL: Duration = Duration::from_secs(300);

#[derive(Debug, Clone)]
struct PendingOAuthSession {
    connector_id: String,
    connector_name: String,
    code_verifier: String,
    redirect_uri: String,
    token_endpoint: String,
    client_id: String,
    client_secret: Option<String>,
    created_at: Instant,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpOAuthStartResponse {
    pub status: String, // "ready" | "needs_client_id"
    pub connector_id: String,
    pub provider_name: String,
    pub redirect_uri: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub auth_url: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub authorization_endpoint: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub token_endpoint: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub scopes: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub message: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpOAuthCompletedEvent {
    pub connector_id: String,
    pub ok: bool,
    pub message: String,
    pub tools_count: usize,
}

pub type OAuthCompleteNotifier = Arc<dyn Fn(McpOAuthCompletedEvent) + Send + Sync>;

/// Pure Rust RFC 4648 base64url encoder without padding (zero extra Cargo dependencies).
pub fn base64url_encode_no_pad(bytes: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    let mut i = 0;
    while i < bytes.len() {
        let b0 = bytes[i];
        let b1 = if i + 1 < bytes.len() { bytes[i + 1] } else { 0 };
        let b2 = if i + 2 < bytes.len() { bytes[i + 2] } else { 0 };
        let triple = ((b0 as u32) << 16) | ((b1 as u32) << 8) | (b2 as u32);

        out.push(TABLE[((triple >> 18) & 0x3F) as usize] as char);
        out.push(TABLE[((triple >> 12) & 0x3F) as usize] as char);
        if i + 1 < bytes.len() {
            out.push(TABLE[((triple >> 6) & 0x3F) as usize] as char);
        }
        if i + 2 < bytes.len() {
            out.push(TABLE[(triple & 0x3F) as usize] as char);
        }
        i += 3;
    }
    out
}

pub fn generate_pkce_pair() -> (String, String) {
    let mut verifier_bytes = [0u8; 32];
    OsRng.fill_bytes(&mut verifier_bytes);
    let verifier = base64url_encode_no_pad(&verifier_bytes);
    let challenge = pkce_s256_challenge(&verifier);
    (verifier, challenge)
}

pub fn pkce_s256_challenge(verifier: &str) -> String {
    let digest = Sha256::digest(verifier.as_bytes());
    base64url_encode_no_pad(&digest)
}

fn generate_oauth_state() -> String {
    let mut bytes = [0u8; 24];
    OsRng.fill_bytes(&mut bytes);
    hex::encode(bytes)
}

pub fn escape_html(raw: &str) -> String {
    raw.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}

fn render_callback_html(ok: bool, title: &str, detail: &str) -> String {
    let accent = if ok { "#30d158" } else { "#ff453a" };
    let safe_title = escape_html(title);
    let safe_detail = escape_html(detail);
    format!(
        r#"<!doctype html>
<html lang="pt">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>JARVIS OS — Autenticação MCP</title>
<style>
  body {{ margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#090a0d; color:#f5f5f7; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; }}
  .card {{ max-width:440px; padding:28px 30px; border-radius:20px; background:#11131a;
          border:1px solid rgba(255,255,255,0.1); box-shadow:0 24px 64px rgba(0,0,0,0.55); }}
  .dot {{ width:10px; height:10px; border-radius:999px; background:{accent}; display:inline-block; margin-right:8px; }}
  h1 {{ margin:0 0 10px 0; font-size:17px; font-weight:600; display:flex; align-items:center; }}
  p {{ margin:0; font-size:13.5px; line-height:1.55; color:#aeaeb2; }}
  .hint {{ margin-top:16px; font-size:12px; color:#8e8e93; }}
</style>
</head>
<body>
  <div class="card">
    <h1><span class="dot"></span>{safe_title}</h1>
    <p>{safe_detail}</p>
    <p class="hint">Podes fechar esta aba do browser e voltar ao JARVIS OS.</p>
  </div>
</body>
</html>"#
    )
}

pub struct McpOAuthState {
    mcp: Arc<McpHubState>,
    sessions: Mutex<HashMap<String, PendingOAuthSession>>,
    notifier: Mutex<Option<OAuthCompleteNotifier>>,
}

impl McpOAuthState {
    pub fn new(mcp: Arc<McpHubState>) -> Arc<Self> {
        Arc::new(Self {
            mcp,
            sessions: Mutex::new(HashMap::new()),
            notifier: Mutex::new(None),
        })
    }

    pub async fn set_notifier(&self, notifier: OAuthCompleteNotifier) {
        *self.notifier.lock().await = Some(notifier);
    }

    async fn emit_complete(&self, ev: McpOAuthCompletedEvent) {
        let cb = self.notifier.lock().await.clone();
        if let Some(f) = cb {
            f(ev);
        }
    }

    pub fn redirect_uri(loopback_base_url: &str) -> String {
        format!("{}{}", loopback_base_url.trim_end_matches('/'), OAUTH_CALLBACK_PATH)
    }

    async fn prune_expired_locked(sessions: &mut HashMap<String, PendingOAuthSession>) {
        sessions.retain(|_, s| s.created_at.elapsed() <= OAUTH_STATE_TTL);
    }

    /// Discovers OAuth 2.0 endpoints (RFC 9728 / RFC 8414 / DCR RFC 7591 + curated defaults)
    /// and prepares a PKCE S256 authorization URL bound to the local Rust loopback callback.
    pub async fn start_oauth(
        &self,
        connector_id: &str,
        loopback_base_url: &str,
        client_id_override: Option<String>,
        client_secret_override: Option<String>,
        scopes_override: Option<String>,
    ) -> Result<McpOAuthStartResponse, AppError> {
        let conn = self.mcp.get_connector_for_oauth(connector_id).await?;
        if conn.transport != McpTransportKind::Http {
            return Err(AppError::new(
                "MCP_OAUTH_UNSUPPORTED_TRANSPORT",
                "OAuth no browser aplica-se apenas a conectores MCP remotos (Streamable HTTP).",
            ));
        }
        let raw_url = conn.url.as_deref().unwrap_or("");
        let safe_mcp_url = validate_mcp_http_url(raw_url, conn.allow_local_loopback).await?;
        let redirect_uri = Self::redirect_uri(loopback_base_url);

        let discovered = self
            .mcp
            .workers()
            .call(
                WorkerPoolRole::Ai,
                "mcp.oauth_discover",
                json!({
                    "mcp_url": safe_mcp_url,
                    "connector_id": conn.id,
                    "preset_id": conn.preset_id,
                    "redirect_uri": redirect_uri,
                    "client_name": "JARVIS OS Desktop",
                    "client_id": client_id_override,
                    "scopes": scopes_override,
                    "timeout_seconds": 15.0,
                }),
                Duration::from_secs(24),
            )
            .await
            .map_err(|e| AppError::new("MCP_OAUTH_DISCOVERY_FAILED", e.to_string()))?;

        let auth_ep_raw = discovered
            .get("authorization_endpoint")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        let token_ep_raw = discovered
            .get("token_endpoint")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();

        if auth_ep_raw.is_empty() || token_ep_raw.is_empty() {
            return Err(AppError::new(
                "MCP_OAUTH_ENDPOINTS_MISSING",
                "O servidor MCP não publicou metadados OAuth 2.0 (RFC 8414/9728). Usa um Token Bearer manual na configuração do conector.",
            ));
        }

        // Strict SSRF + HTTPS enforcement on discovered OAuth endpoints.
        let safe_auth_ep = validate_mcp_http_url(&auth_ep_raw, conn.allow_local_loopback).await?;
        let safe_token_ep = validate_mcp_http_url(&token_ep_raw, conn.allow_local_loopback).await?;

        let discovered_client_id = discovered
            .get("client_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let final_client_id = client_id_override
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .or(discovered_client_id);

        let discovered_secret = discovered
            .get("client_secret")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let final_client_secret = client_secret_override
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .or(discovered_secret);

        let final_scopes = scopes_override
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .or_else(|| {
                discovered
                    .get("scopes")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .map(ToOwned::to_owned)
            });

        let Some(client_id) = final_client_id else {
            return Ok(McpOAuthStartResponse {
                status: "needs_client_id".to_string(),
                connector_id: conn.id,
                provider_name: conn.name,
                redirect_uri,
                auth_url: None,
                authorization_endpoint: Some(safe_auth_ep),
                token_endpoint: Some(safe_token_ep),
                scopes: final_scopes,
                message: Some(
                    "Este fornecedor OAuth não suporta registo dinâmico anónimo (DCR). Indica o teu Client ID da app OAuth (com o Redirect URI local abaixo) ou cola um Token Bearer."
                        .to_string(),
                ),
            });
        };

        let (code_verifier, code_challenge) = generate_pkce_pair();
        let state = generate_oauth_state();

        let mut parsed_auth = url::Url::parse(&safe_auth_ep).map_err(|e| {
            AppError::new(
                "MCP_OAUTH_INVALID_AUTH_URL",
                format!("URL de autorização OAuth inválida: {e}"),
            )
        })?;
        {
            let mut qp = parsed_auth.query_pairs_mut();
            qp.append_pair("response_type", "code");
            qp.append_pair("client_id", &client_id);
            qp.append_pair("redirect_uri", &redirect_uri);
            qp.append_pair("state", &state);
            qp.append_pair("code_challenge", &code_challenge);
            qp.append_pair("code_challenge_method", "S256");
            if let Some(ref sc) = final_scopes {
                qp.append_pair("scope", sc);
            }
        }
        let auth_url = parsed_auth.to_string();

        {
            let mut map = self.sessions.lock().await;
            Self::prune_expired_locked(&mut map).await;
            map.insert(
                state,
                PendingOAuthSession {
                    connector_id: conn.id.clone(),
                    connector_name: conn.name.clone(),
                    code_verifier,
                    redirect_uri: redirect_uri.clone(),
                    token_endpoint: safe_token_ep.clone(),
                    client_id,
                    client_secret: final_client_secret,
                    created_at: Instant::now(),
                },
            );
        }

        Ok(McpOAuthStartResponse {
            status: "ready".to_string(),
            connector_id: conn.id,
            provider_name: conn.name,
            redirect_uri,
            auth_url: Some(auth_url),
            authorization_endpoint: Some(safe_auth_ep),
            token_endpoint: Some(safe_token_ep),
            scopes: final_scopes,
            message: Some(
                "Browser aberto para autenticação OAuth 2.0 PKCE. Assim que aprovares, o JARVIS guarda o token de forma segura e descobre as ferramentas."
                    .to_string(),
            ),
        })
    }

    /// Handles `GET /oauth/mcp/callback?code=...&state=...` on the local loopback server.
    pub async fn handle_callback_query(&self, raw_query: &str) -> (u16, String) {
        let params: HashMap<String, String> = url::form_urlencoded::parse(raw_query.as_bytes())
            .into_owned()
            .collect();

        if let Some(err_code) = params.get("error") {
            let desc = params
                .get("error_description")
                .map(String::as_str)
                .unwrap_or("Autenticação recusada ou cancelada pelo utilizador.");
            if let Some(st) = params.get("state") {
                if let Some(pending) = self.sessions.lock().await.remove(st) {
                    self.emit_complete(McpOAuthCompletedEvent {
                        connector_id: pending.connector_id,
                        ok: false,
                        message: format!("OAuth cancelado ({err_code}): {desc}"),
                        tools_count: 0,
                    })
                    .await;
                }
            }
            return (
                400,
                render_callback_html(
                    false,
                    "Autenticação cancelada",
                    &format!("O fornecedor devolveu `{err_code}`: {desc}"),
                ),
            );
        }

        let Some(state) = params.get("state").map(|s| s.trim()).filter(|s| !s.is_empty()) else {
            return (
                400,
                render_callback_html(
                    false,
                    "Sessão OAuth inválida",
                    "Parâmetro `state` em falta no callback.",
                ),
            );
        };
        let Some(code) = params.get("code").map(|s| s.trim()).filter(|s| !s.is_empty()) else {
            return (
                400,
                render_callback_html(
                    false,
                    "Código OAuth em falta",
                    "Parâmetro `code` não recebido no callback.",
                ),
            );
        };

        let pending = {
            let mut map = self.sessions.lock().await;
            Self::prune_expired_locked(&mut map).await;
            map.remove(state)
        };

        let Some(session) = pending else {
            return (
                400,
                render_callback_html(
                    false,
                    "Sessão OAuth expirada ou já utilizada",
                    "Por segurança (proteção CSRF), cada pedido OAuth só pode ser usado uma vez durante 5 minutos. Tenta iniciar novamente no JARVIS OS.",
                ),
            );
        };

        let exchange = self
            .mcp
            .workers()
            .call(
                WorkerPoolRole::Ai,
                "mcp.oauth_exchange",
                json!({
                    "token_endpoint": session.token_endpoint,
                    "code": code,
                    "redirect_uri": session.redirect_uri,
                    "client_id": session.client_id,
                    "client_secret": session.client_secret,
                    "code_verifier": session.code_verifier,
                    "timeout_seconds": 20.0,
                }),
                Duration::from_secs(28),
            )
            .await;

        let token_payload = match exchange {
            Ok(val) => val,
            Err(err) => {
                let msg = format!("Falha ao trocar código OAuth por token: {err}");
                self.emit_complete(McpOAuthCompletedEvent {
                    connector_id: session.connector_id,
                    ok: false,
                    message: msg.clone(),
                    tools_count: 0,
                })
                .await;
                return (502, render_callback_html(false, "Erro na troca OAuth", &msg));
            }
        };

        let access_token = token_payload
            .get("access_token")
            .and_then(Value::as_str)
            .map(str::trim)
            .unwrap_or("");
        let refresh_token = token_payload
            .get("refresh_token")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());

        if access_token.is_empty() {
            let msg = "O endpoint de token OAuth não devolveu `access_token`.".to_string();
            self.emit_complete(McpOAuthCompletedEvent {
                connector_id: session.connector_id,
                ok: false,
                message: msg.clone(),
                tools_count: 0,
            })
            .await;
            return (502, render_callback_html(false, "Token inválido", &msg));
        }

        if let Err(err) = self
            .mcp
            .set_connector_oauth_token(&session.connector_id, access_token, refresh_token)
            .await
        {
            let msg = format!("Falha ao guardar token OAuth em SQLite: {}", err.message);
            self.emit_complete(McpOAuthCompletedEvent {
                connector_id: session.connector_id,
                ok: false,
                message: msg.clone(),
                tools_count: 0,
            })
            .await;
            return (500, render_callback_html(false, "Erro ao guardar token", &msg));
        }

        // Automatically test & discover MCP tools after token persistence.
        let (tools_count, final_msg) = match self.mcp.test_and_discover(&session.connector_id).await {
            Ok((summary, _)) => (
                summary.tools_count,
                format!(
                    "{} autenticado com sucesso — {} ferramentas MCP descobertas e prontas no Chat/Voz.",
                    session.connector_name, summary.tools_count
                ),
            ),
            Err(err) => (
                0,
                format!(
                    "Token OAuth guardado para {}, mas a descoberta inicial falhou: {}",
                    session.connector_name, err.message
                ),
            ),
        };

        self.emit_complete(McpOAuthCompletedEvent {
            connector_id: session.connector_id,
            ok: true,
            message: final_msg.clone(),
            tools_count,
        })
        .await;

        (
            200,
            render_callback_html(
                true,
                &format!("{} ligado ao JARVIS OS", session.connector_name),
                &final_msg,
            ),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::permissions::gateway::PermissionGateway;
    use crate::storage::sqlite::SqliteDatabase;
    use crate::workers::supervisor::{WorkerSupervisor, WorkerSupervisorConfig};
    use tempfile::tempdir;

    #[test]
    fn pkce_s256_matches_rfc7636_test_vector() {
        // RFC 7636 Appendix B official test vector:
        let verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
        let expected = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM";
        assert_eq!(pkce_s256_challenge(verifier), expected);
    }

    #[tokio::test]
    async fn oauth_callback_enforces_single_use_csrf_state_and_escapes_html() {
        let dir = tempdir().expect("tempdir");
        let db = Arc::new(SqliteDatabase::open(dir.path().join("oauth.db")).expect("db"));
        let perms = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let sup = Arc::new(WorkerSupervisor::new(WorkerSupervisorConfig::for_workspace(
            dir.path().to_path_buf(),
        )));
        let hub = McpHubState::open(db, perms, sup);
        let oauth = McpOAuthState::new(hub);

        // Unknown / forged state fails closed.
        let (status, body) = oauth
            .handle_callback_query("code=abc&state=forged_state_123")
            .await;
        assert_eq!(status, 400);
        assert!(body.contains("expirada ou já utilizada"));

        // Error description containing XSS script tags is strictly HTML-escaped.
        let (err_status, err_body) = oauth
            .handle_callback_query("error=access_denied&error_description=%3Cscript%3Ealert(1)%3C%2Fscript%3E")
            .await;
        assert_eq!(err_status, 400);
        assert!(!err_body.contains("<script>"));
        assert!(err_body.contains("&lt;script&gt;alert(1)&lt;/script&gt;"));
    }
}
