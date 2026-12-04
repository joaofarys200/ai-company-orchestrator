//! Deterministic, code-execution-free condition evaluation and template interpolation.

use serde::{Deserialize, Serialize};
use serde_json::Value;

const MAX_CONDITION_DEPTH: usize = 16;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ComparisonOp {
    Equals,
    NotEquals,
    Contains,
    NotContains,
    StartsWith,
    EndsWith,
    Gt,
    Gte,
    Lt,
    Lte,
    Exists,
    NotExists,
    IsEmpty,
    NotEmpty,
    InList,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ComparisonRule {
    pub path: String,
    pub op: ComparisonOp,
    #[serde(default)]
    pub value: Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ConditionExpr {
    All { rules: Vec<ConditionExpr> },
    Any { rules: Vec<ConditionExpr> },
    Not { rule: Box<ConditionExpr> },
    Compare(ComparisonRule),
}

/// Resolves a dot/index path (e.g. `steps.fetch.output.issues.0.title` or `steps.fetch.output.issues.length`)
/// against a workflow execution context JSON object.
pub fn resolve_context_path<'a>(context: &'a Value, path: &str) -> Option<&'a Value> {
    let trimmed = path.trim();
    if trimmed.is_empty() {
        return Some(context);
    }

    let mut current = context;
    for segment in trimmed.split('.') {
        if segment.is_empty() {
            continue;
        }
        match current {
            Value::Object(map) => {
                if let Some(next) = map.get(segment) {
                    current = next;
                } else {
                    return None;
                }
            }
            Value::Array(arr) => {
                let idx: usize = segment.parse().ok()?;
                current = arr.get(idx)?;
            }
            _ => return None,
        }
    }
    Some(current)
}

/// Evaluates path resolution including virtual `.length` property on arrays/strings/objects.
pub fn resolve_value_or_length(context: &Value, path: &str) -> Value {
    let trimmed = path.trim();
    if let Some(val) = resolve_context_path(context, trimmed) {
        return val.clone();
    }
    if let Some(prefix) = trimmed.strip_suffix(".length") {
        if let Some(target) = resolve_context_path(context, prefix) {
            return match target {
                Value::Array(arr) => Value::from(arr.len() as u64),
                Value::String(s) => Value::from(s.chars().count() as u64),
                Value::Object(map) => Value::from(map.len() as u64),
                _ => Value::Null,
            };
        }
    }
    Value::Null
}

pub fn evaluate_condition(expr: &ConditionExpr, context: &Value) -> Result<bool, String> {
    eval_recursive(expr, context, 0)
}

fn eval_recursive(expr: &ConditionExpr, context: &Value, depth: usize) -> Result<bool, String> {
    if depth > MAX_CONDITION_DEPTH {
        return Err("Condition nesting exceeds maximum allowed depth".to_string());
    }
    match expr {
        ConditionExpr::All { rules } => {
            for r in rules {
                if !eval_recursive(r, context, depth + 1)? {
                    return Ok(false);
                }
            }
            Ok(true)
        }
        ConditionExpr::Any { rules } => {
            if rules.is_empty() {
                return Ok(false);
            }
            for r in rules {
                if eval_recursive(r, context, depth + 1)? {
                    return Ok(true);
                }
            }
            Ok(false)
        }
        ConditionExpr::Not { rule } => Ok(!eval_recursive(rule, context, depth + 1)?),
        ConditionExpr::Compare(rule) => eval_comparison(rule, context),
    }
}

fn eval_comparison(rule: &ComparisonRule, context: &Value) -> Result<bool, String> {
    let lhs = resolve_value_or_length(context, &rule.path);
    let rhs = &rule.value;

    let result = match rule.op {
        ComparisonOp::Exists => !lhs.is_null(),
        ComparisonOp::NotExists => lhs.is_null(),
        ComparisonOp::IsEmpty => is_value_empty(&lhs),
        ComparisonOp::NotEmpty => !is_value_empty(&lhs),
        ComparisonOp::Equals => values_equal(&lhs, rhs),
        ComparisonOp::NotEquals => !values_equal(&lhs, rhs),
        ComparisonOp::Contains => value_contains(&lhs, rhs),
        ComparisonOp::NotContains => !value_contains(&lhs, rhs),
        ComparisonOp::StartsWith => match (value_as_string(&lhs), value_as_string(rhs)) {
            (Some(l), Some(r)) => l.starts_with(&r),
            _ => false,
        },
        ComparisonOp::EndsWith => match (value_as_string(&lhs), value_as_string(rhs)) {
            (Some(l), Some(r)) => l.ends_with(&r),
            _ => false,
        },
        ComparisonOp::Gt => compare_numbers(&lhs, rhs).map(|o| o.is_gt()).unwrap_or(false),
        ComparisonOp::Gte => compare_numbers(&lhs, rhs).map(|o| o.is_ge()).unwrap_or(false),
        ComparisonOp::Lt => compare_numbers(&lhs, rhs).map(|o| o.is_lt()).unwrap_or(false),
        ComparisonOp::Lte => compare_numbers(&lhs, rhs).map(|o| o.is_le()).unwrap_or(false),
        ComparisonOp::InList => match rhs {
            Value::Array(items) => items.iter().any(|item| values_equal(&lhs, item)),
            _ => false,
        },
    };
    Ok(result)
}

fn is_value_empty(val: &Value) -> bool {
    match val {
        Value::Null => true,
        Value::String(s) => s.trim().is_empty(),
        Value::Array(arr) => arr.is_empty(),
        Value::Object(map) => map.is_empty(),
        _ => false,
    }
}

fn values_equal(lhs: &Value, rhs: &Value) -> bool {
    if lhs == rhs {
        return true;
    }
    if let (Some(a), Some(b)) = (as_f64(lhs), as_f64(rhs)) {
        return (a - b).abs() < f64::EPSILON;
    }
    if let (Some(a), Some(b)) = (value_as_string(lhs), value_as_string(rhs)) {
        return a == b;
    }
    false
}

fn value_contains(lhs: &Value, rhs: &Value) -> bool {
    match lhs {
        Value::String(s) => value_as_string(rhs).map(|n| s.contains(&n)).unwrap_or(false),
        Value::Array(arr) => arr.iter().any(|item| values_equal(item, rhs)),
        Value::Object(map) => value_as_string(rhs)
            .map(|k| map.contains_key(&k))
            .unwrap_or(false),
        _ => false,
    }
}

fn as_f64(val: &Value) -> Option<f64> {
    match val {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        Value::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
        _ => None,
    }
}

fn compare_numbers(lhs: &Value, rhs: &Value) -> Option<std::cmp::Ordering> {
    let a = as_f64(lhs)?;
    let b = as_f64(rhs)?;
    a.partial_cmp(&b)
}

fn value_as_string(val: &Value) -> Option<String> {
    match val {
        Value::Null => None,
        Value::String(s) => Some(s.clone()),
        Value::Bool(b) => Some(b.to_string()),
        Value::Number(n) => Some(n.to_string()),
        other => Some(other.to_string()),
    }
}

/// Evaluates `config` forms of either `ConditionExpr` JSON or simplified `{ path, op, value }`.
pub fn evaluate_node_condition(config: &Value, context: &Value) -> Result<bool, String> {
    if let Some(expr_val) = config.get("condition") {
        if let Ok(expr) = serde_json::from_value::<ConditionExpr>(expr_val.clone()) {
            return evaluate_condition(&expr, context);
        }
        if let Ok(rule) = serde_json::from_value::<ComparisonRule>(expr_val.clone()) {
            return eval_comparison(&rule, context);
        }
    }

    if let (Some(path), Some(op_raw)) = (
        config.get("path").and_then(Value::as_str),
        config.get("operator").or_else(|| config.get("op")).and_then(Value::as_str),
    ) {
        let op = parse_operator(op_raw)?;
        let value = config.get("value").cloned().unwrap_or(Value::Null);
        return eval_comparison(
            &ComparisonRule {
                path: path.to_string(),
                op,
                value,
            },
            context,
        );
    }

    Err("IF/ELSE condition node requires `condition` expression or `path` + `operator`".to_string())
}

pub fn parse_operator(raw: &str) -> Result<ComparisonOp, String> {
    match raw.trim().to_ascii_lowercase().as_str() {
        "equals" | "eq" | "==" => Ok(ComparisonOp::Equals),
        "not_equals" | "ne" | "!=" => Ok(ComparisonOp::NotEquals),
        "contains" => Ok(ComparisonOp::Contains),
        "not_contains" => Ok(ComparisonOp::NotContains),
        "starts_with" => Ok(ComparisonOp::StartsWith),
        "ends_with" => Ok(ComparisonOp::EndsWith),
        "gt" | ">" => Ok(ComparisonOp::Gt),
        "gte" | ">=" => Ok(ComparisonOp::Gte),
        "lt" | "<" => Ok(ComparisonOp::Lt),
        "lte" | "<=" => Ok(ComparisonOp::Lte),
        "exists" => Ok(ComparisonOp::Exists),
        "not_exists" => Ok(ComparisonOp::NotExists),
        "is_empty" => Ok(ComparisonOp::IsEmpty),
        "not_empty" => Ok(ComparisonOp::NotEmpty),
        "in_list" | "in" => Ok(ComparisonOp::InList),
        other => Err(format!("Unsupported comparison operator `{other}`")),
    }
}

/// Renders `{{path.to.field}}` placeholders deterministically without arbitrary code evaluation.
pub fn render_template(template: &str, context: &Value) -> String {
    let mut out = String::with_capacity(template.len());
    let mut rest = template;
    while let Some(start) = rest.find("{{") {
        out.push_str(&rest[..start]);
        let after_open = &rest[start + 2..];
        if let Some(end) = after_open.find("}}") {
            let key = after_open[..end].trim();
            let resolved = resolve_value_or_length(context, key);
            if let Some(rendered) = value_as_string(&resolved) {
                out.push_str(&rendered);
            }
            rest = &after_open[end + 2..];
        } else {
            out.push_str("{{");
            rest = after_open;
        }
    }
    out.push_str(rest);
    out
}

/// Recursively interpolates all string values inside a JSON value.
pub fn render_json_templates(val: &Value, context: &Value) -> Value {
    match val {
        Value::String(s) => {
            if s.contains("{{") && s.contains("}}") {
                Value::String(render_template(s, context))
            } else {
                Value::String(s.clone())
            }
        }
        Value::Array(arr) => Value::Array(arr.iter().map(|v| render_json_templates(v, context)).collect()),
        Value::Object(map) => {
            let mut next = serde_json::Map::new();
            for (k, v) in map {
                next.insert(k.clone(), render_json_templates(v, context));
            }
            Value::Object(next)
        }
        other => other.clone(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn evaluates_compound_conditions_and_array_lengths() {
        let ctx = json!({
            "steps": {
                "gh_scan": {
                    "output": {
                        "issues": [{"id": 1, "severity": "high"}, {"id": 2, "severity": "low"}],
                        "tests_passed": false
                    }
                }
            }
        });

        let expr = ConditionExpr::All {
            rules: vec![
                ConditionExpr::Compare(ComparisonRule {
                    path: "steps.gh_scan.output.issues.length".into(),
                    op: ComparisonOp::Gt,
                    value: json!(1),
                }),
                ConditionExpr::Compare(ComparisonRule {
                    path: "steps.gh_scan.output.tests_passed".into(),
                    op: ComparisonOp::Equals,
                    value: json!(false),
                }),
            ],
        };
        assert!(evaluate_condition(&expr, &ctx).unwrap());

        let empty_check = json!({ "path": "steps.gh_scan.output.missing", "operator": "is_empty" });
        assert!(evaluate_node_condition(&empty_check, &ctx).unwrap());
    }

    #[test]
    fn renders_mustache_templates_safely() {
        let ctx = json!({
            "trigger": { "repo": "jarvis-os" },
            "steps": { "devon": { "output": { "summary": "Fixed 2 bugs" } } }
        });
        let text = "Repo={{trigger.repo}}; Summary={{steps.devon.output.summary}}";
        assert_eq!(render_template(text, &ctx), "Repo=jarvis-os; Summary=Fixed 2 bugs");
    }
}
