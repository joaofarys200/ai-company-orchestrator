//! DAG structural & semantic validator, layered auto-layout, and structural diff generator.

use std::collections::{HashMap, HashSet, VecDeque};
use std::path::Path;

use serde_json::Value;

use crate::knowledge::vault::{ensure_vault_writable_for_project, VAULT_READ_ONLY_CODE};

use crate::workflows::cron::validate_cron_expr;
use crate::workflows::registry::NodeRegistry;
use crate::workflows::types::{
    NodeModificationDiff, NodeTypeContract, ValidationIssue, ValidationReport, ValidationSeverity,
    WorkflowDefinition, WorkflowDiffPreview, WorkflowEdgeDef, WorkflowNodeDef, MAX_WORKFLOW_EDGES,
    MAX_WORKFLOW_NODES,
};

/// Validates workflow DAG topology, triggers, contracts, ports, required params, and limits.
pub fn validate_definition(
    def: &WorkflowDefinition,
    registry: &NodeRegistry,
    custom_contracts: &[NodeTypeContract],
) -> ValidationReport {
    validate_definition_with_project(def, registry, custom_contracts, None)
}

/// Validates a workflow definition with optional workspace context (e.g. external read-only Vault preflight).
pub fn validate_definition_with_project(
    def: &WorkflowDefinition,
    registry: &NodeRegistry,
    custom_contracts: &[NodeTypeContract],
    project_root: Option<&Path>,
) -> ValidationReport {
    let contracts = registry.merged_contracts(custom_contracts);
    let mut errors = Vec::new();
    let mut warnings = Vec::new();
    let obsidian_read_only = project_root
        .map(|root| {
            matches!(
                ensure_vault_writable_for_project(root, "workflow_validation"),
                Err(ref err) if err.code == VAULT_READ_ONLY_CODE
            )
        })
        .unwrap_or(false);

    if def.nodes.is_empty() {
        errors.push(issue(
            ValidationSeverity::Error,
            "EMPTY_WORKFLOW",
            None,
            "O workflow precisa de pelo menos um nó (ex: Trigger).",
        ));
    }
    if def.nodes.len() > MAX_WORKFLOW_NODES {
        errors.push(issue(
            ValidationSeverity::Error,
            "MAX_NODES_EXCEEDED",
            None,
            format!(
                "O workflow tem {} nós, acima do limite máximo permitido de {MAX_WORKFLOW_NODES}.",
                def.nodes.len()
            ),
        ));
    }
    if def.edges.len() > MAX_WORKFLOW_EDGES {
        errors.push(issue(
            ValidationSeverity::Error,
            "MAX_EDGES_EXCEEDED",
            None,
            format!(
                "O workflow tem {} ligações, acima do limite máximo de {MAX_WORKFLOW_EDGES}.",
                def.edges.len()
            ),
        ));
    }

    let mut nodes_by_key: HashMap<&str, &WorkflowNodeDef> = HashMap::new();
    let mut trigger_keys = Vec::new();

    for node in &def.nodes {
        let key = node.node_key.trim();
        if key.is_empty() {
            errors.push(issue(
                ValidationSeverity::Error,
                "EMPTY_NODE_KEY",
                None,
                "Existe um nó com identificador vazio.",
            ));
            continue;
        }
        if nodes_by_key.insert(key, node).is_some() {
            errors.push(issue(
                ValidationSeverity::Error,
                "DUPLICATE_NODE_KEY",
                Some(key),
                format!("Identificador de nó duplicado: `{key}`."),
            ));
        }

        if let Some(contract) = contracts.get(&node.node_type) {
            if matches!(
                contract.category,
                crate::workflows::types::NodeCategory::Trigger
            ) {
                trigger_keys.push(key.to_string());
            }
            validate_node_params(node, contract, &mut errors, &mut warnings);
            if obsidian_read_only && node.node_type == "integration.obsidian" {
                let op = node
                    .config
                    .get("operation")
                    .and_then(Value::as_str)
                    .unwrap_or("search");
                if matches!(op, "create_note" | "append") {
                    warnings.push(issue(
                        ValidationSeverity::Warning,
                        "OBSIDIAN_VAULT_READ_ONLY",
                        Some(key),
                        format!(
                            "O Vault externo do Obsidian está associado em modo só de leitura (`VAULT_READ_ONLY`): `{}` com operação `{op}` falhará em execução. Altera para `search`/`read` ou escreve na sandbox via `integration.filesystem` (`write`).",
                            node.label
                        ),
                    ));
                }
            }
        } else {
            errors.push(issue(
                ValidationSeverity::Error,
                "UNKNOWN_NODE_TYPE",
                Some(key),
                format!("Tipo de nó não registado/suportado: `{}`.", node.node_type),
            ));
        }
    }

    if !def.nodes.is_empty() && trigger_keys.is_empty() {
        errors.push(issue(
            ValidationSeverity::Error,
            "MISSING_TRIGGER",
            None,
            "O workflow tem de possuir pelo menos um nó Trigger de entrada.",
        ));
    }

    // Edge & Port contract validation + adjacency construction
    let mut adj: HashMap<String, Vec<String>> = HashMap::new();
    let mut in_degree: HashMap<String, usize> = HashMap::new();
    let mut out_edges_by_port: HashMap<(&str, &str), usize> = HashMap::new();
    let mut outgoing_count: HashMap<&str, usize> = HashMap::new();
    let mut incoming_count: HashMap<&str, usize> = HashMap::new();

    for &k in nodes_by_key.keys() {
        adj.insert(k.to_string(), Vec::new());
        in_degree.insert(k.to_string(), 0);
    }

    for edge in &def.edges {
        let src = edge.source_node_key.trim();
        let dst = edge.target_node_key.trim();
        if src == dst {
            errors.push(issue(
                ValidationSeverity::Error,
                "SELF_LOOP",
                Some(src),
                format!("O nó `{src}` não pode ligar-se a si próprio."),
            ));
            continue;
        }
        let Some(src_node) = nodes_by_key.get(src) else {
            errors.push(issue(
                ValidationSeverity::Error,
                "MISSING_EDGE_SOURCE",
                None,
                format!("Ligação aponta para nó de origem inexistente: `{src}`."),
            ));
            continue;
        };
        let Some(dst_node) = nodes_by_key.get(dst) else {
            errors.push(issue(
                ValidationSeverity::Error,
                "MISSING_EDGE_TARGET",
                None,
                format!("Ligação aponta para nó de destino inexistente: `{dst}`."),
            ));
            continue;
        };

        if let Some(src_contract) = contracts.get(&src_node.node_type) {
            if !src_contract.output_ports.iter().any(|p| p.name == edge.source_port) {
                errors.push(issue(
                    ValidationSeverity::Error,
                    "INVALID_SOURCE_PORT",
                    Some(src),
                    format!(
                        "Porta de saída `{}` inexistente em `{}`.",
                        edge.source_port, src_node.node_type
                    ),
                ));
            }
        }
        if let Some(dst_contract) = contracts.get(&dst_node.node_type) {
            if dst_contract.input_ports.is_empty() {
                errors.push(issue(
                    ValidationSeverity::Error,
                    "EDGE_INTO_TRIGGER",
                    Some(dst),
                    format!(
                        "Trigger `{dst}` não aceita ligações de entrada (`{src}` -> `{dst}`)."
                    ),
                ));
            } else if !dst_contract.input_ports.iter().any(|p| p.name == edge.target_port) {
                errors.push(issue(
                    ValidationSeverity::Error,
                    "INVALID_TARGET_PORT",
                    Some(dst),
                    format!(
                        "Porta de entrada `{}` inexistente em `{}`.",
                        edge.target_port, dst_node.node_type
                    ),
                ));
            }
        }

        adj.entry(src.to_string()).or_default().push(dst.to_string());
        *in_degree.entry(dst.to_string()).or_default() += 1;
        *out_edges_by_port
            .entry((src, edge.source_port.as_str()))
            .or_default() += 1;
        *outgoing_count.entry(src).or_default() += 1;
        *incoming_count.entry(dst).or_default() += 1;
    }

    // Iterative Kahn topological sort for cycle detection
    let mut queue: VecDeque<String> = in_degree
        .iter()
        .filter(|(_, deg)| **deg == 0)
        .map(|(k, _)| k.clone())
        .collect();
    let mut queue_vec: Vec<String> = queue.drain(..).collect();
    queue_vec.sort();
    queue.extend(queue_vec);

    let mut topo = Vec::with_capacity(nodes_by_key.len());
    let mut remaining_deg = in_degree;
    while let Some(u) = queue.pop_front() {
        topo.push(u.clone());
        if let Some(neighbors) = adj.get(&u) {
            let mut newly_ready = Vec::new();
            for v in neighbors {
                if let Some(d) = remaining_deg.get_mut(v) {
                    *d -= 1;
                    if *d == 0 {
                        newly_ready.push(v.clone());
                    }
                }
            }
            newly_ready.sort();
            for v in newly_ready {
                queue.push_back(v);
            }
        }
    }

    if topo.len() < nodes_by_key.len() {
        let mut remaining_candidates: Vec<String> = remaining_deg
            .iter()
            .filter(|(_, d)| **d > 0)
            .map(|(k, _)| k.clone())
            .collect();
        remaining_candidates.sort();
        let cyc = find_cycle_member_nodes(&remaining_candidates, &adj);
        errors.push(issue(
            ValidationSeverity::Error,
            "DAG_CYCLE_DETECTED",
            cyc.first().map(|s| s.as_str()),
            format!(
                "Ciclo detetado no grafo envolvendo os nós: {}.",
                cyc.join(", ")
            ),
        ));
    }

    // Reachability & conditional port completeness
    let reachable = compute_reachable(&trigger_keys, &adj);
    for (key, node) in &nodes_by_key {
        let is_trigger = contracts
            .get(&node.node_type)
            .map(|c| matches!(c.category, crate::workflows::types::NodeCategory::Trigger))
            .unwrap_or(false);

        if !is_trigger && !reachable.contains(*key) {
            errors.push(issue(
                ValidationSeverity::Error,
                "UNREACHABLE_NODE",
                Some(key),
                format!("O nó `{key}` não está ligado a nenhum Trigger inicial."),
            ));
        }
        if !is_trigger && incoming_count.get(key).copied().unwrap_or(0) == 0 {
            errors.push(issue(
                ValidationSeverity::Error,
                "ORPHAN_INPUT_NODE",
                Some(key),
                format!("O nó `{key}` não tem ligações de entrada."),
            ));
        }

        if node.node_type == "logic.if_else" {
            let has_true = out_edges_by_port.get(&(*key, "true")).copied().unwrap_or(0) > 0;
            let has_false = out_edges_by_port.get(&(*key, "false")).copied().unwrap_or(0) > 0;
            if !has_true && !has_false {
                errors.push(issue(
                    ValidationSeverity::Error,
                    "IF_ELSE_NO_BRANCHES",
                    Some(key),
                    format!("Condição IF/ELSE `{key}` não tem nenhuma saída ligada."),
                ));
            } else if !has_true || !has_false {
                warnings.push(issue(
                    ValidationSeverity::Warning,
                    "IF_ELSE_PARTIAL_BRANCH",
                    Some(key),
                    format!(
                        "Condição IF/ELSE `{key}` só tem um ramo ligado ({}). O outro ramo irá ignorar o caminho.",
                        if has_true { "true" } else { "false" }
                    ),
                ));
            }
        }

        if node.node_type == "logic.switch" {
            let total_out = outgoing_count.get(key).copied().unwrap_or(0);
            if total_out == 0 {
                errors.push(issue(
                    ValidationSeverity::Error,
                    "SWITCH_NO_BRANCHES",
                    Some(key),
                    format!("Switch `{key}` não tem nenhuma saída definida."),
                ));
            }
        }

        if is_trigger && outgoing_count.get(key).copied().unwrap_or(0) == 0 && def.nodes.len() > 1 {
            warnings.push(issue(
                ValidationSeverity::Warning,
                "TRIGGER_DISCONNECTED",
                Some(key),
                format!("Trigger `{key}` não tem ligações de saída."),
            ));
        }
    }

    let valid = errors.is_empty();
    let can_activate = valid && !trigger_keys.is_empty();

    ValidationReport {
        valid,
        can_activate,
        errors,
        warnings,
        topological_order: if topo.len() == nodes_by_key.len() {
            topo
        } else {
            Vec::new()
        },
    }
}

fn validate_node_params(
    node: &WorkflowNodeDef,
    contract: &NodeTypeContract,
    errors: &mut Vec<ValidationIssue>,
    warnings: &mut Vec<ValidationIssue>,
) {
    let key = Some(node.node_key.as_str());
    for p in &contract.params {
        if !p.required {
            continue;
        }
        let val = node.config.get(&p.key).or(p.default_value.as_ref());
        let missing = match val {
            None | Some(Value::Null) => true,
            Some(Value::String(s)) => s.trim().is_empty(),
            Some(Value::Object(m)) => m.is_empty(),
            _ => false,
        };
        if missing {
            errors.push(issue(
                ValidationSeverity::Error,
                "MISSING_REQUIRED_PARAM",
                key,
                format!(
                    "Nó `{}` requer configuração obrigatória `{}` ({}).",
                    node.label, p.label, p.key
                ),
            ));
        }
    }

    // Specialized trigger validation
    if node.node_type == "trigger.schedule" {
        let mode = node
            .config
            .get("schedule_mode")
            .and_then(Value::as_str)
            .unwrap_or("cron");
        if mode == "cron" {
            let expr = node
                .config
                .get("cron_expr")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            if expr.is_empty() {
                errors.push(issue(
                    ValidationSeverity::Error,
                    "MISSING_CRON_EXPR",
                    key,
                    "Trigger de agendamento em modo `cron` requer `cron_expr` válido.",
                ));
            } else if let Err(err) = validate_cron_expr(expr) {
                errors.push(issue(
                    ValidationSeverity::Error,
                    "INVALID_CRON_EXPR",
                    key,
                    format!("Expressão Cron inválida em `{}`: {err}", node.label),
                ));
            }
        } else {
            let secs = node
                .config
                .get("every_seconds")
                .and_then(Value::as_i64)
                .unwrap_or(0);
            if secs < 10 {
                errors.push(issue(
                    ValidationSeverity::Error,
                    "INVALID_INTERVAL",
                    key,
                    "O intervalo mínimo para agendamentos periódicos é 10 segundos.",
                ));
            }
        }
    }

    if node.node_type == "integration.http_request" {
        let url = node
            .config
            .get("url")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim();
        if !url.is_empty() {
            validate_http_url_or_template(url, &node.label, key, errors, warnings);
        }
    }

    if node.node_type == "integration.github" || node.node_type == "trigger.github_poll" {
        for field in ["owner", "repo"] {
            if let Some(raw) = node.config.get(field).and_then(Value::as_str) {
                let val = raw.trim();
                if !val.is_empty() && !val.contains("{{") && !is_valid_static_github_slug(val) {
                    errors.push(issue(
                        ValidationSeverity::Error,
                        "INVALID_GITHUB_SLUG",
                        key,
                        format!(
                            "Campo `{field}` inválido em `{}`: apenas caracteres alfanuméricos, `.`, `_` e `-` são permitidos.",
                            node.label
                        ),
                    ));
                }
            }
        }
    }

    if let Some(ref pipeline) = contract.primitive_pipeline {
        for step in pipeline {
            if step.primitive_type == "integration.http_request" {
                if let Some(tmpl_url) = step.config_template.get("url").and_then(Value::as_str) {
                    let trimmed = tmpl_url.trim();
                    if !trimmed.is_empty() {
                        validate_http_url_or_template(trimmed, &node.label, key, errors, warnings);
                    }
                }
            }
        }
    }

    if node.node_type == "logic.if_else" {
        let has_condition = node.config.get("condition").is_some();
        let has_simple = node
            .config
            .get("path")
            .and_then(Value::as_str)
            .map(|s| !s.trim().is_empty())
            .unwrap_or(false)
            && node
                .config
                .get("operator")
                .or_else(|| node.config.get("op"))
                .and_then(Value::as_str)
                .is_some();
        if !has_condition && !has_simple {
            errors.push(issue(
                ValidationSeverity::Error,
                "INCOMPLETE_CONDITION",
                key,
                "O nó IF/ELSE precisa de uma regra de condição válida.",
            ));
        }
    }
}

fn is_valid_static_github_slug(raw: &str) -> bool {
    !raw.is_empty()
        && raw != "."
        && raw != ".."
        && !raw.contains("..")
        && raw
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
}

fn validate_http_url_or_template(
    url: &str,
    node_label: &str,
    key: Option<&str>,
    errors: &mut Vec<ValidationIssue>,
    warnings: &mut Vec<ValidationIssue>,
) {
    if !url.contains("{{") && !url.contains("}}") {
        if let Err(err) = crate::protocol::ssrf_guard::validate_url_syntax(url) {
            errors.push(issue(
                ValidationSeverity::Error,
                "SSRF_URL_BLOCKED",
                key,
                format!("URL bloqueada em `{node_label}`: {err}"),
            ));
        }
        return;
    }

    // Substitute every well-formed `{{...}}` template expression with benign placeholder labels
    // while inspecting static authority fragments and detecting malformed/unclosed braces.
    let mut sanitized = String::with_capacity(url.len() + 16);
    let mut static_parts = Vec::new();
    let mut rest = url;
    let mut bad_template = url.chars().any(|c| c.is_control() || c.is_whitespace());

    while let Some(open_idx) = rest.find("{{") {
        let prefix = &rest[..open_idx];
        static_parts.push(prefix);
        let after_open = &rest[open_idx + 2..];
        let Some(close_idx) = after_open.find("}}") else {
            bad_template = true;
            break;
        };
        let expr = after_open[..close_idx].trim();
        if expr.is_empty() || expr.contains("{{") {
            bad_template = true;
            break;
        }
        if sanitized.is_empty() && prefix.trim().is_empty() {
            // Whole URL or leading host/scheme comes from runtime variable (e.g. `{{steps.x.url}}`).
            let suffix = &after_open[close_idx + 2..];
            if suffix.is_empty() || suffix.starts_with('/') || suffix.starts_with('?') || suffix.starts_with('#') {
                sanitized.push_str("https://dyn.example.com");
            } else if suffix.starts_with('.') {
                sanitized.push_str("https://dyn");
            } else {
                sanitized.push_str("https://dyn.");
            }
        } else {
            sanitized.push_str(prefix);
            sanitized.push_str("dyn.example.com");
        }
        rest = &after_open[close_idx + 2..];
    }
    if !bad_template {
        static_parts.push(rest);
        sanitized.push_str(rest);
        if rest.contains("}}") {
            bad_template = true;
        }
    }

    let static_authority_suspicious = static_parts.iter().any(|part| {
        let lower = part.to_ascii_lowercase();
        lower.contains('@')
            || lower.contains('\\')
            || lower.contains("127.0.0.1")
            || lower.contains("169.254.169.254")
            || lower.contains("localhost")
            || lower.contains("[::1]")
            || lower.contains("::ffff:")
            || lower.contains("0x7f")
            || lower.contains("0177.")
            || lower.contains(".local")
            || lower.contains(".internal")
            || lower.contains(".localdomain")
    });

    if bad_template || static_authority_suspicious || crate::protocol::ssrf_guard::validate_url_syntax(&sanitized).is_err() {
        errors.push(issue(
            ValidationSeverity::Error,
            "SSRF_URL_BLOCKED",
            key,
            format!("URL bloqueada em `{node_label}`: template SSRF inválido, porta proibida ou domínio interno."),
        ));
    } else {
        warnings.push(issue(
            ValidationSeverity::Warning,
            "HTTP_DYNAMIC_URL_TEMPLATE",
            key,
            format!(
                "URL dinâmico em `{node_label}` será validado pela política SSRF antes de cada pedido."
            ),
        ));
    }
}

fn compute_reachable(starts: &[String], adj: &HashMap<String, Vec<String>>) -> HashSet<String> {
    let mut visited = HashSet::new();
    let mut q: VecDeque<String> = starts.iter().cloned().collect();
    while let Some(curr) = q.pop_front() {
        if !visited.insert(curr.clone()) {
            continue;
        }
        if let Some(nexts) = adj.get(&curr) {
            for n in nexts {
                if !visited.contains(n) {
                    q.push_back(n.clone());
                }
            }
        }
    }
    visited
}

/// Assigns clean horizontal DAG coordinates to avoid overlapping nodes and cross-edge clutter.
pub fn auto_layout_definition(def: &mut WorkflowDefinition) {
    if def.nodes.is_empty() {
        return;
    }

    let mut preds: HashMap<String, Vec<String>> = HashMap::new();
    let mut succs: HashMap<String, Vec<String>> = HashMap::new();
    let mut in_deg: HashMap<String, usize> = HashMap::new();

    for n in &def.nodes {
        preds.insert(n.node_key.clone(), Vec::new());
        succs.insert(n.node_key.clone(), Vec::new());
        in_deg.insert(n.node_key.clone(), 0);
    }

    for e in &def.edges {
        if preds.contains_key(&e.target_node_key) && succs.contains_key(&e.source_node_key) {
            preds
                .get_mut(&e.target_node_key)
                .unwrap()
                .push(e.source_node_key.clone());
            succs
                .get_mut(&e.source_node_key)
                .unwrap()
                .push(e.target_node_key.clone());
            *in_deg.get_mut(&e.target_node_key).unwrap() += 1;
        }
    }

    let mut layer: HashMap<String, usize> = HashMap::new();
    let mut q: VecDeque<String> = in_deg
        .iter()
        .filter(|(_, d)| **d == 0)
        .map(|(k, _)| k.clone())
        .collect();
    for k in &q {
        layer.insert(k.clone(), 0);
    }

    let mut rem = in_deg.clone();
    while let Some(u) = q.pop_front() {
        let u_layer = *layer.get(&u).unwrap_or(&0);
        if let Some(nexts) = succs.get(&u) {
            for v in nexts {
                let next_l = u_layer + 1;
                layer
                    .entry(v.clone())
                    .and_modify(|cur| *cur = (*cur).max(next_l))
                    .or_insert(next_l);
                if let Some(d) = rem.get_mut(v) {
                    if *d > 0 {
                        *d -= 1;
                        if *d == 0 {
                            q.push_back(v.clone());
                        }
                    }
                }
            }
        }
    }

    // Group nodes per layer, ordered by average predecessor Y to reduce crossing
    let mut layers_map: HashMap<usize, Vec<usize>> = HashMap::new();
    for (idx, n) in def.nodes.iter().enumerate() {
        let l = *layer.get(&n.node_key).unwrap_or(&0);
        layers_map.entry(l).or_default().push(idx);
    }

    let mut sorted_layers: Vec<usize> = layers_map.keys().copied().collect();
    sorted_layers.sort();

    let x_gap = 320.0;
    let y_gap = 155.0;
    let base_x = 120.0;
    let base_y = 140.0;

    let keys_by_idx: Vec<String> = def.nodes.iter().map(|n| n.node_key.clone()).collect();
    let mut assigned_y: HashMap<String, f64> = HashMap::new();
    for l in sorted_layers {
        let mut indices = layers_map.remove(&l).unwrap_or_default();
        indices.sort_by(|&a, &b| {
            let key_a = keys_by_idx[a].as_str();
            let key_b = keys_by_idx[b].as_str();
            let avg_a = avg_pred_y(key_a, &preds, &assigned_y);
            let avg_b = avg_pred_y(key_b, &preds, &assigned_y);
            avg_a
                .partial_cmp(&avg_b)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| key_a.cmp(key_b))
        });

        let count = indices.len();
        let total_height = if count > 1 {
            (count - 1) as f64 * y_gap
        } else {
            0.0
        };
        let start_y = base_y + (260.0 - total_height / 2.0).max(0.0);

        for (slot, idx) in indices.into_iter().enumerate() {
            let y = start_y + slot as f64 * y_gap;
            let x = base_x + l as f64 * x_gap;
            def.nodes[idx].pos_x = x;
            def.nodes[idx].pos_y = y;
            assigned_y.insert(def.nodes[idx].node_key.clone(), y);
        }
    }
}

fn avg_pred_y(key: &str, preds: &HashMap<String, Vec<String>>, assigned: &HashMap<String, f64>) -> f64 {
    let Some(list) = preds.get(key) else {
        return 0.0;
    };
    let mut sum = 0.0;
    let mut n = 0usize;
    for p in list {
        if let Some(&y) = assigned.get(p) {
            sum += y;
            n += 1;
        }
    }
    if n == 0 {
        0.0
    } else {
        sum / n as f64
    }
}

/// Computes an explicit structural visual diff between an existing workflow definition and a proposed one.
pub fn compute_workflow_diff(
    before: &WorkflowDefinition,
    after: &WorkflowDefinition,
    change_summary: String,
    rationale: String,
    registry: &NodeRegistry,
    custom_contracts: &[NodeTypeContract],
) -> WorkflowDiffPreview {
    compute_workflow_diff_with_project(
        before,
        after,
        change_summary,
        rationale,
        registry,
        custom_contracts,
        None,
    )
}

/// Computes an explicit structural diff and validates the proposed definition with workspace context.
pub fn compute_workflow_diff_with_project(
    before: &WorkflowDefinition,
    after: &WorkflowDefinition,
    change_summary: String,
    rationale: String,
    registry: &NodeRegistry,
    custom_contracts: &[NodeTypeContract],
    project_root: Option<&Path>,
) -> WorkflowDiffPreview {
    let before_nodes: HashMap<&str, &WorkflowNodeDef> = before
        .nodes
        .iter()
        .map(|n| (n.node_key.as_str(), n))
        .collect();
    let after_nodes: HashMap<&str, &WorkflowNodeDef> = after
        .nodes
        .iter()
        .map(|n| (n.node_key.as_str(), n))
        .collect();

    let mut added_nodes = Vec::new();
    let mut modified_nodes = Vec::new();
    let mut removed_nodes = Vec::new();
    let mut affected_dependencies = Vec::new();
    let mut condition_changes = Vec::new();

    for node in &after.nodes {
        match before_nodes.get(node.node_key.as_str()) {
            None => added_nodes.push(node.clone()),
            Some(prev) => {
                let mut changed = Vec::new();
                if prev.node_type != node.node_type {
                    changed.push("node_type".to_string());
                }
                if prev.label != node.label {
                    changed.push("label".to_string());
                }
                if prev.description != node.description {
                    changed.push("description".to_string());
                }
                if prev.config != node.config {
                    changed.push("config".to_string());
                    if node.node_type == "logic.if_else" || node.node_type == "logic.switch" {
                        condition_changes.push(format!("Condição atualizada em `{}`", node.label));
                    }
                }
                if prev.timeout_secs != node.timeout_secs || prev.retry_max != node.retry_max {
                    changed.push("execution_policy".to_string());
                }
                if !changed.is_empty() {
                    modified_nodes.push(NodeModificationDiff {
                        node_key: node.node_key.clone(),
                        label: node.label.clone(),
                        changed_fields: changed,
                        before: (*prev).clone(),
                        after: node.clone(),
                    });
                }
            }
        }
    }

    for node in &before.nodes {
        if !after_nodes.contains_key(node.node_key.as_str()) {
            removed_nodes.push(node.clone());
        }
    }

    let edge_key = |e: &WorkflowEdgeDef| {
        format!(
            "{}:{}->{}:{}",
            e.source_node_key, e.source_port, e.target_node_key, e.target_port
        )
    };
    let before_edges: HashMap<String, &WorkflowEdgeDef> =
        before.edges.iter().map(|e| (edge_key(e), e)).collect();
    let after_edges: HashMap<String, &WorkflowEdgeDef> =
        after.edges.iter().map(|e| (edge_key(e), e)).collect();

    let mut added_edges = Vec::new();
    let mut removed_edges = Vec::new();

    for e in &after.edges {
        if !before_edges.contains_key(&edge_key(e)) {
            added_edges.push(e.clone());
            affected_dependencies.push(format!(
                "+ {} ({}) -> {}",
                e.source_node_key, e.source_port, e.target_node_key
            ));
            if e.source_port == "true" || e.source_port == "false" || e.condition_label.is_some() {
                condition_changes.push(format!(
                    "Nova ligação condicional {} [{}] -> {}",
                    e.source_node_key, e.source_port, e.target_node_key
                ));
            }
        }
    }
    for e in &before.edges {
        if !after_edges.contains_key(&edge_key(e)) {
            removed_edges.push(e.clone());
            affected_dependencies.push(format!(
                "- {} ({}) -> {}",
                e.source_node_key, e.source_port, e.target_node_key
            ));
        }
    }

    let validation =
        validate_definition_with_project(after, registry, custom_contracts, project_root);

    WorkflowDiffPreview {
        change_summary,
        rationale,
        added_nodes,
        modified_nodes,
        removed_nodes,
        added_edges,
        removed_edges,
        affected_dependencies,
        condition_changes,
        proposed_definition: after.clone(),
        validation,
    }
}

fn find_cycle_member_nodes(
    remaining_candidates: &[String],
    adj: &HashMap<String, Vec<String>>,
) -> Vec<String> {
    let mut cand_sorted = remaining_candidates.to_vec();
    cand_sorted.sort();
    let cand_set: HashSet<&str> = cand_sorted.iter().map(|s| s.as_str()).collect();
    let idx_of: HashMap<&str, usize> = cand_sorted
        .iter()
        .enumerate()
        .map(|(i, s)| (s.as_str(), i))
        .collect();
    let n = cand_sorted.len();
    let neighbors: Vec<Vec<usize>> = cand_sorted
        .iter()
        .map(|k| {
            let mut next: Vec<usize> = adj
                .get(k)
                .into_iter()
                .flat_map(|v| v.iter())
                .filter_map(|dst| {
                    if cand_set.contains(dst.as_str()) {
                        idx_of.get(dst.as_str()).copied()
                    } else {
                        None
                    }
                })
                .collect();
            next.sort_unstable();
            next.dedup();
            next
        })
        .collect();

    let mut next_index = 0usize;
    let mut indices: Vec<Option<usize>> = vec![None; n];
    let mut lowlink: Vec<usize> = vec![0; n];
    let mut on_stack: Vec<bool> = vec![false; n];
    let mut scc_stack: Vec<usize> = Vec::with_capacity(n);
    let mut call_stack: Vec<(usize, usize)> = Vec::new();
    let mut in_cycle: Vec<bool> = vec![false; n];

    for start in 0..n {
        if indices[start].is_some() {
            continue;
        }
        indices[start] = Some(next_index);
        lowlink[start] = next_index;
        next_index += 1;
        scc_stack.push(start);
        on_stack[start] = true;
        call_stack.push((start, 0));

        while let Some((v, ni)) = call_stack.last_mut() {
            let v_node = *v;
            if *ni < neighbors[v_node].len() {
                let w = neighbors[v_node][*ni];
                *ni += 1;
                if indices[w].is_none() {
                    indices[w] = Some(next_index);
                    lowlink[w] = next_index;
                    next_index += 1;
                    scc_stack.push(w);
                    on_stack[w] = true;
                    call_stack.push((w, 0));
                } else if on_stack[w] {
                    lowlink[v_node] = lowlink[v_node].min(indices[w].unwrap());
                }
            } else {
                call_stack.pop();
                if let Some(&(parent, _)) = call_stack.last() {
                    lowlink[parent] = lowlink[parent].min(lowlink[v_node]);
                }
                if lowlink[v_node] == indices[v_node].unwrap() {
                    let mut scc = Vec::new();
                    while let Some(w) = scc_stack.pop() {
                        on_stack[w] = false;
                        scc.push(w);
                        if w == v_node {
                            break;
                        }
                    }
                    if scc.len() >= 2 {
                        for m in scc {
                            in_cycle[m] = true;
                        }
                    }
                }
            }
        }
    }

    let result: Vec<String> = in_cycle
        .into_iter()
        .enumerate()
        .filter_map(|(i, flag)| if flag { Some(cand_sorted[i].clone()) } else { None })
        .collect();
    if result.is_empty() {
        cand_sorted
    } else {
        result
    }
}

fn issue(
    severity: ValidationSeverity,
    code: &str,
    node_key: Option<&str>,
    message: impl Into<String>,
) -> ValidationIssue {
    ValidationIssue {
        severity,
        code: code.to_string(),
        node_key: node_key.map(|s| s.to_string()),
        message: message.into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn sample_valid_def() -> WorkflowDefinition {
        WorkflowDefinition {
            nodes: vec![
                WorkflowNodeDef {
                    node_key: "trig".into(),
                    node_type: "trigger.manual".into(),
                    category: "trigger".into(),
                    label: "Start".into(),
                    description: "".into(),
                    config: json!({}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 1000,
                },
                WorkflowNodeDef {
                    node_key: "cond".into(),
                    node_type: "logic.if_else".into(),
                    category: "logic".into(),
                    label: "Has Issues?".into(),
                    description: "".into(),
                    config: json!({"path": "trigger.payload.count", "operator": "gt", "value": 0}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 1000,
                },
                WorkflowNodeDef {
                    node_key: "notify_ok".into(),
                    node_type: "output.notify".into(),
                    category: "output".into(),
                    label: "Notify Issues".into(),
                    description: "".into(),
                    config: json!({"title": "Alert", "body_template": "Found issues"}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 1000,
                },
            ],
            edges: vec![
                WorkflowEdgeDef {
                    source_node_key: "trig".into(),
                    source_port: "out".into(),
                    target_node_key: "cond".into(),
                    target_port: "in".into(),
                    condition_label: None,
                },
                WorkflowEdgeDef {
                    source_node_key: "cond".into(),
                    source_port: "true".into(),
                    target_node_key: "notify_ok".into(),
                    target_port: "in".into(),
                    condition_label: Some("count > 0".into()),
                },
            ],
            variables: json!({}),
            interview_summary: None,
        }
    }

    #[test]
    fn validator_detects_cycles_and_auto_layouts_valid_dag() {
        let reg = NodeRegistry::new();
        let mut def = sample_valid_def();
        let report = validate_definition(&def, &reg, &[]);
        assert!(report.valid);
        assert_eq!(report.topological_order, vec!["trig", "cond", "notify_ok"]);
        assert_eq!(report.warnings.len(), 1); // partial if/else warning

        auto_layout_definition(&mut def);
        assert!(def.nodes[0].pos_x < def.nodes[1].pos_x);
        assert!(def.nodes[1].pos_x < def.nodes[2].pos_x);

        // Introduce cycle notify_ok -> cond
        def.edges.push(WorkflowEdgeDef {
            source_node_key: "notify_ok".into(),
            source_port: "out".into(),
            target_node_key: "cond".into(),
            target_port: "in".into(),
            condition_label: None,
        });
        let cyc_report = validate_definition(&def, &reg, &[]);
        assert!(!cyc_report.valid);
        assert!(cyc_report.errors.iter().any(|e| e.code == "DAG_CYCLE_DETECTED"));
    }

    #[test]
    fn validator_blocks_ssrf_local_urls_on_http_nodes() {
        let reg = NodeRegistry::new();
        let mut def = sample_valid_def();
        def.nodes.push(WorkflowNodeDef {
            node_key: "http_bad".into(),
            node_type: "integration.http_request".into(),
            category: "integration".into(),
            label: "Bad Fetch".into(),
            description: "".into(),
            config: json!({"url": "http://169.254.169.254/latest/meta-data", "method": "GET"}),
            pos_x: 0.0,
            pos_y: 0.0,
            timeout_secs: None,
            retry_max: 0,
            retry_backoff_ms: 1000,
        });
        def.edges.push(WorkflowEdgeDef {
            source_node_key: "cond".into(),
            source_port: "false".into(),
            target_node_key: "http_bad".into(),
            target_port: "in".into(),
            condition_label: None,
        });
        let rep = validate_definition(&def, &reg, &[]);
        assert!(!rep.valid);
        assert!(rep.errors.iter().any(|e| e.code == "SSRF_URL_BLOCKED"));
    }

    #[test]
    fn validator_allows_dynamic_template_urls_and_still_blocks_local_template_prefixes() {
        let reg = NodeRegistry::new();
        let mut def = sample_valid_def();
        def.nodes.push(WorkflowNodeDef {
            node_key: "http_dyn".into(),
            node_type: "integration.http_request".into(),
            category: "integration".into(),
            label: "Dynamic Fetch".into(),
            description: "".into(),
            config: json!({"url": "{{steps.read_excel.output}}", "method": "GET"}),
            pos_x: 0.0,
            pos_y: 0.0,
            timeout_secs: None,
            retry_max: 0,
            retry_backoff_ms: 1000,
        });
        def.edges.push(WorkflowEdgeDef {
            source_node_key: "cond".into(),
            source_port: "false".into(),
            target_node_key: "http_dyn".into(),
            target_port: "in".into(),
            condition_label: None,
        });
        let dyn_rep = validate_definition(&def, &reg, &[]);
        assert!(dyn_rep.valid, "Expected dynamic template URL to pass validation cleanly: {dyn_rep:?}");
        assert!(dyn_rep.warnings.iter().any(|w| w.code == "HTTP_DYNAMIC_URL_TEMPLATE"));

        // Localhost/IP/obfuscation/injection combinations with templates MUST be blocked statically!
        for bad_tmpl in [
            "http://127.0.0.1/{{path}}",
            "http://{{a}}@169.254.169.254/",
            "http://{{a}}.localhost/admin",
            "http://127.1/{{path}}",
            "http://0x7f.0.0.1/{{path}}",
            "http://[::ffff:127.0.0.1]/{{path}}",
            "https://{{domain}}:22/{{path}}",
            "http://{{unclosed",
            "gopher://{{domain}}/1",
            "http://{{a}}\\127.0.0.1/",
        ] {
            def.nodes.last_mut().unwrap().config = json!({"url": bad_tmpl, "method": "GET"});
            let blocked_rep = validate_definition(&def, &reg, &[]);
            assert!(!blocked_rep.valid, "Expected {bad_tmpl:?} to be rejected");
            assert!(
                blocked_rep.errors.iter().any(|e| e.code == "SSRF_URL_BLOCKED"),
                "Expected SSRF_URL_BLOCKED for {bad_tmpl:?}: {blocked_rep:?}"
            );
        }

        // Legitimate dynamic host/path templates must remain valid!
        for ok_tmpl in [
            "{{steps.read_excel.output}}",
            "https://{{domain}}/api/v1/items",
            "https://api.github.com/users/{{steps.start.output.user}}",
        ] {
            def.nodes.last_mut().unwrap().config = json!({"url": ok_tmpl, "method": "GET"});
            let ok_rep = validate_definition(&def, &reg, &[]);
            assert!(ok_rep.valid, "Expected legitimate {ok_tmpl:?} to validate: {ok_rep:?}");
        }
    }

    #[test]
    fn validator_reports_exact_cycle_nodes_excluding_downstream_and_warns_obsidian_readonly() {
        let reg = NodeRegistry::new();
        let cycle_with_tail = WorkflowDefinition {
            nodes: vec![
                WorkflowNodeDef {
                    node_key: "m1".into(),
                    node_type: "trigger.manual".into(),
                    category: "trigger".into(),
                    label: "Start".into(),
                    description: "".into(),
                    config: json!({}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 0,
                },
                WorkflowNodeDef {
                    node_key: "r1".into(),
                    node_type: "agent.quinn".into(),
                    category: "ai_agent".into(),
                    label: "Run".into(),
                    description: "".into(),
                    config: json!({"prompt": "Run checks"}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 0,
                },
                WorkflowNodeDef {
                    node_key: "d1".into(),
                    node_type: "logic.if_else".into(),
                    category: "logic".into(),
                    label: "Has Failures?".into(),
                    description: "".into(),
                    config: json!({"path": "steps.r1.output.failed", "operator": "eq", "value": true}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 0,
                },
                WorkflowNodeDef {
                    node_key: "a1".into(),
                    node_type: "agent.devon".into(),
                    category: "ai_agent".into(),
                    label: "Analyze".into(),
                    description: "".into(),
                    config: json!({"prompt": "Analyze"}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 0,
                },
                WorkflowNodeDef {
                    node_key: "m2".into(),
                    node_type: "data.transform".into(),
                    category: "data".into(),
                    label: "Patch".into(),
                    description: "".into(),
                    config: json!({"mapping": {"patched": true}}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 0,
                },
                WorkflowNodeDef {
                    node_key: "n1".into(),
                    node_type: "output.notify".into(),
                    category: "output".into(),
                    label: "Notify".into(),
                    description: "".into(),
                    config: json!({"title": "Done", "body_template": "OK"}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 0,
                },
                WorkflowNodeDef {
                    node_key: "o1".into(),
                    node_type: "output.report".into(),
                    category: "output".into(),
                    label: "Report".into(),
                    description: "".into(),
                    config: json!({"title": "Final", "template": "All good"}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 0,
                },
            ],
            edges: vec![
                WorkflowEdgeDef {
                    source_node_key: "m1".into(),
                    source_port: "out".into(),
                    target_node_key: "r1".into(),
                    target_port: "in".into(),
                    condition_label: None,
                },
                WorkflowEdgeDef {
                    source_node_key: "r1".into(),
                    source_port: "out".into(),
                    target_node_key: "d1".into(),
                    target_port: "in".into(),
                    condition_label: None,
                },
                WorkflowEdgeDef {
                    source_node_key: "d1".into(),
                    source_port: "true".into(),
                    target_node_key: "a1".into(),
                    target_port: "in".into(),
                    condition_label: None,
                },
                WorkflowEdgeDef {
                    source_node_key: "a1".into(),
                    source_port: "out".into(),
                    target_node_key: "m2".into(),
                    target_port: "in".into(),
                    condition_label: None,
                },
                WorkflowEdgeDef {
                    source_node_key: "m2".into(),
                    source_port: "out".into(),
                    target_node_key: "r1".into(),
                    target_port: "in".into(),
                    condition_label: None,
                },
                WorkflowEdgeDef {
                    source_node_key: "d1".into(),
                    source_port: "false".into(),
                    target_node_key: "n1".into(),
                    target_port: "in".into(),
                    condition_label: None,
                },
                WorkflowEdgeDef {
                    source_node_key: "n1".into(),
                    source_port: "out".into(),
                    target_node_key: "o1".into(),
                    target_port: "in".into(),
                    condition_label: None,
                },
            ],
            variables: json!({}),
            interview_summary: None,
        };
        let cyc_rep = validate_definition(&cycle_with_tail, &reg, &[]);
        assert!(!cyc_rep.valid);
        let cyc_err = cyc_rep
            .errors
            .iter()
            .find(|e| e.code == "DAG_CYCLE_DETECTED")
            .expect("Expected DAG_CYCLE_DETECTED");
        assert!(cyc_err.message.contains("a1, d1, m2, r1"), "Unexpected cycle nodes: {}", cyc_err.message);
        assert!(!cyc_err.message.contains("n1"), "Downstream n1 should not be flagged as cycle member: {}", cyc_err.message);
        assert!(!cyc_err.message.contains("o1"), "Downstream o1 should not be flagged as cycle member: {}", cyc_err.message);

        // Obsidian write ops warn clearly when workspace has an external read-only Vault configured
        let dir = tempfile::tempdir().unwrap();
        let ext_vault = dir.path().join("external_vault");
        std::fs::create_dir_all(&ext_vault).unwrap();
        let db = crate::storage::sqlite::SqliteDatabase::open(dir.path().join("database.db")).unwrap();
        tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap()
            .block_on(db.set_app_setting(
                crate::storage::sqlite::OBSIDIAN_VAULT_PATH_SETTING_KEY,
                ext_vault.to_str().unwrap(),
            ))
            .unwrap();

        let obs_def = WorkflowDefinition {
            nodes: vec![
                WorkflowNodeDef {
                    node_key: "t1".into(),
                    node_type: "trigger.manual".into(),
                    category: "trigger".into(),
                    label: "Start".into(),
                    description: "".into(),
                    config: json!({}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 0,
                },
                WorkflowNodeDef {
                    node_key: "obs_write".into(),
                    node_type: "integration.obsidian".into(),
                    category: "integration".into(),
                    label: "Criar Nota".into(),
                    description: "".into(),
                    config: json!({"operation": "create_note", "note_name": "resumo.md", "content": "ok"}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 0,
                },
            ],
            edges: vec![WorkflowEdgeDef {
                source_node_key: "t1".into(),
                source_port: "out".into(),
                target_node_key: "obs_write".into(),
                target_port: "in".into(),
                condition_label: None,
            }],
            variables: json!({}),
            interview_summary: None,
        };
        let obs_rep = validate_definition_with_project(&obs_def, &reg, &[], Some(dir.path()));
        assert!(obs_rep.valid, "Read-only Vault note write should surface warning rather than corrupt schema");
        assert!(
            obs_rep.warnings.iter().any(|w| w.code == "OBSIDIAN_VAULT_READ_ONLY" && w.node_key.as_deref() == Some("obs_write")),
            "Expected OBSIDIAN_VAULT_READ_ONLY warning: {:?}",
            obs_rep.warnings
        );
    }
}
