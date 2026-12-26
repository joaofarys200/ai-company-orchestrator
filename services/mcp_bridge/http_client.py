"""Spec-compliant Model Context Protocol (MCP) Streamable HTTP / JSON-RPC 2.0 client.

Invoked exclusively by the Rust Tauri core AFTER `ssrf_guard::validate_and_resolve_remote_url`
has validated the target endpoint and `PermissionGateway` has authorized any mutating tool call.
Supports both direct JSON responses (`application/json`) and SSE streams (`text/event-stream`).
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

MCP_PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "jarvis-os", "version": "0.1.0"}


def _scrub_headers(text: str, headers: dict[str, str] | None) -> str:
    out = str(text or "")
    if headers:
        for val in headers.values():
            clean = str(val or "").strip()
            for token in (clean, clean.removeprefix("Bearer ").strip()):
                if len(token) >= 8:
                    out = out.replace(token, "[REDACTED_TOKEN]")
    out = re.sub(r"(?i)bearer\s+[a-z0-9._\-]{10,}", "Bearer [REDACTED_TOKEN]", out)
    return out


def _parse_mcp_http_body(resp: httpx.Response, expected_id: int | None = None) -> dict[str, Any]:
    ctype = (resp.headers.get("content-type") or "").lower()
    text = resp.text or ""
    if "text/event-stream" in ctype or text.lstrip().startswith("event:") or text.lstrip().startswith("data:"):
        last_obj: dict[str, Any] | None = None
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("data:"):
                continue
            payload_str = stripped[len("data:"):].strip()
            if not payload_str or payload_str == "[DONE]":
                continue
            try:
                obj = json.loads(payload_str)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                last_obj = obj
                if expected_id is not None and obj.get("id") == expected_id:
                    return obj
        if last_obj is not None:
            return last_obj
        raise RuntimeError("Resposta SSE MCP vazia ou sem eventos JSON-RPC válidos.")

    if not text.strip():
        return {}
    data = resp.json()
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and (expected_id is None or item.get("id") == expected_id):
                return item
        return data[0] if data and isinstance(data[0], dict) else {}
    if not isinstance(data, dict):
        raise RuntimeError("Servidor MCP devolveu payload não-objeto JSON.")
    return data


async def _send_rpc(
    client: httpx.AsyncClient,
    url: str,
    base_headers: dict[str, str],
    session_id: str | None,
    payload: dict[str, Any],
    *,
    expect_response: bool = True,
) -> tuple[dict[str, Any], str | None]:
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **base_headers,
    }
    if session_id:
        req_headers["Mcp-Session-Id"] = session_id

    resp = await client.post(url, json=payload, headers=req_headers)
    next_session = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id") or session_id

    if resp.status_code >= 400:
        err_preview = _scrub_headers(resp.text[:350], base_headers)
        raise RuntimeError(f"Servidor MCP devolveu HTTP {resp.status_code}: {err_preview}")

    if not expect_response or resp.status_code == 202:
        return {}, next_session

    rpc_id = payload.get("id") if isinstance(payload.get("id"), int) else None
    parsed = _parse_mcp_http_body(resp, expected_id=rpc_id)
    if "error" in parsed and parsed["error"]:
        err = parsed["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise RuntimeError(f"Erro JSON-RPC MCP: {_scrub_headers(str(msg), base_headers)}")
    return parsed, next_session


async def discover_mcp_http_server(
    *,
    url: str,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    """Perform MCP initialize + tools/list + resources/list handshake over Streamable HTTP."""
    safe_headers = {str(k): str(v) for k, v in (headers or {}).items() if str(k).strip()}
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(max(3.0, min(float(timeout_seconds), 45.0))),
            follow_redirects=False,
        ) as client:
            init_resp, session_id = await _send_rpc(
                client,
                url,
                safe_headers,
                None,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {"roots": {"listChanged": False}},
                        "clientInfo": CLIENT_INFO,
                    },
                },
            )
            init_result = init_resp.get("result") if isinstance(init_resp.get("result"), dict) else {}

            # Best-effort initialized notification
            try:
                _, session_id = await _send_rpc(
                    client,
                    url,
                    safe_headers,
                    session_id,
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    expect_response=False,
                )
            except Exception:
                pass

            tools_resp, session_id = await _send_rpc(
                client,
                url,
                safe_headers,
                session_id,
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            tools_res = tools_resp.get("result") if isinstance(tools_resp.get("result"), dict) else {}
            tools = tools_res.get("tools") if isinstance(tools_res.get("tools"), list) else []

            resources: list[dict[str, Any]] = []
            try:
                res_resp, _ = await _send_rpc(
                    client,
                    url,
                    safe_headers,
                    session_id,
                    {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
                )
                res_obj = res_resp.get("result") if isinstance(res_resp.get("result"), dict) else {}
                if isinstance(res_obj.get("resources"), list):
                    resources = res_obj["resources"]
            except Exception:
                resources = []

            return {
                "ok": True,
                "protocol_version": str(init_result.get("protocolVersion") or MCP_PROTOCOL_VERSION),
                "server_info": init_result.get("serverInfo") if isinstance(init_result.get("serverInfo"), dict) else {},
                "tools": tools,
                "resources": resources,
                "latency_ms": int((time.monotonic() - t0) * 1000),
            }
    except Exception as exc:
        raise RuntimeError(_scrub_headers(str(exc), safe_headers)) from exc


async def call_mcp_http_tool(
    *,
    url: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """Execute a real MCP `tools/call` over Streamable HTTP after handshake."""
    safe_headers = {str(k): str(v) for k, v in (headers or {}).items() if str(k).strip()}
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(max(3.0, min(float(timeout_seconds), 60.0))),
            follow_redirects=False,
        ) as client:
            _, session_id = await _send_rpc(
                client,
                url,
                safe_headers,
                None,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": CLIENT_INFO,
                    },
                },
            )
            try:
                _, session_id = await _send_rpc(
                    client,
                    url,
                    safe_headers,
                    session_id,
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    expect_response=False,
                )
            except Exception:
                pass

            call_resp, _ = await _send_rpc(
                client,
                url,
                safe_headers,
                session_id,
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": str(tool_name),
                        "arguments": dict(arguments or {}),
                    },
                },
            )
            result = call_resp.get("result") if isinstance(call_resp.get("result"), dict) else {}
            content = result.get("content") if isinstance(result.get("content"), list) else []
            is_error = bool(result.get("isError", False))
            return {
                "ok": not is_error,
                "is_error": is_error,
                "content": content,
                "structured_content": result.get("structuredContent"),
                "raw_result": result,
                "latency_ms": int((time.monotonic() - t0) * 1000),
            }
    except Exception as exc:
        raise RuntimeError(_scrub_headers(str(exc), safe_headers)) from exc
