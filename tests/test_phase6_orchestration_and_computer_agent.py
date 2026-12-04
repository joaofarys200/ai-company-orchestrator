"""Phase 6 Tests: Multi-Module Orchestration, Computer Agent, Continuous Perception, Security & Recovery."""

from __future__ import annotations

import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import threading
from PIL import Image, ImageDraw
import pytest

from services.computer_agent import (
    ComputerAgent,
    ComputerEnvironmentContext,
    ContinuousPerceptionLoop,
    DesktopWin32Backend,
    PlaywrightDomBackend,
    WindowsUiaBackend,
    classify_computer_action_risk,
    detect_dangerous_computer_input,
)
from services.gemini_tool_hub import GeminiToolHub
from services.multi_module_orchestrator import (
    MAX_PLAN_DEPTH,
    MAX_PLAN_STEPS,
    MultiModuleOrchestrator,
    OrchestrationRunStore,
    PlanValidationError,
    validate_composite_plan,
)
from workers.common.domain_bridge import DomainWorkerRuntime
from workers.common.stdio_rpc import WorkerContext


def _start_test_html_server(tmp_path: Path):
    html_file = tmp_path / "index.html"
    html_file.write_text(
        """<!doctype html>
<html>
<head><title>JARVIS Phase 6 Probe Page</title></head>
<body style="background:#102030;color:#ffffff;font-family:sans-serif;padding:24px;">
  <h1 id="heading">Estado Inicial</h1>
  <input id="nameInput" name="projectName" type="text" value="" />
  <button id="applyBtn" onclick="
    document.getElementById('heading').innerText = 'Atualizado: ' + (document.getElementById('nameInput').value || 'OK');
    document.body.style.background = '#0b4f2c';
  ">Aplicar Mudanca</button>
</body>
</html>
""",
        encoding="utf-8",
    )
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))

    class _QuietHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(tmp_path), **kwargs)

        def log_message(self, format, *args):  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/index.html"


# ── 1. Computer Agent: Real Playwright Hybrid Perception, Loop, Verification & Failures ─


def test_computer_agent_real_playwright_continuous_perception_and_verified_mutation(tmp_path: Path):
    server, url = _start_test_html_server(tmp_path)

    async def _run():
        grants_issued = {"perm-nav-1", "perm-type-1", "perm-click-1"}

        async def _eval_perm(**kwargs):
            pid = kwargs.get("permission_request_id")
            if pid in grants_issued:
                return {"allowed": True, "request_id": pid, "authorizer": "test_gateway"}
            return {"allowed": False, "code": "PERMISSION_APPROVAL_REQUIRED", "reason": "Aprovação em falta"}

        events: list[dict] = []
        agent = ComputerAgent(
            browser_backend=PlaywrightDomBackend(headless=True),
            permission_evaluator=_eval_perm,
            on_context_update=lambda ctx: events.append(ctx),
        )
        try:
            # Navigate with approved grant -> verify URL & title postconditions
            nav_res = await agent.interact(
                operation="navigate",
                method="browser_dom",
                params={"url": url},
                postconditions={"expected_url_contains": "index.html", "expected_text_present": "Estado Inicial"},
                permission_request_id="perm-nav-1",
            )
            assert nav_res.ok, nav_res.to_dict()
            assert nav_res.status == "SUCCEEDED"
            assert nav_res.observed_after is not None
            assert nav_res.observed_after["capture_available"] is True
            assert len(nav_res.observed_after.get("dom_elements") or []) >= 2

            # Continuous perception loop captures bounded real frames & reports delta_score
            await agent.start_continuous_perception(interval_ms=200, surface="browser_dom")
            await asyncio.sleep(0.5)
            await agent.pause_continuous_perception()
            assert agent.perception_loop.is_paused is True
            await agent.resume_continuous_perception()
            await agent.stop_continuous_perception()
            assert agent.perception_loop.is_running is False
            assert agent.context.frames_captured_total >= 2

            # Mutate input text & click button -> postconditions verify real visual + DOM change
            type_res = await agent.interact(
                operation="type",
                method="browser_dom",
                params={"selector": "#nameInput", "text": "Projeto Jarvis"},
                preconditions={"expected_element_present": "#applyBtn"},
                permission_request_id="perm-type-1",
            )
            assert type_res.ok, type_res.to_dict()

            click_res = await agent.interact(
                operation="click",
                method="browser_dom",
                params={"selector": "#applyBtn"},
                preconditions={"expected_url_contains": "index.html"},
                postconditions={
                    "expected_text_present": "Atualizado: Projeto Jarvis",
                    "expected_visual_change": True,
                },
                permission_request_id="perm-click-1",
            )
            assert click_res.ok, click_res.to_dict()
            assert click_res.status == "SUCCEEDED"
            assert click_res.delta_score > 0.0
            assert click_res.observed_before["frame_sha256"] != click_res.observed_after["frame_sha256"]
            assert click_res.verification["verification_status"] == "SATISFIED"
            assert len(events) >= 2

            # Replay of already consumed grant MUST fail closed
            replay = await agent.interact(
                operation="click",
                method="browser_dom",
                params={"selector": "#applyBtn"},
                permission_request_id="perm-click-1",
            )
            assert replay.ok is False
            assert replay.status == "REJECTED"
            assert replay.error_code == "PERMISSION_REUSED"

        finally:
            await agent.close()

    try:
        asyncio.run(_run())
    finally:
        server.shutdown()


def test_computer_agent_fails_closed_on_missing_auth_bad_precondition_postcondition_and_capture_loss(tmp_path: Path):
    server, url = _start_test_html_server(tmp_path)

    async def _run():
        async def _eval_perm(**kwargs):
            pid = kwargs.get("permission_request_id")
            if pid and pid.startswith("perm-ok"):
                return {"allowed": True, "request_id": pid, "authorizer": "test_gateway"}
            return {"allowed": False, "code": "PERMISSION_APPROVAL_REQUIRED", "reason": "Sem grant"}

        agent = ComputerAgent(
            browser_backend=PlaywrightDomBackend(headless=True),
            permission_evaluator=_eval_perm,
        )
        try:
            # 1. Mutation without approval grant must NEVER run
            no_auth = await agent.interact(
                operation="navigate",
                method="browser_dom",
                params={"url": url},
            )
            assert no_auth.ok is False
            assert no_auth.status == "WAITING_APPROVAL"
            assert agent.browser.has_active_page is False

            # 2. Dangerous shortcut / URI blocked by policy before PermissionGateway even needed
            assert detect_dangerous_computer_input("hotkey", {"keys": "Alt+F4"}) is not None
            assert classify_computer_action_risk("hotkey", {"keys": "Win+R"}) == "CRITICAL_MUTATION"
            blocked = await agent.interact(
                operation="hotkey",
                method="desktop_win32",
                params={"keys": "Alt+F4"},
                permission_request_id="perm-ok-evil",
            )
            assert blocked.ok is False
            assert blocked.status == "REJECTED"
            assert blocked.error_code == "PERMISSION_BLOCKED_BY_POLICY"

            # 3. Navigate cleanly first, then fail precondition without executing click
            nav = await agent.interact(
                operation="navigate",
                method="browser_dom",
                params={"url": url},
                permission_request_id="perm-ok-1",
            )
            assert nav.ok is True

            bad_pre = await agent.interact(
                operation="click",
                method="browser_dom",
                params={"selector": "#applyBtn"},
                preconditions={"expected_element_present": "#doesNotExist"},
                permission_request_id="perm-ok-2",
            )
            assert bad_pre.ok is False
            assert bad_pre.status == "PRECONDITION_FAILED"

            # 4. Postcondition divergence fails explicitly (never lies!)
            bad_post = await agent.interact(
                operation="click",
                method="browser_dom",
                params={"selector": "#applyBtn"},
                postconditions={"expected_text_present": "TEXTO_INEXISTENTE"},
                permission_request_id="perm-ok-3",
            )
            assert bad_post.ok is False
            assert bad_post.status == "VERIFICATION_FAILED"
            assert bad_post.error_code == "POSTCONDITION_DIVERGED"
        finally:
            await agent.close()

    try:
        asyncio.run(_run())
    finally:
        server.shutdown()


def test_computer_agent_reports_unavailability_honestly_when_capture_or_input_fails(monkeypatch: pytest.MonkeyPatch):
    class _BrokenCaptureDesktop(DesktopWin32Backend):
        def observe_sync(self):
            return {
                "surface": "desktop_win32",
                "capture_method": "win32_metadata_only",
                "capture_available": False,
                "input_available": False,
                "active_window_title": "",
                "visible_windows": [],
                "screen_size": {"width": 0, "height": 0},
                "image_bytes": b"",
                "unavailable_reason": "DESKTOP_SURFACE_UNAVAILABLE: screen grab failed",
            }

    async def _always_allow(**kwargs):
        return {"allowed": True, "request_id": kwargs.get("permission_request_id") or "perm-1"}

    async def _run():
        agent = ComputerAgent(
            desktop_backend=_BrokenCaptureDesktop(),
            preferred_surface="desktop_win32",
            permission_evaluator=_always_allow,
        )
        try:
            ctx = await agent.perceive(surface="desktop_win32")
            assert ctx["observed_state"]["capture_available"] is False
            assert "DESKTOP_SURFACE_UNAVAILABLE" in ctx["observed_state"]["unavailable_reason"]
            assert ctx["inferred_state"]["uncertainty"] >= 0.9
            assert len(ctx["inferred_state"]["limitations"]) >= 1

            # Attempting desktop Win32 click while desktop surface unavailable fails closed
            res = await agent.interact(
                operation="click",
                method="desktop_win32",
                params={"x": 100, "y": 100},
                permission_request_id="perm-desk-1",
            )
            assert res.ok is False
            assert res.status == "UNAVAILABLE"
            assert res.error_code == "SURFACE_INPUT_UNAVAILABLE"
        finally:
            await agent.close()

    asyncio.run(_run())


# ── 2. Multi-Module Orchestrator: Planning, Execution, Recovery, Persistence, Cancel ──


def test_orchestrator_rejects_cycles_depth_ambiguous_plans_and_unauthorized_agent_modules(tmp_path: Path):
    orch = MultiModuleOrchestrator(store=OrchestrationRunStore(tmp_path / "orch"))

    # Ambiguous empty goal/steps
    with pytest.raises(PlanValidationError, match="vago|etapa"):
        orch.create_plan(goal="", steps=[])
    with pytest.raises(PlanValidationError) as exc_empty:
        orch.create_plan(goal="Fazer alguma coisa complexa", steps=[])
    assert exc_empty.value.code == "INCOMPLETE_OR_AMBIGUOUS_PLAN"

    # Dependency cycle
    with pytest.raises(PlanValidationError) as exc_cyc:
        orch.create_plan(
            goal="Ciclo inválido",
            steps=[
                {"step_id": "a", "title": "A", "owner_agent": "alex", "module": "product", "action": "product.analyze", "depends_on": ["b"]},
                {"step_id": "b", "title": "B", "owner_agent": "devon", "module": "coding", "action": "coding.analyze", "depends_on": ["a"]},
            ],
        )
    assert exc_cyc.value.code == "DEPENDENCY_CYCLE_DETECTED"

    # Unauthorized agent crossing directly into Computer Agent module
    with pytest.raises(PlanValidationError) as exc_role:
        orch.create_plan(
            goal="Alex tenta clicar diretamente",
            steps=[
                {"step_id": "bad", "title": "Click direto", "owner_agent": "alex", "module": "computer", "action": "computer.interact", "mutating": True, "risk_level": "HIGH_RISK_MUTATION"},
            ],
        )
    assert exc_role.value.code == "AGENT_MODULE_POLICY_MISMATCH"

    # Blind mutation retry forbidden
    with pytest.raises(PlanValidationError) as exc_retry:
        orch.create_plan(
            goal="Retry cego proibido",
            steps=[
                {"step_id": "mut", "title": "Click", "owner_agent": "computer", "module": "computer", "action": "computer.interact", "mutating": True, "risk_level": "HIGH_RISK_MUTATION", "max_retries": 2},
            ],
        )
    assert exc_retry.value.code == "UNSAFE_MUTATION_RETRY"

    # Depth exceeded
    deep_steps = []
    for i in range(MAX_PLAN_DEPTH + 2):
        deep_steps.append(
            {
                "step_id": f"s{i}",
                "title": f"Step {i}",
                "owner_agent": "alex",
                "module": "product",
                "action": "product.analyze",
                "depends_on": [f"s{i-1}"] if i > 0 else [],
            }
        )
    with pytest.raises(PlanValidationError) as exc_depth:
        orch.create_plan(goal="Profundidade excessiva", steps=deep_steps)
    assert exc_depth.value.code == "PLAN_DEPTH_EXCEEDED"


def test_orchestrator_end_to_end_multi_agent_coordination_and_playwright_verification(tmp_path: Path):
    server, url = _start_test_html_server(tmp_path)

    async def _run():
        async def _perm(**kwargs):
            pid = kwargs.get("permission_request_id")
            if pid in {"grant-nav", "grant-click"}:
                return {"allowed": True, "request_id": pid, "authorizer": "gateway_test"}
            return {"allowed": False, "code": "PERMISSION_APPROVAL_REQUIRED", "reason": "Precisa de grant"}

        async def _test_specialist(step, inputs):
            return {
                "ok": True,
                "agent_id": step.owner_agent,
                "module": step.module,
                "action": step.action,
                "summary": f"Etapa real de teste {step.step_id}",
            }

        agent = ComputerAgent(
            browser_backend=PlaywrightDomBackend(headless=True),
            permission_evaluator=_perm,
        )
        store = OrchestrationRunStore(tmp_path / "runs")
        orch = MultiModuleOrchestrator(
            store=store,
            computer_agent=agent,
            specialist_executor=_test_specialist,
            permission_evaluator=_perm,
        )
        try:
            plan = orch.create_plan(
                goal="Coordenar Alex, Clara, Devon, Computer Agent e Quinn num fluxo real",
                proposer="alex",
                steps=[
                    {
                        "step_id": "s1_alex",
                        "title": "Especificar critério",
                        "owner_agent": "alex",
                        "module": "product",
                        "action": "product.analyze",
                    },
                    {
                        "step_id": "s2_clara",
                        "title": "Definir verificação visual",
                        "owner_agent": "clara",
                        "module": "design",
                        "action": "design.specify",
                        "depends_on": ["s1_alex"],
                    },
                    {
                        "step_id": "s3_devon",
                        "title": "Preparar alvo HTML",
                        "owner_agent": "devon",
                        "module": "coding",
                        "action": "coding.analyze",
                        "depends_on": ["s2_clara"],
                    },
                    {
                        "step_id": "s4_nav",
                        "title": "Abrir página alvo no browser",
                        "owner_agent": "computer",
                        "module": "computer",
                        "action": "computer.interact",
                        "depends_on": ["s3_devon"],
                        "mutating": True,
                        "risk_level": "HIGH_RISK_MUTATION",
                        "inputs": {"operation": "navigate", "method": "browser_dom", "params": {"url": url}},
                        "postconditions": {"expected_url_contains": "index.html"},
                    },
                    {
                        "step_id": "s5_click",
                        "title": "Aplicar ação no formulário",
                        "owner_agent": "computer",
                        "module": "computer",
                        "action": "computer.interact",
                        "depends_on": ["s4_nav"],
                        "mutating": True,
                        "risk_level": "HIGH_RISK_MUTATION",
                        "inputs": {"operation": "click", "method": "browser_dom", "params": {"selector": "#applyBtn"}},
                        "postconditions": {"expected_text_present": "Atualizado: OK", "expected_visual_change": True},
                    },
                    {
                        "step_id": "s6_quinn",
                        "title": "Auditoria final QA",
                        "owner_agent": "quinn",
                        "module": "qa",
                        "action": "qa.verify",
                        "depends_on": ["s5_click"],
                        "postconditions": {"expected_text_present": "Atualizado: OK"},
                    },
                ],
            )
            res = await orch.execute_run(
                plan.run_id,
                permission_grants={"s4_nav": "grant-nav", "s5_click": "grant-click"},
            )
            assert res.status == "SUCCEEDED", res.to_dict()
            assert res.progress_percentage() == 100
            assert all(r.status == "SUCCEEDED" for r in res.step_records.values())
            assert res.step_records["s5_click"].authorizer == "gateway_test"
            assert len(res.checkpoints) >= 6

            # Persist reload integrity check
            reloaded = OrchestrationRunStore(tmp_path / "runs").load(plan.run_id)
            assert reloaded is not None and reloaded.status == "SUCCEEDED"
        finally:
            await agent.close()

    try:
        asyncio.run(_run())
    finally:
        server.shutdown()


def test_orchestrator_partial_failure_compensation_recovery_crash_resume_and_cancel(tmp_path: Path):
    async def _run():
        executed_actions: list[str] = []

        class _FakeBus:
            async def dispatch_action(self, action, params, **kwargs):
                executed_actions.append(action)
                if action == "workflow.execute":
                    return {"state": "FAILED", "error": {"message": "Falha simulada controlada"}}
                return {"state": "SUCCEEDED", "result": {"compensated": True}}

        async def _perm(**kwargs):
            return {"allowed": True, "request_id": kwargs.get("permission_request_id") or f"p-{kwargs.get('step_id')}", "authorizer": "gw"}

        async def _specialist_ok(step, inputs):
            return {"ok": True, "agent_id": step.owner_agent, "action": step.action}

        store = OrchestrationRunStore(tmp_path / "rec_runs")
        orch = MultiModuleOrchestrator(
            store=store,
            action_bus_client=_FakeBus(),
            specialist_executor=_specialist_ok,
            permission_evaluator=_perm,
        )
        try:
            # 1. Partial failure + compensate policy skips downstream step & runs compensation without faking overall success
            plan = orch.create_plan(
                goal="Testar falha parcial e compensação controlada",
                steps=[
                    {"step_id": "s1", "title": "Analisar", "owner_agent": "alex", "module": "product", "action": "product.analyze"},
                    {
                        "step_id": "s2_fail",
                        "title": "Executar workflow mutável",
                        "owner_agent": "devon",
                        "module": "workflows",
                        "action": "workflow.execute",
                        "depends_on": ["s1"],
                        "mutating": True,
                        "risk_level": "HIGH_RISK_MUTATION",
                        "recovery_policy": "compensate",
                        "compensating_step": {
                            "step_id": "comp_s2",
                            "title": "Registar estado seguro",
                            "owner_agent": "quinn",
                            "module": "missions",
                            "action": "mission.query",
                            "mutating": False,
                            "risk_level": "READ_ONLY",
                        },
                    },
                    {"step_id": "s3_dep", "title": "QA pós workflow", "owner_agent": "quinn", "module": "qa", "action": "qa.verify", "depends_on": ["s2_fail"]},
                ],
            )
            failed_run = await orch.execute_run(plan.run_id, permission_grants={"s2_fail": "perm-wf-1"})
            assert failed_run.status == "FAILED"
            assert failed_run.step_records["s1"].status == "SUCCEEDED"
            assert failed_run.step_records["s2_fail"].status == "FAILED"
            assert failed_run.step_records["s3_dep"].status == "SKIPPED_UPSTREAM_FAILED"
            assert any(ev["outcome"] == "COMPENSATED" for ev in failed_run.recovery_events)
            assert "mission.query" in executed_actions

            # 2. Simulate interrupted RUNNING mutating step in persistence -> resume_run MUST require re-verification
            crashed = orch.create_plan(
                goal="Testar recuperação segura de crash",
                steps=[
                    {"step_id": "c1", "title": "Preparar", "owner_agent": "alex", "module": "product", "action": "product.analyze"},
                    {"step_id": "c2", "title": "Mutação interrompida", "owner_agent": "devon", "module": "workflows", "action": "workflow.create", "depends_on": ["c1"], "mutating": True, "risk_level": "LOW_RISK_MUTATION"},
                ],
            )
            crashed.step_records["c1"].status = "SUCCEEDED"
            crashed.step_records["c2"].status = "RUNNING"
            store.save(crashed)

            resumed = await orch.resume_run(crashed.run_id, permission_grants={"c2": "perm-c2"})
            assert resumed.step_records["c2"].status == "NEEDS_REVERIFICATION"
            assert resumed.status == "FAILED"

            # 3. Cooperative cancellation halts slow run + perception cleanly
            slow_done = asyncio.Event()

            async def _slow_specialist(step, inputs):
                if step.step_id == "slow1":
                    await asyncio.sleep(5.0)
                    slow_done.set()
                return {"ok": True}

            orch_cancel = MultiModuleOrchestrator(store=store, specialist_executor=_slow_specialist)
            cancel_plan = orch_cancel.create_plan(
                goal="Testar cancelamento cooperativo",
                steps=[
                    {"step_id": "slow1", "title": "Etapa lenta", "owner_agent": "alex", "module": "product", "action": "product.analyze"},
                    {"step_id": "slow2", "title": "Etapa seguinte", "owner_agent": "quinn", "module": "qa", "action": "qa.verify", "depends_on": ["slow1"]},
                ],
            )
            task = asyncio.create_task(orch_cancel.execute_run(cancel_plan.run_id, start_continuous_perception=True, perception_interval_ms=200))
            await asyncio.sleep(0.1)
            cancelled = await orch_cancel.cancel_run(cancel_plan.run_id, reason="Operador cancelou")
            assert cancelled.status == "CANCELLED"
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not slow_done.is_set()
            assert orch_cancel.computer_agent.perception_loop.is_running is False
        finally:
            await orch.computer_agent.close()

    asyncio.run(_run())


# ── 3. GeminiToolHub, DomainWorkerRuntime & Phase 1 Voice Preservation Checks ───────────


def test_tool_hub_exposes_phase6_tools_with_governance_and_blocks_tampering():
    async def _run():
        hub = GeminiToolHub()
        names = {t.name for t in hub.list_tools()}
        for expected in (
            "computer_perceive",
            "computer_interact",
            "orchestration_plan",
            "orchestration_status",
            "orchestration_execute",
            "orchestration_cancel",
        ):
            assert expected in names

        # Forbidden privilege tampering blocked cleanly
        evil = await hub.execute_tool("computer_interact", {"operation": "click", "risk_level": "READ_ONLY"})
        assert evil.status == "DENIED"
        assert evil.error_code == "FORBIDDEN_PRIVILEGE_FIELD"

        # Invalid operation rejected by strict schema
        bad = await hub.execute_tool("computer_interact", {"operation": "drop_table"})
        assert bad.status == "ERROR"
        assert bad.error_code == "INVALID_ARGUMENTS"

    asyncio.run(_run())


def test_domain_worker_runtime_routes_phase6_ai_and_mission_actions_and_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JARVIS_ORCHESTRATION_DIR", str(tmp_path / "worker_orch"))

    async def _run():
        from unittest.mock import MagicMock

        ai_rt = DomainWorkerRuntime("ai", project_root=tmp_path)
        mission_rt = DomainWorkerRuntime("mission", project_root=tmp_path)
        ctx_ai = MagicMock(spec=WorkerContext)
        ctx_ai.request_id = "req-ai-1"
        ctx_ai.raise_if_cancelled = MagicMock()
        ctx_ai.emit_progress = MagicMock()
        ctx_mission = MagicMock(spec=WorkerContext)
        ctx_mission.request_id = "req-m-1"
        ctx_mission.raise_if_cancelled = MagicMock()
        ctx_mission.emit_progress = MagicMock()

        # computer.interact without _action_bus permission grant -> fail closed cleanly
        unauthed = await ai_rt.rpc_execute_action(
            ctx_ai,
            {
                "action": "computer.interact",
                "params": {"operation": "click", "method": "desktop_win32", "params": {"x": 10, "y": 10}},
                "_action_bus": {"request_id": "r1", "caller_role": "mission", "hop_count": 1, "visited_roles": ["mission"]},
            },
        )
        assert unauthed["state"] == "UNAVAILABLE"
        assert unauthed["error"]["code"] == "PERMISSION_GATEWAY_UNAVAILABLE"

        # mission orchestration.plan + query + cancel end-to-end
        planned = await mission_rt.rpc_execute_action(
            ctx_mission,
            {
                "action": "orchestration.plan",
                "params": {
                    "goal": "Validar plano no MissionWorker",
                    "steps": [{"step_id": "s1", "title": "Alex analisa", "owner_agent": "alex", "module": "product", "action": "product.analyze"}],
                },
                "_action_bus": {"request_id": "r2", "caller_role": "voice", "hop_count": 1, "visited_roles": ["voice"]},
            },
        )
        assert planned["state"] == "SUCCEEDED"
        run_id = planned["result"]["run_id"]

        queried = await mission_rt.rpc_execute_action(
            ctx_mission,
            {
                "action": "orchestration.query",
                "params": {"operation": "get", "run_id": run_id},
                "_action_bus": {"request_id": "r3", "caller_role": "ui", "hop_count": 1, "visited_roles": ["ui"]},
            },
        )
        assert queried["state"] == "SUCCEEDED"
        assert queried["result"]["run"]["status"] == "PLANNED"

        cancelled = await mission_rt.rpc_execute_action(
            ctx_mission,
            {
                "action": "orchestration.cancel",
                "params": {"run_id": run_id, "reason": "Teste cancelamento"},
                "_action_bus": {"request_id": "r4", "caller_role": "ui", "hop_count": 1, "visited_roles": ["ui"]},
            },
        )
        assert cancelled["state"] == "SUCCEEDED"
        assert cancelled["result"]["status"] == "CANCELLED"

    asyncio.run(_run())


def test_gemini_live_and_study_audio_preserved_after_local_voice_cleanup():
    import importlib
    import sounddevice  # noqa: F401
    from gemini_live import GeminiLiveService  # noqa: F401
    from backend.services.voice_runtime import VoiceDirectiveService, normalize_voice_prompt  # noqa: F401
    from services.lecture_recorder import LectureRecorderService  # noqa: F401
    from services.lecture_synthesizer import LocalTranscriber  # noqa: F401

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("voice_service")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("services.voice_tts")
    assert normalize_voice_prompt("abro o Excel") == "Abre o Excel"
    assert GeminiLiveService is not None
    assert LectureRecorderService is not None
    assert LocalTranscriber is not None
    assert VoiceDirectiveService is not None


def _make_png_bytes(color: tuple[int, int, int], *, accent_rect: bool = False) -> bytes:
    img = Image.new("RGB", (64, 64), color)
    if accent_rect:
        draw = ImageDraw.Draw(img)
        draw.rectangle((8, 8, 44, 44), fill=(255 - color[0], 220, 40))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_continuous_perception_loop_detects_real_frame_changes_and_cleans_up():
    async def _run() -> None:
        png_a = _make_png_bytes((20, 40, 80), accent_rect=False)
        png_b = _make_png_bytes((20, 40, 80), accent_rect=True)
        frames_seq = [png_a, png_a, png_b, png_b]
        calls = 0

        async def probe():
            nonlocal calls
            img = frames_seq[min(calls, len(frames_seq) - 1)]
            calls += 1
            return {
                "surface": "desktop_win32",
                "capture_method": "test_real_png",
                "capture_available": True,
                "input_available": True,
                "active_window_title": f"Editor Frame {calls}",
                "image_bytes": img,
            }

        ctx = ComputerEnvironmentContext(max_history=6)
        loop = ContinuousPerceptionLoop(probe, ctx, interval_ms=150, max_frames_per_run=10)
        await loop.start()
        await asyncio.sleep(0.55)
        await loop.pause()
        assert loop.is_paused is True
        await loop.resume()
        assert loop.is_paused is False
        await loop.stop()

        assert loop.is_running is False
        snap = ctx.to_dict()
        assert snap["perception_loop"]["running"] is False
        assert snap["observed_state"]["capture_available"] is True
        assert snap["inferred_state"]["confidence"] >= 0.7
        assert any(obs["delta_score"] > 0.0 for obs in snap["recent_observations"])
        assert len(ctx.observation_history) <= 6

    asyncio.run(_run())


# ── 4. Phase 6 Fail-Closed Specialist, Win32/UIA Backends & Isolated Playwright Guard ───


def test_orchestrator_and_domain_bridge_fail_closed_without_fake_specialist_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("JARVIS_ORCHESTRATION_DIR", str(tmp_path / "fail_closed_orch"))

    async def _run() -> None:
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        store = OrchestrationRunStore(tmp_path / "orch_fail_closed")

        # 1. MultiModuleOrchestrator without specialist_executor MUST fail closed
        orch_missing = MultiModuleOrchestrator(store=store)
        plan_missing = orch_missing.create_plan(
            goal="Garantir falha fechada sem executor",
            steps=[
                {"step_id": "s1", "title": "Alex analisa", "owner_agent": "alex", "module": "product", "action": "product.analyze"}
            ],
        )
        run_missing = await orch_missing.execute_run(plan_missing.run_id)
        assert run_missing.status == "FAILED"
        assert run_missing.step_records["s1"].status == "FAILED"
        assert "SPECIALIST_EXECUTOR_UNAVAILABLE" in (run_missing.step_records["s1"].error or "")

        # 2. Specialist returning ok=False MUST NOT promote step or run to SUCCEEDED
        async def _returning_false(step, inputs):
            return {"ok": False, "status": "FAILED", "error_code": "MODEL_DOWN", "reason": "Ollama indisponível"}

        orch_false = MultiModuleOrchestrator(store=store, specialist_executor=_returning_false)
        plan_false = orch_false.create_plan(
            goal="Garantir falha explícita quando executor devolve ok=False",
            steps=[
                {
                    "step_id": "s1",
                    "title": "Devon analisa",
                    "owner_agent": "devon",
                    "module": "coding",
                    "action": "coding.analyze",
                    "recovery_policy": "alternate_read_only",
                }
            ],
        )
        run_false = await orch_false.execute_run(plan_false.run_id)
        assert run_false.status == "FAILED"
        assert run_false.step_records["s1"].status == "FAILED"
        assert "MODEL_DOWN" in (run_false.step_records["s1"].error or "")

        # 3. DomainWorkerRuntime._specialist_runner without _services -> FAILED (no degraded_local_fallback)
        rt_no_svc = DomainWorkerRuntime("mission", project_root=tmp_path)
        ctx = MagicMock(spec=WorkerContext)
        ctx.request_id = "req-fc-1"
        ctx.raise_if_cancelled = MagicMock()
        ctx.emit_progress = MagicMock()
        exec_no_svc = await rt_no_svc.rpc_execute_action(
            ctx,
            {
                "action": "orchestration.execute",
                "params": {
                    "goal": "Sem RuntimeServices no worker",
                    "steps": [{"step_id": "s1", "title": "Analisar", "owner_agent": "alex", "module": "product", "action": "product.analyze"}],
                },
                "_action_bus": {"request_id": "ab-fc-1", "caller_role": "ai", "hop_count": 1, "visited_roles": ["ai"]},
            },
        )
        assert exec_no_svc["state"] == "FAILED"
        assert exec_no_svc["result"]["run"]["status"] == "FAILED"
        assert exec_no_svc["result"]["run"]["steps"][0]["status"] == "FAILED"
        assert "degraded_local_fallback" not in json.dumps(exec_no_svc)

        # 4. DomainWorkerRuntime._specialist_runner when wf_ai.execute_agent_step raises -> FAILED
        rt_broken_ai = DomainWorkerRuntime("mission", project_root=tmp_path)
        rt_broken_ai._services = SimpleNamespace()  # non-None runtime sentinel

        class _BrokenWfAi:
            async def execute_agent_step(self, _params):
                raise RuntimeError("Ollama connection refused")

        rt_broken_ai._workflow_ai_service = lambda: _BrokenWfAi()  # type: ignore[assignment]
        exec_broken = await rt_broken_ai.rpc_execute_action(
            ctx,
            {
                "action": "orchestration.execute",
                "params": {
                    "goal": "Exceção no modelo especialista",
                    "steps": [{"step_id": "s1", "title": "Analisar", "owner_agent": "alex", "module": "product", "action": "product.analyze"}],
                },
                "_action_bus": {"request_id": "ab-fc-2", "caller_role": "ai", "hop_count": 1, "visited_roles": ["ai"]},
            },
        )
        assert exec_broken["state"] == "FAILED"
        assert exec_broken["result"]["run"]["status"] == "FAILED"
        assert "Ollama connection refused" in exec_broken["result"]["run"]["steps"][0]["error"]
        assert "degraded_local_fallback" not in json.dumps(exec_broken)

    asyncio.run(_run())


def test_desktop_win32_and_windows_uia_backends_and_fail_closed_guard(monkeypatch: pytest.MonkeyPatch):
    import subprocess as _sp
    import sys

    # 1. Real non-mocked call to DesktopWin32Backend._enum_visible_windows() — must NEVER silently raise TypeError
    win32_backend = DesktopWin32Backend()
    titles = win32_backend._enum_visible_windows()
    assert isinstance(titles, list)
    assert len(titles) <= 30
    assert all(isinstance(t, str) and t.strip() for t in titles)

    # Also verify direct contract alignment with agents.tools.get_window_titles_observation()
    if sys.platform == "win32":
        from agents.tools import get_window_titles_observation

        raw_obs = get_window_titles_observation()
        assert raw_obs["ok"] is True
        expected_head = [str(t) for t in (raw_obs.get("window_titles") or []) if str(t).strip()][:30]
        assert titles[:5] == expected_head[:5]

    # 2. Real Win32 & UIA observe(): structured contract with honest availability (never lies in headless CI)
    async def _run() -> None:
        win_obs = await win32_backend.observe()
        assert win_obs["surface"] == "desktop_win32"
        assert "capture_available" in win_obs
        assert "input_available" in win_obs
        if not win_obs["capture_available"]:
            assert win_obs["unavailable_reason"]

        uia_backend = WindowsUiaBackend()
        uia_obs = await uia_backend.observe()
        assert uia_obs["surface"] == "windows_uia"
        assert uia_obs["capture_method"] in {"windows_uia_tree", "windows_uia_unavailable"}
        assert isinstance(uia_obs.get("ui_elements"), list)
        if not uia_obs["capture_available"]:
            assert uia_obs["unavailable_reason"]

        # 3. Verify WindowsUiaBackend._run_ps_uia enforces windowless creationflags + SW_HIDE on Windows
        if sys.platform == "win32":
            captured_kwargs: dict[str, object] = {}

            def _spy_run(cmd, **kwargs):
                captured_kwargs.update(kwargs)

                class _Done:
                    returncode = 0
                    stdout = json.dumps({"ok": True, "focused_element": {"name": "MockBtn"}, "ui_elements": []})
                    stderr = ""

                return _Done()

            monkeypatch.setattr(_sp, "run", _spy_run)
            out = uia_backend._run_ps_uia("Write-Output '{}'")
            assert out["ok"] is True
            cflags = int(captured_kwargs.get("creationflags") or 0)
            assert cflags & 0x08000000  # CREATE_NO_WINDOW
            assert not (cflags & 0x00000008)  # never combined with DETACHED_PROCESS
            si = captured_kwargs.get("startupinfo")
            assert si is not None and int(getattr(si, "wShowWindow", -1)) == 0  # SW_HIDE

        # 4. ComputerAgent.interact with chosen_method == "windows_uia" MUST fail closed when input_available=False
        class _UnavailableUia(WindowsUiaBackend):
            def observe_sync(self, *, max_elements: int = 25):
                return {
                    "surface": "windows_uia",
                    "capture_method": "windows_uia_unavailable",
                    "capture_available": False,
                    "input_available": False,
                    "ui_elements": [],
                    "focused_element": None,
                    "unavailable_reason": "UIA_FOCUSED_ELEMENT_UNAVAILABLE",
                }

            async def execute(self, operation: str, params: dict):
                raise AssertionError("execute() MUST NOT be called when input_available=False")

        async def _always_allow(**kwargs):
            return {"allowed": True, "request_id": kwargs.get("permission_request_id") or "perm-uia"}

        agent = ComputerAgent(
            uia_backend=_UnavailableUia(),
            preferred_surface="windows_uia",
            permission_evaluator=_always_allow,
        )
        try:
            blocked = await agent.interact(
                operation="invoke_control",
                method="windows_uia",
                params={"automation_id": "btnRun"},
                permission_request_id="perm-uia-1",
            )
            assert blocked.ok is False
            assert blocked.status == "UNAVAILABLE"
            assert blocked.error_code == "SURFACE_INPUT_UNAVAILABLE"
            assert "UIA_FOCUSED_ELEMENT_UNAVAILABLE" in blocked.message
        finally:
            await agent.close()

    asyncio.run(_run())


def test_isolated_runtime_bundle_excludes_playwright_and_fails_closed_browser_dom():
    import subprocess
    import sys
    import zipfile
    from scripts.prepare_python_runtime import ALLOWED_SITE_PACKAGE_PREFIXES, MANIFEST_PATH, OUTPUT_DIR

    assert "playwright" not in ALLOWED_SITE_PACKAGE_PREFIXES
    bundle_zip = OUTPUT_DIR / "runtime-bundle.zip"
    if bundle_zip.is_file() and MANIFEST_PATH.is_file():
        with zipfile.ZipFile(bundle_zip, "r") as zf:
            names = [n.lower() for n in zf.namelist()]
        assert not any("/site-packages/playwright" in n or "/site-packages/greenlet" in n for n in names)

    repo_root = Path(__file__).resolve().parent.parent
    probe_script = f"""
import asyncio, json, sys
sys.path[:] = [p for p in sys.path if "site-packages" not in p.lower()]
sys.path.insert(0, {repo_root.as_posix()!r})

from services.computer_agent import ComputerAgent, PlaywrightDomBackend

async def main():
    async def allow(**kwargs):
        return {{"allowed": True, "request_id": kwargs.get("permission_request_id") or "p1"}}
    dom = PlaywrightDomBackend(headless=True)
    caps = await dom.capabilities()
    obs = await dom.observe(url="https://example.com")
    agent = ComputerAgent(browser_backend=dom, permission_evaluator=allow)
    nav = await agent.interact(
        operation="navigate",
        method="browser_dom",
        params={{"url": "https://example.com"}},
        permission_request_id="p-nav-1",
    )
    auto_ctx = await agent.perceive(surface="auto")
    print(json.dumps({{
        "backend_available": dom.is_backend_available(),
        "caps_reason": caps.unavailable_reason,
        "obs_reason": obs.get("unavailable_reason"),
        "obs_fallbacks": obs.get("fallback_surfaces"),
        "nav_ok": nav.ok,
        "nav_status": nav.status,
        "nav_code": nav.error_code,
        "auto_surface": auto_ctx["observed_state"]["surface"],
    }}))

asyncio.run(main())
"""
    # -I (isolated mode) + stripped site-packages verifies real runtime-bundle isolation without Playwright
    proc = subprocess.run(
        [sys.executable, "-I", "-c", probe_script],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["backend_available"] is False
    assert data["caps_reason"] == "BROWSER_BACKEND_UNAVAILABLE"
    assert data["obs_reason"] == "BROWSER_BACKEND_UNAVAILABLE"
    assert data["obs_fallbacks"] == ["windows_uia", "desktop_win32"]
    assert data["nav_ok"] is False
    assert data["nav_status"] == "UNAVAILABLE"
    assert data["nav_code"] == "BROWSER_BACKEND_UNAVAILABLE"
    assert data["auto_surface"] in {"desktop_win32", "windows_uia"}
