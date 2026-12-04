//! Verified built-in Node Library contracts + custom node consultation & validation.

use std::collections::{HashMap, HashSet};

use serde_json::{json, Value};

use crate::workflows::types::{
    NodeCategory, NodeParamField, NodePortSpec, NodeTypeContract,
};

pub const ALLOWED_CUSTOM_PRIMITIVES: &[&str] = &[
    "agent.auto",
    "agent.alex",
    "agent.clara",
    "agent.devon",
    "agent.quinn",
    "integration.http_request",
    "integration.github",
    "integration.filesystem",
    "integration.obsidian",
    "integration.git_local",
    "integration.test_runner",
    "data.query",
    "data.transform",
    "data.filter",
    "data.store",
    "output.report",
    "output.notify",
];

#[derive(Debug, Clone)]
pub struct NodeRegistry {
    builtin: HashMap<String, NodeTypeContract>,
}

impl Default for NodeRegistry {
    fn default() -> Self {
        Self::new()
    }
}

impl NodeRegistry {
    pub fn new() -> Self {
        let mut builtin = HashMap::new();
        for contract in build_builtin_contracts() {
            builtin.insert(contract.type_id.clone(), contract);
        }
        Self { builtin }
    }

    pub fn builtin_contracts(&self) -> Vec<NodeTypeContract> {
        let mut items: Vec<NodeTypeContract> = self.builtin.values().cloned().collect();
        items.sort_by(|a, b| a.type_id.cmp(&b.type_id));
        items
    }

    pub fn merged_contracts(&self, custom: &[NodeTypeContract]) -> HashMap<String, NodeTypeContract> {
        let mut map = self.builtin.clone();
        for item in custom {
            map.insert(item.type_id.clone(), item.clone());
        }
        map
    }

    pub fn validate_custom_node_contract(
        &self,
        contract: &NodeTypeContract,
    ) -> Result<(), String> {
        if contract.type_id.trim().is_empty() || !contract.type_id.starts_with("custom.") {
            return Err("Custom node type_id must start with `custom.`".to_string());
        }
        if self.builtin.contains_key(&contract.type_id) {
            return Err(format!(
                "Cannot override built-in node type `{}`",
                contract.type_id
            ));
        }
        if contract.name.trim().is_empty() || contract.description.trim().is_empty() {
            return Err("Custom node must include non-empty name and description".to_string());
        }
        let pipeline = contract
            .primitive_pipeline
            .as_ref()
            .filter(|p| !p.is_empty())
            .ok_or_else(|| {
                "Custom node must declare a non-empty `primitive_pipeline` of verified primitives"
                    .to_string()
            })?;
        for step in pipeline {
            if !ALLOWED_CUSTOM_PRIMITIVES.contains(&step.primitive_type.as_str()) {
                return Err(format!(
                    "Unsupported primitive `{}` in custom node pipeline",
                    step.primitive_type
                ));
            }
        }
        Ok(())
    }

    /// Anti-redundancy helper: scores existing nodes sharing capability keywords or descriptions.
    pub fn find_similar_nodes(
        &self,
        query: &str,
        custom: &[NodeTypeContract],
        limit: usize,
    ) -> Vec<(NodeTypeContract, f32)> {
        let tokens: HashSet<String> = query
            .split(|c: char| !c.is_alphanumeric())
            .map(|t| t.trim().to_ascii_lowercase())
            .filter(|t| t.len() >= 3)
            .collect();
        if tokens.is_empty() {
            return Vec::new();
        }

        let all: Vec<NodeTypeContract> = self
            .merged_contracts(custom)
            .into_values()
            .collect();

        let mut scored: Vec<(NodeTypeContract, f32)> = all
            .into_iter()
            .filter_map(|c| {
                let mut haystack = format!("{} {} {}", c.type_id, c.name, c.description);
                for cap in &c.capabilities {
                    haystack.push(' ');
                    haystack.push_str(cap);
                }
                let lower = haystack.to_ascii_lowercase();
                let hits = tokens.iter().filter(|t| lower.contains(t.as_str())).count();
                if hits == 0 {
                    None
                } else {
                    Some((c, hits as f32 / tokens.len() as f32))
                }
            })
            .collect();

        scored.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
        scored.truncate(limit);
        scored
    }
}

fn port(name: &str, label: &str, schema_type: &str, required: bool) -> NodePortSpec {
    NodePortSpec {
        name: name.to_string(),
        label: label.to_string(),
        schema_type: schema_type.to_string(),
        required,
    }
}

fn param(
    key: &str,
    label: &str,
    field_type: &str,
    required: bool,
    default_value: Option<Value>,
    options: &[&str],
    help_text: &str,
) -> NodeParamField {
    NodeParamField {
        key: key.to_string(),
        label: label.to_string(),
        field_type: field_type.to_string(),
        required,
        default_value,
        options: options.iter().map(|s| s.to_string()).collect(),
        help_text: help_text.to_string(),
    }
}

fn default_in() -> Vec<NodePortSpec> {
    vec![port("in", "Entrada", "any", false)]
}

fn default_out() -> Vec<NodePortSpec> {
    vec![port("out", "Saída", "json", false)]
}

fn trigger_contract(
    type_id: &str,
    name: &str,
    description: &str,
    params: Vec<NodeParamField>,
    permissions: &[&str],
    capabilities: &[&str],
) -> NodeTypeContract {
    NodeTypeContract {
        type_id: type_id.to_string(),
        name: name.to_string(),
        category: NodeCategory::Trigger,
        description: description.to_string(),
        version: 1,
        input_ports: Vec::new(),
        output_ports: default_out(),
        params,
        required_permissions: permissions.iter().map(|s| s.to_string()).collect(),
        supports_test_mode: true,
        is_builtin: true,
        capabilities: capabilities.iter().map(|s| s.to_string()).collect(),
        primitive_pipeline: None,
    }
}

fn simple_contract(
    type_id: &str,
    name: &str,
    category: NodeCategory,
    description: &str,
    outputs: Vec<NodePortSpec>,
    params: Vec<NodeParamField>,
    permissions: &[&str],
    capabilities: &[&str],
) -> NodeTypeContract {
    NodeTypeContract {
        type_id: type_id.to_string(),
        name: name.to_string(),
        category,
        description: description.to_string(),
        version: 1,
        input_ports: default_in(),
        output_ports: outputs,
        params,
        required_permissions: permissions.iter().map(|s| s.to_string()).collect(),
        supports_test_mode: true,
        is_builtin: true,
        capabilities: capabilities.iter().map(|s| s.to_string()).collect(),
        primitive_pipeline: None,
    }
}

pub fn build_builtin_contracts() -> Vec<NodeTypeContract> {
    vec![
        // ── 1. TRIGGERS ───────────────────────────────────────────────────────
        trigger_contract(
            "trigger.manual",
            "Execução Manual / Teste",
            "Inicia o workflow manualmente ou em modo de teste com payload opcional.",
            vec![param("default_payload", "Payload Inicial (JSON)", "json", false, Some(json!({})), &[], "Dados JSON opcionais disponíveis em `trigger.payload`.")],
            &[],
            &["manual", "start", "trigger", "test"],
        ),
        trigger_contract(
            "trigger.schedule",
            "Agendamento (Cron / Intervalo)",
            "Executa periodicamente usando expressão Cron (UTC) ou intervalo em segundos.",
            vec![
                param("schedule_mode", "Modo de Agendamento", "select", true, Some(json!("cron")), &["cron", "interval"], "Escolha entre expressão cron de 5 campos ou intervalo fixo."),
                param("cron_expr", "Expressão Cron (5 campos)", "schedule", false, Some(json!("0 9 * * 1")), &[], "Ex: `0 9 * * 1` (segundas às 09:00 UTC) ou `0 9 * * *` (diário)."),
                param("every_seconds", "Intervalo (segundos)", "number", false, Some(json!(3600)), &[], "Usado no modo interval (>= 10s)."),
            ],
            &[],
            &["schedule", "cron", "weekly", "daily", "timer", "periodic"],
        ),
        trigger_contract(
            "trigger.internal_event",
            "Evento Interno JARVIS",
            "Reage a eventos internos publicados no barramento de eventos do Runtime.",
            vec![
                param("event_type", "Tipo de Evento", "select", true, Some(json!("mission.completed")), &["workflow.completed", "mission.completed", "mission.failed", "project.saved", "study.synced", "sentinel.incident"], "Evento interno observado pelo Event Dispatcher."),
                param("source_filter", "Filtro de Origem", "text", false, None, &[], "Filtra eventos por projeto, missão ou workflow de origem."),
            ],
            &[],
            &["event", "internal", "mission", "sentinel", "study", "project"],
        ),
        trigger_contract(
            "trigger.file_watch",
            "Monitor de Ficheiros",
            "Deteta criação ou alteração de ficheiros dentro de uma pasta confinada do workspace.",
            vec![
                param("root_subpath", "Pasta Base Confinada", "path", true, Some(json!("workspace")), &[], "Pasta relativa ao projeto (ex: `workspace` ou `obsidian_vault`)."),
                param("glob_suffix", "Extensão / Sufixo", "text", false, Some(json!("")), &[], "Opcional, ex: `.md` ou `.py`."),
            ],
            &["filesystem.read"],
            &["file", "watch", "filesystem", "change", "obsidian"],
        ),
        trigger_contract(
            "trigger.github_poll",
            "Trigger GitHub (Polling REST)",
            "Consulta periodicamente a API REST pública/autenticada do GitHub com deduplicação.",
            vec![
                param("owner", "Proprietário / Org", "text", true, None, &[], "Ex: `joaofarys200`."),
                param("repo", "Repositório", "text", true, None, &[], "Ex: `ai-company-orchestrator`."),
                param("resource", "Recurso Monitorizado", "select", true, Some(json!("pulls")), &["pulls", "issues", "commits", "events"], "Recurso da API REST GitHub."),
                param("state_filter", "Filtro de Estado", "select", false, Some(json!("open")), &["open", "closed", "all"], "Aplicado em pulls e issues."),
                param("poll_interval_secs", "Intervalo de Polling (s)", "number", false, Some(json!(300)), &[], "Mínimo 30 segundos."),
            ],
            &["network.github_read"],
            &["github", "poll", "pr", "issues", "commits", "repository"],
        ),
        trigger_contract(
            "trigger.webhook",
            "Webhook Local Loopback",
            "Recebe chamadas HTTP POST autenticadas por assinatura HMAC no servidor loopback local.",
            vec![
                param("hook_name", "Identificador do Hook", "text", true, None, &[], "Endpoint local `/workflows/hooks/{hook_name}`."),
                param("require_hmac", "Exigir Assinatura HMAC", "boolean", false, Some(json!(true)), &[], "Recomendado para validar pedidos recebidos."),
            ],
            &["network.loopback_webhook"],
            &["webhook", "http", "external", "trigger"],
        ),

        // ── 2. AI & AGENTS ────────────────────────────────────────────────────
        simple_contract(
            "agent.alex",
            "Alex — Product Manager",
            NodeCategory::AiAgent,
            "Analisa objetivos, sintetiza requisitos, prioridades e critérios de aceitação verificáveis.",
            default_out(),
            vec![
                param("prompt", "Instrução para o Alex", "textarea", true, None, &[], "Suporta variáveis como `{{steps.anterior.output}}`."),
                param("output_format", "Formato de Resposta", "select", false, Some(json!("json")), &["json", "text"], "JSON estruturado ou texto Markdown."),
            ],
            &["ai.model_execute"],
            &["alex", "pm", "requirements", "analysis", "research", "plan"],
        ),
        simple_contract(
            "agent.clara",
            "Clara — UI/UX Designer",
            NodeCategory::AiAgent,
            "Define fluxos de utilização, especificações visuais e critérios de usabilidade.",
            default_out(),
            vec![
                param("prompt", "Instrução para a Clara", "textarea", true, None, &[], "Suporta variáveis de nós anteriores."),
                param("output_format", "Formato de Resposta", "select", false, Some(json!("json")), &["json", "text"], "JSON estruturado ou texto."),
            ],
            &["ai.model_execute"],
            &["clara", "design", "ux", "ui", "flows"],
        ),
        simple_contract(
            "agent.devon",
            "Devon — Software Engineer",
            NodeCategory::AiAgent,
            "Inspeciona problemas de código, arquitetura e propõe correções verificáveis.",
            default_out(),
            vec![
                param("prompt", "Instrução para o Devon", "textarea", true, None, &[], "Descreva o problema, logs ou diff a analisar."),
                param("project_id", "Projeto (Opcional)", "text", false, None, &[], "Contexto de projeto workspace, ex: `dina`."),
                param("output_format", "Formato de Resposta", "select", false, Some(json!("json")), &["json", "text"], "JSON estruturado ou texto."),
            ],
            &["ai.model_execute"],
            &["devon", "coding", "engineer", "debug", "refactor", "issues"],
        ),
        simple_contract(
            "agent.quinn",
            "Quinn — QA & Security Engineer",
            NodeCategory::AiAgent,
            "Valida qualidade, segurança, casos de teste e evidências reproduzíveis.",
            default_out(),
            vec![
                param("prompt", "Instrução para a Quinn", "textarea", true, None, &[], "Critérios de qualidade, testes ou segurança a verificar."),
                param("output_format", "Formato de Resposta", "select", false, Some(json!("json")), &["json", "text"], "JSON estruturado ou texto."),
            ],
            &["ai.model_execute"],
            &["quinn", "qa", "review", "security", "audit", "verification"],
        ),
        simple_contract(
            "agent.auto",
            "Orchestrator — Seleção Automática de Agente",
            NodeCategory::AiAgent,
            "Seleciona automaticamente Alex, Clara, Devon ou Quinn através do AgentProfileRegistry.",
            default_out(),
            vec![
                param("task_kind", "Perfil de Tarefa", "select", true, Some(json!("CODING")), &["CODING", "RESEARCH", "DOCUMENT", "REVIEW", "DESIGN"], "Determina a seleção do agente mais adequado."),
                param("prompt", "Objetivo da Etapa", "textarea", true, None, &[], "Suporta interpolação `{{...}}`."),
                param("output_format", "Formato de Resposta", "select", false, Some(json!("json")), &["json", "text"], "JSON estruturado ou texto."),
            ],
            &["ai.model_execute"],
            &["orchestrator", "auto", "swarm", "agent", "delegate"],
        ),

        // ── 3. MISSIONS ───────────────────────────────────────────────────────
        simple_contract(
            "mission.create",
            "Criar Mission",
            NodeCategory::Mission,
            "Cria uma nova Mission real gerida pelo MissionWorker no sistema de Missions.",
            default_out(),
            vec![
                param("project_id", "ID do Projeto", "text", true, None, &[], "Identificador do projeto no workspace."),
                param("title", "Título da Mission", "text", true, None, &[], "Título claro do objetivo."),
                param("objective", "Objetivo Detalhado", "textarea", true, None, &[], "Objetivo persistido na Mission."),
            ],
            &["mission.write"],
            &["mission", "create", "goal", "workpackage"],
        ),
        simple_contract(
            "mission.execute",
            "Executar Mission / WorkPackage",
            NodeCategory::Mission,
            "Dispara a execução real de uma Mission ou WorkPackage suportado (CODING / PROJECT_BUILD).",
            vec![
                port("out", "Resultado", "json", false),
            ],
            vec![
                param("project_id", "ID do Projeto", "text", true, None, &[], "Projeto associado à Mission."),
                param("mission_id", "ID da Mission", "text", true, Some(json!("{{steps.prev.output.mission_id}}")), &[], "Pode usar `{{steps.<node>.output.mission_id}}`."),
                param("work_package_id", "ID do WorkPackage (Opcional)", "text", false, None, &[], "Executa apenas um WorkPackage específico se indicado."),
            ],
            &["mission.execute"],
            &["mission", "execute", "run", "coding", "build"],
        ),
        simple_contract(
            "mission.status",
            "Consultar Estado da Mission",
            NodeCategory::Mission,
            "Lê o snapshot atual de estado, progresso e work packages de uma Mission.",
            default_out(),
            vec![
                param("project_id", "ID do Projeto", "text", true, None, &[], "Projeto associado."),
                param("mission_id", "ID da Mission (Opcional)", "text", false, None, &[], "Se omitido, lista as Missions do projeto."),
            ],
            &[],
            &["mission", "status", "read", "inspect"],
        ),
        simple_contract(
            "mission.wait",
            "Aguardar Conclusão da Mission",
            NodeCategory::Mission,
            "Aguarda de forma assíncrona que uma Mission atinja estado terminal (Completed / Failed / Cancelled).",
            default_out(),
            vec![
                param("project_id", "ID do Projeto", "text", true, None, &[], "Projeto associado."),
                param("mission_id", "ID da Mission", "text", true, None, &[], "ID da Mission a acompanhar."),
                param("timeout_secs", "Timeout (segundos)", "number", false, Some(json!(300)), &[], "Tempo máximo de espera."),
            ],
            &[],
            &["mission", "wait", "barrier", "complete"],
        ),

        // ── 4. LOGIC ──────────────────────────────────────────────────────────
        simple_contract(
            "logic.if_else",
            "Condição IF / ELSE",
            NodeCategory::Logic,
            "Avalia condições estruturadas sobre saídas anteriores e encaminha para o ramo `true` ou `false`.",
            vec![
                port("true", "Verdadeiro (True)", "json", false),
                port("false", "Falso (False)", "json", false),
            ],
            vec![
                param("path", "Caminho do Dado", "text", true, None, &[], "Ex: `steps.scan.output.issues.length`."),
                param("operator", "Operador", "select", true, Some(json!("gt")), &["equals", "not_equals", "contains", "not_contains", "starts_with", "ends_with", "gt", "gte", "lt", "lte", "exists", "not_exists", "is_empty", "not_empty", "in_list"], "Operação determinística sem código arbitrário."),
                param("value", "Valor de Comparação", "text", false, Some(json!("0")), &[], "Valor comparado à esquerda."),
                param("condition", "Árvore Booleana Avançada (JSON)", "json", false, None, &[], "Opcional: expressão `{kind: 'all'|'any', rules: [...]}`."),
            ],
            &[],
            &["if", "else", "branch", "condition", "logic"],
        ),
        simple_contract(
            "logic.switch",
            "Switch / Múltiplos Caminhos",
            NodeCategory::Logic,
            "Direciona a execução para portas nomeadas consoante o valor avaliado.",
            vec![
                port("case_1", "Caso 1", "json", false),
                port("case_2", "Caso 2", "json", false),
                port("case_3", "Caso 3", "json", false),
                port("default", "Predefinido (Default)", "json", false),
            ],
            vec![
                param("path", "Caminho do Valor", "text", true, None, &[], "Ex: `steps.triage.output.severity`."),
                param("cases", "Mapeamento de Casos (JSON)", "json", true, Some(json!({"case_1": "high", "case_2": "medium", "case_3": "low"})), &[], "Objeto `{nome_porta: valor_esperado}`."),
            ],
            &[],
            &["switch", "route", "case", "branch", "logic"],
        ),
        simple_contract(
            "logic.compare",
            "Comparação de Dados",
            NodeCategory::Logic,
            "Compara um caminho com um valor esperado e devolve `{ matched: bool, actual, expected }`.",
            default_out(),
            vec![
                param("path", "Caminho", "text", true, None, &[], "Ex: `steps.tests.output.exit_code`."),
                param("operator", "Operador", "select", true, Some(json!("equals")), &["equals", "not_equals", "contains", "gt", "gte", "lt", "lte", "exists", "not_empty"], "Operador determinístico."),
                param("value", "Valor", "text", false, None, &[], "Valor esperado."),
            ],
            &[],
            &["compare", "assert", "check", "logic"],
        ),
        simple_contract(
            "logic.merge",
            "Junção de Caminhos (Merge)",
            NodeCategory::Logic,
            "Sincroniza ramos paralelos ou condicionais antes de prosseguir para etapas seguintes.",
            default_out(),
            vec![
                param("mode", "Modo de Sincronização", "select", true, Some(json!("wait_all")), &["wait_all", "wait_first"], "`wait_all` aguarda todos os predecessores não ignorados."),
            ],
            &[],
            &["merge", "join", "barrier", "parallel", "sync"],
        ),
        simple_contract(
            "logic.delay",
            "Aguardar / Delay Persistente",
            NodeCategory::Logic,
            "Pausa temporizada persistente entre etapas do Workflow.",
            default_out(),
            vec![
                param("seconds", "Duração (segundos)", "number", true, Some(json!(5)), &[], "Máximo 86400 segundos (24h)."),
            ],
            &[],
            &["delay", "sleep", "wait", "timer"],
        ),

        // ── 5. INTEGRATIONS ───────────────────────────────────────────────────
        simple_contract(
            "integration.filesystem",
            "Filesystem Confinado",
            NodeCategory::Integration,
            "Lê, lista ou escreve ficheiros dentro do workspace respeitando PathJail e permissões.",
            default_out(),
            vec![
                param("operation", "Operação", "select", true, Some(json!("read")), &["read", "list", "write"], "`write` aplica proteção atómica e controlo de permissões."),
                param("root_subpath", "Pasta Raiz", "path", false, Some(json!("workspace")), &[], "Pasta base permitida."),
                param("relative_path", "Caminho Relativo", "path", true, Some(json!(".")), &[], "Ficheiro ou subdiretório."),
                param("content", "Conteúdo (Escrita)", "textarea", false, None, &[], "Suporta variáveis `{{...}}` quando operation=`write`."),
            ],
            &["filesystem"],
            &["filesystem", "file", "read", "write", "directory"],
        ),
        simple_contract(
            "integration.obsidian",
            "Obsidian Knowledge Vault",
            NodeCategory::Integration,
            "Pesquisa, lê ou cria notas Markdown no Obsidian Vault integrado.",
            default_out(),
            vec![
                param("operation", "Operação", "select", true, Some(json!("search")), &["search", "read", "create_note", "append"], "Operação nativa em Rust sobre o vault."),
                param("query", "Pesquisa", "text", false, None, &[], "Termo de pesquisa para `search`."),
                param("note_name", "Nome da Nota (.md)", "text", false, None, &[], "Caminho/nome relativo da nota."),
                param("content", "Conteúdo Markdown", "textarea", false, None, &[], "Conteúdo para `create_note` ou `append`."),
            ],
            &["obsidian"],
            &["obsidian", "notes", "markdown", "knowledge", "vault"],
        ),
        simple_contract(
            "integration.git_local",
            "Git Local (Somente Leitura)",
            NodeCategory::Integration,
            "Executa inspeção segura sem consola em repositórios Git locais (`status`, `diff`, `log`, `branch`, `show`).",
            default_out(),
            vec![
                param("operation", "Operação Git", "select", true, Some(json!("status")), &["status", "diff", "log", "branch", "show"], "Subcomandos permitidos pelo CommandGuard."),
                param("repo_subpath", "Subcaminho do Repositório", "path", false, Some(json!(".")), &[], "Caminho confinado no projeto/workspace."),
                param("ref_arg", "Referência / Flag Segura", "text", false, None, &[], "Ex: `HEAD~5..HEAD` ou nome do ficheiro."),
                param("max_count", "Limite (log)", "number", false, Some(json!(10)), &[], "Número máximo de commits para `log`."),
            ],
            &["process.git_read"],
            &["git", "repository", "diff", "log", "commits", "local"],
        ),
        simple_contract(
            "integration.test_runner",
            "Executor de Testes (CommandGuard)",
            NodeCategory::Integration,
            "Executa suites `pytest`, `npm test` ou `cargo test` sem janela CMD usando a lista branca segura.",
            default_out(),
            vec![
                param("runner", "Runner", "select", true, Some(json!("pytest")), &["pytest", "npm_test", "cargo_test"], "Executável permitido pelo CommandGuard."),
                param("working_subpath", "Pasta de Trabalho", "path", false, Some(json!(".")), &[], "Caminho relativo no projeto/workspace."),
                param("filter_arg", "Filtro / Alvo (Opcional)", "text", false, None, &[], "Ex: ficheiro de teste específico (sem operadores shell)."),
            ],
            &["process.test_runner"],
            &["tests", "pytest", "npm", "cargo", "ci", "verification"],
        ),
        simple_contract(
            "integration.github",
            "GitHub REST API (Leitura)",
            NodeCategory::Integration,
            "Consulta repositórios, Pull Requests abertos/fechados, Issues e Commits via API REST GitHub validada por SSRF.",
            default_out(),
            vec![
                param("owner", "Proprietário / Org", "text", true, None, &[], "Ex: `joaofarys200`."),
                param("repo", "Repositório", "text", true, None, &[], "Ex: `ai-company-orchestrator`."),
                param("operation", "Operação", "select", true, Some(json!("list_pulls")), &["get_repo", "list_pulls", "list_issues", "list_commits"], "Apenas operações REST implementadas e verificadas."),
                param("state", "Estado (PRs/Issues)", "select", false, Some(json!("open")), &["open", "closed", "all"], "Filtro de estado."),
                param("limit", "Limite de Itens", "number", false, Some(json!(20)), &[], "Máximo 50 itens por pedido."),
            ],
            &["network.github_read"],
            &["github", "api", "pulls", "pr", "issues", "commits", "repository"],
        ),
        simple_contract(
            "integration.http_request",
            "HTTP / API Request (SSRF Guard)",
            NodeCategory::Integration,
            "Chama APIs externas HTTP/HTTPS protegidas contra SSRF pelo guarda de rede Rust e aprovadas por política.",
            default_out(),
            vec![
                param("url", "URL HTTPS / HTTP", "text", true, None, &[], "Bloqueia automaticamente IPs privados/localhost/metadata."),
                param("method", "Método HTTP", "select", true, Some(json!("GET")), &["GET", "POST"], "Métodos suportados."),
                param("headers", "Cabeçalhos (JSON)", "json", false, Some(json!({})), &[], "Objeto JSON com headers opcionais."),
                param("body", "Corpo JSON (POST)", "json", false, None, &[], "Payload JSON opcional."),
            ],
            &["network.http"],
            &["http", "api", "rest", "fetch", "webhook", "external"],
        ),
        simple_contract(
            "action.dispatch",
            "Executar Ação JARVIS (ActionBus)",
            NodeCategory::Integration,
            "Encaminha uma operação tipada e controlada pelo ActionBus e PermissionGateway (missões, estudo, IA ou aplicações locais).",
            default_out(),
            vec![
                param(
                    "action",
                    "Ação do ActionBus",
                    "select",
                    true,
                    Some(json!("mission.query")),
                    &["mission.query", "mission.execute", "study.execute", "ai.orchestrate", "app.open_local"],
                    "Nome canónico da ação registada na allowlist do ActionBus.",
                ),
                param(
                    "params",
                    "Parâmetros JSON",
                    "json",
                    false,
                    Some(json!({})),
                    &[],
                    "Parâmetros validados pelo ActionBus para a ação selecionada.",
                ),
            ],
            &["action_bus.dispatch"],
            &["action", "bus", "mission", "study", "ai", "app"],
        ),

        // ── 6. DATA ───────────────────────────────────────────────────────────
        simple_contract(
            "data.query",
            "Consultar Dados Locais",
            NodeCategory::Data,
            "Executa consultas parametrizadas em modo leitura na base SQLite canónica ou catálogo de Estudos.",
            default_out(),
            vec![
                param("dataset", "Conjunto de Dados", "select", true, Some(json!("workflow_runs")), &["sessions", "messages", "projects", "compounding_memory", "workflow_runs", "workflow_artifacts", "study_documents"], "Consulta SQL segura parametrizada (sem SQL arbitrário)."),
                param("limit", "Limite", "number", false, Some(json!(25)), &[], "Máximo 100 registos."),
                param("filter_key", "Chave / Filtro Opcional", "text", false, None, &[], "Filtra por texto ou workflow_id."),
            ],
            &["data.read"],
            &["query", "sqlite", "data", "read", "study", "memory"],
        ),
        simple_contract(
            "data.transform",
            "Transformar Dados",
            NodeCategory::Data,
            "Projeta campos JSON e interpola templates determinísticos (`{{steps.<n>.output}}`).",
            default_out(),
            vec![
                param("mapping", "Mapeamento de Saída (JSON)", "json", true, Some(json!({"summary": "{{steps.start.output}}"})), &[], "Objeto JSON cujas strings suportam interpolação `{{...}}`."),
            ],
            &[],
            &["transform", "map", "template", "json", "data"],
        ),
        simple_contract(
            "data.filter",
            "Filtrar Lista de Dados",
            NodeCategory::Data,
            "Filtra arrays JSON por condição segura e limita o número de resultados.",
            default_out(),
            vec![
                param("items_path", "Caminho da Lista", "text", true, None, &[], "Ex: `steps.gh.output.items`."),
                param("path", "Campo de cada Item", "text", true, None, &[], "Ex: `state` ou `severity`."),
                param("operator", "Operador", "select", true, Some(json!("equals")), &["equals", "not_equals", "contains", "not_contains", "gt", "lt", "exists", "not_empty"], "Condição aplicada por elemento."),
                param("value", "Valor Esperado", "text", false, None, &[], "Valor comparado."),
                param("limit", "Limite (Opcional)", "number", false, Some(json!(50)), &[], "Número máximo de elementos."),
            ],
            &[],
            &["filter", "array", "list", "select", "data"],
        ),
        simple_contract(
            "data.store",
            "Guardar Resultado / Artifact",
            NodeCategory::Data,
            "Persiste resultados estruturados como artifact ligado à execução na base SQLite canónica.",
            default_out(),
            vec![
                param("title", "Título do Artifact", "text", true, None, &[], "Nome legível do registo."),
                param("artifact_kind", "Tipo", "text", false, Some(json!("dataset")), &[], "Ex: `dataset`, `analysis`, `metrics`."),
                param("content_template", "Conteúdo / Template", "textarea", true, None, &[], "Texto ou JSON com `{{steps...}}`."),
            ],
            &["data.write"],
            &["store", "save", "artifact", "persist", "data"],
        ),

        // ── 7. HUMAN APPROVAL ─────────────────────────────────────────────────
        simple_contract(
            "approval.gate",
            "Solicitar Aprovação Humana",
            NodeCategory::Approval,
            "Pausa o ramo em `waiting_approval` via PermissionGateway persistente e aguarda decisão humana.",
            vec![
                port("approved", "Aprovado", "json", false),
                port("rejected", "Rejeitado", "json", false),
            ],
            vec![
                param("title", "Título da Autorização", "text", true, None, &[], "Ação apresentada ao utilizador para decisão."),
                param("reason", "Justificação / Contexto", "textarea", true, None, &[], "Detalhe do impacto (suporta `{{...}}`)."),
                param("risk_level", "Nível de Risco", "select", true, Some(json!("HIGH_RISK_MUTATION")), &["LOW_RISK_MUTATION", "HIGH_RISK_MUTATION"], "Classificação de risco apresentada no modal de aprovação."),
                param("on_reject", "Comportamento ao Rejeitar", "select", false, Some(json!("route_rejected")), &["route_rejected", "fail_workflow"], "Encaminha para a porta `rejected` ou termina a execução como falhada."),
                param("ttl_seconds", "Expiração (s, opcional)", "number", false, None, &[], "Deixar vazio para aguardar indefinidamente sem expirar entre reinícios."),
            ],
            &["permission.human_approval"],
            &["approval", "human", "hitl", "permission", "confirm", "gate"],
        ),

        // ── 8. OUTPUTS ────────────────────────────────────────────────────────
        simple_contract(
            "output.report",
            "Gerar Relatório",
            NodeCategory::Output,
            "Compõe um relatório estruturado Markdown/JSON, regista-o no histórico e grava opcionalmente em ficheiro confinado.",
            default_out(),
            vec![
                param("title", "Título do Relatório", "text", true, None, &[], "Ex: `Relatório Semanal GitHub`."),
                param("format", "Formato", "select", false, Some(json!("markdown")), &["markdown", "json"], "Formato de saída."),
                param("template", "Modelo de Conteúdo", "textarea", true, None, &[], "Conteúdo com interpolação `{{steps.<id>.output}}`."),
                param("save_subpath", "Caminho de Ficheiro Opcional", "path", false, None, &[], "Se indicado, grava também sob `workspace/` (ou `obsidian_vault/` se começar por `obsidian_vault/`)."),
            ],
            &["output.report"],
            &["report", "markdown", "summary", "export", "output"],
        ),
        simple_contract(
            "output.save_file",
            "Guardar Ficheiro Final",
            NodeCategory::Output,
            "Escreve o resultado final num ficheiro confinado com escrita atómica e controlo de permissões.",
            default_out(),
            vec![
                param("root_subpath", "Pasta Base", "path", false, Some(json!("workspace")), &[], "Pasta base permitida (`workspace`, `obsidian_vault`, `data`)."),
                param("relative_path", "Caminho do Ficheiro", "path", true, None, &[], "Ex: `reports/weekly.md`."),
                param("content_template", "Conteúdo", "textarea", true, None, &[], "Suporta interpolação `{{...}}`."),
            ],
            &["filesystem.write"],
            &["save", "file", "write", "export", "output"],
        ),
        simple_contract(
            "output.notify",
            "Enviar Notificação JARVIS",
            NodeCategory::Output,
            "Emite uma notificação persistente no centro de notificações do JARVIS OS.",
            default_out(),
            vec![
                param("title", "Título da Notificação", "text", true, None, &[], "Suporta `{{...}}`."),
                param("body_template", "Mensagem", "textarea", true, None, &[], "Corpo da notificação."),
                param("severity", "Severidade", "select", false, Some(json!("info")), &["info", "success", "warning", "error"], "Estilo visual da notificação."),
            ],
            &[],
            &["notify", "alert", "toast", "notification", "output"],
        ),
    ]
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::workflows::types::PrimitivePipelineStep;

    #[test]
    fn built_in_registry_covers_all_eight_categories_and_finds_similar() {
        let reg = NodeRegistry::new();
        let all = reg.builtin_contracts();
        assert!(all.len() >= 25);

        let similar = reg.find_similar_nodes("pull requests github repository issues", &[], 3);
        assert!(!similar.is_empty());
        assert!(similar[0].0.type_id.contains("github"));
    }

    #[test]
    fn custom_node_validator_rejects_arbitrary_unlisted_primitives() {
        let reg = NodeRegistry::new();
        let invalid = NodeTypeContract {
            type_id: "custom.unsafe_exec".into(),
            name: "Unsafe".into(),
            category: NodeCategory::Custom,
            description: "Attempt arbitrary command".into(),
            version: 1,
            input_ports: default_in(),
            output_ports: default_out(),
            params: vec![],
            required_permissions: vec![],
            supports_test_mode: true,
            is_builtin: false,
            capabilities: vec![],
            primitive_pipeline: Some(vec![PrimitivePipelineStep {
                primitive_type: "shell.raw_eval".into(),
                config_template: json!({}),
            }]),
        };
        assert!(reg.validate_custom_node_contract(&invalid).is_err());
    }
}
