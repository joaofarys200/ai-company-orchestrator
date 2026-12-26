"""Tests for Continuous Personal Memory, Chat<->MCP Bridge, GeminiToolHub MCP/Memory tools, and OAuth 2.0 PKCE client."""

from __future__ import annotations

import asyncio
import http.server
import json
import socketserver
import threading
from urllib.parse import parse_qs

from services.gemini_tool_hub import GeminiToolHub
from services.mcp_bridge.oauth_client import discover_oauth_metadata, exchange_oauth_code
from services.mcp_chat_bridge import (
    build_mcp_prompt_section,
    derive_jarvis_widget_block_from_mcp,
    extract_mcp_tool_calls,
    strip_mcp_tool_call_markers,
)
from services.personal_memory import (
    detect_explicit_memory_capture,
    format_memories_for_prompt,
)


def test_personal_memory_explicit_capture_and_prompt_formatting() -> None:
    study_mem = detect_explicit_memory_capture(
        "Jarvis, lembra-te que o meu exame de Sistemas Distribuídos é dia 14 de janeiro #exame #raft"
    )
    assert study_mem is not None
    assert study_mem["category"] == "study"
    assert "exame" in study_mem["tags"]
    assert "raft" in study_mem["tags"]
    assert study_mem["importance"] == 4

    pref_mem = detect_explicit_memory_capture(
        "Guarda na memória que prefiro sempre respostas curtas em Português de Portugal."
    )
    assert pref_mem is not None
    assert pref_mem["category"] == "preference"
    assert pref_mem["pinned"] is True

    # Normal conversational questions must NOT be captured as explicit memory directives.
    assert detect_explicit_memory_capture("Como funciona o protocolo Raft?") is None

    block = format_memories_for_prompt(
        [
            {
                "category": "study",
                "title": "Exame de Redes",
                "content": "Exame dia 14 às 09h00.",
                "pinned": True,
            }
        ]
    )
    assert "MEMÓRIA PESSOAL CONTÍNUA" in block
    assert "[Estudo [FIXADA]]" in block
    assert "Exame de Redes" in block


def test_mcp_chat_bridge_extraction_and_auto_widgets() -> None:
    tools = [
        {
            "connector_id": "canva",
            "connector_name": "Canva",
            "tool": {
                "name": "search_designs",
                "description": "Pesquisa designs Canva do utilizador",
                "read_only": True,
                "input_schema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            },
        },
        {
            "connector_id": "github",
            "connector_name": "GitHub",
            "tool": {
                "name": "list_pull_requests",
                "description": "Lista Pull Requests abertos",
                "read_only": True,
                "input_schema": {"type": "object", "properties": {"repo": {"type": "string"}}},
            },
        },
    ]
    prompt_block = build_mcp_prompt_section(tools, "mostra os meus designs no Canva")
    assert "[[MCP_TOOL_CALL]]" in prompt_block
    assert "`canva` (Canva) -> `search_designs` [READ-ONLY]" in prompt_block

    raw_llm = (
        'Vou consultar o Canva:\n'
        '[[MCP_TOOL_CALL]]{"connector_id":"canva","tool_name":"search_designs","arguments":{"query":"arquitetura"}}[[/MCP_TOOL_CALL]]'
    )
    calls = extract_mcp_tool_calls(raw_llm)
    assert len(calls) == 1
    assert calls[0]["connector_id"] == "canva"
    assert calls[0]["tool_name"] == "search_designs"
    assert calls[0]["arguments"] == {"query": "arquitetura"}
    assert strip_mcp_tool_call_markers(raw_llm) == "Vou consultar o Canva:"

    # Canva design outcome -> auto-derives design_preview jarvis-widget block
    canva_widget = derive_jarvis_widget_block_from_mcp(
        "canva",
        "create_design",
        {
            "status": "OK",
            "result": {
                "structured_content": {
                    "title": "Deck Arquitetura JARVIS",
                    "edit_url": "https://www.canva.com/design/DA123/edit",
                    "format": "Apresentação 16:9",
                }
            },
        },
    )
    assert "```jarvis-widget" in canva_widget
    assert '"type": "design_preview"' in canva_widget
    assert "https://www.canva.com/design/DA123/edit" in canva_widget

    # GitHub list outcome -> auto-derives data_table jarvis-widget block
    gh_widget = derive_jarvis_widget_block_from_mcp(
        "github",
        "list_pull_requests",
        {
            "status": "OK",
            "result": {
                "structured_content": {
                    "pull_requests": [
                        {"number": 42, "title": "MCP Hub", "state": "open"},
                        {"number": 43, "title": "Personal Memory", "state": "open"},
                    ]
                }
            },
        },
    )
    assert "```jarvis-widget" in gh_widget
    assert '"type": "data_table"' in gh_widget


def test_gemini_tool_hub_exposes_mcp_and_memory_tools() -> None:
    hub = GeminiToolHub(caller_role="voice")
    names = {spec.name for spec in hub.list_tools()}
    assert {"mcp_list_tools", "mcp_call_tool", "memory_recall", "memory_save"}.issubset(names)

    decls = hub.get_gemini_function_declarations()
    decl_names = {d["name"] for d in decls}
    assert {"mcp_list_tools", "mcp_call_tool", "memory_recall", "memory_save"}.issubset(decl_names)


def test_oauth_discovery_and_pkce_code_exchange_real_http() -> None:
    captured_form: dict[str, list[str]] = {}

    class _OAuthMockHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            base = f"http://127.0.0.1:{self.server.server_address[1]}"
            if self.path == "/.well-known/oauth-authorization-server":
                body = json.dumps(
                    {
                        "authorization_endpoint": f"{base}/authorize",
                        "token_endpoint": f"{base}/token",
                        "scopes_supported": ["designs:read", "designs:write"],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8")
            captured_form.update(parse_qs(raw))
            body = json.dumps(
                {
                    "access_token": "tok_oauth_live_12345",
                    "refresh_token": "rt_oauth_live_67890",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = socketserver.TCPServer(("127.0.0.1", 0), _OAuthMockHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        meta = asyncio.run(
            discover_oauth_metadata(
                mcp_url=f"{base}/mcp",
                connector_id="custom_demo",
                redirect_uri="http://127.0.0.1:55555/oauth/mcp/callback",
            )
        )
        assert meta["authorization_endpoint"] == f"{base}/authorize"
        assert meta["token_endpoint"] == f"{base}/token"
        assert meta["scopes"] == "designs:read designs:write"
        assert meta["discovery_source"] == "rfc8414"

        tok = asyncio.run(
            exchange_oauth_code(
                token_endpoint=f"{base}/token",
                code="auth_code_xyz",
                redirect_uri="http://127.0.0.1:55555/oauth/mcp/callback",
                client_id="jarvis_demo_client",
                code_verifier="dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
            )
        )
        assert tok["access_token"] == "tok_oauth_live_12345"
        assert tok["refresh_token"] == "rt_oauth_live_67890"
        assert captured_form["grant_type"] == ["authorization_code"]
        assert captured_form["code_verifier"] == ["dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"]
    finally:
        httpd.shutdown()
        httpd.server_close()
