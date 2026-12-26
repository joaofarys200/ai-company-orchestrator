"""Chat <-> Native MCP Tool Loop & Generative UI Auto-Visualization Bridge.

Connects `OrchestrationService.run_casual_chat` directly to:
1. Rust `ActionBus` `mcp.list_tools` (read-only discovery, zero secrets in Python).
2. Rust `ActionBus` `mcp.call_tool` (strictly governed by Rust `PermissionGateway` HITL).
3. Native React `jarvis-widget` blocks (zero eval, zero unsafe HTML).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from workers.common.action_bus import ActionBusClient, ActionState

logger = logging.getLogger("jarvis.mcp_chat_bridge")

TOOL_CALL_PATTERN = re.compile(
    r"\[\[MCP_TOOL_CALL\]\]\s*(\{.*?\})\s*\[\[/MCP_TOOL_CALL\]\]",
    re.DOTALL,
)

GENERATIVE_UI_CHAT_GUIDE = (
    "### UI GENERATIVA NA CONVERSA (`jarvis-widget`)\n"
    "Quando a resposta beneficiar claramente de um componente interativo (comparações numéricas, listas/tabelas "
    "de itens/PRs/tarefas, planos com checklist, métricas-chave, pré-visualização de designs Canva/Figma ou diffs de código), "
    "podes incluir 1 ou 2 blocos JSON válidos neste formato exato (NUNCA uses HTML, `<script>` ou JSX):\n"
    "```jarvis-widget\n"
    '{"type":"checklist","title":"Plano","items":[{"id":"1","label":"Passo 1","checked":false,"priority":"alta"}]}\n'
    "```\n"
    "Tipos suportados: `kpi_grid` (`items:[{label,value,delta?,tone?}]`), `chart` (`kind:'bar'|'line', unit?, points:[{label,value,highlight?}]`), "
    "`data_table` (`columns:[{key,label}], rows:[{...}]`), `checklist` (`items:[{id,label,detail?,checked?,priority?}]`), "
    "`design_preview` (`provider?,url?,preview_url?,format?,dimensions?,palette?,tags?`), `code_diff` (`filename?,language?,before,after`). "
    "Em perguntas simples ou conversa curta, responde apenas em texto normal sem forçar widgets."
)


def fetch_enabled_mcp_tools(*, caller_role: str = "ai") -> list[dict[str, Any]]:
    """Queries enabled MCP tools from Rust ActionBus (never returns tokens/secrets)."""
    try:
        bus = ActionBusClient(caller_role=caller_role)
        res = bus.dispatch("mcp.list_tools", {}, timeout_ms=5000)
        if res.state == ActionState.SUCCEEDED and isinstance(res.result, dict):
            raw = res.result.get("tools")
            if isinstance(raw, list):
                return [item for item in raw if isinstance(item, dict)]
    except Exception as exc:
        logger.debug("mcp_chat_bridge.list_tools_unavailable: %s", exc)
    return []


def select_relevant_mcp_tools(
    tools: list[dict[str, Any]],
    prompt: str,
    *,
    max_tools: int = 20,
) -> list[dict[str, Any]]:
    if len(tools) <= max_tools:
        return tools
    q_words = {w for w in re.findall(r"[a-zA-Z0-9_]{3,}", (prompt or "").lower())}

    def _score(item: dict[str, Any]) -> tuple[int, str]:
        tool = item.get("tool") or {}
        hay = " ".join(
            [
                str(item.get("connector_id") or ""),
                str(item.get("connector_name") or ""),
                str(tool.get("name") or ""),
                str(tool.get("description") or ""),
            ]
        ).lower()
        hits = sum(1 for w in q_words if w in hay)
        return (-hits, str(tool.get("name") or ""))

    return sorted(tools, key=_score)[:max_tools]


def build_mcp_prompt_section(tools: list[dict[str, Any]], prompt: str) -> str:
    if not tools:
        return ""
    selected = select_relevant_mcp_tools(tools, prompt, max_tools=20)
    lines = [
        "### CONECTORES MCP ATIVOS (FERRAMENTAS REAIS VIA RUST ACTIONBUS + HITL)",
        "Se o pedido do utilizador precisar de dados ou ações reais de uma destas ferramentas MCP, "
        "emite APENAS o bloco abaixo (sem inventar resultados) para o JARVIS executar a ferramenta real:",
        '[[MCP_TOOL_CALL]]{"connector_id":"<id>","tool_name":"<nome>","arguments":{...}}[[/MCP_TOOL_CALL]]',
        "Ferramentas mutáveis pedirão confirmação humana automática no PermissionGateway antes de executar.",
        "Ferramentas disponíveis agora:",
    ]
    for item in selected:
        cid = str(item.get("connector_id") or "").strip()
        cname = str(item.get("connector_name") or cid).strip()
        tool = item.get("tool") if isinstance(item.get("tool"), dict) else {}
        tname = str(tool.get("name") or "").strip()
        if not cid or not tname:
            continue
        desc = str(tool.get("description") or "").strip().replace("\n", " ")[:140]
        mode = "READ-ONLY" if tool.get("read_only") else "HITL"
        schema = tool.get("input_schema") if isinstance(tool.get("input_schema"), dict) else {}
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req = schema.get("required") if isinstance(schema.get("required"), list) else []
        arg_summary = ", ".join(
            f"{k}{'*' if k in req else ''}" for k in list(props.keys())[:6]
        )
        lines.append(
            f"- `{cid}` ({cname}) -> `{tname}` [{mode}]"
            + (f" args({arg_summary})" if arg_summary else "")
            + (f": {desc}" if desc else "")
        )
    return "\n".join(lines)


def extract_mcp_tool_calls(text: str) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for match in TOOL_CALL_PATTERN.finditer(text or ""):
        raw = match.group(1).strip()
        try:
            parsed = json.loads(raw)
        except Exception:
            continue
        if not isinstance(parsed, dict):
            continue
        cid = str(parsed.get("connector_id") or "").strip()
        tname = str(parsed.get("tool_name") or "").strip()
        args = parsed.get("arguments")
        if cid and tname:
            calls.append(
                {
                    "connector_id": cid,
                    "tool_name": tname,
                    "arguments": args if isinstance(args, dict) else {},
                }
            )
    return calls


def strip_mcp_tool_call_markers(text: str) -> str:
    return TOOL_CALL_PATTERN.sub("", text or "").strip()


def execute_mcp_tool_via_action_bus(
    *,
    connector_id: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    caller_role: str = "ai",
) -> dict[str, Any]:
    """Executes an MCP tool through Rust ActionBus + PermissionGateway HITL."""
    bus = ActionBusClient(caller_role=caller_role)
    res = bus.dispatch(
        "mcp.call_tool",
        {
            "connector_id": connector_id,
            "tool_name": tool_name,
            "arguments": arguments or {},
        },
        timeout_ms=35000,
    )
    payload = res.result if isinstance(res.result, dict) else {}
    if res.state == ActionState.WAITING_APPROVAL or payload.get("awaiting_approval"):
        perm_id = payload.get("permission_request_id") or (
            res.error.details.get("permission_request_id")
            if res.error and isinstance(res.error.details, dict)
            else None
        )
        return {
            "status": "WAITING_APPROVAL",
            "connector_id": connector_id,
            "tool_name": tool_name,
            "permission_request_id": perm_id,
            "message": payload.get("message")
            or (res.error.message if res.error else "Aguarda aprovação humana no PermissionGateway."),
        }
    if res.state == ActionState.SUCCEEDED:
        return {
            "status": "OK",
            "connector_id": connector_id,
            "tool_name": tool_name,
            "result": payload.get("result") or payload,
            "message": payload.get("message"),
        }
    return {
        "status": "DENIED" if res.state == ActionState.REJECTED else "ERROR",
        "connector_id": connector_id,
        "tool_name": tool_name,
        "error_code": res.error.code if res.error else "MCP_TOOL_FAILED",
        "message": res.error.message if res.error else "Falha ao executar ferramenta MCP.",
    }


def _extract_result_object(tool_result: dict[str, Any]) -> Any:
    res = tool_result.get("result")
    if isinstance(res, dict):
        if isinstance(res.get("structured_content"), (dict, list)):
            return res["structured_content"]
        content = res.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    txt = block["text"].strip()
                    if txt.startswith("{") or txt.startswith("["):
                        try:
                            return json.loads(txt)
                        except Exception:
                            pass
    return None


def derive_jarvis_widget_block_from_mcp(
    connector_id: str,
    tool_name: str,
    tool_outcome: dict[str, Any],
) -> str:
    """Produces a deterministic native `jarvis-widget` markdown block from structured MCP outputs."""
    data = _extract_result_object(tool_outcome)
    if data is None:
        return ""

    widget: dict[str, Any] | None = None
    if isinstance(data, dict):
        url = data.get("edit_url") or data.get("design_url") or data.get("url")
        preview = data.get("thumbnail_url") or data.get("preview_url") or data.get("image_url")
        if (
            isinstance(url, str)
            and url.startswith(("https://", "http://"))
            and (
                "canva" in connector_id.lower()
                or "figma" in connector_id.lower()
                or preview
                or "design" in tool_name.lower()
            )
        ):
            widget = {
                "type": "design_preview",
                "title": str(data.get("title") or data.get("name") or f"{connector_id} · {tool_name}")[:120],
                "subtitle": f"MCP `{connector_id}` · `{tool_name}`",
                "provider": connector_id.capitalize(),
                "url": url,
                **({"preview_url": preview} if isinstance(preview, str) and preview.startswith(("https://", "http://")) else {}),
                **({"format": str(data["format"])} if isinstance(data.get("format"), str) else {}),
                **({"dimensions": str(data["dimensions"])} if isinstance(data.get("dimensions"), str) else {}),
            }
        else:
            for list_key in ("items", "designs", "issues", "pull_requests", "results", "files", "pages"):
                arr = data.get(list_key)
                if isinstance(arr, list) and arr and isinstance(arr[0], dict):
                    data = arr
                    break

    if widget is None and isinstance(data, list) and data and isinstance(data[0], dict):
        sample_keys = [
            k
            for k, v in data[0].items()
            if isinstance(v, (str, int, float, bool)) or v is None
        ][:5]
        if sample_keys:
            widget = {
                "type": "data_table",
                "title": f"{connector_id.capitalize()} — {tool_name}",
                "subtitle": f"{len(data)} resultado(s) MCP em tempo real",
                "columns": [{"key": k, "label": k.replace("_", " ").capitalize()} for k in sample_keys],
                "rows": [
                    {k: row.get(k) for k in sample_keys}
                    for row in data[:25]
                    if isinstance(row, dict)
                ],
            }

    if not widget:
        return ""
    return f"\n\n```jarvis-widget\n{json.dumps(widget, ensure_ascii=False)}\n```"
