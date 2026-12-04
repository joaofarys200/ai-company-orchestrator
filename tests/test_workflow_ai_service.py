"""Integration & contract tests for WorkflowAiService, ModelExecutionService, domain_bridge, and SSRF HTTP."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpcore
import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.model_harness import (  # noqa: E402
    GeminiOpenAIProvider,
    ModelHarness,
    ModelResponse,
    ModelResponseStatus,
    OllamaChatProvider,
    ProviderRegistry,
)
from backend.services.model_service import ModelExecutionService  # noqa: E402
from backend.services.workflow_ai_service import (  # noqa: E402
    GENERATE_DAG_SCHEMA,
    INTERVIEW_BACKGROUND_ENRICH_SCHEMA,
    INTERVIEW_DELTA_COMPACT_SCHEMA,
    INTERVIEW_FIRST_QUESTION_SCHEMA,
    INTERVIEW_INCREMENTAL_SCHEMA,
    INTERVIEW_PLAN_SCHEMA,
    INTERVIEW_SCHEMA,
    MAX_HTTP_RESPONSE_BYTES,
    MODIFY_WORKFLOW_SCHEMA,
    PROPOSE_NODE_SCHEMA,
    WorkflowAiService,
    _CONFIG_ENTRY_SCHEMA,
    _EDGE_ITEM_SCHEMA,
    _NODE_ITEM_SCHEMA,
    _PinnedIpAsyncTransport,
    _verify_public_resolution,
    validate_strict_json_schema,
)
from workers.common.domain_bridge import DomainWorkerRuntime  # noqa: E402
from workers.common.stdio_rpc import WorkerContext, _ActiveTask  # noqa: E402


def _ollama_harness_from_replies(
    replies: list[str | Exception],
    *,
    gemini_replies: list[str | Exception] | None = None,
    captured_requests: list[tuple[str, dict]] | None = None,
) -> ModelHarness:
    ollama_queue = list(replies)

    async def ollama_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if captured_requests is not None:
            captured_requests.append(("ollama", body))
        item = ollama_queue.pop(0)
        if isinstance(item, Exception):
            raise item
        if body.get("stream"):
            chunk = {
                "message": {"role": "assistant", "content": item, "tool_calls": []},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 10,
                "eval_count": 15,
            }
            return httpx.Response(200, content=(json.dumps(chunk) + "\n").encode("utf-8"))
        return httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": item, "tool_calls": []},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 10,
                "eval_count": 15,
            },
        )

    providers: list = [
        OllamaChatProvider(
            base_url="http://127.0.0.1:21439",
            default_model="qwen3.5:9b",
            transport=httpx.MockTransport(ollama_handler),
        )
    ]
    if gemini_replies is not None:
        gemini_queue = list(gemini_replies)

        async def gemini_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if captured_requests is not None:
                captured_requests.append(("gemini", body))
            item = gemini_queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"content": item}}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 12, "total_tokens": 20},
                },
            )

        providers.append(
            GeminiOpenAIProvider(
                api_key="test-gemini-key",
                base_url="https://gemini.invalid/v1beta/openai",
                default_model="gemini-2.5-flash",
                transport=httpx.MockTransport(gemini_handler),
            )
        )

    return ModelHarness(ProviderRegistry(providers))


class _RecordingNetworkStream(httpcore.AsyncNetworkStream):
    """Fake TCP/TLS stream recording TLS SNI hostname, outgoing wire HTTP, and bounded chunk reads."""

    def __init__(self, response_chunks: list[bytes], *, abort_after_bytes: int | None = None) -> None:
        self._chunks = list(response_chunks)
        self._buf = bytearray()
        self._abort_after_bytes = abort_after_bytes
        self.pulled_bytes = 0
        self.written_bytes = bytearray()
        self.tls_server_hostnames: list[str | None] = []
        self.tls_check_hostname: list[bool] = []
        self.closed = False

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.written_bytes.extend(buffer)

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        while not self._buf and self._chunks:
            chunk = self._chunks.pop(0)
            self.pulled_bytes += len(chunk)
            if self._abort_after_bytes is not None and self.pulled_bytes > self._abort_after_bytes:
                raise AssertionError(
                    f"HTTP reader pulled {self.pulled_bytes} bytes exceeding cap {self._abort_after_bytes}"
                )
            self._buf.extend(chunk)
        if not self._buf:
            return b""
        out = bytes(self._buf[:max_bytes])
        del self._buf[:max_bytes]
        return out

    async def start_tls(
        self,
        ssl_context,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.tls_server_hostnames.append(server_hostname)
        self.tls_check_hostname.append(bool(ssl_context.check_hostname))
        return self

    def get_extra_info(self, info: str):
        return None

    async def aclose(self) -> None:
        self.closed = True


class _RecordingNetworkBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, attempts_plan: list[Exception | _RecordingNetworkStream]) -> None:
        self._plan = list(attempts_plan)
        self.connect_calls: list[tuple[str, int]] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ) -> httpcore.AsyncNetworkStream:
        self.connect_calls.append((host, port))
        outcome = self._plan.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def connect_unix_socket(self, path: str, timeout=None, socket_options=None):
        raise AssertionError("connect_unix_socket must never be invoked")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class TestWorkflowAiServiceContracts(unittest.TestCase):
    def test_all_schemas_satisfy_gemini_strict_mode_recursively(self) -> None:
        for schema in (
            _CONFIG_ENTRY_SCHEMA,
            _NODE_ITEM_SCHEMA,
            _EDGE_ITEM_SCHEMA,
            INTERVIEW_SCHEMA,
            INTERVIEW_PLAN_SCHEMA,
            INTERVIEW_INCREMENTAL_SCHEMA,
            INTERVIEW_FIRST_QUESTION_SCHEMA,
            INTERVIEW_BACKGROUND_ENRICH_SCHEMA,
            INTERVIEW_DELTA_COMPACT_SCHEMA,
            GENERATE_DAG_SCHEMA,
            MODIFY_WORKFLOW_SCHEMA,
            PROPOSE_NODE_SCHEMA,
        ):
            validate_strict_json_schema(schema)

    def test_gemini_provider_sends_strict_valid_schemas_and_real_model_response(self) -> None:
        seen_payloads: list[dict] = []
        ready_reply = {
            "status": "ready",
            "question": None,
            "intent_spec": {
                "trigger_kind": "schedule",
                "trigger_summary": "Todas as segundas às 09:00 UTC",
                "steps": ["Consultar PRs", "Auditar com Quinn"],
                "agents": ["quinn"],
                "approvals_needed": False,
                "output_targets": ["output.report"],
                "constraints": ["Sem escrita sem aprovação"],
            },
        }
        harness = _ollama_harness_from_replies(
            [],
            gemini_replies=[json.dumps(ready_reply)],
            captured_requests=[],
        )

        # Wrap Gemini transport to inspect exact strict schema envelope
        orig_gemini = harness.providers.get("gemini")
        orig_transport = orig_gemini.transport

        async def spying_gemini(request: httpx.Request) -> httpx.Response:
            seen_payloads.append(json.loads(request.content))
            return await orig_transport.handle_async_request(request)

        orig_gemini.transport = httpx.MockTransport(spying_gemini)
        svc = WorkflowAiService(harness)

        with patch.dict(os.environ, {"ORCHESTRATOR_MODE": "gemini", "GEMINI_API_KEY": "test-gemini-key"}):
            out = asyncio.run(svc.ai_interview({"name": "GH", "objective": "Monitor PRs"}))

        self.assertEqual(out["status"], "ready")
        self.assertIsNone(out["question"])
        self.assertEqual(out["intent_spec"]["trigger_kind"], "schedule")
        self.assertEqual(len(seen_payloads), 1)
        rf = seen_payloads[0]["response_format"]
        self.assertEqual(rf["type"], "json_schema")
        self.assertIs(rf["json_schema"]["strict"], True)
        validate_strict_json_schema(rf["json_schema"]["schema"])

    def test_four_structured_flows_and_agent_step_via_real_model_harness_and_responses(self) -> None:
        interview_reply = {
            "status": "needs_info",
            "question": {
                "id": "q1_repo",
                "prompt": "Que repositórios GitHub pretendes analisar?",
                "field_type": "text",
                "required": True,
                "options": None,
                "placeholder": "owner/repo",
                "default_value": None,
                "help_text": "Indica no formato owner/repo",
            },
            "intent_spec": None,
        }
        generate_reply = {
            "summary": "Análise semanal GitHub + transform",
            "definition": {
                "nodes": [
                    {
                        "node_key": "sched",
                        "node_type": "trigger.schedule",
                        "category": "trigger",
                        "label": "Semanal",
                        "description": "",
                        "config_entries": [
                            {"key": "schedule_mode", "value": "cron", "value_is_json": False},
                            {"key": "cron_expr", "value": "0 9 * * 1", "value_is_json": False},
                        ],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 1000,
                    },
                    {
                        "node_key": "proj",
                        "node_type": "data.transform",
                        "category": "data",
                        "label": "Projetar",
                        "description": "",
                        "config_entries": [
                            {
                                "key": "mapping",
                                "value": json.dumps({"ok": True, "source": "{{steps.sched.output}}"}),
                                "value_is_json": True,
                            },
                        ],
                        "timeout_secs": 30,
                        "retry_max": 1,
                        "retry_backoff_ms": 500,
                    },
                ],
                "edges": [
                    {
                        "source_node_key": "sched",
                        "source_port": "out",
                        "target_node_key": "proj",
                        "target_port": "in",
                        "condition_label": None,
                    }
                ],
            },
        }
        modify_reply = {
            "change_summary": "Aumentar timeout",
            "rationale": "Mais margem para transform.",
            "proposed_definition": generate_reply["definition"],
        }
        propose_safe_reply = {
            "decision": "propose_new",
            "matched_type_id": None,
            "configuration_hint": None,
            "rationale": "Composição reutilizável",
            "proposed_node": {
                "type_id": "custom.metric_digest",
                "name": "Metric Digest",
                "category": "custom",
                "description": "Fetch JSON and notify",
                "is_builtin": True,  # Intentionally adversarial; service must coerce False
                "input_ports": [{"name": "in", "label": "In", "schema_type": "any", "required": False}],
                "output_ports": [{"name": "out", "label": "Out", "schema_type": "json", "required": False}],
                "params": [
                    {
                        "key": "url",
                        "label": "URL",
                        "field_type": "text",
                        "required": True,
                        "options": [],
                        "help_text": "HTTPS endpoint",
                    }
                ],
                "required_permissions": ["network.http"],
                "capabilities": ["metrics"],
                "primitive_pipeline": [
                    {
                        "primitive_type": "integration.http_request",
                        "config_template_entries": [
                            {"key": "url", "value": "{{params.url}}", "value_is_json": False},
                            {"key": "method", "value": "GET", "value_is_json": False},
                        ],
                    }
                ],
            },
        }
        propose_unsafe_reply = {
            **propose_safe_reply,
            "proposed_node": {
                **propose_safe_reply["proposed_node"],
                "type_id": "custom.arbitrary_exec",
                "primitive_pipeline": [
                    {
                        "primitive_type": "shell.arbitrary_code",
                        "config_template_entries": [],
                    }
                ],
            },
        }
        agent_json_reply = {"verdict": "ok"}
        captured: list[tuple[str, dict]] = []

        harness = _ollama_harness_from_replies(
            [
                json.dumps(interview_reply),
                json.dumps(generate_reply),
                json.dumps(modify_reply),
                json.dumps(propose_safe_reply),
                json.dumps(propose_unsafe_reply),
                json.dumps(agent_json_reply),
                "Relatório markdown final da Quinn",
            ],
            captured_requests=captured,
        )
        svc = WorkflowAiService(harness)

        with patch.dict(os.environ, {"ORCHESTRATOR_MODE": "local", "OLLAMA_NUM_CTX": "12288"}):
            out1 = asyncio.run(svc.ai_interview({"name": "GH", "objective": "Monitor PRs", "history": [], "node_library": []}))
            self.assertEqual(out1["status"], "needs_info")
            self.assertEqual(out1["question"]["id"], "q1_repo")

            out2 = asyncio.run(svc.ai_generate({"name": "GH", "objective": "Monitor PRs"}))
            self.assertEqual(
                out2["definition"]["nodes"][0]["config"],
                {"schedule_mode": "cron", "cron_expr": "0 9 * * 1"},
            )
            self.assertEqual(
                out2["definition"]["nodes"][1]["config"],
                {"mapping": {"ok": True, "source": "{{steps.sched.output}}"}},
            )
            self.assertNotIn("config_entries", out2["definition"]["nodes"][0])

            out3 = asyncio.run(
                svc.ai_modify(
                    {
                        "workflow_name": "GH",
                        "instruction": "Adjust",
                        "current_definition": out2["definition"],
                    }
                )
            )
            self.assertEqual(out3["change_summary"], "Aumentar timeout")
            self.assertIn("config", out3["proposed_definition"]["nodes"][0])

            out4 = asyncio.run(
                svc.ai_propose_node(
                    {
                        "capability_description": "Fetch metrics",
                        "allowed_primitives": ["integration.http_request", "data.transform"],
                    }
                )
            )
            self.assertIs(out4["proposed_node"]["is_builtin"], False)
            self.assertEqual(
                out4["proposed_node"]["primitive_pipeline"][0]["config_template"],
                {"url": "{{params.url}}", "method": "GET"},
            )

            with self.assertRaises(RuntimeError):
                asyncio.run(
                    svc.ai_propose_node(
                        {
                            "capability_description": "Run custom command",
                            "allowed_primitives": ["integration.http_request", "data.transform"],
                        }
                    )
                )

            agent_res_json = asyncio.run(
                svc.execute_agent_step(
                    {
                        "agent_id": "auto",
                        "task_kind": "REVIEW",
                        "prompt": "Audita este código",
                        "upstream": {"tests": {"passed": True}},
                        "output_format": "json",
                    }
                )
            )
            self.assertEqual(agent_res_json["agent_id"], "quinn")
            self.assertEqual(agent_res_json["provider"], "ollama")
            self.assertEqual(agent_res_json["model"], "qwen3.5:9b")
            self.assertEqual(agent_res_json["data"], {"verdict": "ok"})

            agent_res_text = asyncio.run(
                svc.execute_agent_step(
                    {
                        "agent_id": "quinn",
                        "task_kind": "REVIEW",
                        "prompt": "Resume em markdown",
                        "upstream": {},
                        "output_format": "text",
                    }
                )
            )
            self.assertEqual(agent_res_text["provider"], "ollama")
            self.assertEqual(agent_res_text["model"], "qwen3.5:9b")
            self.assertEqual(agent_res_text["data"], "Relatório markdown final da Quinn")

        # Verify centralized ModelExecutionService configuration (`OLLAMA_NUM_CTX`) reached provider payload
        self.assertEqual(captured[0][0], "ollama")
        self.assertEqual(captured[0][1]["options"]["num_ctx"], 12288)

    def test_model_harness_recovery_and_strict_schema_rejects_negative_integers(self) -> None:
        bad_node_reply = {
            "summary": "Invalid retry_max",
            "definition": {
                "nodes": [
                    {
                        "node_key": "t",
                        "node_type": "trigger.manual",
                        "category": "trigger",
                        "label": "Start",
                        "description": "",
                        "config_entries": [],
                        "timeout_secs": None,
                        "retry_max": -1,
                        "retry_backoff_ms": 1000,
                    },
                    {
                        "node_key": "n",
                        "node_type": "output.notify",
                        "category": "output",
                        "label": "Notify",
                        "description": "",
                        "config_entries": [],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 1000,
                    },
                ],
                "edges": [
                    {
                        "source_node_key": "t",
                        "source_port": "out",
                        "target_node_key": "n",
                        "target_port": "in",
                        "condition_label": None,
                    }
                ],
            },
        }
        good_node_reply = json.loads(json.dumps(bad_node_reply))
        good_node_reply["definition"]["nodes"][0]["retry_max"] = 2

        harness = _ollama_harness_from_replies([json.dumps(bad_node_reply), json.dumps(good_node_reply)])
        svc = WorkflowAiService(harness)
        with patch.dict(os.environ, {"ORCHESTRATOR_MODE": "local"}):
            res = asyncio.run(svc.ai_generate({"name": "Retry", "objective": "Test recovery"}))
        self.assertEqual(res["definition"]["nodes"][0]["retry_max"], 2)

        # Also prove both attempts failing raises cleanly without masking ModelResponse errors
        failing_harness = _ollama_harness_from_replies([json.dumps(bad_node_reply), json.dumps(bad_node_reply)])
        svc_fail = WorkflowAiService(failing_harness)
        with patch.dict(os.environ, {"ORCHESTRATOR_MODE": "local"}):
            with self.assertRaises(RuntimeError):
                asyncio.run(svc_fail.ai_generate({"name": "Fail", "objective": "Test rejection"}))

    def test_failover_respects_allow_external_fallback_policy(self) -> None:
        reply_json = json.dumps(
            {
                "status": "ready",
                "question": None,
                "intent_spec": {
                    "trigger_kind": "manual",
                    "trigger_summary": "Manual",
                    "steps": ["Notify"],
                    "agents": [],
                    "approvals_needed": False,
                    "output_targets": ["output.notify"],
                    "constraints": [],
                },
            }
        )
        req_stub = httpx.Request("POST", "http://127.0.0.1:21439/api/chat")

        # 1. Privacy policy default: ALLOW_EXTERNAL_FALLBACK=false blocks Ollama -> Gemini failover
        seen_blocked: list[tuple[str, dict]] = []
        harness_blocked = _ollama_harness_from_replies(
            [
                httpx.ConnectError("Ollama offline", request=req_stub),
                httpx.ConnectError("Ollama offline", request=req_stub),
            ],
            gemini_replies=[reply_json],
            captured_requests=seen_blocked,
        )
        svc_blocked = WorkflowAiService(ModelExecutionService(harness_blocked))
        with patch.dict(
            os.environ,
            {"ORCHESTRATOR_MODE": "local", "ALLOW_EXTERNAL_FALLBACK": "false", "GEMINI_API_KEY": "secret"},
        ):
            with self.assertRaises(RuntimeError) as ctx_err:
                asyncio.run(svc_blocked.ai_interview({"name": "T", "objective": "Obj"}))
        self.assertIn("bloqueado por política", str(ctx_err.exception).lower())
        self.assertEqual([prov for prov, _ in seen_blocked], ["ollama", "ollama"])

        # 2. Explicit opt-in: ALLOW_EXTERNAL_FALLBACK=true enables Ollama -> Gemini with Gemini's own model
        seen_allowed: list[tuple[str, dict]] = []
        harness_allowed = _ollama_harness_from_replies(
            [
                httpx.ConnectError("Ollama offline", request=req_stub),
                httpx.ConnectError("Ollama offline", request=req_stub),
            ],
            gemini_replies=[reply_json],
            captured_requests=seen_allowed,
        )
        svc_allowed = WorkflowAiService(ModelExecutionService(harness_allowed))
        with patch.dict(
            os.environ,
            {
                "ORCHESTRATOR_MODE": "local",
                "ALLOW_EXTERNAL_FALLBACK": "true",
                "GEMINI_API_KEY": "secret",
                "GEMINI_CREW_MODEL": "gemini/gemini-2.5-flash",
                "OLLAMA_MODEL": "qwen3.5:9b",
            },
        ):
            out = asyncio.run(svc_allowed.ai_interview({"name": "T", "objective": "Obj"}))
        self.assertEqual(out["status"], "ready")
        self.assertEqual([prov for prov, _ in seen_allowed], ["ollama", "ollama", "gemini"])
        self.assertEqual(seen_allowed[2][1]["model"], "gemini-2.5-flash")

        # 3. Cloud primary with Gemini failure auto-downgrades Gemini -> Ollama via ModelHarness
        seen_cloud: list[tuple[str, dict]] = []
        gem_req = httpx.Request("POST", "https://gemini.invalid/v1beta/openai/chat/completions")
        harness_cloud = _ollama_harness_from_replies(
            [reply_json],
            gemini_replies=[httpx.ConnectError("Gemini unreachable", request=gem_req)],
            captured_requests=seen_cloud,
        )
        svc_cloud = WorkflowAiService(ModelExecutionService(harness_cloud))
        with patch.dict(os.environ, {"ORCHESTRATOR_MODE": "gemini", "GEMINI_API_KEY": "secret"}):
            out_cloud = asyncio.run(svc_cloud.ai_interview({"name": "T", "objective": "Obj"}))
        self.assertEqual(out_cloud["status"], "ready")
        self.assertEqual([prov for prov, _ in seen_cloud], ["gemini", "ollama"])

    def test_domain_bridge_rpc_model_execute_uses_real_model_response_fields(self) -> None:
        harness = _ollama_harness_from_replies(
            [
                "plain response",
                '{"answer": 42}',
                '{"answer": 99}',
            ]
        )
        rt = DomainWorkerRuntime("ai", project_root=PROJECT_ROOT)
        rt._services = SimpleNamespace(model_harness=harness)

        def make_ctx(rid: str) -> WorkerContext:
            server = SimpleNamespace(writer=SimpleNamespace(send_stream_chunk=lambda *_a, **_kw: None))
            return WorkerContext(request_id=rid, server=server, active_task=_ActiveTask(request_id=rid))

        res_text = asyncio.run(
            rt.rpc_model_execute(
                make_ctx("r1"),
                {"provider": "ollama", "model": "qwen3.5:9b", "user_prompt": "hi", "output_format": "text"},
            )
        )
        self.assertEqual(res_text["provider"], "ollama")
        self.assertEqual(res_text["model"], "qwen3.5:9b")
        self.assertEqual(res_text["raw_text"], "plain response")
        self.assertEqual(res_text["structured_output"], "plain response")
        self.assertNotIn("parsed_json", res_text)

        res_json = asyncio.run(
            rt.rpc_model_execute(
                make_ctx("r2"),
                {"provider": "ollama", "model": "qwen3.5:9b", "user_prompt": "hi", "output_format": "json"},
            )
        )
        self.assertEqual(res_json["structured_output"], {"answer": 42})

        res_schema = asyncio.run(
            rt.rpc_model_execute(
                make_ctx("r3"),
                {
                    "provider": "ollama",
                    "model": "qwen3.5:9b",
                    "user_prompt": "hi",
                    "output_format": "json_schema",
                    "schema": {
                        "type": "object",
                        "required": ["answer"],
                        "additionalProperties": False,
                        "properties": {"answer": {"type": "integer"}},
                    },
                },
            )
        )
        self.assertEqual(res_schema["structured_output"], {"answer": 99})

        # Verify ModelResponse contract assumption directly
        sample = ModelResponse(request_id="x", status=ModelResponseStatus.SUCCEEDED)
        self.assertFalse(hasattr(sample, "parsed_json"))
        self.assertFalse(hasattr(sample, "model_name"))
        self.assertFalse(hasattr(sample, "provider_name"))

    def test_ssrf_blocks_internal_obfuscated_credentials_and_bad_pinned_ips(self) -> None:
        harness = _ollama_harness_from_replies([])
        svc = WorkflowAiService(harness)

        for blocked_host in ("localhost", "sub.localhost", "api.internal", "printer.local"):
            with self.assertRaises(ValueError):
                _verify_public_resolution(blocked_host, 443)

        bad_urls = [
            "http://127.0.0.1/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://100.64.0.1/internal",
            "http://198.18.0.1/bench",
            "http://0.0.0.0/root",
            "http://[::ffff:127.0.0.1]/admin",
            "http://[fc00::1]/ula",
            "http://2130706433/decimal",
            "http://0x7f000001/hex",
            "https://user:pass@example.com/secret",
            "file:///C:/Windows/win.ini",
        ]
        for url in bad_urls:
            with self.assertRaises(ValueError, msg=f"Should block {url}"):
                asyncio.run(svc.execute_ssrf_safe_http({"url": url, "method": "GET"}))

        for bad_pinned in ([], ["127.0.0.1"], ["10.0.0.2"], ["100.64.1.5"], ["not-an-ip"]):
            with self.assertRaises(ValueError, msg=f"Should reject pinned_ips={bad_pinned!r}"):
                asyncio.run(
                    svc.execute_ssrf_safe_http(
                        {"url": "https://api.github.com/repos/a/b", "pinned_ips": bad_pinned}
                    )
                )

    def test_http_pins_ip_without_second_dns_disables_trust_env_and_redirects_and_streams_cap(self) -> None:
        harness = _ollama_harness_from_replies([])
        svc = WorkflowAiService(harness)

        # 1. Pinned IP connect test + zero DNS lookups + TLS SNI/Host + trust_env=False (ignores env proxy)
        json_body = b'[{"id": 123}]'
        wire_ok = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(json_body)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + json_body
        )
        ok_stream = _RecordingNetworkStream([wire_ok])
        backend = _RecordingNetworkBackend([httpcore.ConnectError("first IP down"), ok_stream])

        with patch.object(
            svc,
            "_build_ssrf_http_transport",
            side_effect=lambda *, host, port, pinned_ips: _PinnedIpAsyncTransport(
                expected_host=host,
                expected_port=port,
                pinned_ips=pinned_ips,
                inner_backend=backend,
            ),
        ), patch(
            "socket.getaddrinfo",
            side_effect=AssertionError("DNS resolution must NOT run when valid pinned_ips are supplied"),
        ), patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://127.0.0.1:9999",
                "HTTPS_PROXY": "http://127.0.0.1:9999",
                "ALL_PROXY": "http://127.0.0.1:9999",
            },
        ):
            res = asyncio.run(
                svc.execute_ssrf_safe_http(
                    {
                        "url": "https://api.github.com/repos/octocat/hello/pulls",
                        "method": "GET",
                        "pinned_ips": ["93.184.216.34", "93.184.216.35"],
                        "normalize_github": True,
                    }
                )
            )

        self.assertEqual(res["status_code"], 200)
        self.assertFalse(res["truncated"])
        self.assertEqual(res["items"], [{"id": 123}])
        self.assertEqual(res["count"], 1)
        # TCP socket connected directly to pinned IPs (never hostname)
        self.assertEqual(backend.connect_calls, [("93.184.216.34", 443), ("93.184.216.35", 443)])
        # TLS verified original hostname for SNI and certificate matching
        self.assertEqual(ok_stream.tls_server_hostnames, ["api.github.com"])
        self.assertEqual(ok_stream.tls_check_hostname, [True])
        # Wire HTTP request preserved Host header
        self.assertIn(b"host: api.github.com\r\n", ok_stream.written_bytes.lower())

        # 2. Verify redirects are NOT followed (302 pointing to 127.0.0.1 does not trigger second request)
        wire_redir = (
            b"HTTP/1.1 302 Found\r\n"
            b"Location: http://127.0.0.1:8080/internal\r\n"
            b"Content-Length: 0\r\n"
            b"Connection: close\r\n\r\n"
        )
        redir_stream = _RecordingNetworkStream([wire_redir])
        redir_backend = _RecordingNetworkBackend([redir_stream])
        with patch.object(
            svc,
            "_build_ssrf_http_transport",
            side_effect=lambda *, host, port, pinned_ips: _PinnedIpAsyncTransport(
                expected_host=host,
                expected_port=port,
                pinned_ips=pinned_ips,
                inner_backend=redir_backend,
            ),
        ):
            redir_res = asyncio.run(
                svc.execute_ssrf_safe_http(
                    {
                        "url": "https://api.github.com/redirect",
                        "pinned_ips": ["93.184.216.34"],
                    }
                )
            )
        self.assertEqual(redir_res["status_code"], 302)
        self.assertEqual(len(redir_backend.connect_calls), 1)

        # 3. Streaming byte cap stops iteration during read before buffering full oversized response
        chunk_size = 64 * 1024
        oversized_chunks = [b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n"] + [
            b"A" * chunk_size for _ in range(32)  # 2 MiB body
        ]
        # Abort if reader attempts to pull >= 1.25 MiB (strictly below full 2 MiB payload)
        cap_stream = _RecordingNetworkStream(
            oversized_chunks,
            abort_after_bytes=MAX_HTTP_RESPONSE_BYTES + 2 * chunk_size,
        )
        cap_backend = _RecordingNetworkBackend([cap_stream])
        with patch.object(
            svc,
            "_build_ssrf_http_transport",
            side_effect=lambda *, host, port, pinned_ips: _PinnedIpAsyncTransport(
                expected_host=host,
                expected_port=port,
                pinned_ips=pinned_ips,
                inner_backend=cap_backend,
            ),
        ):
            cap_res = asyncio.run(
                svc.execute_ssrf_safe_http(
                    {
                        "url": "http://example.org/huge.txt",
                        "pinned_ips": ["93.184.216.34"],
                    }
                )
            )
        self.assertTrue(cap_res["truncated"])
        self.assertIsNone(cap_res["json"])
        self.assertEqual(len(cap_res["text"]), MAX_HTTP_RESPONSE_BYTES)
        self.assertTrue(cap_stream.closed)

        # 4. When pinned_ips is omitted, resolves DNS ONCE and pins that resolved public IP in TCP connect
        single_dns_stream = _RecordingNetworkStream(
            [b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"]
        )
        single_dns_backend = _RecordingNetworkBackend([single_dns_stream])
        dns_calls: list[str] = []

        def fake_getaddrinfo(host, port, *_args, **_kwargs):
            dns_calls.append(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.99", port))]

        with patch.object(
            svc,
            "_build_ssrf_http_transport",
            side_effect=lambda *, host, port, pinned_ips: _PinnedIpAsyncTransport(
                expected_host=host,
                expected_port=port,
                pinned_ips=pinned_ips,
                inner_backend=single_dns_backend,
            ),
        ), patch("socket.getaddrinfo", side_effect=fake_getaddrinfo):
            res_once = asyncio.run(svc.execute_ssrf_safe_http({"url": "https://example.com/ping", "method": "GET"}))
        self.assertEqual(dns_calls, ["example.com"])
        self.assertEqual(single_dns_backend.connect_calls, [("93.184.216.99", 443)])
        self.assertEqual(res_once["text"], "ok")

    def test_ai_interview_repairs_null_question_when_status_needs_info(self) -> None:
        captured: list[tuple[str, dict]] = []
        null_first_reply = json.dumps({"status": "needs_info", "question": None, "intent_spec": None})
        repaired_reply = json.dumps(
            {
                "status": "needs_info",
                "question": {
                    "id": "q_freq",
                    "prompt": "A que horas queres receber o resumo diário?",
                    "field_type": "text",
                    "required": True,
                    "options": None,
                    "placeholder": "08:30",
                    "default_value": "08:30",
                    "help_text": "Define o horário pretendido.",
                },
                "intent_spec": None,
            }
        )
        harness = _ollama_harness_from_replies([null_first_reply, repaired_reply], captured_requests=captured)
        svc = WorkflowAiService(ModelExecutionService(harness))

        out = asyncio.run(
            svc.ai_interview(
                {
                    "name": "Resumo",
                    "objective": "Enviar resumo diário",
                    "history": [],
                    "node_library": [{"type_id": "trigger.manual", "name": "Manual", "required_params": []}],
                    "repo_context": {},
                }
            )
        )
        self.assertEqual(out["status"], "needs_info")
        self.assertIsInstance(out["question"], dict)
        self.assertEqual(out["question"]["id"], "q_freq")
        self.assertEqual(len(captured), 2)

    def test_interview_plan_filters_technical_questions_and_pre_plans_queue(self) -> None:
        captured: list[tuple[str, dict]] = []
        plan_reply = {
            "status": "needs_info",
            "question": {
                "id": "q_cli_vs_agent",
                "slot_key": "execution_method",
                "category": "functional",
                "prompt": "Para descarregar os vídeos, escolhe entre CLI (yt-dlp) ou Agente Playwright?",
                "field_type": "single_choice",
                "required": True,
                "options": [
                    {"value": "cli", "label": "CLI", "description": "Usa yt-dlp"},
                    {"value": "agent", "label": "Agente", "description": "Usa browser"},
                ],
                "placeholder": None,
                "default_value": "cli",
                "help_text": None,
                "safe_default": "cli",
            },
            "queued_questions": [
                {
                    "id": "q_cli_cmd",
                    "slot_key": "cli_command",
                    "category": "functional",
                    "prompt": "Qual é o comando exato da ferramenta CLI que devo usar?",
                    "field_type": "text",
                    "required": True,
                    "options": None,
                    "placeholder": "yt-dlp",
                    "default_value": None,
                    "help_text": None,
                    "safe_default": None,
                },
                {
                    "id": "q_excel",
                    "slot_key": "input_excel_path",
                    "category": "indispensable",
                    "prompt": "Qual é o ficheiro Excel que contém os links?",
                    "field_type": "text",
                    "required": True,
                    "options": None,
                    "placeholder": "C:/Dados/links.xlsx",
                    "default_value": None,
                    "help_text": "Indica o caminho do Excel.",
                    "safe_default": None,
                },
                {
                    "id": "q_dest",
                    "slot_key": "output_folder",
                    "category": "functional",
                    "prompt": "Em que pasta devo guardar os vídeos?",
                    "field_type": "text",
                    "required": True,
                    "options": None,
                    "placeholder": "Downloads/GTA6",
                    "default_value": "Downloads/GTA6",
                    "help_text": None,
                    "safe_default": "Downloads/GTA6",
                },
            ],
            "technical_decisions": [
                {
                    "topic": "excel_parser",
                    "decision": "Leitura Excel integrada sem perguntar biblioteca ao utilizador",
                    "rationale": "Decisão técnica autónoma.",
                }
            ],
            "intent_spec": None,
        }
        harness = _ollama_harness_from_replies([json.dumps(plan_reply)], captured_requests=captured)
        svc = WorkflowAiService(ModelExecutionService(harness))

        out = asyncio.run(
            svc.ai_interview(
                {
                    "mode": "plan",
                    "name": "Download GTA6",
                    "objective": "Descarregar vídeos de links num Excel",
                    "known_requirements": {},
                    "technical_decisions": [],
                    "node_library": [{"type_id": "trigger.manual", "name": "Manual", "category": "trigger"}],
                }
            )
        )
        self.assertEqual(len(captured), 1)
        self.assertEqual(out["status"], "needs_info")
        self.assertEqual(out["question"]["id"], "q_excel")
        self.assertEqual([q["id"] for q in out["queued_questions"]], ["q_dest"])
        self.assertGreaterEqual(len(out["technical_decisions"]), 3)

    def test_interview_incremental_blocks_duplicate_question_and_preserves_compact_prompt(self) -> None:
        captured: list[tuple[str, dict]] = []
        dup_reply = {
            "status": "needs_info",
            "resolution_status": "answered",
            "question": {
                "id": "q_excel",
                "slot_key": "input_excel_path",
                "category": "indispensable",
                "prompt": "Qual é o ficheiro Excel que contém os links?",
                "field_type": "text",
                "required": True,
                "options": None,
                "placeholder": None,
                "default_value": None,
                "help_text": None,
                "safe_default": None,
            },
            "technical_decisions": [],
            "intent_spec": None,
        }
        harness = _ollama_harness_from_replies([json.dumps(dup_reply)], captured_requests=captured)
        svc = WorkflowAiService(ModelExecutionService(harness))

        out = asyncio.run(
            svc.ai_interview(
                {
                    "mode": "incremental_step",
                    "name": "Download GTA6",
                    "objective": "Descarregar vídeos",
                    "active_question": {"id": "q_excel", "prompt": "Qual é o ficheiro Excel que contém os links?"},
                    "user_answer": "C:/Dados/links.xlsx",
                    "reason": "test",
                    "known_requirements": {"input_excel_path": "C:/Dados/links.xlsx"},
                    "already_asked_ids": ["q_excel"],
                    "already_asked_prompts": ["Qual é o ficheiro Excel que contém os links?"],
                    "pending_questions": [],
                }
            )
        )
        self.assertEqual(len(captured), 1)
        # Incremental mode must NOT re-ask repeated question unless contradiction
        self.assertEqual(out["status"], "ready")
        self.assertIsNone(out["question"])
        self.assertIsInstance(out["intent_spec"], dict)

    def test_first_question_background_enrich_and_delta_compact_skip_harness_rules_and_normalize_options(self) -> None:
        captured: list[tuple[str, dict]] = []
        fq_reply = {
            "status": "needs_info",
            "question": {
                "id": "q_start_1",
                "slot_key": "trigger_mode",
                "category": "functional",
                "prompt": "Como desejas iniciar o workflow?",
                "field_type": "single_choice",
                "options": ["Manual", "Diário"],
                "placeholder": None,
                "safe_default": "Manual",
            },
            "remaining_slots": ["output_folder"],
            "technical_summary": "Execução CLI autónoma com yt-dlp.",
            "intent_summary": "Descarregar vídeos do Excel.",
        }
        bg_reply = {
            "queued_questions": [
                {
                    "id": "q_dup",
                    "slot_key": "trigger_mode",
                    "category": "functional",
                    "prompt": "Como desejas iniciar o workflow?",
                    "field_type": "text",
                    "options": None,
                    "placeholder": None,
                    "safe_default": None,
                },
                {
                    "id": "q_out",
                    "slot_key": "output_folder",
                    "category": "functional",
                    "prompt": "Qual a pasta de destino?",
                    "field_type": "text",
                    "options": None,
                    "placeholder": "Downloads/GTA6",
                    "safe_default": "Downloads/GTA6",
                },
            ],
            "technical_decisions": [
                {"topic": "excel", "decision": "Leitura Excel integrada", "rationale": "Autónomo"}
            ],
        }
        delta_reply = {
            "resolution_status": "ready",
            "extracted_value": "auditoria faturas",
            "updated_slot_key": "scope",
            "question": None,
            "tech_decision": "Processar PDFs localmente",
        }
        harness = _ollama_harness_from_replies(
            [json.dumps(fq_reply), json.dumps(bg_reply), json.dumps(delta_reply)],
            captured_requests=captured,
        )
        svc = WorkflowAiService(ModelExecutionService(harness))

        out_fq = asyncio.run(
            svc.ai_interview(
                {
                    "mode": "first_question",
                    "name": "GTA6",
                    "objective": "Ler Excel com ficheiro e salvar vídeos",
                    "known_requirements": {},
                }
            )
        )
        self.assertEqual(out_fq["status"], "needs_info")
        self.assertEqual(out_fq["question"]["options"][0]["label"], "Manual")
        self.assertIn("_telemetry", out_fq)
        # skip_harness_rules=True prevents SHE ENGINE rule injection even though prompt contains "ficheiro"/"salvar"!
        sys_msg_fq = captured[0][1]["messages"][0]["content"]
        self.assertNotIn("SHE ENGINE", sys_msg_fq)

        out_bg = asyncio.run(
            svc.ai_interview(
                {
                    "mode": "background_enrich",
                    "name": "GTA6",
                    "objective": "Ler Excel",
                    "remaining_slots": ["output_folder"],
                    "already_asked_ids": ["q_start_1"],
                    "already_asked_prompts": ["Como desejas iniciar o workflow?"],
                    "node_library": [{"type_id": "trigger.manual", "name": "Manual", "category": "trigger"}],
                }
            )
        )
        # Duplicate q_start_1 prompt stripped by background_enrich filter
        self.assertEqual([q["id"] for q in out_bg["queued_questions"]], ["q_out"])

        out_delta = asyncio.run(
            svc.ai_interview(
                {
                    "mode": "delta_compact",
                    "name": "GTA6",
                    "objective": "Ler Excel",
                    "active_question": {"id": "q_out", "prompt": "Qual a pasta de destino?"},
                    "user_answer": "Afinal quero auditoria de faturas",
                    "known_requirements": {},
                    "already_asked_ids": ["q_out"],
                    "already_asked_prompts": ["Qual a pasta de destino?"],
                }
            )
        )
        self.assertEqual(out_delta["status"], "ready")
        self.assertEqual(out_delta["extracted_value"], "auditoria faturas")
        self.assertIn("_telemetry", out_delta)
        self.assertNotIn("SHE ENGINE", captured[2][1]["messages"][0]["content"])

    def test_ssrf_blocks_obfuscated_ports_zone_fec0_localdomain_single_label_and_bad_scheme(self) -> None:
        svc = WorkflowAiService(ModelExecutionService(_ollama_harness_from_replies(["ok"])))
        blocked_urls = [
            "http://localhost/admin",
            "http://sub.localhost./admin",
            "http://127.1/secret",
            "http://0177.0.0.1/secret",
            "http://0x7f.0.0.1/secret",
            "http://0x7f.1/secret",
            "http://[::1]/secret",
            "http://[fe80::1%25eth0]/",
            "http://[fec0::1]/",
            "http://[64:ff9b::127.0.0.1]/",
            "https://93.184.216.34:22/",
            "http://93.184.216.34:6379/",
            "http://1.1.1.1:11434/api/tags",
            "http://api.github.com\\@127.0.0.1/",
            "http://%31%32%37.0.0.1/",
            "http://myhost.localdomain/",
            "http://redis/",
            "gopher://127.0.0.1:6379/_INFO",
            "ftp://example.com/file",
        ]
        for url in blocked_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    asyncio.run(svc.execute_ssrf_safe_http({"url": url, "method": "GET"}))

    def test_ai_generate_skips_harness_rules_handles_mustache_value_is_json_and_returns_telemetry(self) -> None:
        captured: list[tuple[str, dict]] = []
        reply = {
            "summary": "Lê Excel e guarda resumo.",
            "definition": {
                "nodes": [
                    {
                        "node_key": "start",
                        "node_type": "trigger.manual",
                        "category": "trigger",
                        "label": "Iniciar",
                        "description": "",
                        "config_entries": [{"key": "default_payload", "value": None, "value_is_json": False}],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 0,
                    },
                    {
                        "node_key": "save",
                        "node_type": "data.store",
                        "category": "data",
                        "label": "Guardar",
                        "description": "",
                        "config_entries": [
                            {"key": "title", "value": "Resumo", "value_is_json": False},
                            {"key": "output_format", "value": "json", "value_is_json": True},
                            {"key": "content_template", "value": "{{steps.start.output}}", "value_is_json": True},
                        ],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 0,
                    },
                ],
                "edges": [
                    {
                        "source_node_key": "start",
                        "source_port": "out",
                        "target_node_key": "save",
                        "target_port": "in",
                        "condition_label": None,
                    }
                ],
            },
        }
        harness = _ollama_harness_from_replies([json.dumps(reply)], captured_requests=captured)
        svc = WorkflowAiService(ModelExecutionService(harness))

        out = asyncio.run(
            svc.ai_generate(
                {
                    "name": "Excel Safe",
                    "objective": "Ler ficheiro Excel e salvar JSON.",
                    "history": [{"question": "Q", "answer": "A"}],
                    "spec": {
                        "goal": "Ler Excel e salvar",
                        "requirements": {"excel_path": "links.xlsx"},
                        "constraints": ["excel_path=links.xlsx", "Sem retries longos"],
                    },
                    "node_library": [
                        {
                            "type_id": "trigger.manual",
                            "name": "Manual",
                            "description": "Início manual",
                            "output_ports": ["out"],
                            "required_params": [],
                            "param_keys": ["default_payload"],
                            "param_options": {},
                        }
                    ],
                }
            )
        )
        self.assertIn("_telemetry", out)
        self.assertIn("normalization_duration_ms", out["_telemetry"])
        self.assertEqual(out["definition"]["nodes"][0]["config"], {})
        self.assertEqual(
            out["definition"]["nodes"][1]["config"],
            {"title": "Resumo", "output_format": "json", "content_template": "{{steps.start.output}}"},
        )
        sys_msg = captured[0][1]["messages"][0]["content"]
        self.assertNotIn("SHE ENGINE", sys_msg)
        # Redundant history dropped when structured requirements exist
        self.assertNotIn('"history":', captured[0][1]["messages"][1]["content"])

    def test_ai_generate_cancellation_aborts_prefill_and_releases_gpu_lock(self) -> None:
        from backend.model_harness.providers.ollama import _OLLAMA_GPU_SEM

        started = asyncio.Event()
        cancelled_flag = False

        class SlowPrefillStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                started.set()
                await asyncio.sleep(5.0)
                yield b"{}\n"

        async def slow_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=SlowPrefillStream())

        harness = ModelHarness(
            ProviderRegistry(
                providers=(
                    OllamaChatProvider(
                        base_url="http://127.0.0.1:21439",
                        default_model="qwen3.5:9b",
                        transport=httpx.MockTransport(slow_handler),
                    ),
                )
            )
        )
        svc = WorkflowAiService(ModelExecutionService(harness))

        async def _scenario() -> None:
            nonlocal cancelled_flag
            task = asyncio.create_task(
                svc.ai_generate(
                    {
                        "name": "Cancel Prefill",
                        "objective": "Test prefill cancellation",
                        "node_library": [],
                    },
                    cancellation_check=lambda: cancelled_flag,
                )
            )
            await asyncio.wait_for(started.wait(), timeout=2.0)
            cancelled_flag = True
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)

        asyncio.run(_scenario())
        # Verify GPU semaphore was cleanly released upon cancellation.
        acquired = _OLLAMA_GPU_SEM.acquire(blocking=False)
        self.assertTrue(acquired)
        if acquired:
            _OLLAMA_GPU_SEM.release()

    def test_streaming_node_counter_progress_and_worker_task_cancel_propagation(self) -> None:
        from backend.services.workflow_ai_service import _StreamingNodeArrayCounter

        reply_obj = {
            "summary": "Fluxo streaming validado.",
            "definition": {
                "nodes": [
                    {
                        "node_key": "trig",
                        "node_type": "trigger.manual",
                        "category": "trigger",
                        "label": "Início",
                        "description": "",
                        "config_entries": [],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 0,
                    },
                    {
                        "node_key": "out",
                        "node_type": "output.notification",
                        "category": "output",
                        "label": "Notificar",
                        "description": "",
                        "config_entries": [{"key": "title", "value": "OK", "value_is_json": False}],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 0,
                    },
                ],
                "edges": [
                    {
                        "source_node_key": "trig",
                        "source_port": "out",
                        "target_node_key": "out",
                        "target_port": "in",
                        "condition_label": None,
                    }
                ],
            },
        }
        raw_reply = json.dumps(reply_obj, ensure_ascii=False, separators=(",", ":"))
        counter = _StreamingNodeArrayCounter()
        observed_counts: list[int] = []
        for idx in range(0, len(raw_reply), 17):
            observed_counts.append(counter.feed(raw_reply[idx : idx + 17]))
        self.assertEqual(observed_counts[-1], 2)

        async def _stream_chunks_and_cancel() -> None:
            class ChunkedStream(httpx.AsyncByteStream):
                async def __aiter__(self):
                    mid = len(raw_reply) // 2
                    c1 = {
                        "message": {"role": "assistant", "content": raw_reply[:mid], "tool_calls": []},
                        "done": False,
                    }
                    yield (json.dumps(c1) + "\n").encode("utf-8")
                    await asyncio.sleep(5.0)

            async def handler(_request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, stream=ChunkedStream())

            harness = ModelHarness(
                ProviderRegistry(
                    providers=(
                        OllamaChatProvider(
                            base_url="http://127.0.0.1:21439",
                            default_model="qwen3.5:9b",
                            transport=httpx.MockTransport(handler),
                        ),
                    )
                )
            )
            svc = WorkflowAiService(ModelExecutionService(harness))
            progress_events: list[tuple[str, str, dict]] = []
            cancel_flag = False

            def on_prog(stage: str, msg: str, meta: dict) -> None:
                progress_events.append((stage, msg, dict(meta)))

            task = asyncio.create_task(
                svc.ai_generate(
                    {
                        "name": "Stream Cancel",
                        "objective": "Stream then cancel",
                        "node_library": [],
                    },
                    cancellation_check=lambda: cancel_flag,
                    progress_callback=on_prog,
                )
            )
            for _ in range(40):
                if any(ev[2].get("nodes_detected", 0) >= 1 for ev in progress_events):
                    break
                await asyncio.sleep(0.025)
            cancel_flag = True
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)
            self.assertTrue(any(ev[0] == "ai_inference" for ev in progress_events))
            self.assertTrue(any(ev[2].get("nodes_detected", 0) >= 1 for ev in progress_events))
            for _, _, meta in progress_events:
                self.assertEqual(meta.get("quantifiable"), False)
                self.assertNotIn("percent", meta)

        asyncio.run(_stream_chunks_and_cancel())

    def test_domain_bridge_worker_rpc_server_propagates_task_cancel_and_progress(self) -> None:
        import io
        import tempfile
        from workers.common.stdio_rpc import ProtocolFrameWriter, WorkerRpcServer

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_buf = io.StringIO()
                writer = ProtocolFrameWriter(out_buf)
                server = WorkerRpcServer(worker_type="ai", writer=writer)

                class HangingStream(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        c1 = {
                            "message": {
                                "role": "assistant",
                                "content": '{"summary":"Partial","definition":{"nodes":[{"node_key":"n1","node_type":"trigger.manual","category":"trigger","label":"T","description":"","config_entries":[],"timeout_secs":null,"retry_max":0,"retry_backoff_ms":0}',
                                "tool_calls": [],
                            },
                            "done": False,
                        }
                        yield (json.dumps(c1) + "\n").encode("utf-8")
                        await asyncio.sleep(5.0)

                async def handler(_request: httpx.Request) -> httpx.Response:
                    return httpx.Response(200, stream=HangingStream())

                harness = ModelHarness(
                    ProviderRegistry(
                        providers=(
                            OllamaChatProvider(
                                base_url="http://127.0.0.1:21439",
                                default_model="qwen3.5:9b",
                                transport=httpx.MockTransport(handler),
                            ),
                        )
                    )
                )
                runtime = DomainWorkerRuntime("ai", project_root=tmpdir)
                runtime._services = SimpleNamespace(model_harness=harness)
                server.register("workflow.ai_generate", runtime.rpc_workflow_ai_generate)

                job = asyncio.create_task(
                    server._run_request(
                        "rpc-gen-cancel-1",
                        "workflow.ai_generate",
                        runtime.rpc_workflow_ai_generate,
                        {"name": "BridgeCancel", "objective": "Test bridge cancel", "node_library": []},
                    )
                )
                for _ in range(50):
                    frames = [
                        json.loads(line)
                        for line in out_buf.getvalue().splitlines()
                        if line.strip()
                    ]
                    if any(
                        f.get("method") == "task.progress"
                        and f.get("params", {}).get("metadata", {}).get("nodes_detected", 0) >= 1
                        for f in frames
                    ):
                        break
                    await asyncio.sleep(0.02)

                # Simulate incoming task.cancel frame setting _active_tasks cancel_event
                active = server._active_tasks.get("rpc-gen-cancel-1")
                self.assertIsNotNone(active)
                active.cancel_reason = "user_cancelled"
                active.cancel_event.set()

                await asyncio.wait_for(job, timeout=2.0)
                self.assertNotIn("rpc-gen-cancel-1", server._active_tasks)

                frames = [
                    json.loads(line)
                    for line in out_buf.getvalue().splitlines()
                    if line.strip()
                ]
                prog_frames = [f for f in frames if f.get("method") == "task.progress"]
                self.assertTrue(len(prog_frames) >= 1)
                self.assertEqual(prog_frames[-1]["params"]["stage"], "ai_inference")
                self.assertEqual(prog_frames[-1]["params"]["metadata"]["nodes_detected"], 1)

                resp_frames = [f for f in frames if f.get("id") == "rpc-gen-cancel-1"]
                self.assertEqual(len(resp_frames), 1)
                self.assertEqual(resp_frames[0]["result"]["status"], "cancelled")

        asyncio.run(_run())

    def test_ai_modify_and_generate_detect_and_repair_trigger_edges_cycles_and_readonly_vault(self) -> None:
        from backend.services.workflow_ai_service import _detect_structural_dag_errors

        # 1. Exact cycle detection excludes non-cycle downstream nodes (n1, o1)
        cycle_def = {
            "nodes": [
                {"node_key": "m1", "node_type": "trigger.manual", "category": "trigger", "config": {}},
                {"node_key": "r1", "node_type": "agent.quinn", "category": "ai_agent", "config": {}},
                {"node_key": "d1", "node_type": "logic.if_else", "category": "logic", "config": {}},
                {"node_key": "a1", "node_type": "agent.devon", "category": "ai_agent", "config": {}},
                {"node_key": "m2", "node_type": "data.transform", "category": "data", "config": {}},
                {"node_key": "n1", "node_type": "output.notification", "category": "output", "config": {}},
                {"node_key": "o1", "node_type": "output.report", "category": "output", "config": {}},
            ],
            "edges": [
                {"source_node_key": "m1", "source_port": "out", "target_node_key": "r1", "target_port": "in"},
                {"source_node_key": "r1", "source_port": "out", "target_node_key": "d1", "target_port": "in"},
                {"source_node_key": "d1", "source_port": "true", "target_node_key": "a1", "target_port": "in"},
                {"source_node_key": "a1", "source_port": "out", "target_node_key": "m2", "target_port": "in"},
                {"source_node_key": "m2", "source_port": "out", "target_node_key": "r1", "target_port": "in"},
                {"source_node_key": "d1", "source_port": "false", "target_node_key": "n1", "target_port": "in"},
                {"source_node_key": "n1", "source_port": "out", "target_node_key": "o1", "target_port": "in"},
            ],
        }
        cyc_errs = _detect_structural_dag_errors(cycle_def)
        self.assertTrue(any(e["code"] == "DAG_CYCLE_DETECTED" for e in cyc_errs))
        cyc_msg = next(e["message"] for e in cyc_errs if e["code"] == "DAG_CYCLE_DETECTED")
        self.assertIn("a1, d1, m2, r1", cyc_msg)
        self.assertNotIn("n1", cyc_msg)
        self.assertNotIn("o1", cyc_msg)

        # 2. ai_modify repairs EDGE_INTO_TRIGGER (n4 -> n5 where n5 is trigger.manual) automatically
        bad_trigger_modify = {
            "change_summary": "Adicionar loop Trigger",
            "rationale": "Tentativa inválida",
            "proposed_definition": {
                "nodes": [
                    {
                        "node_key": "n1",
                        "node_type": "trigger.manual",
                        "category": "trigger",
                        "label": "Início",
                        "description": "",
                        "config_entries": [],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 0,
                    },
                    {
                        "node_key": "n4",
                        "node_type": "logic.if_else",
                        "category": "logic",
                        "label": "Repetir?",
                        "description": "",
                        "config_entries": [],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 0,
                    },
                    {
                        "node_key": "n5",
                        "node_type": "trigger.manual",
                        "category": "trigger",
                        "label": "Nova Run",
                        "description": "",
                        "config_entries": [],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 0,
                    },
                ],
                "edges": [
                    {"source_node_key": "n1", "source_port": "out", "target_node_key": "n4", "target_port": "in", "condition_label": None},
                    {"source_node_key": "n4", "source_port": "true", "target_node_key": "n5", "target_port": "in", "condition_label": None},
                ],
            },
        }
        repaired_modify = {
            "change_summary": "Sequência finita com retry",
            "rationale": "DAG acíclico válido",
            "proposed_definition": {
                "nodes": [
                    bad_trigger_modify["proposed_definition"]["nodes"][0],
                    bad_trigger_modify["proposed_definition"]["nodes"][1],
                    {
                        "node_key": "n5",
                        "node_type": "agent.devon",
                        "category": "ai_agent",
                        "label": "Re-verificar Patch",
                        "description": "",
                        "config_entries": [{"key": "prompt", "value": "Re-run checks", "value_is_json": False}],
                        "timeout_secs": None,
                        "retry_max": 1,
                        "retry_backoff_ms": 500,
                    },
                ],
                "edges": [
                    {"source_node_key": "n1", "source_port": "out", "target_node_key": "n4", "target_port": "in", "condition_label": None},
                    {"source_node_key": "n4", "source_port": "true", "target_node_key": "n5", "target_port": "in", "condition_label": None},
                ],
            },
        }

        # 3. ai_generate repairs OBSIDIAN_VAULT_READ_ONLY when external vault is read-only
        bad_obs_generate = {
            "summary": "Criar nota no Vault",
            "definition": {
                "nodes": [
                    bad_trigger_modify["proposed_definition"]["nodes"][0],
                    {
                        "node_key": "obs1",
                        "node_type": "integration.obsidian",
                        "category": "integration",
                        "label": "Criar Nota",
                        "description": "",
                        "config_entries": [
                            {"key": "operation", "value": "create_note", "value_is_json": False},
                            {"key": "note_name", "value": "out.md", "value_is_json": False},
                        ],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 0,
                    },
                ],
                "edges": [
                    {"source_node_key": "n1", "source_port": "out", "target_node_key": "obs1", "target_port": "in", "condition_label": None}
                ],
            },
        }
        repaired_fs_generate = {
            "summary": "Escrever nota na sandbox",
            "definition": {
                "nodes": [
                    bad_trigger_modify["proposed_definition"]["nodes"][0],
                    {
                        "node_key": "fs1",
                        "node_type": "integration.filesystem",
                        "category": "integration",
                        "label": "Escrever Ficheiro",
                        "description": "",
                        "config_entries": [
                            {"key": "operation", "value": "write", "value_is_json": False},
                            {"key": "relative_path", "value": "notes/out.md", "value_is_json": False},
                        ],
                        "timeout_secs": None,
                        "retry_max": 0,
                        "retry_backoff_ms": 0,
                    },
                ],
                "edges": [
                    {"source_node_key": "n1", "source_port": "out", "target_node_key": "fs1", "target_port": "in", "condition_label": None}
                ],
            },
        }

        captured: list[tuple[str, dict]] = []
        harness = _ollama_harness_from_replies(
            [
                json.dumps(bad_trigger_modify),
                json.dumps(repaired_modify),
                json.dumps(bad_obs_generate),
                json.dumps(repaired_fs_generate),
            ],
            captured_requests=captured,
        )
        svc = WorkflowAiService(ModelExecutionService(harness))

        with patch.dict(os.environ, {"ORCHESTRATOR_MODE": "local"}):
            mod_res = asyncio.run(
                svc.ai_modify(
                    {
                        "workflow_name": "Patch Flow",
                        "instruction": "Correr runs, analisar falhas e repetir",
                        "current_definition": {"nodes": [], "edges": []},
                        "repo_context": {"obsidian_vault_read_only": False},
                    }
                )
            )
            self.assertEqual(mod_res["proposed_definition"]["nodes"][2]["node_type"], "agent.devon")
            self.assertTrue(mod_res["_telemetry"]["structural_repair_applied"])

            gen_res = asyncio.run(
                svc.ai_generate(
                    {
                        "name": "Criar Vault",
                        "objective": "Guardar resumo em nota Markdown",
                        "repo_context": {"obsidian_vault_read_only": True},
                    }
                )
            )
            self.assertEqual(gen_res["definition"]["nodes"][1]["node_type"], "integration.filesystem")
            self.assertTrue(gen_res["_telemetry"]["structural_repair_applied"])

        self.assertEqual(len(captured), 4)
        self.assertIn("EDGE_INTO_TRIGGER", captured[1][1]["messages"][1]["content"])
        self.assertIn("OBSIDIAN_VAULT_READ_ONLY", captured[3][1]["messages"][1]["content"])


if __name__ == "__main__":
    unittest.main()
