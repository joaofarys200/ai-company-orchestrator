"""Unit & concurrency tests for Parallel Agent Swarms (MultiModuleOrchestrator)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from services.multi_module_orchestrator import (
    MultiModuleOrchestrator,
    OrchestrationRunStore,
    PlanStepSpec,
    compute_execution_waves,
    decompose_goal_to_swarm_steps,
)


def test_decompose_goal_builds_two_parallel_waves_with_isolated_scopes() -> None:
    steps = decompose_goal_to_swarm_steps(
        "Pesquisar WebAuthn, desenhar arquitetura e preparar guia técnico final",
        include_browser_qa=True,
        include_document_synthesis=True,
    )
    ids = [s["step_id"] for s in steps]
    assert ids == ["sub_research", "sub_coding", "sub_browser_qa", "sub_document"]

    wave0 = [s for s in steps if s["wave_index"] == 0]
    wave1 = [s for s in steps if s["wave_index"] == 1]
    assert len(wave0) == 3
    assert len(wave1) == 1
    assert all(s["depends_on"] == [] for s in wave0)
    assert set(wave1[0]["depends_on"]) == {"sub_research", "sub_coding", "sub_browser_qa"}
    # Distinct isolated scopes per subagent
    assert len({s["context_scope"] for s in steps}) == 4


def test_parallel_swarm_executes_wave0_concurrently_with_strict_context_isolation(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    in_flight = 0
    peak_in_flight = 0
    seen_contexts: dict[str, dict[str, Any]] = {}

    async def fake_specialist(step: PlanStepSpec, inputs: dict[str, Any]) -> dict[str, Any]:
        nonlocal in_flight, peak_in_flight
        in_flight += 1
        peak_in_flight = max(peak_in_flight, in_flight)
        try:
            seen_contexts[step.step_id] = dict(inputs)
            if step.step_id != "sub_document":
                # Mutate local inputs aggressively to prove siblings cannot observe mutation
                inputs["poisoned_by"] = step.step_id
                await asyncio.sleep(0.14)
                return {
                    "ok": True,
                    "summary": f"Resultado isolado de {step.step_id}",
                    "subagent_id": inputs["subagent_context"]["subagent_id"],
                }

            upstream = inputs.get("upstream_outputs") or {}
            assert set(upstream.keys()) == {"sub_research", "sub_coding", "sub_browser_qa"}
            # Mutate local copy of upstream_outputs to prove shared_context stays untouched
            upstream["mutated_locally"] = True
            await asyncio.sleep(0.03)
            return {
                "ok": True,
                "final_document": "Documento consolidado com pesquisa, código e QA.",
                "merged_count": 3,
            }
        finally:
            in_flight -= 1

    async def _run() -> None:
        store = OrchestrationRunStore(storage_dir=tmp_path)
        orch = MultiModuleOrchestrator(
            store=store,
            specialist_executor=fake_specialist,
            event_emitter=lambda ev: events.append(ev),
        )
        plan = orch.create_swarm_plan(
            goal="Construir módulo completo de autenticação com pesquisa, código, QA e relatório",
            max_concurrency=4,
        )
        assert plan.execution_mode == "parallel_swarm"
        assert plan.total_waves == 2

        t0 = time.monotonic()
        done = await orch.execute_run(plan.run_id)
        elapsed = time.monotonic() - t0

        assert done.status == "SUCCEEDED"
        assert peak_in_flight == 3, f"Expected 3 simultaneous subagents in wave 0, got {peak_in_flight}"
        # Sequential would take >= 3*0.14 + 0.03 = 0.45s; parallel wave takes ~0.17s
        assert elapsed < 0.40, f"Swarm did not execute wave 0 in parallel (elapsed={elapsed:.3f}s)"

        # Verify Wave 0 subagents had ZERO cross-bleed from siblings
        for sid in ("sub_research", "sub_coding", "sub_browser_qa"):
            ctx = seen_contexts[sid]
            assert "upstream_outputs" not in ctx
            assert ctx["subagent_context"]["context_scope"].startswith("isolated:")
            assert done.step_records[sid].duration_ms is not None
            assert len(done.step_records[sid].live_logs) >= 2

        # Verify consolidated final_summary populated from Wave 1 synthesis subagent
        assert done.final_summary == "Documento consolidado com pesquisa, código e QA."
        assert any(
            ev.get("type") == "orchestration_status" and (ev.get("run") or {}).get("active_subagents", 0) >= 2
            for ev in events
        )

        # Verify SQLite persistence round-trip preserves swarm metadata
        reloaded = store.load(plan.run_id)
        assert reloaded is not None
        assert reloaded.execution_mode == "parallel_swarm"
        assert reloaded.total_waves == 2
        assert reloaded.final_summary == done.final_summary

    asyncio.run(_run())


def test_parallel_swarm_enforces_max_concurrency_and_supports_cancellation(tmp_path: Path) -> None:
    in_flight = 0
    peak = 0

    async def bounded_specialist(step: PlanStepSpec, inputs: dict[str, Any]) -> dict[str, Any]:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            await asyncio.sleep(0.08)
            return {"ok": True, "summary": f"done {step.step_id}"}
        finally:
            in_flight -= 1

    async def _run() -> None:
        store = OrchestrationRunStore(storage_dir=tmp_path / "bounded")
        orch = MultiModuleOrchestrator(store=store, specialist_executor=bounded_specialist)
        plan = orch.create_swarm_plan(
            goal="Executar 4 frentes em paralelo com limite de 2",
            roles=["research", "coding", "browser_qa", "document"],
            max_concurrency=2,
        )
        waves = compute_execution_waves(plan.plan)
        assert len(waves) == 2
        res = await orch.execute_run(plan.run_id)
        assert res.status == "SUCCEEDED"
        assert peak == 2, f"Expected concurrency capped at 2, saw {peak}"

        # Test cooperative cancellation while Wave 0 is running
        started = asyncio.Event()

        async def slow_specialist(step: PlanStepSpec, inputs: dict[str, Any]) -> dict[str, Any]:
            started.set()
            await asyncio.sleep(5.0)
            return {"ok": True}

        orch2 = MultiModuleOrchestrator(
            store=OrchestrationRunStore(storage_dir=tmp_path / "cancel"),
            specialist_executor=slow_specialist,
        )
        p2 = orch2.create_swarm_plan(goal="Tarefa longa cancelável em swarm")
        task = asyncio.create_task(orch2.execute_run(p2.run_id))
        await asyncio.wait_for(started.wait(), timeout=2.0)
        cancelled = await orch2.cancel_run(p2.run_id, reason="Parado pelo utilizador")
        assert cancelled.status == "CANCELLED"
        try:
            await asyncio.wait_for(task, timeout=2.0)
        except asyncio.CancelledError:
            pass
        assert all(r.status == "CANCELLED" for r in cancelled.step_records.values())

    asyncio.run(_run())
