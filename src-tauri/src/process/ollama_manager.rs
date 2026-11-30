//! Guided Ollama & local model runtime diagnostics, safe process supervision,
//! and cancellable/resumable model pull manager.
//!
//! Exposes a closed set of typed operations over local loopback Ollama HTTP APIs
//! and strictly allowlisted `ollama` binary locations without accepting arbitrary
//! shell commands or external URLs from the frontend.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;
use tokio::sync::{watch, Mutex};
use url::Url;

use crate::process::job_object::WORKER_CREATION_FLAGS;

pub const DEFAULT_OLLAMA_BASE_URL: &str = "http://127.0.0.1:11434";
pub const DEFAULT_OLLAMA_MODEL: &str = "qwen3.5:9b";
pub const OFFICIAL_OLLAMA_DOWNLOAD_URL: &str = "https://ollama.com/download";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OllamaDiagnosticState {
    InstalledAndReady,
    InstalledNotRunning,
    NotInstalled,
    ModelMissing,
    ModelUnavailable,
    ServiceUnresponsive,
    ModelLoadFailed,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OllamaPullPhase {
    Idle,
    StartingService,
    Downloading,
    Verifying,
    Completed,
    Cancelled,
    Failed,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OllamaDiagnosticSnapshot {
    pub state: OllamaDiagnosticState,
    pub binary_installed: bool,
    pub binary_path: Option<String>,
    pub service_running: bool,
    pub service_responsive: bool,
    pub endpoint: String,
    pub target_model: String,
    pub model_present: bool,
    pub model_available: bool,
    pub model_loaded: bool,
    pub installed_models: Vec<String>,
    pub summary: String,
    pub detail: Option<String>,
    pub recommended_action: String,
    pub official_download_url: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OllamaPullStatus {
    pub phase: OllamaPullPhase,
    pub active: bool,
    pub model: String,
    pub status_text: String,
    pub digest: Option<String>,
    pub completed_bytes: u64,
    pub total_bytes: u64,
    pub percent: Option<f64>,
    pub verified_ready: bool,
    pub cancelled: bool,
    pub error: Option<String>,
}

impl OllamaPullStatus {
    pub fn idle(model: &str) -> Self {
        Self {
            phase: OllamaPullPhase::Idle,
            active: false,
            model: model.to_string(),
            status_text: "A aguardar ação do utilizador.".to_string(),
            digest: None,
            completed_bytes: 0,
            total_bytes: 0,
            percent: None,
            verified_ready: false,
            cancelled: false,
            error: None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct OllamaManagerConfig {
    pub base_url: String,
    pub target_model: String,
    pub logs_dir: PathBuf,
    pub explicit_binary: Option<PathBuf>,
    pub skip_system_binary_discovery: bool,
    pub connect_timeout: Duration,
    pub request_timeout: Duration,
}

impl OllamaManagerConfig {
    pub fn from_env(project_root: &Path) -> Self {
        let base_url = std::env::var("OLLAMA_BASE_URL")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .or_else(|| std::env::var("OLLAMA_HOST").ok().filter(|s| !s.trim().is_empty()))
            .unwrap_or_else(|| DEFAULT_OLLAMA_BASE_URL.to_string());

        let target_model = std::env::var("OLLAMA_MODEL")
            .ok()
            .filter(|s| is_valid_model_tag(s.trim()))
            .unwrap_or_else(|| DEFAULT_OLLAMA_MODEL.to_string());

        Self {
            base_url,
            target_model,
            logs_dir: project_root.join("logs"),
            explicit_binary: None,
            skip_system_binary_discovery: false,
            connect_timeout: Duration::from_millis(2500),
            request_timeout: Duration::from_millis(2500),
        }
    }
}

pub fn is_valid_model_tag(tag: &str) -> bool {
    let t = tag.trim();
    !t.is_empty()
        && t.len() <= 128
        && !t.contains("..")
        && t.chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ':' | '-' | '/'))
}

#[derive(Debug, Clone)]
struct LoopbackEndpoint {
    host: String,
    port: u16,
    base_url: String,
}

fn parse_loopback_endpoint(raw: &str) -> Result<LoopbackEndpoint, String> {
    let normalized_in = if raw.contains("://") {
        raw.trim().to_string()
    } else {
        format!("http://{}", raw.trim())
    };
    let parsed = Url::parse(&normalized_in).map_err(|e| format!("Invalid Ollama URL: {e}"))?;
    if parsed.scheme() != "http" {
        return Err("Ollama local endpoint must use HTTP over loopback".to_string());
    }
    let host_raw = parsed
        .host_str()
        .ok_or_else(|| "Ollama URL missing host".to_string())?;
    let host = host_raw
        .trim_start_matches('[')
        .trim_end_matches(']')
        .to_ascii_lowercase();
    if !matches!(host.as_str(), "127.0.0.1" | "localhost" | "::1") {
        return Err(format!(
            "SECURITY_VIOLATION: Ollama manager restricted to loopback hosts, got `{host}`"
        ));
    }
    let connect_host = if host == "localhost" {
        "127.0.0.1".to_string()
    } else {
        host_raw.to_string()
    };
    let port = parsed.port_or_known_default().unwrap_or(11434);
    Ok(LoopbackEndpoint {
        host: connect_host,
        port,
        base_url: format!("http://{host_raw}:{port}"),
    })
}

fn find_ollama_binary(cfg: &OllamaManagerConfig) -> Option<PathBuf> {
    if let Some(ref p) = cfg.explicit_binary {
        if p.is_file() {
            return Some(p.clone());
        }
    }
    if cfg.skip_system_binary_discovery {
        return None;
    }

    let bin_name = if cfg!(windows) { "ollama.exe" } else { "ollama" };
    if let Some(path_var) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&path_var) {
            let candidate = dir.join(bin_name);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }

    #[cfg(windows)]
    {
        if let Some(local) = std::env::var_os("LOCALAPPDATA") {
            let c = PathBuf::from(local)
                .join("Programs")
                .join("Ollama")
                .join("ollama.exe");
            if c.is_file() {
                return Some(c);
            }
        }
        if let Some(pf) = std::env::var_os("ProgramFiles") {
            let c = PathBuf::from(pf).join("Ollama").join("ollama.exe");
            if c.is_file() {
                return Some(c);
            }
        }
    }
    None
}

fn model_matches_target(candidate: &str, target: &str) -> bool {
    let c = candidate.trim().to_ascii_lowercase();
    let t = target.trim().to_ascii_lowercase();
    if c == t {
        return true;
    }
    // Ollama sometimes omits `:latest` on default tag, or includes `:latest` when omitted.
    if !t.contains(':') && c == format!("{t}:latest") {
        return true;
    }
    if t.ends_with(":latest") && c == t.trim_end_matches(":latest") {
        return true;
    }
    false
}

struct ActivePullState {
    status: OllamaPullStatus,
    cancel_tx: Option<watch::Sender<bool>>,
}

pub type PullProgressSink = Arc<dyn Fn(&OllamaPullStatus) + Send + Sync>;

pub struct OllamaManager {
    config: OllamaManagerConfig,
    last_load_error: Mutex<Option<String>>,
    pull_state: Arc<Mutex<ActivePullState>>,
    service_start_lock: Mutex<()>,
}

impl OllamaManager {
    pub fn new(config: OllamaManagerConfig) -> Self {
        let model = config.target_model.clone();
        Self {
            config,
            last_load_error: Mutex::new(None),
            pull_state: Arc::new(Mutex::new(ActivePullState {
                status: OllamaPullStatus::idle(&model),
                cancel_tx: None,
            })),
            service_start_lock: Mutex::new(()),
        }
    }

    pub fn target_model(&self) -> &str {
        &self.config.target_model
    }

    pub async fn record_load_failure(&self, err: impl Into<String>) {
        let mut guard = self.last_load_error.lock().await;
        *guard = Some(err.into());
    }

    pub async fn clear_load_failure(&self) {
        let mut guard = self.last_load_error.lock().await;
        *guard = None;
    }

    pub async fn pull_status(&self) -> OllamaPullStatus {
        self.pull_state.lock().await.status.clone()
    }

    pub async fn diagnose(&self, force_verify_load: bool) -> OllamaDiagnosticSnapshot {
        let binary_path = find_ollama_binary(&self.config);
        let binary_installed = binary_path.is_some();
        let binary_str = binary_path.as_ref().map(|p| p.to_string_lossy().into_owned());
        let endpoint = match parse_loopback_endpoint(&self.config.base_url) {
            Ok(ep) => ep,
            Err(err) => {
                return OllamaDiagnosticSnapshot {
                    state: OllamaDiagnosticState::ServiceUnresponsive,
                    binary_installed,
                    binary_path: binary_str,
                    service_running: false,
                    service_responsive: false,
                    endpoint: self.config.base_url.clone(),
                    target_model: self.config.target_model.clone(),
                    model_present: false,
                    model_available: false,
                    model_loaded: false,
                    installed_models: Vec::new(),
                    summary: "Configuração de endpoint Ollama inválida.".to_string(),
                    detail: Some(err),
                    recommended_action: "Verificar OLLAMA_BASE_URL (apenas loopback local)."
                        .to_string(),
                    official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
                };
            }
        };

        // 1. Check TCP connectivity first so ConnectionRefused is separated cleanly from HTTP hangs.
        let mut stream = match tokio::time::timeout(
            self.config.connect_timeout,
            TcpStream::connect((endpoint.host.as_str(), endpoint.port)),
        )
        .await
        {
            Ok(Ok(s)) => s,
            Ok(Err(conn_err)) if conn_err.kind() == std::io::ErrorKind::ConnectionRefused => {
                if binary_installed {
                    return OllamaDiagnosticSnapshot {
                        state: OllamaDiagnosticState::InstalledNotRunning,
                        binary_installed: true,
                        binary_path: binary_str,
                        service_running: false,
                        service_responsive: false,
                        endpoint: endpoint.base_url,
                        target_model: self.config.target_model.clone(),
                        model_present: false,
                        model_available: false,
                        model_loaded: false,
                        installed_models: Vec::new(),
                        summary: "Ollama instalado, mas o serviço local está desligado.".to_string(),
                        detail: Some(conn_err.to_string()),
                        recommended_action: "start_service".to_string(),
                        official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
                    };
                }
                return OllamaDiagnosticSnapshot {
                    state: OllamaDiagnosticState::NotInstalled,
                    binary_installed: false,
                    binary_path: None,
                    service_running: false,
                    service_responsive: false,
                    endpoint: endpoint.base_url,
                    target_model: self.config.target_model.clone(),
                    model_present: false,
                    model_available: false,
                    model_loaded: false,
                    installed_models: Vec::new(),
                    summary: "Ollama não está instalado neste computador.".to_string(),
                    detail: Some(
                        "Instala o runtime oficial Ollama para executar o assistente IA e workflows localmente."
                            .to_string(),
                    ),
                    recommended_action: "open_official_download".to_string(),
                    official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
                };
            }
            Ok(Err(err)) => {
                return OllamaDiagnosticSnapshot {
                    state: if binary_installed {
                        OllamaDiagnosticState::ServiceUnresponsive
                    } else {
                        OllamaDiagnosticState::NotInstalled
                    },
                    binary_installed,
                    binary_path: binary_str,
                    service_running: false,
                    service_responsive: false,
                    endpoint: endpoint.base_url,
                    target_model: self.config.target_model.clone(),
                    model_present: false,
                    model_available: false,
                    model_loaded: false,
                    installed_models: Vec::new(),
                    summary: if binary_installed {
                        "Serviço Ollama sem resposta.".to_string()
                    } else {
                        "Ollama não está instalado neste computador.".to_string()
                    },
                    detail: Some(err.to_string()),
                    recommended_action: if binary_installed {
                        "retry_or_start_service".to_string()
                    } else {
                        "open_official_download".to_string()
                    },
                    official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
                };
            }
            Err(_) => {
                return OllamaDiagnosticSnapshot {
                    state: if binary_installed {
                        OllamaDiagnosticState::ServiceUnresponsive
                    } else {
                        OllamaDiagnosticState::NotInstalled
                    },
                    binary_installed,
                    binary_path: binary_str,
                    service_running: binary_installed,
                    service_responsive: false,
                    endpoint: endpoint.base_url,
                    target_model: self.config.target_model.clone(),
                    model_present: false,
                    model_available: false,
                    model_loaded: false,
                    installed_models: Vec::new(),
                    summary: if binary_installed {
                        "Timeout ao contactar o serviço local Ollama.".to_string()
                    } else {
                        "Ollama não está instalado neste computador.".to_string()
                    },
                    detail: Some(if binary_installed {
                        "A porta do Ollama aceitou ligação ou bloqueou sem responder.".to_string()
                    } else {
                        "Instala o runtime oficial Ollama para executar o assistente IA e workflows localmente."
                            .to_string()
                    }),
                    recommended_action: if binary_installed {
                        "retry_or_restart_ollama".to_string()
                    } else {
                        "open_official_download".to_string()
                    },
                    official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
                };
            }
        };

        // 2. Query GET /api/tags
        let tags_resp = match http_exchange(
            &mut stream,
            &endpoint,
            "GET",
            "/api/tags",
            None,
            self.config.request_timeout,
        )
        .await
        {
            Ok(r) => r,
            Err(err) => {
                return OllamaDiagnosticSnapshot {
                    state: OllamaDiagnosticState::ServiceUnresponsive,
                    binary_installed,
                    binary_path: binary_str,
                    service_running: true,
                    service_responsive: false,
                    endpoint: endpoint.base_url,
                    target_model: self.config.target_model.clone(),
                    model_present: false,
                    model_available: false,
                    model_loaded: false,
                    installed_models: Vec::new(),
                    summary: "Serviço Ollama sem resposta válida em `/api/tags`.".to_string(),
                    detail: Some(err),
                    recommended_action: "retry_or_restart_ollama".to_string(),
                    official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
                };
            }
        };

        if tags_resp.status_code >= 500 || tags_resp.status_code == 0 {
            return OllamaDiagnosticSnapshot {
                state: OllamaDiagnosticState::ServiceUnresponsive,
                binary_installed,
                binary_path: binary_str,
                service_running: true,
                service_responsive: false,
                endpoint: endpoint.base_url,
                target_model: self.config.target_model.clone(),
                model_present: false,
                model_available: false,
                model_loaded: false,
                installed_models: Vec::new(),
                summary: format!("Serviço Ollama respondeu HTTP {}.", tags_resp.status_code),
                detail: Some(tags_resp.body_text),
                recommended_action: "retry_or_restart_ollama".to_string(),
                official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
            };
        }

        let Ok(tags_json) = serde_json::from_str::<serde_json::Value>(&tags_resp.body_text) else {
            return OllamaDiagnosticSnapshot {
                state: OllamaDiagnosticState::ServiceUnresponsive,
                binary_installed,
                binary_path: binary_str,
                service_running: true,
                service_responsive: false,
                endpoint: endpoint.base_url,
                target_model: self.config.target_model.clone(),
                model_present: false,
                model_available: false,
                model_loaded: false,
                installed_models: Vec::new(),
                summary: "Serviço Ollama devolveu JSON inválido em `/api/tags`.".to_string(),
                detail: Some(tags_resp.body_text),
                recommended_action: "retry_or_restart_ollama".to_string(),
                official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
            };
        };

        let models_arr = tags_json
            .get("models")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        let mut installed_models = Vec::with_capacity(models_arr.len());
        let mut matched_entry: Option<serde_json::Value> = None;
        for m in &models_arr {
            let name = m
                .get("name")
                .or_else(|| m.get("model"))
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim();
            if !name.is_empty() {
                installed_models.push(name.to_string());
                if matched_entry.is_none() && model_matches_target(name, &self.config.target_model) {
                    matched_entry = Some(m.clone());
                }
            }
        }

        let Some(entry) = matched_entry else {
            return OllamaDiagnosticSnapshot {
                state: OllamaDiagnosticState::ModelMissing,
                binary_installed: true,
                binary_path: binary_str,
                service_running: true,
                service_responsive: true,
                endpoint: endpoint.base_url,
                target_model: self.config.target_model.clone(),
                model_present: false,
                model_available: false,
                model_loaded: false,
                installed_models,
                summary: format!("Modelo `{}` não está instalado.", self.config.target_model),
                detail: Some(format!(
                    "O Ollama está ativo, mas falta descarregar `{}` (~6,6 GB).",
                    self.config.target_model
                )),
                recommended_action: "pull_model".to_string(),
                official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
            };
        };

        let reported_size = entry.get("size").and_then(|v| v.as_u64()).unwrap_or(0);
        if reported_size == 0 {
            return OllamaDiagnosticSnapshot {
                state: OllamaDiagnosticState::ModelUnavailable,
                binary_installed: true,
                binary_path: binary_str,
                service_running: true,
                service_responsive: true,
                endpoint: endpoint.base_url,
                target_model: self.config.target_model.clone(),
                model_present: true,
                model_available: false,
                model_loaded: false,
                installed_models,
                summary: format!(
                    "Modelo `{}` presente mas incompleto/indisponível.",
                    self.config.target_model
                ),
                detail: Some("O manifesto reportado tem tamanho 0 bytes.".to_string()),
                recommended_action: "pull_model".to_string(),
                official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
            };
        }

        // 3. Verify model integrity / manifest availability via POST /api/show
        let show_body = serde_json::json!({ "model": self.config.target_model }).to_string();
        let show_ok = match one_shot_http(
            &endpoint,
            "POST",
            "/api/show",
            Some(&show_body),
            self.config.connect_timeout,
            self.config.request_timeout,
        )
        .await
        {
            Ok(resp) if resp.status_code == 200 => {
                serde_json::from_str::<serde_json::Value>(&resp.body_text)
                    .ok()
                    .map(|v| v.get("modelfile").is_some() || v.get("details").is_some() || v.get("model_info").is_some())
                    .unwrap_or(false)
            }
            _ => false,
        };

        if !show_ok {
            return OllamaDiagnosticSnapshot {
                state: OllamaDiagnosticState::ModelUnavailable,
                binary_installed: true,
                binary_path: binary_str,
                service_running: true,
                service_responsive: true,
                endpoint: endpoint.base_url,
                target_model: self.config.target_model.clone(),
                model_present: true,
                model_available: false,
                model_loaded: false,
                installed_models,
                summary: format!(
                    "Modelo `{}` registado mas indisponível no manifesto.",
                    self.config.target_model
                ),
                detail: Some(
                    "A consulta `/api/show` falhou para o modelo instalado; recomenda-se reparar via `ollama pull`."
                        .to_string(),
                ),
                recommended_action: "pull_model".to_string(),
                official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
            };
        }

        // 4. Query /api/ps to check if currently resident in memory/VRAM
        let model_loaded = match one_shot_http(
            &endpoint,
            "GET",
            "/api/ps",
            None,
            self.config.connect_timeout,
            self.config.request_timeout,
        )
        .await
        {
            Ok(resp) if resp.status_code == 200 => {
                serde_json::from_str::<serde_json::Value>(&resp.body_text)
                    .ok()
                    .and_then(|v| v.get("models").and_then(|m| m.as_array()).cloned())
                    .map(|arr| {
                        arr.iter().any(|item| {
                            let n = item
                                .get("name")
                                .or_else(|| item.get("model"))
                                .and_then(|x| x.as_str())
                                .unwrap_or("");
                            model_matches_target(n, &self.config.target_model)
                        })
                    })
                    .unwrap_or(false)
            }
            _ => false,
        };

        // 5. Optional active load check (`POST /api/generate` with empty prompt loads model cleanly)
        if force_verify_load {
            let load_body = serde_json::json!({
                "model": self.config.target_model,
                "prompt": "",
                "stream": false
            })
            .to_string();
            match one_shot_http(
                &endpoint,
                "POST",
                "/api/generate",
                Some(&load_body),
                self.config.connect_timeout,
                Duration::from_secs(30),
            )
            .await
            {
                Ok(resp) if resp.status_code == 200 => {
                    let parsed = serde_json::from_str::<serde_json::Value>(&resp.body_text).ok();
                    if let Some(err_str) = parsed.as_ref().and_then(|v| v.get("error")).and_then(|e| e.as_str()) {
                        self.record_load_failure(err_str.to_string()).await;
                    } else {
                        self.clear_load_failure().await;
                    }
                }
                Ok(resp) => {
                    let msg = extract_ollama_error(&resp.body_text)
                        .unwrap_or_else(|| format!("HTTP {} ao carregar modelo.", resp.status_code));
                    self.record_load_failure(msg).await;
                }
                Err(err) => {
                    self.record_load_failure(err).await;
                }
            }
        }

        if let Some(load_err) = self.last_load_error.lock().await.clone() {
            return OllamaDiagnosticSnapshot {
                state: OllamaDiagnosticState::ModelLoadFailed,
                binary_installed: true,
                binary_path: binary_str,
                service_running: true,
                service_responsive: true,
                endpoint: endpoint.base_url,
                target_model: self.config.target_model.clone(),
                model_present: true,
                model_available: true,
                model_loaded: false,
                installed_models,
                summary: format!(
                    "Falha ao carregar o modelo `{}` em memória/GPU.",
                    self.config.target_model
                ),
                detail: Some(load_err),
                recommended_action: "verify_or_pull_model".to_string(),
                official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
            };
        }

        OllamaDiagnosticSnapshot {
            state: OllamaDiagnosticState::InstalledAndReady,
            binary_installed: true,
            binary_path: binary_str,
            service_running: true,
            service_responsive: true,
            endpoint: endpoint.base_url,
            target_model: self.config.target_model.clone(),
            model_present: true,
            model_available: true,
            model_loaded,
            installed_models,
            summary: format!("Ollama ativo e modelo `{}` pronto.", self.config.target_model),
            detail: None,
            recommended_action: "ready".to_string(),
            official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL.to_string(),
        }
    }

    /// Safely starts the already-installed local `ollama serve` daemon once (bounded 10s wait, no loop).
    pub async fn start_service(&self) -> Result<OllamaDiagnosticSnapshot, String> {
        let _guard = self.service_start_lock.lock().await;
        let current = self.diagnose(false).await;
        if current.service_responsive {
            return Ok(current);
        }
        let Some(binary) = find_ollama_binary(&self.config) else {
            return Err("Ollama não está instalado neste computador.".to_string());
        };

        let _ = std::fs::create_dir_all(&self.config.logs_dir);
        let log_path = self.config.logs_dir.join("ollama.log");
        let stdout_cfg = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log_path)
            .map(Stdio::from)
            .unwrap_or_else(|_| Stdio::null());
        let stderr_cfg = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log_path)
            .map(Stdio::from)
            .unwrap_or_else(|_| Stdio::null());

        let mut cmd = std::process::Command::new(&binary);
        cmd.arg("serve")
            .env("OLLAMA_FLASH_ATTENTION", "1")
            .env("OLLAMA_KV_CACHE_TYPE", "q8_0")
            .stdin(Stdio::null())
            .stdout(stdout_cfg)
            .stderr(stderr_cfg);

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_BREAKAWAY_FROM_JOB: u32 = 0x0100_0000;
            cmd.creation_flags(WORKER_CREATION_FLAGS | CREATE_BREAKAWAY_FROM_JOB);
        }

        let spawn_res = cmd.spawn();
        if let Err(err) = spawn_res {
            // Fallback without CREATE_BREAKAWAY_FROM_JOB if restricted by nested job policy
            let mut retry_cmd = std::process::Command::new(&binary);
            retry_cmd
                .arg("serve")
                .env("OLLAMA_FLASH_ATTENTION", "1")
                .env("OLLAMA_KV_CACHE_TYPE", "q8_0")
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null());
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                retry_cmd.creation_flags(WORKER_CREATION_FLAGS);
            }
            retry_cmd
                .spawn()
                .map_err(|e2| format!("Falha ao iniciar `ollama serve` ({err}; retry: {e2})"))?;
        }

        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            let snap = self.diagnose(false).await;
            if snap.service_responsive {
                return Ok(snap);
            }
            tokio::time::sleep(Duration::from_millis(250)).await;
        }
        Ok(self.diagnose(false).await)
    }

    /// Starts asynchronous pull for the configured target model (`qwen3.5:9b`) if missing/unusable.
    /// Prevents concurrent pulls, returns immediately without blocking UI, supports cancellation/resume,
    /// and verifies model readiness before completing.
    pub async fn start_model_pull(
        self: &Arc<Self>,
        progress_sink: Option<PullProgressSink>,
    ) -> Result<OllamaPullStatus, String> {
        {
            let guard = self.pull_state.lock().await;
            if guard.status.active {
                return Ok(guard.status.clone());
            }
        }

        let mut diag = self.diagnose(false).await;
        if diag.state == OllamaDiagnosticState::InstalledAndReady {
            let status = OllamaPullStatus {
                phase: OllamaPullPhase::Completed,
                active: false,
                model: self.config.target_model.clone(),
                status_text: format!(
                    "Modelo `{}` já está instalado e pronto.",
                    self.config.target_model
                ),
                digest: None,
                completed_bytes: 0,
                total_bytes: 0,
                percent: Some(100.0),
                verified_ready: true,
                cancelled: false,
                error: None,
            };
            self.pull_state.lock().await.status = status.clone();
            if let Some(sink) = progress_sink.as_ref() {
                sink(&status);
            }
            return Ok(status);
        }

        if diag.state == OllamaDiagnosticState::NotInstalled {
            return Err("Ollama não está instalado. Instala o Ollama a partir da página oficial antes de descarregar o modelo.".to_string());
        }

        if diag.state == OllamaDiagnosticState::InstalledNotRunning {
            let starting = OllamaPullStatus {
                phase: OllamaPullPhase::StartingService,
                active: true,
                model: self.config.target_model.clone(),
                status_text: "A iniciar o serviço local Ollama...".to_string(),
                digest: None,
                completed_bytes: 0,
                total_bytes: 0,
                percent: None,
                verified_ready: false,
                cancelled: false,
                error: None,
            };
            self.pull_state.lock().await.status = starting.clone();
            if let Some(sink) = progress_sink.as_ref() {
                sink(&starting);
            }
            diag = self.start_service().await?;
            if !diag.service_responsive {
                let failed = OllamaPullStatus {
                    phase: OllamaPullPhase::Failed,
                    active: false,
                    error: Some("Serviço Ollama não respondeu após arranque.".to_string()),
                    status_text: "Falha ao iniciar o serviço Ollama.".to_string(),
                    ..starting
                };
                self.pull_state.lock().await.status = failed.clone();
                if let Some(sink) = progress_sink.as_ref() {
                    sink(&failed);
                }
                return Err("Serviço Ollama não respondeu após arranque.".to_string());
            }
        }

        if !diag.service_responsive {
            return Err(diag.summary);
        }

        let endpoint = parse_loopback_endpoint(&self.config.base_url)?;
        let (cancel_tx, cancel_rx) = watch::channel(false);
        let initial_status = OllamaPullStatus {
            phase: OllamaPullPhase::Downloading,
            active: true,
            model: self.config.target_model.clone(),
            status_text: format!("A iniciar `ollama pull {}`...", self.config.target_model),
            digest: None,
            completed_bytes: 0,
            total_bytes: 0,
            percent: None,
            verified_ready: false,
            cancelled: false,
            error: None,
        };
        {
            let mut guard = self.pull_state.lock().await;
            if guard.status.active {
                return Ok(guard.status.clone());
            }
            guard.status = initial_status.clone();
            guard.cancel_tx = Some(cancel_tx);
        }
        if let Some(sink) = progress_sink.as_ref() {
            sink(&initial_status);
        }

        let mgr = Arc::clone(self);
        tokio::spawn(async move {
            mgr.run_pull_task(endpoint, cancel_rx, progress_sink).await;
        });

        Ok(initial_status)
    }

    pub async fn cancel_model_pull(&self) -> OllamaPullStatus {
        let mut guard = self.pull_state.lock().await;
        if let Some(tx) = guard.cancel_tx.take() {
            let _ = tx.send(true);
        }
        if guard.status.active {
            guard.status.phase = OllamaPullPhase::Cancelled;
            guard.status.active = false;
            guard.status.cancelled = true;
            guard.status.status_text =
                "Descarga cancelada. Podes retomar a qualquer momento a partir do progresso guardado."
                    .to_string();
        }
        guard.status.clone()
    }

    async fn run_pull_task(
        self: Arc<Self>,
        endpoint: LoopbackEndpoint,
        mut cancel_rx: watch::Receiver<bool>,
        progress_sink: Option<PullProgressSink>,
    ) {
        let emit = |st: &OllamaPullStatus| {
            if let Some(ref sink) = progress_sink {
                sink(st);
            }
        };

        let body = serde_json::json!({
            "model": self.config.target_model,
            "stream": true
        })
        .to_string();

        let cancel_rx_check = cancel_rx.clone();
        let stream_res = stream_pull_ndjson(
            &endpoint,
            &body,
            self.config.connect_timeout,
            &mut cancel_rx,
            |line_val| {
                let mgr = Arc::clone(&self);
                let cancel_rx_cb = cancel_rx_check.clone();
                let progress_sink = progress_sink.clone();
                async move {
                    if let Some(err_msg) = line_val.get("error").and_then(|v| v.as_str()) {
                        return Err(err_msg.to_string());
                    }
                    let status_str = line_val
                        .get("status")
                        .and_then(|v| v.as_str())
                        .unwrap_or("A processar...")
                        .to_string();
                    let digest = line_val
                        .get("digest")
                        .and_then(|v| v.as_str())
                        .map(String::from);
                    let total = line_val.get("total").and_then(|v| v.as_u64()).unwrap_or(0);
                    let completed = line_val.get("completed").and_then(|v| v.as_u64()).unwrap_or(0);
                    let pct = if total > 0 {
                        Some(((completed as f64 / total as f64) * 100.0).clamp(0.0, 100.0))
                    } else {
                        None
                    };

                    let mut guard = mgr.pull_state.lock().await;
                    if *cancel_rx_cb.borrow() {
                        return Err("cancelled".to_string());
                    }
                    guard.status.status_text = status_str;
                    if digest.is_some() {
                        guard.status.digest = digest;
                    }
                    if total > 0 {
                        guard.status.total_bytes = total;
                        guard.status.completed_bytes = completed;
                        guard.status.percent = pct;
                    }
                    if let Some(ref sink) = progress_sink {
                        sink(&guard.status);
                    }
                    Ok(())
                }
            },
        )
        .await;

        if matches!(stream_res, Ok(())) && *cancel_rx.borrow() {
            let mut guard = self.pull_state.lock().await;
            guard.cancel_tx = None;
            guard.status.phase = OllamaPullPhase::Cancelled;
            guard.status.active = false;
            guard.status.cancelled = true;
            guard.status.status_text =
                "Descarga cancelada. Podes retomar a partir do ponto em que ficou.".to_string();
            emit(&guard.status);
            return;
        }

        match stream_res {
            Err(PullStreamStop::Cancelled) => {
                let mut guard = self.pull_state.lock().await;
                guard.cancel_tx = None;
                guard.status.phase = OllamaPullPhase::Cancelled;
                guard.status.active = false;
                guard.status.cancelled = true;
                guard.status.status_text =
                    "Descarga cancelada. Podes retomar a partir do ponto em que ficou.".to_string();
                emit(&guard.status);
                return;
            }
            Err(PullStreamStop::Error(err)) => {
                let mut guard = self.pull_state.lock().await;
                guard.cancel_tx = None;
                guard.status.phase = OllamaPullPhase::Failed;
                guard.status.active = false;
                guard.status.error = Some(err.clone());
                guard.status.status_text = format!("Falha ao descarregar `{}`.", self.config.target_model);
                emit(&guard.status);
                return;
            }
            Ok(()) => {}
        }

        // Mandatory post-pull verification: confirm model exists, shows valid manifest, and loads.
        {
            let mut guard = self.pull_state.lock().await;
            guard.status.phase = OllamaPullPhase::Verifying;
            guard.status.status_text =
                format!("A confirmar disponibilidade de `{}`...", self.config.target_model);
            emit(&guard.status);
        }

        self.clear_load_failure().await;
        let verified_diag = self.diagnose(true).await;
        let mut guard = self.pull_state.lock().await;
        guard.cancel_tx = None;
        guard.status.active = false;
        if verified_diag.state == OllamaDiagnosticState::InstalledAndReady {
            guard.status.phase = OllamaPullPhase::Completed;
            guard.status.percent = Some(100.0);
            guard.status.verified_ready = true;
            guard.status.error = None;
            guard.status.status_text =
                format!("Modelo `{}` instalado e verificado.", self.config.target_model);
        } else {
            guard.status.phase = OllamaPullPhase::Failed;
            guard.status.verified_ready = false;
            guard.status.error = verified_diag
                .detail
                .clone()
                .or_else(|| Some(verified_diag.summary.clone()));
            guard.status.status_text = format!(
                "Descarga terminou, mas a verificação do modelo falhou: {}",
                verified_diag.summary
            );
        }
        emit(&guard.status);
    }
}

struct SimpleHttpResponse {
    status_code: u16,
    body_text: String,
}

fn extract_ollama_error(body: &str) -> Option<String> {
    serde_json::from_str::<serde_json::Value>(body)
        .ok()
        .and_then(|v| v.get("error").and_then(|e| e.as_str()).map(String::from))
}

async fn one_shot_http(
    endpoint: &LoopbackEndpoint,
    method: &str,
    path: &str,
    body: Option<&str>,
    connect_timeout: Duration,
    request_timeout: Duration,
) -> Result<SimpleHttpResponse, String> {
    let mut stream = tokio::time::timeout(
        connect_timeout,
        TcpStream::connect((endpoint.host.as_str(), endpoint.port)),
    )
    .await
    .map_err(|_| "Timeout ao ligar ao Ollama".to_string())?
    .map_err(|e| format!("Falha ao ligar ao Ollama: {e}"))?;

    http_exchange(&mut stream, endpoint, method, path, body, request_timeout).await
}

async fn http_exchange(
    stream: &mut TcpStream,
    endpoint: &LoopbackEndpoint,
    method: &str,
    path: &str,
    body: Option<&str>,
    request_timeout: Duration,
) -> Result<SimpleHttpResponse, String> {
    let req_str = match body {
        Some(b) => format!(
            "{method} {path} HTTP/1.1\r\nHost: {}:{}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{b}",
            endpoint.host,
            endpoint.port,
            b.len()
        ),
        None => format!(
            "{method} {path} HTTP/1.1\r\nHost: {}:{}\r\nConnection: close\r\n\r\n",
            endpoint.host,
            endpoint.port
        ),
    };

    tokio::time::timeout(request_timeout, async {
        stream
            .write_all(req_str.as_bytes())
            .await
            .map_err(|e| format!("Falha escrita HTTP: {e}"))?;
        let mut raw = Vec::with_capacity(8192);
        stream
            .read_to_end(&mut raw)
            .await
            .map_err(|e| format!("Falha leitura HTTP: {e}"))?;
        parse_http_response_bytes(&raw)
    })
    .await
    .map_err(|_| "Timeout HTTP ao aguardar resposta do Ollama".to_string())?
}

fn parse_http_headers(header_raw: &str) -> Result<(u16, HashMap<String, String>), String> {
    let mut lines = header_raw.split("\r\n");
    let status_line = lines.next().ok_or_else(|| "Resposta HTTP vazia".to_string())?;
    let status_code = status_line
        .split_whitespace()
        .nth(1)
        .and_then(|s| s.parse::<u16>().ok())
        .ok_or_else(|| format!("Linha HTTP inválida: `{status_line}`"))?;
    let mut headers = HashMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }
    Ok((status_code, headers))
}

fn parse_http_response_bytes(raw: &[u8]) -> Result<SimpleHttpResponse, String> {
    let Some(split_pos) = raw.windows(4).position(|w| w == b"\r\n\r\n") else {
        return Err("Cabeçalhos HTTP inválidos".to_string());
    };
    let header_raw = String::from_utf8_lossy(&raw[..split_pos]);
    let (status_code, headers) = parse_http_headers(&header_raw)?;
    let body_bytes = &raw[split_pos + 4..];

    let is_chunked = headers
        .get("transfer-encoding")
        .map(|v| v.to_ascii_lowercase().contains("chunked"))
        .unwrap_or(false);

    let decoded = if is_chunked {
        decode_chunked_body(body_bytes)?
    } else if let Some(len) = headers.get("content-length").and_then(|v| v.parse::<usize>().ok()) {
        body_bytes[..len.min(body_bytes.len())].to_vec()
    } else {
        body_bytes.to_vec()
    };

    Ok(SimpleHttpResponse {
        status_code,
        body_text: String::from_utf8_lossy(&decoded).into_owned(),
    })
}

fn decode_chunked_body(mut src: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    loop {
        let Some(crlf) = src.windows(2).position(|w| w == b"\r\n") else {
            break;
        };
        let size_hex = String::from_utf8_lossy(&src[..crlf]);
        let size_str = size_hex.split(';').next().unwrap_or("").trim();
        let chunk_len = usize::from_str_radix(size_str, 16)
            .map_err(|_| format!("Tamanho de chunk inválido: `{size_str}`"))?;
        src = &src[crlf + 2..];
        if chunk_len == 0 {
            break;
        }
        if src.len() < chunk_len {
            out.extend_from_slice(src);
            break;
        }
        out.extend_from_slice(&src[..chunk_len]);
        src = &src[chunk_len..];
        if src.starts_with(b"\r\n") {
            src = &src[2..];
        }
    }
    Ok(out)
}

enum PullStreamStop {
    Cancelled,
    Error(String),
}

async fn stream_pull_ndjson<F, Fut>(
    endpoint: &LoopbackEndpoint,
    body: &str,
    connect_timeout: Duration,
    cancel_rx: &mut watch::Receiver<bool>,
    mut on_line: F,
) -> Result<(), PullStreamStop>
where
    F: FnMut(serde_json::Value) -> Fut,
    Fut: std::future::Future<Output = Result<(), String>>,
{
    let stream = tokio::select! {
        _ = cancel_rx.changed() => return Err(PullStreamStop::Cancelled),
        res = tokio::time::timeout(connect_timeout, TcpStream::connect((endpoint.host.as_str(), endpoint.port))) => {
            match res {
                Ok(Ok(s)) => s,
                Ok(Err(e)) => return Err(PullStreamStop::Error(format!("Falha ao ligar ao Ollama: {e}"))),
                Err(_) => return Err(PullStreamStop::Error("Timeout ao ligar ao Ollama para pull.".to_string())),
            }
        }
    };

    let req = format!(
        "POST /api/pull HTTP/1.1\r\nHost: {}:{}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        endpoint.host,
        endpoint.port,
        body.len()
    );

    let (reader_half, mut writer_half) = stream.into_split();
    if let Err(e) = writer_half.write_all(req.as_bytes()).await {
        return Err(PullStreamStop::Error(format!("Erro ao enviar `/api/pull`: {e}")));
    }
    let mut reader = BufReader::new(reader_half);

    // Read HTTP headers
    let mut header_buf = String::new();
    loop {
        let mut line = String::new();
        let read_res = tokio::select! {
            _ = cancel_rx.changed() => return Err(PullStreamStop::Cancelled),
            r = reader.read_line(&mut line) => r,
        };
        let n = read_res.map_err(|e| PullStreamStop::Error(format!("Erro cabeçalho pull: {e}")))?;
        if n == 0 || line == "\r\n" || line == "\n" {
            break;
        }
        header_buf.push_str(&line);
    }

    let (status_code, headers) =
        parse_http_headers(&header_buf).map_err(PullStreamStop::Error)?;
    if status_code >= 400 {
        let mut err_body = String::new();
        let _ = tokio::time::timeout(Duration::from_secs(2), reader.read_to_string(&mut err_body)).await;
        let msg = extract_ollama_error(&err_body)
            .unwrap_or_else(|| format!("Ollama `/api/pull` respondeu HTTP {status_code}: {err_body}"));
        return Err(PullStreamStop::Error(msg));
    }

    let is_chunked = headers
        .get("transfer-encoding")
        .map(|v| v.to_ascii_lowercase().contains("chunked"))
        .unwrap_or(false);

    if is_chunked {
        let mut pending = String::new();
        loop {
            if *cancel_rx.borrow() {
                return Err(PullStreamStop::Cancelled);
            }
            let mut size_line = String::new();
            let n = tokio::select! {
                _ = cancel_rx.changed() => return Err(PullStreamStop::Cancelled),
                r = reader.read_line(&mut size_line) => r.map_err(|e| PullStreamStop::Error(e.to_string()))?,
            };
            if n == 0 {
                break;
            }
            let hex = size_line.trim().split(';').next().unwrap_or("");
            if hex.is_empty() {
                continue;
            }
            let chunk_len = usize::from_str_radix(hex, 16)
                .map_err(|_| PullStreamStop::Error(format!("Chunk hex inválido no `/api/pull`: `{hex}`")))?;
            if chunk_len == 0 {
                break;
            }
            let mut chunk = vec![0u8; chunk_len];
            tokio::select! {
                _ = cancel_rx.changed() => return Err(PullStreamStop::Cancelled),
                r = reader.read_exact(&mut chunk) => r.map_err(|e| PullStreamStop::Error(e.to_string()))?,
            };
            let mut crlf = [0u8; 2];
            let _ = reader.read_exact(&mut crlf).await;

            pending.push_str(&String::from_utf8_lossy(&chunk));
            while let Some(pos) = pending.find('\n') {
                let raw_line = pending[..pos].trim().to_string();
                pending.drain(..=pos);
                if raw_line.is_empty() {
                    continue;
                }
                if let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw_line) {
                    if let Err(err) = on_line(val).await {
                        if err == "cancelled" {
                            return Err(PullStreamStop::Cancelled);
                        }
                        return Err(PullStreamStop::Error(err));
                    }
                }
            }
        }
    } else {
        loop {
            if *cancel_rx.borrow() {
                return Err(PullStreamStop::Cancelled);
            }
            let mut line = String::new();
            let n = tokio::select! {
                _ = cancel_rx.changed() => return Err(PullStreamStop::Cancelled),
                r = reader.read_line(&mut line) => r.map_err(|e| PullStreamStop::Error(e.to_string()))?,
            };
            if n == 0 {
                break;
            }
            let trimmed = line.trim();
            if trimmed.is_empty() {
                continue;
            }
            if let Ok(val) = serde_json::from_str::<serde_json::Value>(trimmed) {
                if let Err(err) = on_line(val).await {
                    if err == "cancelled" {
                        return Err(PullStreamStop::Cancelled);
                    }
                    return Err(PullStreamStop::Error(err));
                }
            }
        }
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
    use tempfile::tempdir;
    use tokio::net::TcpListener;

    async fn spawn_mock_ollama<F, Fut>(handler: F) -> (String, tokio::task::JoinHandle<()>)
    where
        F: Fn(String, String, TcpStream) -> Fut + Send + Sync + 'static,
        Fut: std::future::Future<Output = ()> + Send,
    {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let handler = Arc::new(handler);
        let handle = tokio::spawn(async move {
            loop {
                let Ok((mut stream, _)) = listener.accept().await else {
                    break;
                };
                let h = Arc::clone(&handler);
                tokio::spawn(async move {
                    let mut buf = vec![0u8; 8192];
                    let n = match stream.read(&mut buf).await {
                        Ok(n) if n > 0 => n,
                        _ => return,
                    };
                    let raw = String::from_utf8_lossy(&buf[..n]);
                    let (hdrs, body) = raw.split_once("\r\n\r\n").unwrap_or((&raw, ""));
                    let first = hdrs.lines().next().unwrap_or("");
                    let mut parts = first.split_whitespace();
                    let method = parts.next().unwrap_or("GET").to_string();
                    let path = parts.next().unwrap_or("/").to_string();
                    h(method, format!("{path}::{body}"), stream).await;
                });
            }
        });
        (format!("http://127.0.0.1:{}", addr.port()), handle)
    }

    fn write_http_json(code: u16, json_val: serde_json::Value) -> Vec<u8> {
        let body = json_val.to_string();
        format!(
            "HTTP/1.1 {code} OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        )
        .into_bytes()
    }

    #[tokio::test]
    async fn diagnoses_all_seven_ollama_states_accurately() {
        let dir = tempdir().unwrap();

        // Find guaranteed closed loopback port
        let tmp_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let closed_port = tmp_listener.local_addr().unwrap().port();
        drop(tmp_listener);

        // State 3: NotInstalled (no binary, closed port)
        let mgr_not_installed = OllamaManager::new(OllamaManagerConfig {
            base_url: format!("http://127.0.0.1:{closed_port}"),
            target_model: "qwen3.5:9b".into(),
            logs_dir: dir.path().join("logs"),
            explicit_binary: None,
            skip_system_binary_discovery: true,
            connect_timeout: Duration::from_millis(2500),
            request_timeout: Duration::from_millis(1000),
        });
        let s_not_inst = mgr_not_installed.diagnose(false).await;
        assert_eq!(s_not_inst.state, OllamaDiagnosticState::NotInstalled);

        // State 2: InstalledNotRunning (binary exists on disk, closed port)
        let fake_bin = dir.path().join("ollama.exe");
        std::fs::write(&fake_bin, b"stub").unwrap();
        let mgr_stopped = OllamaManager::new(OllamaManagerConfig {
            base_url: format!("http://127.0.0.1:{closed_port}"),
            target_model: "qwen3.5:9b".into(),
            logs_dir: dir.path().join("logs"),
            explicit_binary: Some(fake_bin.clone()),
            skip_system_binary_discovery: true,
            connect_timeout: Duration::from_millis(2500),
            request_timeout: Duration::from_millis(1000),
        });
        assert_eq!(mgr_stopped.diagnose(false).await.state, OllamaDiagnosticState::InstalledNotRunning);

        // State 6: ServiceUnresponsive (500 from /api/tags)
        let (unresp_url, h_unresp) = spawn_mock_ollama(|_, _, mut s| async move {
            let _ = s.write_all(&write_http_json(503, serde_json::json!({"error": "down"}))).await;
        })
        .await;
        let mgr_unresp = OllamaManager::new(OllamaManagerConfig {
            base_url: unresp_url,
            target_model: "qwen3.5:9b".into(),
            logs_dir: dir.path().join("logs"),
            explicit_binary: Some(fake_bin.clone()),
            skip_system_binary_discovery: true,
            connect_timeout: Duration::from_millis(500),
            request_timeout: Duration::from_millis(1000),
        });
        assert_eq!(mgr_unresp.diagnose(false).await.state, OllamaDiagnosticState::ServiceUnresponsive);
        h_unresp.abort();

        // State 4: ModelMissing
        let (miss_url, h_miss) = spawn_mock_ollama(|_, _, mut s| async move {
            let _ = s
                .write_all(&write_http_json(
                    200,
                    serde_json::json!({"models": [{"name": "llama3:8b", "size": 100}]}),
                ))
                .await;
        })
        .await;
        let mgr_miss = OllamaManager::new(OllamaManagerConfig {
            base_url: miss_url,
            target_model: "qwen3.5:9b".into(),
            logs_dir: dir.path().join("logs"),
            explicit_binary: Some(fake_bin.clone()),
            skip_system_binary_discovery: true,
            connect_timeout: Duration::from_millis(500),
            request_timeout: Duration::from_millis(1000),
        });
        assert_eq!(mgr_miss.diagnose(false).await.state, OllamaDiagnosticState::ModelMissing);
        h_miss.abort();

        // State 5: ModelUnavailable (present in /api/tags, /api/show fails)
        let (unavail_url, h_unavail) = spawn_mock_ollama(|_, req, mut s| async move {
            let resp = if req.starts_with("/api/tags") {
                write_http_json(
                    200,
                    serde_json::json!({"models": [{"name": "qwen3.5:9b", "size": 6594474711u64}]}),
                )
            } else {
                write_http_json(404, serde_json::json!({"error": "corrupt manifest"}))
            };
            let _ = s.write_all(&resp).await;
        })
        .await;
        let mgr_unavail = OllamaManager::new(OllamaManagerConfig {
            base_url: unavail_url,
            target_model: "qwen3.5:9b".into(),
            logs_dir: dir.path().join("logs"),
            explicit_binary: Some(fake_bin.clone()),
            skip_system_binary_discovery: true,
            connect_timeout: Duration::from_millis(500),
            request_timeout: Duration::from_millis(1000),
        });
        assert_eq!(mgr_unavail.diagnose(false).await.state, OllamaDiagnosticState::ModelUnavailable);
        h_unavail.abort();

        // State 1 & State 7: InstalledAndReady -> force_verify_load failure -> ModelLoadFailed
        let fail_load = Arc::new(AtomicBool::new(false));
        let fl_clone = Arc::clone(&fail_load);
        let (ok_url, h_ok) = spawn_mock_ollama(move |_, req, mut s| {
            let fl = Arc::clone(&fl_clone);
            async move {
                let resp = if req.starts_with("/api/tags") {
                    write_http_json(
                        200,
                        serde_json::json!({"models": [{"name": "qwen3.5:9b", "size": 6594474711u64}]}),
                    )
                } else if req.starts_with("/api/show") {
                    write_http_json(200, serde_json::json!({"modelfile": "FROM qwen3.5"}))
                } else if req.starts_with("/api/ps") {
                    write_http_json(200, serde_json::json!({"models": [{"name": "qwen3.5:9b"}]}))
                } else if req.starts_with("/api/generate") {
                    if fl.load(Ordering::SeqCst) {
                        write_http_json(500, serde_json::json!({"error": "CUDA out of memory"}))
                    } else {
                        write_http_json(200, serde_json::json!({"done": true}))
                    }
                } else {
                    write_http_json(404, serde_json::json!({}))
                };
                let _ = s.write_all(&resp).await;
            }
        })
        .await;
        let mgr_ok = OllamaManager::new(OllamaManagerConfig {
            base_url: ok_url,
            target_model: "qwen3.5:9b".into(),
            logs_dir: dir.path().join("logs"),
            explicit_binary: Some(fake_bin),
            skip_system_binary_discovery: true,
            connect_timeout: Duration::from_millis(500),
            request_timeout: Duration::from_millis(1000),
        });
        let s_ready = mgr_ok.diagnose(true).await;
        assert_eq!(s_ready.state, OllamaDiagnosticState::InstalledAndReady);
        assert!(s_ready.model_loaded);

        fail_load.store(true, Ordering::SeqCst);
        let s_load_fail = mgr_ok.diagnose(true).await;
        assert_eq!(s_load_fail.state, OllamaDiagnosticState::ModelLoadFailed);
        assert!(s_load_fail.detail.unwrap_or_default().contains("CUDA out of memory"));
        h_ok.abort();
    }

    #[tokio::test]
    async fn pull_streams_chunked_progress_cancels_resumes_verifies_and_prevents_duplicates() {
        let dir = tempdir().unwrap();
        let fake_bin = dir.path().join("ollama.exe");
        std::fs::write(&fake_bin, b"stub").unwrap();

        let installed = Arc::new(AtomicBool::new(false));
        let pull_calls = Arc::new(AtomicUsize::new(0));
        let inst_c = Arc::clone(&installed);
        let pulls_c = Arc::clone(&pull_calls);

        let (url, handle) = spawn_mock_ollama(move |_, req, mut s| {
            let inst = Arc::clone(&inst_c);
            let pulls = Arc::clone(&pulls_c);
            async move {
                if req.starts_with("/api/tags") {
                    let models = if inst.load(Ordering::SeqCst) {
                        vec![serde_json::json!({"name": "qwen3.5:9b", "size": 6594474711u64})]
                    } else {
                        vec![]
                    };
                    let _ = s.write_all(&write_http_json(200, serde_json::json!({"models": models}))).await;
                } else if req.starts_with("/api/show") {
                    let _ = s
                        .write_all(&write_http_json(200, serde_json::json!({"modelfile": "FROM qwen3.5"})))
                        .await;
                } else if req.starts_with("/api/ps") || req.starts_with("/api/generate") {
                    let _ = s.write_all(&write_http_json(200, serde_json::json!({"models": [], "done": true}))).await;
                } else if req.starts_with("/api/pull") {
                    let n = pulls.fetch_add(1, Ordering::SeqCst);
                    let hdr = b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n";
                    let _ = s.write_all(hdr).await;

                    let c1 = b"{\"status\":\"pulling abc\",\"digest\":\"sha256:abc\",\"total\":1000,\"completed\":300}\n";
                    let frame1 = format!("{:x}\r\n{}\r\n", c1.len(), std::str::from_utf8(c1).unwrap());
                    let _ = s.write_all(frame1.as_bytes()).await;

                    if n == 0 {
                        // Keep slow stream open on first pull so test cancels deterministically
                        tokio::time::sleep(Duration::from_secs(3)).await;
                    } else {
                        let c2 = b"{\"status\":\"pulling abc\",\"digest\":\"sha256:abc\",\"total\":1000,\"completed\":1000}\n";
                        let frame2 = format!("{:x}\r\n{}\r\n", c2.len(), std::str::from_utf8(c2).unwrap());
                        let _ = s.write_all(frame2.as_bytes()).await;
                        inst.store(true, Ordering::SeqCst);
                        let c3 = b"{\"status\":\"success\"}\n";
                        let frame3 = format!("{:x}\r\n{}\r\n0\r\n\r\n", c3.len(), std::str::from_utf8(c3).unwrap());
                        let _ = s.write_all(frame3.as_bytes()).await;
                    }
                }
            }
        })
        .await;

        let mgr = Arc::new(OllamaManager::new(OllamaManagerConfig {
            base_url: url,
            target_model: "qwen3.5:9b".into(),
            logs_dir: dir.path().join("logs"),
            explicit_binary: Some(fake_bin),
            skip_system_binary_discovery: true,
            connect_timeout: Duration::from_millis(500),
            request_timeout: Duration::from_millis(1500),
        }));

        // 1. Start pull + prevent duplicate simultaneous pull
        let st1 = mgr.start_model_pull(None).await.unwrap();
        assert!(st1.active);
        let st_dup = mgr.start_model_pull(None).await.unwrap();
        assert!(st_dup.active);
        tokio::time::sleep(Duration::from_millis(120)).await;
        assert_eq!(pull_calls.load(Ordering::SeqCst), 1);

        // 2. Cancel pull
        let st_cancel = mgr.cancel_model_pull().await;
        assert_eq!(st_cancel.phase, OllamaPullPhase::Cancelled);
        assert!(!st_cancel.active);

        // 3. Resume pull and verify post-pull availability check
        let _ = mgr.start_model_pull(None).await.unwrap();
        let mut final_st = mgr.pull_status().await;
        for _ in 0..40 {
            final_st = mgr.pull_status().await;
            if !final_st.active && final_st.phase != OllamaPullPhase::Idle {
                break;
            }
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        assert_eq!(final_st.phase, OllamaPullPhase::Completed);
        assert!(final_st.verified_ready);
        assert_eq!(pull_calls.load(Ordering::SeqCst), 2);

        // 4. Starting pull again when already installed must NOT re-download
        let st_already = mgr.start_model_pull(None).await.unwrap();
        assert_eq!(st_already.phase, OllamaPullPhase::Completed);
        assert!(st_already.verified_ready);
        assert_eq!(pull_calls.load(Ordering::SeqCst), 2);

        handle.abort();
    }
}
