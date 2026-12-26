"""Unit & loopback integration tests for MCP Streamable HTTP JSON-RPC / SSE client."""

from __future__ import annotations

import asyncio
import http.server
import json
import socketserver
import threading
from typing import Any

from services.mcp_bridge.http_client import (
    _scrub_headers,
    call_mcp_http_tool,
    discover_mcp_http_server,
)


def _start_mock_mcp_http_server() -> tuple[socketserver.TCPServer, str, list[str]]:
    seen_sessions: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            method = body.get("method")
            req_id = body.get("id")
            if self.headers.get("Mcp-Session-Id"):
                seen_sessions.append(str(self.headers.get("Mcp-Session-Id")))

            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return

            if method == "initialize":
                payload = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "serverInfo": {"name": "canva-http-test", "version": "2.0.0"},
                        "capabilities": {"tools": {}},
                    },
                }
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "sess_test_123")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
                return

            if method == "tools/list":
                # Test SSE (`text/event-stream`) framing per Streamable HTTP spec!
                payload = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "tools": [
                            {
                                "name": "search_designs",
                                "description": "Pesquisa designs no Canva",
                                "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
                                "annotations": {"readOnlyHint": True},
                            }
                        ]
                    },
                }
                sse = f"event: message\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)
                return

            if method == "resources/list":
                payload = {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
                return

            if method == "tools/call":
                params = body.get("params") or {}
                payload = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": False,
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "designs": [
                                            {"id": "DAF123", "title": "Apresentação JARVIS OS", "url": "https://www.canva.com/design/DAF123/edit"}
                                        ],
                                        "echo_args": params.get("arguments"),
                                    }
                                ),
                            }
                        ],
                    },
                }
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
                return

            self.send_response(404)
            self.end_headers()

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{port}/mcp", seen_sessions


def test_mcp_http_client_discovers_sse_tools_and_calls_tool_with_session() -> None:
    httpd, url, seen_sessions = _start_mock_mcp_http_server()
    try:
        async def _run() -> None:
            disc = await discover_mcp_http_server(
                url=url,
                headers={"Authorization": "Bearer secret_canva_token_xyz"},
            )
            assert disc["ok"] is True
            assert disc["server_info"]["name"] == "canva-http-test"
            assert len(disc["tools"]) == 1
            assert disc["tools"][0]["name"] == "search_designs"
            assert "sess_test_123" in seen_sessions

            call_res = await call_mcp_http_tool(
                url=url,
                tool_name="search_designs",
                arguments={"query": "JARVIS"},
                headers={"Authorization": "Bearer secret_canva_token_xyz"},
            )
            assert call_res["ok"] is True
            parsed_content = json.loads(call_res["content"][0]["text"])
            assert parsed_content["designs"][0]["title"] == "Apresentação JARVIS OS"
            assert parsed_content["echo_args"]["query"] == "JARVIS"

        asyncio.run(_run())
    finally:
        httpd.shutdown()
        httpd.server_close()

    scrubbed = _scrub_headers(
        "Auth failed for Bearer secret_canva_token_xyz",
        {"Authorization": "Bearer secret_canva_token_xyz"},
    )
    assert "secret_canva_token_xyz" not in scrubbed
    assert "[REDACTED_TOKEN]" in scrubbed
