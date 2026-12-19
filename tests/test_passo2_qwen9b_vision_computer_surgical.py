"""Passo 2 Contract & Unit Tests: qwen3.5:9b Vision, ComputerAgent Set-of-Mark, Surgical AST Patch & Tool Budget."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from backend.model_harness import (
    ExecutionConstraints,
    ExpectedOutput,
    ModelHarness,
    ModelPreferences,
    ModelRequest,
    ModelResponseStatus,
    OllamaChatProvider,
    OutputFormat,
    ProviderRegistry,
    create_default_task_profile_registry,
    prepare_ollama_image,
)
from backend.model_harness.router import ModelRouter
from backend.services.chat_mission_bridge import (
    ChatIntentType,
    ChatMissionBridge,
    ResolvedChatRequest,
)
from backend.services.model_service import ModelExecutionService
from intelligence.coding_session import CodingSessionService
from intelligence.project_context import ProjectContextService
from intelligence.surgical_patch import (
    SurgicalPatchEngine,
    apply_search_replace_blocks,
    extract_surgical_context,
    parse_search_replace_blocks,
    tail_error_lines,
)
from services.computer_agent import (
    COMPUTER_NEXT_ACTION_SCHEMA,
    ComputerAgent,
    build_numbered_targets,
    encode_bounded_preview_data_url,
    render_set_of_mark_image,
)
from services.gemini_tool_hub import (
    LOCAL_DOMAIN_TOOL_BUDGETS,
    GeminiToolHub,
    normalize_tool_budget_mode,
)


def _make_sample_png(width: int = 1600, height: int = 1000, color: tuple[int, int, int] = (28, 36, 52)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    # Paint a contrasting rectangle so visual/dHash/SoM diffs are unmistakable.
    for x in range(min(220, width // 4), min(420, width // 2)):
        for y in range(min(120, height // 4), min(220, height // 2)):
            img.putpixel((x, y), (210, 140, 80))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ── 1. Multimodal Vision in OllamaChatProvider & ModelExecutionService ────────


def test_prepare_ollama_image_resizes_and_bounds_bytes() -> None:
    big_png = _make_sample_png(2048, 1536)
    b64_out = prepare_ollama_image(big_png, max_width=1024, max_bytes=120_000)

    assert not b64_out.startswith("data:")
    decoded = base64.b64decode(b64_out)
    assert len(decoded) <= 120_000
    with Image.open(io.BytesIO(decoded)) as img:
        assert max(img.size) <= 1024
        assert img.format == "JPEG"

    # Also accepts data URL strings cleanly
    data_url = f"data:image/png;base64,{base64.b64encode(big_png).decode('ascii')}"
    b64_from_url = prepare_ollama_image(data_url, max_width=800, max_bytes=100_000)
    assert len(base64.b64decode(b64_from_url)) <= 100_000


def test_ollama_provider_attaches_images_and_keeps_text_only_compatible() -> None:
    async def _run() -> None:
        captured_payloads: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            captured_payloads.append(body)
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": '{"ok": true}'},
                    "done": True,
                    "prompt_eval_count": 120,
                    "eval_count": 12,
                },
            )

        provider = OllamaChatProvider(
            base_url="http://127.0.0.1:11434",
            default_model="qwen3.5:9b",
            transport=httpx.MockTransport(handler),
        )
        harness = ModelHarness(ProviderRegistry([provider]))
        service = ModelExecutionService(harness=harness)

        # A) Text-only call: must NOT add an "images" key anywhere
        text_resp = await service.execute_local(
            operation="text_only_check",
            system_prompt="Responde em JSON.",
            user_prompt="Estado?",
            output_format=OutputFormat.JSON,
            streaming=False,
        )
        assert text_resp.status == ModelResponseStatus.SUCCEEDED
        assert len(captured_payloads) == 1
        assert all("images" not in msg for msg in captured_payloads[0]["messages"])

        # B) Multimodal call with image: attaches bounded base64 to the last user message
        sample_b64 = base64.b64encode(_make_sample_png(1400, 900)).decode("ascii")
        vision_resp = await service.execute_local(
            operation="vision_check",
            system_prompt="Descreve em JSON.",
            user_prompt="O que ves no ecra?",
            images=[sample_b64],
            output_format=OutputFormat.JSON,
            streaming=False,
        )
        assert vision_resp.status == ModelResponseStatus.SUCCEEDED
        assert len(captured_payloads) == 2
        user_msgs = [m for m in captured_payloads[1]["messages"] if m["role"] == "user"]
        assert len(user_msgs) == 1
        assert "images" in user_msgs[0]
        assert len(user_msgs[0]["images"]) == 1
        decoded = base64.b64decode(user_msgs[0]["images"][0])
        with Image.open(io.BytesIO(decoded)) as img:
            assert max(img.size) <= 1024

        # Fingerprint stays unchanged for text-only and differs when image is present
        req_a = ModelRequest(task_profile="LOCAL_CHOICE", system_prompt="s", user_prompt="u")
        req_b = ModelRequest(task_profile="LOCAL_CHOICE", system_prompt="s", user_prompt="u", images=(sample_b64,))
        assert req_a.fingerprint() != req_b.fingerprint()

    asyncio.run(_run())


# ── 2. ComputerAgent Eyes, Set-of-Mark, target_id & plan_next_action ──────────


def test_preview_data_url_numbered_targets_and_som_rendering() -> None:
    png = _make_sample_png(1600, 900)
    data_url = encode_bounded_preview_data_url(png, max_width=1024, max_bytes=120_000)
    assert data_url is not None
    assert data_url.startswith("data:image/jpeg;base64,")
    raw_jpg = base64.b64decode(data_url.split(",", 1)[1])
    assert len(raw_jpg) <= 120_000

    targets = build_numbered_targets(
        ui_elements=[
            {
                "name": "Guardar",
                "automation_id": "btnSave",
                "control_type": "ControlType.Button",
                "bounds": {"x": 100, "y": 80, "width": 120, "height": 36},
            }
        ],
        dom_elements=[
            {
                "tag": "input",
                "name": "Pesquisar",
                "selector": "#search-box",
                "bounds": {"x": 400, "y": 140, "width": 260, "height": 40},
            }
        ],
    )
    assert len(targets) == 2
    assert targets[0]["target_id"] == 1
    assert targets[0]["compact_line"] == '[1] Button "Guardar"'
    assert targets[0]["center"] == {"x": 160, "y": 98}
    assert targets[1]["target_id"] == 2
    assert targets[1]["compact_line"] == '[2] Input "Pesquisar"'
    assert targets[1]["selector"] == "#search-box"

    som_bytes = render_set_of_mark_image(png, targets, max_width=1024, max_bytes=160_000)
    assert som_bytes != raw_jpg
    assert len(som_bytes) <= 160_000
    with Image.open(io.BytesIO(som_bytes)) as som_img:
        assert max(som_img.size) <= 1024


class _StubDesktopBackend:
    surface = "desktop_win32"

    def __init__(self, image_bytes: bytes, *, capture_available: bool = True) -> None:
        self._image_bytes = image_bytes
        self._capture_available = capture_available
        self.executed: list[tuple[str, dict[str, Any]]] = []

    async def observe(self) -> dict[str, Any]:
        return {
            "surface": "desktop_win32",
            "capture_method": "stub_desktop",
            "capture_available": self._capture_available,
            "input_available": self._capture_available,
            "active_window_title": "JARVIS Demo App",
            "screen_size": {"width": 1280, "height": 720},
            "image_bytes": self._image_bytes if self._capture_available else b"",
            "unavailable_reason": None if self._capture_available else "CAPTURE_OFF",
        }

    async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        self.executed.append((operation, dict(params)))
        return {"ok": True, "x": params.get("x"), "y": params.get("y")}


class _StubUiaBackend:
    surface = "windows_uia"

    def __init__(self, ui_elements: list[dict[str, Any]]) -> None:
        self._ui_elements = ui_elements
        self.executed: list[tuple[str, dict[str, Any]]] = []

    async def observe(self) -> dict[str, Any]:
        return {
            "surface": "windows_uia",
            "capture_method": "windows_uia_tree",
            "capture_available": True,
            "input_available": True,
            "active_window_title": "JARVIS Demo App",
            "ui_elements": list(self._ui_elements),
            "focused_element": self._ui_elements[0] if self._ui_elements else None,
        }

    async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        self.executed.append((operation, dict(params)))
        return {"ok": True, "automation_id": params.get("automation_id"), "control_name": params.get("control_name")}


class _StubBrowserBackend:
    surface = "browser_dom"
    has_active_page = False

    @staticmethod
    def is_backend_available() -> bool:
        return False

    async def observe(self, **kwargs: Any) -> dict[str, Any]:
        return {"surface": "browser_dom", "capture_available": False, "input_available": False}

    async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"ok": False, "error": "BROWSER_BACKEND_UNAVAILABLE"}

    async def close(self) -> None:
        return None


def test_computer_agent_target_id_resolution_permission_gate_and_planner() -> None:
    async def _run() -> None:
        png = _make_sample_png(1280, 720)
        ui_items = [
            {
                "name": "Enviar Fatura",
                "automation_id": "btnSubmitInvoice",
                "control_type": "ControlType.Button",
                "bounds": {"x": 200, "y": 300, "width": 160, "height": 40},
            },
            {
                "name": "Campo Notas",
                "automation_id": "txtNotes",
                "control_type": "ControlType.Edit",
                "bounds": {"x": 200, "y": 180, "width": 320, "height": 44},
            },
        ]
        desktop = _StubDesktopBackend(png)
        uia = _StubUiaBackend(ui_items)
        browser = _StubBrowserBackend()

        # 1. Fail-closed permission evaluator: blocks without explicit grant
        def gate(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("permission_request_id") == "grant-ok-1":
                return {"allowed": True, "request_id": "grant-ok-1"}
            return {"allowed": False, "code": "PERMISSION_APPROVAL_REQUIRED", "reason": "Aprovação humana obrigatória."}

        agent = ComputerAgent(
            desktop_backend=desktop,  # type: ignore[arg-type]
            uia_backend=uia,  # type: ignore[arg-type]
            browser_backend=browser,  # type: ignore[arg-type]
            permission_evaluator=gate,
        )

        ctx = await agent.perceive(surface="auto")
        obs = ctx["observed_state"]
        assert obs["capture_available"] is True
        assert obs["screenshot_data_url"] and obs["screenshot_data_url"].startswith("data:image/jpeg;base64,")
        assert len(obs["numbered_targets"]) == 2
        assert obs["numbered_targets"][0]["target_id"] == 1
        assert obs["numbered_targets"][0]["automation_id"] == "btnSubmitInvoice"

        # 2. Invalid target_id fails closed BEFORE touching backend
        bad = await agent.interact(operation="click", target_id=99, permission_request_id="grant-ok-1")
        assert bad.ok is False
        assert bad.status == "REJECTED"
        assert bad.error_code == "INVALID_TARGET_ID"
        assert len(uia.executed) == 0

        # 3. Valid target_id WITHOUT approval fails closed at PermissionGateway
        denied = await agent.interact(operation="click", target_id=1)
        assert denied.ok is False
        assert denied.status == "WAITING_APPROVAL"
        assert len(uia.executed) == 0

        # 4. Valid target_id WITH approval resolves deterministically to UIA automation_id
        ok_res = await agent.interact(operation="click", target_id=1, permission_request_id="grant-ok-1")
        assert ok_res.ok is True
        assert ok_res.method == "windows_uia"
        assert len(uia.executed) == 1
        assert uia.executed[0][1]["automation_id"] == "btnSubmitInvoice"
        assert uia.executed[0][1]["x"] == 280
        assert uia.executed[0][1]["y"] == 320

        # 5. plan_next_action sends compact targets + Set-of-Mark JPEG to Ollama and NEVER executes
        seen_ollama_bodies: list[dict[str, Any]] = []

        def mock_ollama(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen_ollama_bodies.append(body)
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "action": "click",
                                "target_id": 1,
                                "text": None,
                                "postconditions": {"expected_visual_change": True},
                                "reason": "Clicar no botão Enviar Fatura [1].",
                            }
                        ),
                    },
                    "done": True,
                },
            )

        ollama = OllamaChatProvider(
            base_url="http://127.0.0.1:11434",
            default_model="qwen3.5:9b",
            transport=httpx.MockTransport(mock_ollama),
        )
        harness = ModelHarness(ProviderRegistry([ollama]))
        plan_res = await agent.plan_next_action(
            "Clica no botão Enviar Fatura",
            model_harness=harness,
            include_som_image=True,
        )
        assert plan_res["ok"] is True
        assert plan_res["executed"] is False
        assert plan_res["requires_permission"] is True
        assert plan_res["used_som_image"] is True
        assert plan_res["plan"]["action"] == "click"
        assert plan_res["plan"]["target_id"] == 1
        assert plan_res["resolved_target"]["automation_id"] == "btnSubmitInvoice"
        # Verify Ollama received the JSON schema + Set-of-Mark image + non-thinking mode
        assert len(seen_ollama_bodies) == 1
        sent = seen_ollama_bodies[0]
        assert sent["think"] is False
        assert sent["format"] == COMPUTER_NEXT_ACTION_SCHEMA
        user_msg = [m for m in sent["messages"] if m["role"] == "user"][-1]
        assert '[1] Button "Enviar Fatura"' in user_msg["content"]
        assert "images" in user_msg and len(user_msg["images"]) == 1
        # Confirm plan_next_action did NOT run another click!
        assert len(uia.executed) == 1

    asyncio.run(_run())


# ── 3. 9B Profiles, Surgical AST Patch Engine & Tool Budget ───────────────────


def test_local_9b_profiles_calibrated_and_thinking_overridable() -> None:
    registry = create_default_task_profile_registry()
    for name, expected_ctx in (
        ("LOCAL_CHOICE", 4_096),
        ("TOOL_SELECTION", 8_192),
        ("CODE_REASONING", 8_192),
        ("STRUCTURED_EXTRACTION", 8_192),
    ):
        prof = registry.get(name)
        assert 4_096 <= prof.max_context_tokens <= 8_192
        assert prof.max_context_tokens == expected_ctx
        assert 0.0 <= prof.temperature <= 0.1
        assert prof.thinking is False

    # Verify explicit ExecutionConstraints(thinking=True) overrides default thinking=False
    ollama = OllamaChatProvider(base_url="http://127.0.0.1:11434", default_model="qwen3.5:9b")
    router = ModelRouter(ProviderRegistry([ollama]))
    req_fast = ModelRequest(task_profile="CODE_REASONING", system_prompt="s", user_prompt="u")
    req_think = ModelRequest(
        task_profile="CODE_REASONING",
        system_prompt="s",
        user_prompt="u",
        execution_constraints=ExecutionConstraints(thinking=True),
    )
    assert router.route(req_fast, registry.get("CODE_REASONING")).thinking is False
    assert router.route(req_think, registry.get("CODE_REASONING")).thinking is True


def test_extract_surgical_context_slices_large_python_file_to_target_symbol(tmp_path: Path) -> None:
    lines: list[str] = ["import math", "from typing import Iterable", ""]
    for i in range(45):
        lines.extend([
            f"def helper_{i}(value: int) -> int:",
            f'    """Helper {i}."""',
            f"    acc = value + {i}",
            f"    acc = acc * 2 - {i}",
            "    return acc",
            "",
        ])
    lines.extend([
        "def compute_invoice_total(items: Iterable[float], tax_rate: float = 0.23) -> float:",
        '    """Compute net + tax invoice total."""',
        "    subtotal = sum(items)",
        "    return round(subtotal * (1.0 + tax_rate), 2)",
        "",
    ])
    target_file = tmp_path / "billing.py"
    target_file.write_text("\n".join(lines), encoding="utf-8")

    ctx_slice = extract_surgical_context(
        str(tmp_path),
        "billing.py",
        objective="Corrige compute_invoice_total para rejeitar valores negativos",
        max_lines=160,
    )
    assert ctx_slice.original_file_lines > 270
    assert ctx_slice.used_ast_slicing is True
    assert ctx_slice.target_symbol == "compute_invoice_total"
    assert ctx_slice.context_lines <= 160
    assert "import math" in ctx_slice.context_text
    assert "def compute_invoice_total" in ctx_slice.context_text
    assert "def helper_0" in ctx_slice.context_text  # signature included
    assert "acc = acc * 2 - 12" not in ctx_slice.context_text  # unrelated bodies excluded!


def test_surgical_patch_loop_repairs_syntax_and_test_with_25_line_error_tail(tmp_path: Path) -> None:
    async def _run() -> None:
        module_path = tmp_path / "math_ops.py"
        original = (
            "def divide_safe(a: float, b: float) -> float:\n"
            "    return a / b\n"
        )
        module_path.write_text(original, encoding="utf-8")

        prompts_seen: list[str] = []

        def fake_9b_model(system_prompt: str, user_prompt: str) -> str:
            prompts_seen.append(user_prompt)
            attempt_idx = len(prompts_seen)
            if attempt_idx == 1:
                # Attempt 1: syntax error (missing colon)
                return (
                    "<<<<<<< SEARCH\n"
                    "def divide_safe(a: float, b: float) -> float:\n"
                    "    return a / b\n"
                    "=======\n"
                    "def divide_safe(a: float, b: float) -> float\n"
                    "    return 0.0 if b == 0 else a / b\n"
                    ">>>>>>> REPLACE"
                )
            if attempt_idx == 2:
                # Attempt 2: valid syntax, wrong edge case (returns -1 instead of 0.0)
                return (
                    "<<<<<<< SEARCH\n"
                    "def divide_safe(a: float, b: float) -> float:\n"
                    "    return a / b\n"
                    "=======\n"
                    "def divide_safe(a: float, b: float) -> float:\n"
                    "    return -1.0 if b == 0 else a / b\n"
                    ">>>>>>> REPLACE"
                )
            # Attempt 3: exact fix
            return (
                "<<<<<<< SEARCH\n"
                "def divide_safe(a: float, b: float) -> float:\n"
                "    return a / b\n"
                "=======\n"
                "def divide_safe(a: float, b: float) -> float:\n"
                "    return 0.0 if b == 0 else a / b\n"
                ">>>>>>> REPLACE"
            )

        def fake_test_runner(abs_file: str) -> tuple[bool, int, str]:
            ns: dict[str, Any] = {}
            exec(Path(abs_file).read_text(encoding="utf-8"), ns)
            val = ns["divide_safe"](10, 0)
            if val == 0.0:
                return True, 0, "1 passed"
            noisy_lines = [f"noise_line_{i}" for i in range(40)]
            noisy_lines.append(f"AssertionError: expected 0.0, got {val}")
            return False, 1, "\n".join(noisy_lines)

        engine = SurgicalPatchEngine(str(tmp_path), max_attempts=3, error_tail_lines=25)
        result = await engine.run_surgical_patch_loop(
            relative_path="math_ops.py",
            objective="Retornar 0.0 em divide_safe quando b == 0",
            symbol_name="divide_safe",
            requester=fake_9b_model,
            test_runner=fake_test_runner,
        )

        assert result.ok is True
        assert result.status == "SUCCEEDED"
        assert result.attempts_used == 3
        assert result.syntax_valid is True
        assert result.test_passed is True
        assert result.lines_added == 1
        assert result.lines_removed == 1
        assert result.rollback_performed is False
        assert "0.0 if b == 0" in module_path.read_text(encoding="utf-8")

        # Confirm attempt 3 received strictly the last 25 lines (noise_line_0 trimmed, AssertionError present!)
        assert "AssertionError: expected 0.0, got -1.0" in prompts_seen[2]
        assert "noise_line_0" not in prompts_seen[2]
        assert "noise_line_39" in prompts_seen[2]

    asyncio.run(_run())


def test_surgical_patch_loop_fail_closed_and_rolls_back_after_max_attempts(tmp_path: Path) -> None:
    async def _run() -> None:
        module_path = tmp_path / "calc.py"
        original = "def add(a: int, b: int) -> int:\n    return a + b\n"
        module_path.write_text(original, encoding="utf-8")

        def always_bad_model(_sys: str, _usr: str) -> str:
            return (
                "<<<<<<< SEARCH\n"
                "    return a + b\n"
                "=======\n"
                "    return a - b\n"
                ">>>>>>> REPLACE"
            )

        def failing_test(_abs_file: str) -> tuple[bool, int, str]:
            return False, 1, "AssertionError: add(2, 3) != 5"

        engine = SurgicalPatchEngine(str(tmp_path), max_attempts=3)
        res = await engine.run_surgical_patch_loop(
            relative_path="calc.py",
            objective="Alterar add",
            requester=always_bad_model,
            test_runner=failing_test,
        )

        assert res.ok is False
        assert res.status == "TEST_FAILED"
        assert res.attempts_used == 3
        assert res.rollback_performed is True
        assert "AssertionError: add(2, 3) != 5" in res.last_error_tail
        # Original content restored byte-for-byte on disk
        assert module_path.read_text(encoding="utf-8") == original

    asyncio.run(_run())


def test_coding_session_exposes_real_patch_metrics(tmp_path: Path) -> None:
    async def _run() -> None:
        proj_dir = tmp_path / "workspace" / "projects" / "demo-app"
        proj_dir.mkdir(parents=True)
        (proj_dir / "main.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

        project_service = ProjectContextService(workspace_root=str(tmp_path))
        project_service.index_project("demo-app")
        coding_service = CodingSessionService(project_service=project_service)

        async def fake_requester(_payload: dict[str, Any], _correction: str | None) -> dict[str, Any]:
            return {
                "changes": [
                    {
                        "file": "main.py",
                        "operation": "replace_symbol",
                        "symbol": "greet",
                        "new_code": "def greet(name='JARVIS'):\n    return f'hello {name}'\n",
                        "reason": "Aceitar nome opcional em greet",
                    }
                ],
                "risks": [],
            }

        session = await coding_service.create_assisted_session(
            "demo-app",
            "Atualiza greet para aceitar nome",
            requester=fake_requester,
        )
        assert session.patch_metrics["lines_added"] >= 2
        assert session.patch_metrics["lines_removed"] >= 2
        assert session.patch_metrics["context_tokens_estimated"] > 0

    asyncio.run(_run())


def test_domain_tool_budget_restricts_local_9b_tools_to_4_to_6_per_mode() -> None:
    hub = GeminiToolHub()
    all_tools = hub.list_tools()
    assert len(all_tools) > 12  # Full hub has ~21 tools

    for mode in ("code", "screen", "study", "workflow"):
        scoped = hub.get_tools_for_mode(mode, include_mutations=True)
        assert 4 <= len(scoped) <= 6, f"Mode {mode} expected 4-6 tools, got {len(scoped)}"
        schemas = hub.get_ollama_tool_schemas(mode=mode, include_mutations=True)
        assert len(schemas) == len(scoped)
        assert all(s["type"] == "function" and "name" in s["function"] for s in schemas)

    # Alias normalization & screen isolation
    assert normalize_tool_budget_mode("ecra") == "screen"
    assert normalize_tool_budget_mode("project") == "code"
    assert normalize_tool_budget_mode("estudos") == "study"
    assert normalize_tool_budget_mode("workflows") == "workflow"

    screen_names = {t.name for t in hub.get_tools_for_mode("screen")}
    assert "computer_perceive" in screen_names
    assert "computer_interact" in screen_names
    assert "study_generate_flashcards" not in screen_names
    assert "workflow_create" not in screen_names

    # ChatMissionBridge mode resolution & focused schemas
    resolved_study = ResolvedChatRequest(
        raw_prompt="Cria flashcards",
        intent=ChatIntentType.STUDY_OPERATION,
        title="Flashcards",
        objective="Cria flashcards",
    )
    assert ChatMissionBridge.resolve_active_tool_budget_mode(resolved_study) == "study"
    assert ChatMissionBridge.resolve_active_tool_budget_mode(context={"active_domain": "computer"}) == "screen"
    assert ChatMissionBridge.resolve_active_tool_budget_mode(prompt="Cria um workflow com gatilho") == "workflow"

    focused_wf = ChatMissionBridge.get_focused_tools_for_mode("workflow")
    assert 4 <= len(focused_wf) <= 6
    assert {s["function"]["name"] for s in focused_wf} == set(LOCAL_DOMAIN_TOOL_BUDGETS["workflow"])


def test_parse_and_apply_search_replace_helpers() -> None:
    blocks = parse_search_replace_blocks(
        "<<<<<<< SEARCH\nx = 1\n=======\nx = 2\n>>>>>>> REPLACE"
    )
    assert len(blocks) == 1
    out, added, removed = apply_search_replace_blocks("x = 1\ny = 3\n", blocks)
    assert out == "x = 2\ny = 3\n"
    assert (added, removed) == (1, 1)

    assert len(tail_error_lines("\n".join(f"L{i}" for i in range(50)), max_lines=25).splitlines()) == 25
