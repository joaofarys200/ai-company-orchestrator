"""Persistent SQLite storage & checksummed checkpoints for Phase 6 Multi-Module Orchestration."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any
import uuid

from services.multi_module_orchestrator.contracts import CompositePlanSpec


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _canonical_checksum(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _resolve_db_path(
    db_path: str | Path | None = None,
    storage_dir: str | Path | None = None,
    project_root: str | Path | None = None,
) -> Path:
    if db_path is not None:
        candidate = Path(db_path)
        if candidate.is_dir() or candidate.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate / "orchestration_state.db"
        candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate
    if storage_dir is not None:
        base = Path(storage_dir)
        base.mkdir(parents=True, exist_ok=True)
        return base / "orchestration_state.db"
    env_dir = (os.getenv("JARVIS_ORCHESTRATION_DIR") or "").strip()
    if env_dir:
        base = Path(env_dir)
    elif project_root:
        base = Path(project_root) / ".jarvis" / "orchestration"
    else:
        base = Path.cwd() / ".jarvis" / "orchestration"
    base.mkdir(parents=True, exist_ok=True)
    return base / "orchestration_state.db"


@dataclass(slots=True)
class StepRuntimeRecord:
    step_id: str
    title: str
    owner_agent: str
    module: str
    action: str
    status: str = "PENDING"
    depends_on: list[str] = field(default_factory=list)
    mutating: bool = False
    risk_level: str = "READ_ONLY"
    attempt_count: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    permission_request_id: str | None = None
    authorizer: str | None = None
    executor: str | None = None
    outputs: dict[str, Any] = field(default_factory=dict)
    verification: dict[str, Any] | None = None
    error: str | None = None
    recovery_note: str | None = None
    wave_index: int = 0
    subagent_id: str | None = None
    context_scope: str = "isolated"
    live_logs: list[str] = field(default_factory=list)
    duration_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "title": self.title,
            "owner_agent": self.owner_agent,
            "module": self.module,
            "action": self.action,
            "status": self.status,
            "depends_on": list(self.depends_on),
            "mutating": self.mutating,
            "risk_level": self.risk_level,
            "attempt_count": self.attempt_count,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "permission_request_id": self.permission_request_id,
            "authorizer": self.authorizer,
            "executor": self.executor,
            "outputs": dict(self.outputs),
            "verification": dict(self.verification) if self.verification else None,
            "error": self.error,
            "recovery_note": self.recovery_note,
            "wave_index": self.wave_index,
            "subagent_id": self.subagent_id,
            "context_scope": self.context_scope,
            "live_logs": list(self.live_logs[-20:]),
            "duration_ms": self.duration_ms,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> StepRuntimeRecord:
        return cls(
            step_id=str(raw.get("step_id") or ""),
            title=str(raw.get("title") or ""),
            owner_agent=str(raw.get("owner_agent") or raw.get("agent_id") or ""),
            module=str(raw.get("module") or ""),
            action=str(raw.get("action") or ""),
            status=str(raw.get("status") or "PENDING"),
            depends_on=list(raw.get("depends_on") or []),
            mutating=bool(raw.get("mutating", False)),
            risk_level=str(raw.get("risk_level") or "READ_ONLY"),
            attempt_count=int(raw.get("attempt_count") or 0),
            started_at=raw.get("started_at"),
            finished_at=raw.get("finished_at"),
            permission_request_id=raw.get("permission_request_id"),
            authorizer=raw.get("authorizer"),
            executor=raw.get("executor"),
            outputs=dict(raw.get("outputs") or {}),
            verification=dict(raw["verification"]) if isinstance(raw.get("verification"), dict) else None,
            error=raw.get("error"),
            recovery_note=raw.get("recovery_note"),
            wave_index=max(0, int(raw.get("wave_index") or 0)),
            subagent_id=raw.get("subagent_id"),
            context_scope=str(raw.get("context_scope") or "isolated"),
            live_logs=[str(x) for x in (raw.get("live_logs") or [])][-20:],
            duration_ms=int(raw["duration_ms"]) if raw.get("duration_ms") is not None else None,
        )


@dataclass(slots=True)
class RunCheckpoint:
    checkpoint_id: str
    seq: int
    reason: str
    created_at: str
    run_status: str
    completed_steps: list[str]
    running_steps: list[str]
    failed_steps: list[str]
    environment_snapshot: dict[str, Any] = field(default_factory=dict)
    checksum: str = ""

    def _signed_payload(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "seq": self.seq,
            "reason": self.reason,
            "created_at": self.created_at,
            "run_status": self.run_status,
            "completed_steps": self.completed_steps,
            "running_steps": self.running_steps,
            "failed_steps": self.failed_steps,
            "environment_snapshot": self.environment_snapshot,
        }

    def finalize_checksum(self) -> None:
        self.checksum = _canonical_checksum(self._signed_payload())

    def verify_checksum(self) -> bool:
        return self.checksum == _canonical_checksum(self._signed_payload())

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "seq": self.seq,
            "reason": self.reason,
            "created_at": self.created_at,
            "run_status": self.run_status,
            "completed_steps": list(self.completed_steps),
            "running_steps": list(self.running_steps),
            "failed_steps": list(self.failed_steps),
            "environment_snapshot": dict(self.environment_snapshot),
            "checksum": self.checksum,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RunCheckpoint:
        return cls(
            checkpoint_id=str(raw.get("checkpoint_id") or ""),
            seq=int(raw.get("seq") or 0),
            reason=str(raw.get("reason") or raw.get("stage") or ""),
            created_at=str(raw.get("created_at") or ""),
            run_status=str(raw.get("run_status") or "PENDING"),
            completed_steps=list(raw.get("completed_steps") or raw.get("completed_step_ids") or []),
            running_steps=list(raw.get("running_steps") or []),
            failed_steps=list(raw.get("failed_steps") or []),
            environment_snapshot=dict(raw.get("environment_snapshot") or {}),
            checksum=str(raw.get("checksum") or ""),
        )


@dataclass(slots=True)
class RunRecord:
    run_id: str
    operation_id: str | None
    plan: CompositePlanSpec
    status: str = "PLANNED"
    proposer: str = "orchestrator"
    caller_role: str = "mission"
    step_records: dict[str, StepRuntimeRecord] = field(default_factory=dict)
    shared_context: dict[str, Any] = field(default_factory=dict)
    checkpoints: list[RunCheckpoint] = field(default_factory=list)
    recovery_events: list[dict[str, Any]] = field(default_factory=list)
    environment_snapshot: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_utc_iso)
    updated_at: str = field(default_factory=_utc_iso)
    cancel_requested: bool = False
    cancel_reason: str | None = None
    error: str | None = None
    execution_mode: str = "sequential"
    max_concurrency: int = 4
    active_wave: int = 0
    total_waves: int = 1
    final_summary: str | None = None
    reasoning_mode: str = "auto"
    llm_provider: str = "auto"
    resolved_provider: str | None = None
    resolved_model: str | None = None
    llm_concurrency: int = 1
    vram_guard_active: bool = False

    def progress_percentage(self) -> int:
        if not self.step_records:
            return 0
        done_states = {"SUCCEEDED", "FAILED", "SKIPPED_UPSTREAM_FAILED", "CANCELLED"}
        done = sum(1 for st in self.step_records.values() if st.status in done_states)
        return int(round((done / max(1, len(self.step_records))) * 100))

    def active_subagents_count(self) -> int:
        return sum(1 for st in self.step_records.values() if st.status == "RUNNING")

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "operation_id": self.operation_id,
            "plan": self.plan.to_dict(),
            "status": self.status,
            "progress_percentage": self.progress_percentage(),
            "proposer": self.proposer,
            "caller_role": self.caller_role,
            "steps": [s.to_dict() for s in self.step_records.values()],
            "shared_context": dict(self.shared_context),
            "checkpoints": [cp.to_dict() for cp in self.checkpoints[-10:]],
            "recovery_events": list(self.recovery_events[-12:]),
            "environment_snapshot": dict(self.environment_snapshot),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "cancel_requested": self.cancel_requested,
            "cancel_reason": self.cancel_reason,
            "error": self.error,
            "execution_mode": self.execution_mode,
            "max_concurrency": self.max_concurrency,
            "active_wave": self.active_wave,
            "total_waves": self.total_waves,
            "active_subagents": self.active_subagents_count(),
            "final_summary": self.final_summary,
            "reasoning_mode": self.reasoning_mode,
            "llm_provider": self.llm_provider,
            "resolved_provider": self.resolved_provider,
            "resolved_model": self.resolved_model,
            "llm_concurrency": self.llm_concurrency,
            "vram_guard_active": self.vram_guard_active,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RunRecord:
        plan = CompositePlanSpec.from_dict(dict(raw.get("plan") or {}))
        step_map: dict[str, StepRuntimeRecord] = {}
        for item in raw.get("steps") or []:
            if isinstance(item, dict) and item.get("step_id"):
                rec = StepRuntimeRecord.from_dict(item)
                step_map[rec.step_id] = rec
        checkpoints = [
            RunCheckpoint.from_dict(cp)
            for cp in (raw.get("checkpoints") or [])
            if isinstance(cp, dict)
        ]
        return cls(
            run_id=str(raw.get("run_id") or ""),
            operation_id=raw.get("operation_id"),
            plan=plan,
            status=str(raw.get("status") or "PLANNED"),
            proposer=str(raw.get("proposer") or "orchestrator"),
            caller_role=str(raw.get("caller_role") or "mission"),
            step_records=step_map,
            shared_context=dict(raw.get("shared_context") or {}),
            checkpoints=checkpoints,
            recovery_events=list(raw.get("recovery_events") or []),
            environment_snapshot=dict(raw.get("environment_snapshot") or {}),
            created_at=str(raw.get("created_at") or _utc_iso()),
            updated_at=str(raw.get("updated_at") or _utc_iso()),
            cancel_requested=bool(raw.get("cancel_requested", False)),
            cancel_reason=raw.get("cancel_reason"),
            error=raw.get("error"),
            execution_mode=str(raw.get("execution_mode") or "sequential"),
            max_concurrency=max(1, min(int(raw.get("max_concurrency") or 4), 8)),
            active_wave=max(0, int(raw.get("active_wave") or 0)),
            total_waves=max(1, int(raw.get("total_waves") or 1)),
            final_summary=raw.get("final_summary"),
            reasoning_mode=str(raw.get("reasoning_mode") or "auto"),
            llm_provider=str(raw.get("llm_provider") or "auto"),
            resolved_provider=raw.get("resolved_provider"),
            resolved_model=raw.get("resolved_model"),
            llm_concurrency=max(0, int(raw.get("llm_concurrency") if raw.get("llm_concurrency") is not None else 1)),
            vram_guard_active=bool(raw.get("vram_guard_active", False)),
        )


class OrchestrationRunStore:
    """Thread-safe WAL SQLite store for composite plans, step state, checksummed checkpoints & audit trail."""

    def __init__(
        self,
        storage_or_db: str | Path | None = None,
        *,
        storage_dir: str | Path | None = None,
        db_path: str | Path | None = None,
        project_root: str | Path | None = None,
    ) -> None:
        resolved_db = db_path if db_path is not None else storage_or_db
        self.db_path = _resolve_db_path(
            db_path=resolved_db,
            storage_dir=storage_dir,
            project_root=project_root,
        )
        self.storage_dir = self.db_path.parent
        self._lock = threading.Lock()
        self._cache: dict[str, RunRecord] = {}
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS orchestration_runs (
                    run_id TEXT PRIMARY KEY,
                    operation_id TEXT,
                    plan_id TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    status TEXT NOT NULL,
                    proposer_role TEXT NOT NULL,
                    caller_role TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    shared_context_json TEXT NOT NULL,
                    computer_context_json TEXT,
                    recovery_events_json TEXT NOT NULL,
                    audit_trail_json TEXT NOT NULL,
                    error_json TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    cancel_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS orchestration_steps (
                    run_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    seq_idx INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    module TEXT NOT NULL,
                    action TEXT NOT NULL,
                    depends_on_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    mutating INTEGER NOT NULL,
                    risk_level TEXT NOT NULL,
                    permission_request_id TEXT,
                    authorizer TEXT,
                    executor TEXT,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    inputs_json TEXT NOT NULL,
                    outputs_json TEXT,
                    postcondition_verified INTEGER,
                    verification_json TEXT,
                    recovery_json TEXT,
                    error_json TEXT,
                    started_at TEXT,
                    finished_at TEXT,
                    PRIMARY KEY (run_id, step_id),
                    FOREIGN KEY (run_id) REFERENCES orchestration_runs(run_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS orchestration_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    stage TEXT NOT NULL,
                    completed_step_ids_json TEXT NOT NULL,
                    running_step_ids_json TEXT NOT NULL DEFAULT '[]',
                    failed_step_ids_json TEXT NOT NULL DEFAULT '[]',
                    shared_context_json TEXT NOT NULL,
                    computer_context_json TEXT,
                    checksum TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES orchestration_runs(run_id) ON DELETE CASCADE
                );
                """
            )

    def save(self, record: RunRecord) -> None:
        record.updated_at = _utc_iso()
        self._cache[record.run_id] = record
        is_terminal = record.status in {"SUCCEEDED", "FAILED", "CANCELLED"}
        completed_at = record.updated_at if is_terminal else None

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO orchestration_runs (
                    run_id, operation_id, plan_id, goal, status, proposer_role, caller_role,
                    plan_json, shared_context_json, computer_context_json, recovery_events_json,
                    audit_trail_json, error_json, cancel_requested, cancel_reason,
                    created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    operation_id = excluded.operation_id,
                    status = excluded.status,
                    plan_json = excluded.plan_json,
                    shared_context_json = excluded.shared_context_json,
                    computer_context_json = excluded.computer_context_json,
                    recovery_events_json = excluded.recovery_events_json,
                    audit_trail_json = excluded.audit_trail_json,
                    error_json = excluded.error_json,
                    cancel_requested = excluded.cancel_requested,
                    cancel_reason = excluded.cancel_reason,
                    updated_at = excluded.updated_at,
                    completed_at = COALESCE(orchestration_runs.completed_at, excluded.completed_at)
                """,
                (
                    record.run_id,
                    record.operation_id,
                    record.plan.plan_id,
                    record.plan.goal,
                    record.status,
                    record.proposer,
                    record.caller_role,
                    json.dumps(record.plan.to_dict(), ensure_ascii=False),
                    json.dumps(record.shared_context, ensure_ascii=False),
                    json.dumps(record.environment_snapshot, ensure_ascii=False),
                    json.dumps(record.recovery_events, ensure_ascii=False),
                    json.dumps(record.shared_context.get("audit") or {}, ensure_ascii=False),
                    json.dumps(record.error, ensure_ascii=False) if record.error is not None else None,
                    1 if record.cancel_requested else 0,
                    record.cancel_reason,
                    record.created_at,
                    record.updated_at,
                    completed_at,
                ),
            )

            for idx, step in enumerate(record.step_records.values()):
                conn.execute(
                    """
                    INSERT INTO orchestration_steps (
                        run_id, step_id, seq_idx, title, agent_id, module, action,
                        depends_on_json, status, mutating, risk_level, permission_request_id,
                        authorizer, executor, attempt_count, inputs_json, outputs_json,
                        verification_json, recovery_json, error_json, started_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id, step_id) DO UPDATE SET
                        status = excluded.status,
                        permission_request_id = excluded.permission_request_id,
                        authorizer = excluded.authorizer,
                        executor = excluded.executor,
                        attempt_count = excluded.attempt_count,
                        outputs_json = excluded.outputs_json,
                        verification_json = excluded.verification_json,
                        recovery_json = excluded.recovery_json,
                        error_json = excluded.error_json,
                        started_at = excluded.started_at,
                        finished_at = excluded.finished_at
                    """,
                    (
                        record.run_id,
                        step.step_id,
                        idx,
                        step.title,
                        step.owner_agent,
                        step.module,
                        step.action,
                        json.dumps(step.depends_on, ensure_ascii=False),
                        step.status,
                        1 if step.mutating else 0,
                        step.risk_level,
                        step.permission_request_id,
                        step.authorizer,
                        step.executor,
                        step.attempt_count,
                        json.dumps({}, ensure_ascii=False),
                        json.dumps(step.outputs, ensure_ascii=False),
                        json.dumps(step.verification, ensure_ascii=False) if step.verification else None,
                        json.dumps(step.recovery_note, ensure_ascii=False) if step.recovery_note else None,
                        json.dumps(step.error, ensure_ascii=False) if step.error is not None else None,
                        step.started_at,
                        step.finished_at,
                    ),
                )

            for cp in record.checkpoints:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO orchestration_checkpoints (
                        checkpoint_id, run_id, seq, stage, completed_step_ids_json,
                        running_step_ids_json, failed_step_ids_json, shared_context_json,
                        computer_context_json, checksum, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cp.checkpoint_id,
                        record.run_id,
                        cp.seq,
                        cp.reason,
                        json.dumps(cp.completed_steps, ensure_ascii=False),
                        json.dumps(cp.running_steps, ensure_ascii=False),
                        json.dumps(cp.failed_steps, ensure_ascii=False),
                        json.dumps({"run_status": cp.run_status}, ensure_ascii=False),
                        json.dumps(cp.environment_snapshot, ensure_ascii=False),
                        cp.checksum,
                        cp.created_at,
                    ),
                )

    def create_checkpoint(
        self,
        record: RunRecord,
        *,
        reason: str,
        environment_snapshot: dict[str, Any] | None = None,
    ) -> RunCheckpoint:
        seq = (record.checkpoints[-1].seq + 1) if record.checkpoints else 1
        completed = [s.step_id for s in record.step_records.values() if s.status == "SUCCEEDED"]
        running = [s.step_id for s in record.step_records.values() if s.status == "RUNNING"]
        failed = [s.step_id for s in record.step_records.values() if s.status == "FAILED"]
        cp = RunCheckpoint(
            checkpoint_id=f"ckpt_{record.run_id}_{seq:03d}_{uuid.uuid4().hex[:6]}",
            seq=seq,
            reason=reason,
            created_at=_utc_iso(),
            run_status=record.status,
            completed_steps=completed,
            running_steps=running,
            failed_steps=failed,
            environment_snapshot=dict(environment_snapshot or record.environment_snapshot),
        )
        cp.finalize_checksum()
        record.checkpoints.append(cp)
        self.save(record)
        return cp

    def load(self, run_id: str) -> RunRecord | None:
        if run_id in self._cache:
            return self._cache[run_id]
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM orchestration_runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            step_rows = conn.execute(
                "SELECT * FROM orchestration_steps WHERE run_id = ? ORDER BY seq_idx ASC",
                (run_id,),
            ).fetchall()
            cp_rows = conn.execute(
                "SELECT * FROM orchestration_checkpoints WHERE run_id = ? ORDER BY seq ASC",
                (run_id,),
            ).fetchall()

        plan = CompositePlanSpec.from_dict(json.loads(row["plan_json"]))
        step_records: dict[str, StepRuntimeRecord] = {}
        for sr in step_rows:
            rec = StepRuntimeRecord(
                step_id=str(sr["step_id"]),
                title=str(sr["title"]),
                owner_agent=str(sr["agent_id"]),
                module=str(sr["module"]),
                action=str(sr["action"]),
                status=str(sr["status"]),
                depends_on=json.loads(sr["depends_on_json"]),
                mutating=bool(sr["mutating"]),
                risk_level=str(sr["risk_level"]),
                attempt_count=int(sr["attempt_count"] or 0),
                started_at=sr["started_at"],
                finished_at=sr["finished_at"],
                permission_request_id=sr["permission_request_id"],
                authorizer=sr["authorizer"],
                executor=sr["executor"],
                outputs=json.loads(sr["outputs_json"]) if sr["outputs_json"] else {},
                verification=json.loads(sr["verification_json"]) if sr["verification_json"] else None,
                error=json.loads(sr["error_json"]) if sr["error_json"] else None,
                recovery_note=json.loads(sr["recovery_json"]) if sr["recovery_json"] else None,
            )
            step_records[rec.step_id] = rec

        checkpoints: list[RunCheckpoint] = []
        for c in cp_rows:
            shared_meta = json.loads(c["shared_context_json"]) if c["shared_context_json"] else {}
            cp = RunCheckpoint(
                checkpoint_id=str(c["checkpoint_id"]),
                seq=int(c["seq"]),
                reason=str(c["stage"]),
                created_at=str(c["created_at"]),
                run_status=str(shared_meta.get("run_status") or row["status"]),
                completed_steps=json.loads(c["completed_step_ids_json"]),
                running_steps=json.loads(c["running_step_ids_json"]),
                failed_steps=json.loads(c["failed_step_ids_json"]),
                environment_snapshot=json.loads(c["computer_context_json"]) if c["computer_context_json"] else {},
                checksum=str(c["checksum"]),
            )
            if not cp.verify_checksum():
                raise ValueError(f"Checksum corrompido no checkpoint `{cp.checkpoint_id}`.")
            checkpoints.append(cp)

        rec_obj = RunRecord(
            run_id=str(row["run_id"]),
            operation_id=row["operation_id"],
            plan=plan,
            status=str(row["status"]),
            proposer=str(row["proposer_role"]),
            caller_role=str(row["caller_role"]),
            step_records=step_records,
            shared_context=json.loads(row["shared_context_json"]),
            checkpoints=checkpoints,
            recovery_events=json.loads(row["recovery_events_json"]),
            environment_snapshot=json.loads(row["computer_context_json"]) if row["computer_context_json"] else {},
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            cancel_requested=bool(row["cancel_requested"]),
            cancel_reason=row["cancel_reason"],
            error=json.loads(row["error_json"]) if row["error_json"] else None,
        )
        self._cache[run_id] = rec_obj
        return rec_obj

    def list_runs(self, *, limit: int = 20) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 100))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id FROM orchestration_runs ORDER BY updated_at DESC LIMIT ?",
                (capped,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            loaded = self.load(str(r["run_id"]))
            if loaded is not None:
                out.append(loaded.to_dict())
        return out
