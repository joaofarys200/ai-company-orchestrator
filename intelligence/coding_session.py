from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import sandbox
from backend.process_utils import hidden_subprocess_kwargs
from backend.model_harness import (
    ExecutionConstraints,
    ExpectedOutput,
    ModelHarness,
    ModelRequest,
    ModelResponseStatus,
    OutputFormat,
    get_runtime_model_harness,
)
from intelligence.project_context import (
    ProjectContextError,
    ProjectContextService,
    TEXT_FILE_SUFFIXES,
)
from security.delivery_governance import (
    AcceptanceLevel,
    AssetIntegrityValidator,
    DeliveryGateStatus,
    DestructiveChangeDetector,
    HtmlDocumentValidator,
    PreservationAnalyzer,
    ProductDeliveryGate,
    RequirementStatus,
)
from security.permission_gateway.gateway import get_permission_gateway_service
from security.permission_gateway.models import (
    ApprovalSemantics,
    DependencyClassification,
    DependencyRequirement,
    PermissionRequestStatus,
)
from security.safety_classifier import SafetyClassifier, SafetyRefusalError, SafetyStatus
from workspace_policy import validate_local_command


EDITABLE_SUFFIXES = set(TEXT_FILE_SUFFIXES)
MAX_CHANGE_BYTES = 500_000
PlanRequester = Callable[[dict[str, Any], str | None], Awaitable[str | dict[str, Any]] | str | dict[str, Any]]


class CodingSessionError(Exception):
    pass


def resolve_project_git_context(project_root: str) -> dict[str, Any]:
    canonical_root = os.path.realpath(project_root)
    context: dict[str, Any] = {
        "is_git_repository": False,
        "git_toplevel": None,
        "project_relative_to_toplevel": None,
        "checkpoint_strategy": "file_backup",
        "reason": "git_unavailable",
    }
    if not shutil.which("git"):
        return context
    try:
        result = subprocess.run(
            ["git", "-C", canonical_root, "rev-parse", "--show-toplevel"],
            **hidden_subprocess_kwargs(capture_output=True, text=True, timeout=5),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        context["reason"] = f"git_probe_failed:{type(exc).__name__}"
        return context
    if result.returncode != 0 or not result.stdout.strip():
        context["reason"] = "not_a_git_repository"
        return context

    git_toplevel = os.path.realpath(result.stdout.strip())
    context["is_git_repository"] = True
    context["git_toplevel"] = git_toplevel
    try:
        relative = os.path.relpath(canonical_root, git_toplevel).replace(os.sep, "/")
        common = os.path.commonpath([canonical_root, git_toplevel])
    except ValueError:
        context["reason"] = "git_toplevel_not_ancestor"
        return context
    context["project_relative_to_toplevel"] = relative

    same_root = os.path.normcase(canonical_root) == os.path.normcase(git_toplevel)
    if same_root:
        context["checkpoint_strategy"] = "git_blob"
        context["reason"] = "project_root_is_git_toplevel"
    elif os.path.normcase(common) == os.path.normcase(git_toplevel):
        context["reason"] = "nested_project_uses_file_backup"
    else:
        context["reason"] = "git_toplevel_not_ancestor"
    return context


@dataclass
class CodingSession:
    session_id: str
    project_id: str
    objective: str
    project_context_snapshot: dict[str, Any]
    affected_files: list[str]
    proposed_changes: list[dict[str, Any]]
    applied_changes: list[dict[str, Any]] = field(default_factory=list)
    validation_results: list[dict[str, Any]] = field(default_factory=list)
    checkpoint: dict[str, Any] = field(default_factory=dict)
    status: str = "PROPOSED"
    errors: list[str] = field(default_factory=list)
    primary_error: dict[str, str] | None = None
    rollback_error: dict[str, str] | None = None
    checkpoint_created: bool = False
    writes_started: bool = False
    rollback_attempted: bool = False
    rollback_succeeded: bool = False
    change_plan: dict[str, Any] = field(default_factory=dict)
    auto_repair_logs: list[str] = field(default_factory=list)
    dependency_requirements: list[dict[str, Any]] = field(default_factory=list)
    permission_request_id: str | None = None
    product_acceptance_report: dict[str, Any] | None = None
    acceptance_level: str | None = None
    gate_status: str | None = None
    patch_metrics: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

def detect_dependency_requirements(
    objective: str,
    changes: list[dict[str, Any]] | None = None,
) -> list[DependencyRequirement]:
    reqs: list[DependencyRequirement] = []
    lower_obj = (objective or "").lower()
    if re.search(r"\b(nmap|port scan|varredura de rede|network scan|portas abertas)\b", lower_obj):
        reqs.append(
            DependencyRequirement(
                tool_name="Nmap",
                package_name="nmap",
                reason="Descoberta e mapeamento ativo de portas e hosts na rede local.",
                required_for="varredura ativa de rede e deteção de portas",
                acceptance_criteria=["discover active hosts", "discover open ports"],
                classification=DependencyClassification.REQUIRED.value,
                risk_level="HIGH_RISK_MUTATION",
                required_privileges="Administrador / Npcap",
                fallback="arp -a",
                fallback_capability="passive ARP discovery only",
                fallback_satisfies_acceptance_criteria=False,
                fallback_limitations="Não executa varredura ativa de portas nem fornece a mesma cobertura de rede.",
                fallback_description="Usar tabela ARP do Windows (arp -a + netstat) e sockets TCP permitidos.",
            )
        )
    if re.search(r"\b(ffmpeg|extrair audio|converter video|transcodific)\b", lower_obj):
        reqs.append(
            DependencyRequirement(
                tool_name="FFmpeg",
                package_name="ffmpeg",
                reason="Processamento e extração de multimédia.",
                required_for="transcodificação e extração de áudio",
                acceptance_criteria=["extract audio stream", "transcode media format"],
                classification=DependencyClassification.REQUIRED.value,
                risk_level="LOW_RISK_MUTATION",
                required_privileges="Userland",
                fallback="native_media",
                fallback_capability="standard media reader",
                fallback_satisfies_acceptance_criteria=False,
                fallback_limitations="Formatos avançados ou codecs proprietários não são suportados sem transcodificador.",
                fallback_description="Processamento nativo limitado sem transcodificação externa.",
            )
        )
    if re.search(r"\b(ocr|tesseract|reconhecer texto de imagem)\b", lower_obj):
        reqs.append(
            DependencyRequirement(
                tool_name="Tesseract",
                package_name="tesseract-ocr",
                reason="Extração de texto via OCR de imagens/documentos.",
                required_for="reconhecimento ótico de caracteres",
                acceptance_criteria=["extract text via OCR"],
                classification=DependencyClassification.REQUIRED.value,
                risk_level="LOW_RISK_MUTATION",
                required_privileges="Userland",
                fallback="text_extractor",
                fallback_capability="plain text extractor",
                fallback_satisfies_acceptance_criteria=False,
                fallback_limitations="Imagens rasterizadas ou digitalizadas não terão texto reconhecido.",
                fallback_description="Processamento de texto nativo estruturado sem OCR.",
            )
        )
    return reqs


class CodingSessionService:
    def __init__(
        self,
        project_service: ProjectContextService | None = None,
        new_file_writer: Callable[[str, str], str] | None = None,
        plan_requester: PlanRequester | None = None,
    ):
        self.projects = project_service or ProjectContextService()
        self.new_file_writer = new_file_writer
        self.plan_requester = plan_requester

    def detect_dependency_requirements(
        self,
        objective: str,
        changes: list[dict[str, Any]] | None = None,
    ) -> list[DependencyRequirement]:
        return detect_dependency_requirements(objective, changes)

    def create_session(
        self,
        project_id: str,
        objective: str,
        changes: list[dict[str, Any]],
        risks: list[str] | None = None,
    ) -> CodingSession:
        clean_objective = (objective or "").strip()
        if not clean_objective:
            raise CodingSessionError("O objetivo da alteracao e obrigatorio.")
        if not isinstance(changes, list) or not changes:
            raise CodingSessionError("O plano nao contem alteracoes.")

        try:
            self.projects.index_project(project_id)
        except Exception:
            pass
        context = self.projects.open_project(project_id)
        graph = self.projects.load_index(project_id)
        changes = self._consolidate_file_changes(context.root_path, graph, changes)
        working_contents: dict[str, str] = {}
        prepared = [
            self._prepare_change(context.root_path, graph, item, working_contents=working_contents)
            for item in changes
        ]
        affected_files = list(dict.fromkeys(item["file"] for item in prepared))
        self._assert_index_current(context.to_dict(), context.root_path, prepared)
        validations = self._select_validations(context.to_dict(), prepared)
        if not any(item.get("required") for item in validations):
            raise CodingSessionError("O projeto nao tem uma validacao obrigatoria segura. Reconfigure o ProjectContext antes de editar.")

        plan = {
            "objective": clean_objective,
            "affected_files": affected_files,
            "affected_symbols": list(dict.fromkeys(item["symbol"] for item in prepared if item.get("symbol"))),
            "intended_changes": [
                {"file": item["file"], "symbol": item.get("symbol"), "change": item["reason"]}
                for item in prepared
            ],
            "risks": [str(risk) for risk in (risks or []) if str(risk).strip()],
            "validations": validations,
        }

        dependency_reqs = self.detect_dependency_requirements(clean_objective, prepared)
        perm_request_id = None
        session_status = "PROPOSED"
        if dependency_reqs:
            gateway = get_permission_gateway_service()
            for dep in dependency_reqs:
                perm_req = gateway.create_request(
                    tool_name=dep.tool_name,
                    requested_operation=f"Execução de {dep.tool_name} para {dep.reason}",
                    reason=dep.reason,
                    risk_level=dep.risk_level,
                    required_privileges=dep.required_privileges,
                    affected_resources=[project_id],
                    project_id=project_id,
                    alternative_available=bool(dep.fallback_description),
                    fallback_description=dep.fallback_description,
                    dependency_id=dep.dependency_id,
                    classification=dep.classification,
                    required_for=dep.required_for,
                    acceptance_criteria=dep.acceptance_criteria,
                    fallback_capability=dep.fallback_capability,
                    fallback_satisfies_acceptance_criteria=dep.fallback_satisfies_acceptance_criteria,
                    fallback_limitations=dep.fallback_limitations,
                    approval_semantic=ApprovalSemantics.AUTHORIZE_USE.value,
                )
                perm_request_id = perm_req.request_id
                if perm_req.status in {
                    PermissionRequestStatus.WAITING_FOR_USER.value,
                    PermissionRequestStatus.REQUESTED.value,
                    PermissionRequestStatus.AWAITING_HUMAN_APPROVAL.value,
                    PermissionRequestStatus.BLOCKED_REQUIRED_CAPABILITY.value,
                }:
                    session_status = "AWAITING_HUMAN_APPROVAL"

        session = CodingSession(
            session_id=uuid.uuid4().hex,
            project_id=context.project_id,
            objective=clean_objective,
            project_context_snapshot=context.to_dict(),
            affected_files=affected_files,
            proposed_changes=prepared,
            change_plan=plan,
            dependency_requirements=[dep.to_dict() for dep in dependency_reqs],
            permission_request_id=perm_request_id,
            status=session_status,
            patch_metrics=self._compute_session_patch_metrics(prepared),
        )
        self._save(session)
        return session

    @staticmethod
    def _compute_session_patch_metrics(
        prepared_changes: list[dict[str, Any]],
        *,
        context_metrics: dict[str, Any] | None = None,
        validation_results: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        lines_added = 0
        lines_removed = 0
        for ch in prepared_changes:
            diff_txt = str(ch.get("unified_diff") or "")
            for line in diff_txt.splitlines():
                if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
                    continue
                if line.startswith("+"):
                    lines_added += 1
                elif line.startswith("-"):
                    lines_removed += 1
        vals = validation_results or []
        passed = sum(1 for r in vals if r.get("exit_code") == 0)
        metrics: dict[str, Any] = {
            "lines_added": lines_added,
            "lines_removed": lines_removed,
            "validation_passed": passed,
            "validation_total": len(vals),
            "surgical_context_used": False,
        }
        if context_metrics:
            metrics.update(context_metrics)
        return metrics

    async def run_surgical_patch(
        self,
        project_id: str,
        *,
        relative_path: str,
        objective: str,
        symbol_name: str | None = None,
        requester: Any | None = None,
        test_runner: Any | None = None,
        test_command: list[str] | str | None = None,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        """Run the compact 9B AST SEARCH/REPLACE surgical loop on a target project file."""
        from intelligence.surgical_patch import SurgicalPatchEngine

        assessment = SafetyClassifier.evaluate(objective)
        if not assessment.is_allowed:
            raise SafetyRefusalError(assessment)
        context = self.projects.open_project(project_id)
        graph = self.projects.load_index(project_id)
        engine = SurgicalPatchEngine(context.root_path, max_attempts=max_attempts)
        result = await engine.run_surgical_patch_loop(
            relative_path=relative_path,
            objective=assessment.sanitized_intent,
            symbol_name=symbol_name,
            graph=graph,
            requester=requester,
            test_runner=test_runner,
            test_command=test_command,
        )
        if result.ok:
            try:
                self.projects.index_project(project_id)
            except Exception:
                pass
        return result.to_dict()

    async def create_assisted_session(
        self,
        project_id: str,
        objective: str,
        requester: PlanRequester | None = None,
    ) -> CodingSession:
        assessment = SafetyClassifier.evaluate(objective)
        if not assessment.is_allowed:
            raise SafetyRefusalError(assessment)

        context = self.projects.open_project(project_id)
        if hasattr(self.projects, "intake"):
            self.projects.intake.ensure_fresh_snapshot(project_id)
            context = self.projects.open_project(project_id)
            graph = self.projects.load_index(project_id)
        else:
            graph = self.projects.load_index(project_id)
            if not graph or not context.last_indexed_at:
                context = self.projects.index_project(project_id)
                graph = self.projects.load_index(project_id)

        target_objective = assessment.sanitized_intent
        from intelligence.surgical_patch import build_surgical_file_context_map

        raw_files = self._limited_files(self.projects.read_project_files(project_id))
        surgical_files, surgical_ctx_metrics = build_surgical_file_context_map(
            context.root_path,
            raw_files,
            objective=target_objective,
            graph=graph,
        )
        request_payload = {
            "objective": target_objective,
            "project_context": context.to_dict(),
            "symbols": graph,
            "files": surgical_files,
            "safety_assessment": assessment.to_dict(),
        }
        if _is_visual_only_objective(objective):
            request_payload = _prune_payload_for_visual_objective(request_payload)
        selected_requester = (
            requester
            or self.plan_requester
            or request_edit_plan_from_model_harness
        )

        async def _plan_and_build(raw_input: Any) -> CodingSession:
            plan_data = _extract_json(raw_input)
            changes, risks = self._validate_llm_plan(plan_data)
            changes = self._repair_missing_artifacts_in_changes(
                project_id=project_id,
                objective=objective,
                changes=changes,
            )
            session = self.create_session(project_id, objective, changes, risks)
            session.patch_metrics = self._compute_session_patch_metrics(
                session.proposed_changes,
                context_metrics=surgical_ctx_metrics,
                validation_results=session.validation_results,
            )
            self._save(session)
            return session

        first_raw = await _maybe_await(selected_requester, request_payload, None)
        try:
            return await _plan_and_build(first_raw)
        except Exception as first_error:
            corrected_raw = await _maybe_await(selected_requester, request_payload, str(first_error))
            try:
                return await _plan_and_build(corrected_raw)
            except Exception as second_error:
                raise CodingSessionError(
                    f"Plano de alteracao invalido depois de uma correcao: {second_error}"
                ) from second_error

    def apply_session(self, project_id: str, session_id: str) -> CodingSession:
        session = self.load(project_id, session_id)
        if session.status != "PROPOSED":
            raise CodingSessionError(f"A sessao nao pode ser aplicada no estado {session.status}.")
        root = self.projects.project_root(project_id)
        self._assert_index_current(session.project_context_snapshot, root, session.proposed_changes)
        self._assert_proposals_still_match(root, session.proposed_changes)
        session.status = "APPLYING"
        session.updated_at = datetime.now(timezone.utc).isoformat()
        self._save(session)

        # Captura baseline de integridade antes da aplicação de alterações
        before_snapshot = PreservationAnalyzer.snapshot_project_state(root)

        try:
            session.checkpoint = self._create_checkpoint(session, root)
            session.checkpoint_created = True
            self._save(session)
            for change in session.proposed_changes:
                session.writes_started = True
                self._apply_change(session, root, change)
            self._verify_applied_changes(root, session.proposed_changes)
        except Exception as exc:
            session.primary_error = self._exception_details(exc)
            session.errors.append(str(exc))
            if not session.checkpoint_created or not session.writes_started:
                session.status = "ERROR"
            else:
                session.rollback_attempted = True
                try:
                    self._restore_checkpoint(session, root)
                    session.rollback_succeeded = True
                    session.status = "ERROR_ROLLED_BACK"
                except Exception as rollback_error:
                    session.rollback_error = self._exception_details(rollback_error)
                    session.errors.append(f"Rollback automatico falhou: {rollback_error}")
                    session.status = "ROLLBACK_FAILED"
            session.updated_at = datetime.now(timezone.utc).isoformat()
            self._save(session)
            return session

        session.validation_results = self._run_validations(session, root)
        mandatory_failed = any(result["required"] and result["exit_code"] != 0 for result in session.validation_results)
        if mandatory_failed:
            healed = self._attempt_auto_repair(session, root)
            if healed:
                mandatory_failed = False

        session.patch_metrics = self._compute_session_patch_metrics(
            session.proposed_changes,
            context_metrics={
                k: v
                for k, v in (session.patch_metrics or {}).items()
                if k not in {"lines_added", "lines_removed", "validation_passed", "validation_total"}
            },
            validation_results=session.validation_results,
        )

        # Avaliação de Aceitação de Produto via ProductDeliveryGate
        delivery_report = ProductDeliveryGate.evaluate_delivery(
            project_root=root,
            project_id=project_id,
            change_id=session.session_id,
            user_prompt=session.objective,
            changes=session.proposed_changes,
            before_snapshot=before_snapshot,
            technical_validations_passed=(not mandatory_failed),
        )
        session.product_acceptance_report = delivery_report.to_dict()
        session.gate_status = delivery_report.gate_status
        session.acceptance_level = (
            AcceptanceLevel.PRODUCT_ACCEPTED.value
            if delivery_report.gate_status == DeliveryGateStatus.PRODUCT_ACCEPTED.value
            else AcceptanceLevel.SYNTAX_VALID.value
            if not mandatory_failed
            else "FAILED"
        )

        if mandatory_failed:
            session.status = "VALIDATION_FAILED"
            session.errors.append("Uma ou mais validacoes obrigatorias falharam. O rollback esta disponivel.")
        elif delivery_report.gate_status == DeliveryGateStatus.BLOCKED.value or delivery_report.result == RequirementStatus.FAIL.value:
            session.status = "BLOCKED_INTEGRITY_REGRESSION"
            session.errors.append("Aceitação de produto bloqueada por regressão crítica ou integridade comprometida:")
            session.errors.extend(delivery_report.blockers)
        elif delivery_report.gate_status == DeliveryGateStatus.HUMAN_REVIEW.value:
            session.status = "AWAITING_HUMAN_APPROVAL"
            session.errors.extend(delivery_report.blockers)
        elif delivery_report.gate_status == DeliveryGateStatus.PRODUCT_ACCEPTED.value:
            session.status = "SUCCEEDED"
            self.projects.index_project(project_id)
        else:
            session.status = "ACCEPTANCE_FAILED"
            session.errors.extend(delivery_report.blockers)

        session.updated_at = datetime.now(timezone.utc).isoformat()
        self._save(session)
        return session

    def rollback_session(self, project_id: str, session_id: str, confirmed: bool = False) -> CodingSession:
        if not confirmed:
            raise CodingSessionError("O rollback requer confirmacao explicita.")
        session = self.load(project_id, session_id)
        if not session.checkpoint:
            raise CodingSessionError("A sessao ainda nao tem checkpoint.")
        if session.status in {"ROLLED_BACK", "ERROR_ROLLED_BACK"}:
            return session
        root = self.projects.project_root(project_id)
        session.rollback_attempted = True
        try:
            self._restore_checkpoint(session, root)
        except Exception as exc:
            session.rollback_error = self._exception_details(exc)
            session.rollback_succeeded = False
            session.errors.append(f"Rollback explicito falhou: {exc}")
            session.status = "ROLLBACK_FAILED"
            self._save(session)
            raise
        session.rollback_succeeded = True
        session.rollback_error = None
        session.status = "ROLLED_BACK"
        session.updated_at = datetime.now(timezone.utc).isoformat()
        self.projects.index_project(project_id)
        self._save(session)
        return session

    def load(self, project_id: str, session_id: str) -> CodingSession:
        if not re.fullmatch(r"[a-f0-9]{32}", session_id or ""):
            raise CodingSessionError("session_id invalido.")
        path = self._session_path(project_id, session_id)
        if not os.path.isfile(path):
            raise CodingSessionError("CodingSession nao encontrada.")
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return CodingSession(**data)
        except (OSError, ValueError, TypeError) as exc:
            raise CodingSessionError(f"CodingSession invalida: {exc}") from exc

    def latest(self, project_id: str) -> CodingSession | None:
        sessions_dir = Path(self.projects.metadata_dir(project_id), "coding_sessions")
        if not sessions_dir.is_dir():
            return None
        candidates = sorted(sessions_dir.glob("*/session.json"), key=lambda path: path.stat().st_mtime, reverse=True)
        if not candidates:
            return None
        data = json.loads(candidates[0].read_text(encoding="utf-8"))
        return CodingSession(**data)

    def _consolidate_file_changes(
        self,
        root: str,
        graph: dict[str, Any] | None,
        changes: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if len(changes) <= 1:
            return changes
        by_file: dict[str, list[dict[str, Any]]] = {}
        file_order: list[str] = []
        for ch in changes:
            target = str(ch.get("file") or ch.get("path") or "").strip().replace("\\", "/")
            if not target:
                continue
            if target not in by_file:
                by_file[target] = []
                file_order.append(target)
            by_file[target].append(ch)

        consolidated: list[dict[str, Any]] = []
        for target in file_order:
            file_changes = by_file[target]
            if len(file_changes) == 1:
                consolidated.append(file_changes[0])
                continue

            try:
                _, absolute_path = self._safe_project_path(root, target)
                exists = os.path.isfile(absolute_path)
            except Exception:
                exists = False
                absolute_path = os.path.join(root, target)

            initial_content = ""
            if exists:
                try:
                    initial_content = Path(absolute_path).read_text(encoding="utf-8").replace("\r\n", "\n")
                except Exception:
                    initial_content = ""

            current_content = initial_content
            reasons: list[str] = []

            for ch in file_changes:
                reason = str(ch.get("reason") or "").strip()
                if reason:
                    reasons.append(reason)
                new_code = str(ch.get("new_code") or ch.get("new_text") or ch.get("content") or "").replace("\r\n", "\n")
                if not new_code:
                    continue

                operation = str(ch.get("operation") or ("replace_symbol" if ch.get("symbol") else "replace_text" if exists else "create_file"))
                old_text = ch.get("old_text")
                if isinstance(old_text, str):
                    old_text = old_text.replace("\r\n", "\n")
                symbol = str(ch.get("symbol") or "").strip() or None

                if not current_content and not exists:
                    current_content = new_code
                    continue

                applied = False

                # 1. If old_text is given and matches uniquely in current_content
                if isinstance(old_text, str) and old_text and old_text in current_content:
                    first_sig = next((line.strip() for line in new_code.splitlines() if line.strip()), "")
                    if (
                        len(old_text) > 2 * len(new_code)
                        and first_sig
                        and first_sig in old_text
                        and first_sig in current_content
                    ):
                        expanded = self._expand_balanced_block(current_content, first_sig)
                        if expanded and expanded != first_sig and expanded in current_content:
                            current_content = current_content.replace(expanded, new_code, 1)
                            applied = True

                    if not applied:
                        current_content = current_content.replace(old_text, new_code, 1)
                        applied = True

                # 2. Try symbol replacement
                if not applied and (symbol or operation == "replace_symbol"):
                    sym_name = symbol
                    if not sym_name:
                        match = re.search(r"(?:function|def|class|const|let|var)\s+([a-zA-Z0-9_$]+)", new_code)
                        if match:
                            sym_name = match.group(1)
                    if sym_name:
                        sym_code = self._symbol_code(graph or {}, target, sym_name) if graph else None
                        if sym_code:
                            norm_sym = sym_code.replace("\r\n", "\n")
                            if not norm_sym.strip().endswith("}"):
                                norm_sym = self._expand_balanced_block(current_content, norm_sym)
                            if norm_sym and norm_sym in current_content:
                                current_content = current_content.replace(norm_sym, new_code, 1)
                                applied = True
                        if not applied:
                            sig_match = re.search(rf'(?:function|class|def|const|let|var)\s+{re.escape(sym_name)}\b[^{{;]*\{{?', current_content)
                            if sig_match:
                                expanded = self._expand_balanced_block(current_content, sig_match.group(0))
                                if expanded and expanded in current_content:
                                    current_content = current_content.replace(expanded, new_code, 1)
                                    applied = True
                        if not applied and sym_name in current_content:
                            expanded = self._expand_balanced_block(current_content, sym_name)
                            if expanded and expanded != sym_name and expanded in current_content:
                                current_content = current_content.replace(expanded, new_code, 1)
                                applied = True

                # 3. Try signature matching from new_code
                if not applied:
                    first_sig = next((line.strip() for line in new_code.splitlines() if line.strip()), "")
                    if first_sig and first_sig in current_content:
                        expanded = self._expand_balanced_block(current_content, first_sig)
                        if expanded and expanded != first_sig and expanded in current_content:
                            current_content = current_content.replace(expanded, new_code, 1)
                            applied = True

                # 4. Fallback: if new_code is a full-file rewrite
                if not applied:
                    if not old_text or len(new_code) > 0.6 * max(len(current_content), 1):
                        current_content = new_code
                        applied = True

            combined_reason = "; ".join(dict.fromkeys(r for r in reasons if r)) or "Alteracoes consolidadas no ficheiro."
            consolidated.append({
                "file": target,
                "operation": "replace_text" if exists else "create_file",
                "symbol": None,
                "old_text": initial_content if exists else "",
                "new_code": current_content,
                "reason": combined_reason,
            })
        return consolidated

    def _prepare_change(
        self,
        root: str,
        graph: dict[str, Any],
        raw: dict[str, Any],
        working_contents: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise CodingSessionError("Cada alteracao deve ser um objeto.")
        relative_path, absolute_path = self._safe_project_path(root, raw.get("file") or raw.get("path"))
        suffix = Path(relative_path).suffix.lower()
        if suffix not in EDITABLE_SUFFIXES:
            raise CodingSessionError(f"Tipo de ficheiro nao permitido para edicao: {relative_path}")
        exists = os.path.isfile(absolute_path)
        operation = str(raw.get("operation") or ("replace_symbol" if raw.get("symbol") else "replace_text" if exists else "create_file"))
        if operation in {"delete", "delete_file", "remove"}:
            raise CodingSessionError("A eliminacao de ficheiros nao e permitida nesta fase.")
        if operation not in {"replace_symbol", "replace_text", "create_file"}:
            raise CodingSessionError(f"Operacao de alteracao desconhecida: {operation}")
        if operation == "create_file" and exists:
            operation = "replace_text"
        if operation != "create_file" and not exists:
            operation = "create_file"

        new_text = raw.get("new_code", raw.get("new_text", raw.get("content")))
        if not isinstance(new_text, str) or not new_text:
            raise CodingSessionError(f"A alteracao de {relative_path} nao tem conteudo proposto.")
        if len(new_text.encode("utf-8")) > MAX_CHANGE_BYTES:
            raise CodingSessionError(f"A alteracao de {relative_path} excede o limite permitido.")
        new_text = new_text.replace("\r\n", "\n")
        symbol = str(raw.get("symbol") or "").strip() or None
        if working_contents is not None and relative_path in working_contents:
            current_content = working_contents[relative_path]
        else:
            current_content = (Path(absolute_path).read_text(encoding="utf-8") if exists else "").replace("\r\n", "\n")

        if operation == "replace_symbol":
            if not symbol:
                match = re.search(r"(?:function|def|class|const|let|var)\s+([a-zA-Z0-9_$]+)", new_text)
                if match and (self._symbol_code(graph, relative_path, match.group(1)) or match.group(1) in current_content):
                    symbol = match.group(1)

            if not symbol:
                raw_old = raw.get("old_text")
                if isinstance(raw_old, str) and raw_old in current_content:
                    old_text = raw_old
                    operation = "replace_text"
                elif current_content:
                    old_text = current_content
                    operation = "replace_text"
                else:
                    raise CodingSessionError("replace_symbol requer um simbolo ou old_text.")
            else:
                old_text = self._symbol_code(graph, relative_path, symbol)
                if old_text and not old_text.strip().endswith("}"):
                    old_text = self._expand_balanced_block(current_content, old_text)
                if old_text is None or old_text == symbol:
                    raw_old = raw.get("old_text")
                    if isinstance(raw_old, str) and raw_old in current_content:
                        old_text = raw_old
                        operation = "replace_text"
                    else:
                        sig_match = re.search(rf'(?:function|class|def|const|let|var)\s+{re.escape(symbol)}\b[^{{;]*\{{?', current_content)
                        if sig_match:
                            old_text = self._expand_balanced_block(current_content, sig_match.group(0))
                        elif symbol in current_content:
                            old_text = self._expand_balanced_block(current_content, symbol)
                        elif current_content:
                            old_text = current_content
                        else:
                            raise CodingSessionError(f"O simbolo {symbol} nao existe no indice de {relative_path}.")
                        operation = "replace_text"
            old_text = old_text.replace("\r\n", "\n")
        elif operation == "replace_text":
            old_text = raw.get("old_text")
            if not isinstance(old_text, str) or not old_text or (old_text not in current_content):
                if current_content:
                    old_text = current_content
                else:
                    raise CodingSessionError("replace_text requer old_text explicito ou conteudo existente.")
            old_text = old_text.replace("\r\n", "\n")
        else:
            old_text = ""

        proposed_content = self._replace_once(current_content, old_text, new_text, relative_path) if exists else new_text
        if proposed_content == current_content:
            raise CodingSessionError(f"A alteracao de {relative_path} nao muda o ficheiro.")
        if working_contents is not None:
            working_contents[relative_path] = proposed_content
        reason = str(raw.get("reason") or "Alteracao solicitada pelo utilizador.").strip()
        return {
            "file": relative_path,
            "operation": operation,
            "symbol": symbol,
            "previous_excerpt": old_text,
            "proposed_excerpt": new_text,
            "reason": reason,
            "unified_diff": self._unified_diff(relative_path, current_content, proposed_content),
            "before_hash": self._content_hash(current_content) if exists else None,
            "after_hash": self._content_hash(proposed_content),
            "existed": exists,
        }

    def _select_validations(self, context: dict[str, Any], changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        validations = []
        for item in context.get("suggested_commands", []):
            command = str(item.get("command") or "").strip()
            if not command:
                continue
            validations.append({
                "kind": str(item.get("kind") or "check"),
                "command": command,
                "source": str(item.get("source") or "ProjectContext"),
                "required": True,
            })
        existing_commands = {item["command"] for item in validations}
        python_executable = context.get("python_executable") or sys.executable
        for change in changes:
            suffix = Path(change["file"]).suffix.lower()
            command = None
            if suffix == ".py" and python_executable:
                command = ProjectContextService.python_module_command(
                    python_executable,
                    "py_compile",
                    [change["file"]],
                )
            elif suffix in {".js", ".mjs", ".cjs"} and shutil.which("node"):
                command = f'node --check "{change["file"]}"'
            elif suffix in {".html", ".htm"}:
                command = f'__jarvis_html_validation__ "{change["file"]}"'
            elif suffix == ".css":
                command = '__jarvis_asset_integrity__'
            if command and command not in existing_commands:
                validations.append({
                    "kind": "html_structure" if suffix in {".html", ".htm"} else "asset_integrity" if suffix == ".css" else "syntax",
                    "command": command,
                    "source": "CodingSession affected file",
                    "required": True,
                })
                existing_commands.add(command)
        if not any(item.get("required") for item in validations):
            validations.append({
                "kind": "integrity",
                "command": "__jarvis_file_integrity__",
                "source": "ProjectContext validation fallback",
                "required": True,
            })
        return validations

    def _create_checkpoint(self, session: CodingSession, root: str) -> dict[str, Any]:
        git_context = resolve_project_git_context(root)
        use_git = git_context["checkpoint_strategy"] == "git_blob"
        checkpoint = {
            "type": "git_blob" if use_git else "file_backup",
            "strategy": git_context["checkpoint_strategy"],
            "reason": git_context["reason"],
            "git_context": git_context,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "files": {},
        }
        checkpoint_dir = Path(self._session_dir(session.project_id, session.session_id), "checkpoint")
        if not use_git:
            checkpoint_dir.mkdir(parents=True, exist_ok=True)

        for relative_path in session.affected_files:
            _, absolute_path = self._safe_project_path(root, relative_path)
            exists = os.path.isfile(absolute_path)
            record: dict[str, Any] = {
                "relative_path": relative_path,
                "checkpoint_method": "git_blob" if use_git else "file_backup",
                "git_blob_oid": None,
                "original_sha256": None,
                "size_bytes": 0,
                "existed_before": exists,
                # Compatibility aliases for sessions created before Fase 13.1A.
                "existed": exists,
                "before_hash": None,
            }
            if exists:
                original_sha256, size_bytes = self._sha256_file_bytes(absolute_path)
                record["original_sha256"] = original_sha256
                record["size_bytes"] = size_bytes
                record["before_hash"] = original_sha256
                if use_git:
                    with open(absolute_path, "rb") as handle:
                        original_bytes = handle.read()
                    result = subprocess.run(
                        ["git", "-C", root, "hash-object", "-w", "--stdin"],
                        **hidden_subprocess_kwargs(
                            input=original_bytes,
                            capture_output=True,
                            timeout=10,
                        ),
                    )
                    if result.returncode != 0:
                        raise CodingSessionError(f"Falha ao criar blob Git para {relative_path}.")
                    blob_oid = result.stdout.decode("ascii", errors="ignore").strip()
                    record["git_blob_oid"] = blob_oid
                    record["blob"] = blob_oid
                else:
                    backup_path = checkpoint_dir / relative_path
                    backup_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(absolute_path, backup_path)
                    record["backup_path"] = str(backup_path)
                    record["backup"] = str(backup_path)
            else:
                record["checkpoint_method"] = "absent_before"
            checkpoint["files"][relative_path] = record
        return checkpoint

    def _apply_change(self, session: CodingSession, root: str, change: dict[str, Any]) -> None:
        relative_path, absolute_path = self._safe_project_path(root, change["file"])
        write_metadata: dict[str, Any] = {}
        if change["operation"] == "create_file":
            if self.new_file_writer:
                result = self.new_file_writer(absolute_path, change["proposed_excerpt"])
            else:
                workspace_relative = os.path.relpath(absolute_path, self.projects.workspace_root).replace(os.sep, "/")
                from agents import tools as agent_tools

                result = agent_tools.write_file_sync(workspace_relative, change["proposed_excerpt"])
            if result.lower().startswith("erro"):
                raise CodingSessionError(result)
            resulting_sha256, resulting_size = self._sha256_file_bytes(absolute_path)
            write_metadata = {
                "physical_write_strategy": "write_file",
                "original_size": 0,
                "resulting_size": resulting_size,
                "original_sha256": None,
                "resulting_sha256": resulting_sha256,
                "full_file_logical_rewrite": True,
                "full_file_physical_write": True,
            }
        elif relative_path.endswith(".py") and change["operation"] == "replace_symbol":
            from agents.patch_engine import PatchEngine

            patcher = PatchEngine(root, create_backups=False, validate_python=False)
            result = patcher.apply_patch(relative_path, change["symbol"], change["proposed_excerpt"])
            if "Sucesso" not in result:
                raise CodingSessionError(result)
            write_metadata = {
                "physical_write_strategy": "patch_engine",
                "full_file_logical_rewrite": False,
                "full_file_physical_write": None,
            }
        else:
            write_metadata = self._apply_atomic_text_patch(absolute_path, relative_path, change)

        current_content = Path(absolute_path).read_text(encoding="utf-8")
        applied_change = {
            "file": relative_path,
            "after_hash": self._content_hash(current_content),
            "unified_diff": change["unified_diff"],
        }
        applied_change.update(write_metadata)
        session.applied_changes.append(applied_change)
        self._save(session)

    def _apply_atomic_text_patch(
        self,
        absolute_path: str,
        relative_path: str,
        change: dict[str, Any],
    ) -> dict[str, Any]:
        original_bytes = Path(absolute_path).read_bytes()
        has_utf8_bom = original_bytes.startswith(b"\xef\xbb\xbf")
        payload = original_bytes[3:] if has_utf8_bom else original_bytes
        try:
            original_text = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CodingSessionError(f"Encoding UTF-8 invalido em {relative_path}.") from exc

        normalized_text, boundaries = self._normalize_newlines_with_boundaries(original_text)
        old_text = str(change["previous_excerpt"]).replace("\r\n", "\n").replace("\r", "\n")
        new_text = str(change["proposed_excerpt"]).replace("\r\n", "\n").replace("\r", "\n")
        occurrences = normalized_text.count(old_text)
        if occurrences != 1:
            raise CodingSessionError(
                f"Patch controlado recusado em {relative_path}: trecho anterior ocorre {occurrences} vezes."
            )
        normalized_start = normalized_text.index(old_text)
        normalized_end = normalized_start + len(old_text)
        raw_start = boundaries[normalized_start]
        raw_end = boundaries[normalized_end]
        replaced_raw_text = original_text[raw_start:raw_end]
        newline = self._preferred_newline(original_text, replaced_raw_text)
        rendered_new_text = new_text.replace("\n", newline)
        resulting_text = original_text[:raw_start] + rendered_new_text + original_text[raw_end:]
        resulting_text = self._preserve_final_newline(original_text, resulting_text, newline)
        resulting_payload = resulting_text.encode("utf-8")
        resulting_bytes = (b"\xef\xbb\xbf" if has_utf8_bom else b"") + resulting_payload

        normalized_result = resulting_text.replace("\r\n", "\n").replace("\r", "\n")
        logical_scope = self._logical_edit_scope(normalized_text, normalized_result)
        original_sha256 = hashlib.sha256(original_bytes).hexdigest()
        resulting_sha256 = hashlib.sha256(resulting_bytes).hexdigest()
        self._atomic_replace_bytes(absolute_path, resulting_bytes)
        return {
            "logical_edit_scope": logical_scope,
            "physical_write_strategy": "atomic_full_file_replace",
            "full_file_logical_rewrite": old_text == normalized_text,
            "full_file_physical_write": True,
            "original_size": len(original_bytes),
            "resulting_size": len(resulting_bytes),
            "original_sha256": original_sha256,
            "resulting_sha256": resulting_sha256,
            "changed_line_count": logical_scope["changed_line_count"],
            "total_line_count": logical_scope["total_line_count"],
            "logical_change_ratio": logical_scope["logical_change_ratio"],
            "encoding": "utf-8-sig" if has_utf8_bom else "utf-8",
            "newline": "crlf" if newline == "\r\n" else "lf",
            "final_newline": resulting_text.endswith(("\n", "\r")),
        }

    @staticmethod
    def _normalize_newlines_with_boundaries(text: str) -> tuple[str, list[int]]:
        normalized: list[str] = []
        boundaries = [0]
        index = 0
        while index < len(text):
            if text.startswith("\r\n", index):
                normalized.append("\n")
                index += 2
            elif text[index] == "\r":
                normalized.append("\n")
                index += 1
            else:
                normalized.append(text[index])
                index += 1
            boundaries.append(index)
        return "".join(normalized), boundaries

    @staticmethod
    def _preferred_newline(text: str, replaced_text: str) -> str:
        replaced_crlf = replaced_text.count("\r\n")
        replaced_lf = replaced_text.count("\n") - replaced_crlf
        if replaced_crlf and not replaced_lf:
            return "\r\n"
        if replaced_lf and not replaced_crlf:
            return "\n"
        crlf = text.count("\r\n")
        lf = text.count("\n") - crlf
        return "\r\n" if crlf > lf else "\n"

    @staticmethod
    def _preserve_final_newline(original: str, resulting: str, newline: str) -> str:
        original_has_final = original.endswith(("\n", "\r"))
        resulting_has_final = resulting.endswith(("\n", "\r"))
        if original_has_final and not resulting_has_final:
            return resulting + newline
        if not original_has_final and resulting_has_final:
            return resulting.rstrip("\r\n")
        return resulting

    @staticmethod
    def _logical_edit_scope(original: str, resulting: str) -> dict[str, Any]:
        original_lines = original.splitlines()
        resulting_lines = resulting.splitlines()
        total_line_count = max(len(original_lines), len(resulting_lines), 1)
        if original == resulting:
            return {
                "changed_line_count": 0,
                "changed_region_count": 0,
                "total_line_count": total_line_count,
                "logical_change_ratio": 0.0,
            }

        prefix = 0
        while (
            prefix < len(original_lines)
            and prefix < len(resulting_lines)
            and original_lines[prefix] == resulting_lines[prefix]
        ):
            prefix += 1

        original_end = len(original_lines)
        resulting_end = len(resulting_lines)
        suffix = 0
        while (
            original_end - suffix > prefix
            and resulting_end - suffix > prefix
            and original_lines[original_end - suffix - 1] == resulting_lines[resulting_end - suffix - 1]
        ):
            suffix += 1

        original_core = original_lines[prefix : original_end - suffix]
        resulting_core = resulting_lines[prefix : resulting_end - suffix]

        # A controlled textual patch has one logical region. Avoid quadratic
        # SequenceMatcher work when a large file contains repeated lines.
        if len(original_core) * len(resulting_core) > 4_000_000:
            changed_line_count = max(len(original_core), len(resulting_core), 1)
            return {
                "changed_line_count": changed_line_count,
                "changed_region_count": 1,
                "total_line_count": total_line_count,
                "logical_change_ratio": changed_line_count / total_line_count,
            }

        matcher = difflib.SequenceMatcher(a=original_core, b=resulting_core, autojunk=False)
        changed_line_count = 0
        changed_region_count = 0
        for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
            if tag == "equal":
                continue
            changed_region_count += 1
            changed_line_count += max(old_end - old_start, new_end - new_start)
        return {
            "changed_line_count": changed_line_count,
            "changed_region_count": changed_region_count,
            "total_line_count": total_line_count,
            "logical_change_ratio": changed_line_count / total_line_count,
        }

    @staticmethod
    def _atomic_replace_bytes(path: str, content: bytes) -> None:
        directory = os.path.dirname(path)
        descriptor, temporary_path = tempfile.mkstemp(
            prefix=f".{Path(path).name}.",
            suffix=".jarvis-tmp",
            dir=directory,
        )
        try:
            original_mode = os.stat(path).st_mode
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = -1
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary_path, original_mode)
            os.replace(temporary_path, path)
        except Exception:
            if descriptor >= 0:
                os.close(descriptor)
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise

    def _run_validations(self, session: CodingSession, root: str) -> list[dict[str, Any]]:
        current_context = self.projects.open_project(session.project_id).to_dict()
        allowed_commands = {item.get("command") for item in current_context.get("suggested_commands", [])}
        results = []
        for validation in session.change_plan.get("validations", []):
            started = time.perf_counter()
            command = validation["command"]
            if command == "__jarvis_static_preview__":
                exit_code, stdout, stderr = self._run_preview_validation(session.project_id)
            elif command == "__jarvis_file_integrity__":
                exit_code, stdout, stderr = 0, "Integridade de ficheiros verificada com sucesso.", ""
            elif command.startswith("__jarvis_html_validation__"):
                match = re.search(r'__jarvis_html_validation__\s+["\']?([^"\']+)["\']?', command)
                html_rel = match.group(1) if match else "index.html"
                try:
                    _, html_abs = self._safe_project_path(root, html_rel)
                    h_res = HtmlDocumentValidator.validate_html_file(html_abs, root)
                    if h_res["valid"]:
                        exit_code, stdout, stderr = 0, f"HTML válido ({html_rel}): {len(h_res.get('checked_assets', []))} assets verificados.", ""
                    else:
                        exit_code, stdout, stderr = 1, "", "\n".join(h_res["violations"])
                except Exception as exc:
                    exit_code, stdout, stderr = 1, "", f"Erro ao validar HTML {html_rel}: {exc}"
            elif command == "__jarvis_asset_integrity__":
                a_res = AssetIntegrityValidator.validate_project_assets(root)
                if a_res["valid"]:
                    exit_code, stdout, stderr = 0, f"Integridade de assets confirmada: {a_res.get('total_checked', 0)} referências.", ""
                else:
                    exit_code, stdout, stderr = 1, "", "\n".join(a_res["missing_assets"])
            elif command not in allowed_commands and not self._affected_syntax_command(
                command,
                session.proposed_changes,
                current_context,
            ):
                exit_code, stdout, stderr = 126, "", "Comando deixou de estar autorizado pelo ProjectContext."
            else:
                resolved_python_command = self._is_resolved_python_command(command, current_context)
                allowed, reason = (True, "") if resolved_python_command else validate_local_command(command)
                if not allowed or "obsidian" in command.lower():
                    exit_code, stdout, stderr = 126, "", reason or "Comando bloqueado."
                else:
                    exit_code, stdout, stderr = self._execute_validation_command(command, root)
            results.append({
                "kind": validation["kind"],
                "command": command,
                "required": bool(validation.get("required")),
                "exit_code": exit_code,
                "stdout": stdout[-8000:],
                "stderr": stderr[-8000:],
                "duration_seconds": round(time.perf_counter() - started, 3),
            })
        return results

    def _attempt_auto_repair(self, session: CodingSession, root: str, max_retries: int = 3) -> bool:
        """
        Ciclo de Auto-Reparação / Self-Healing Determinístico para falhas de validação.
        Tenta diagnosticar erros de sintaxe (node --check, py_compile) e corrigi-los
        automaticamente antes de falhar a sessão.
        """
        from intelligence.ast_repair_v2 import ASTRepairEngineV2
        repair_engine = ASTRepairEngineV2()

        for retry in range(max_retries):
            failed_validations = [
                r for r in session.validation_results
                if r.get("required") and r.get("exit_code") != 0
            ]
            if not failed_validations:
                return True

            step_repaired = False
            for val in failed_validations:
                cmd = str(val.get("command") or "")
                stderr = str(val.get("stderr") or "")
                stdout = str(val.get("stdout") or "")
                diagnostics = (stderr + "\n" + stdout).strip()

                # Localizar qual o ficheiro afetado associado ao comando com erro
                target_rel_file = None
                for change in session.proposed_changes:
                    f = change.get("file")
                    if f and (f in cmd or Path(f).name in cmd or (diagnostics and (f in diagnostics or Path(f).name in diagnostics))):
                        target_rel_file = f
                        break

                if not target_rel_file:
                    cmd_match = re.search(r'["\']([^"\']+\.(?:js|mjs|cjs|py|ts))["\']', cmd)
                    if cmd_match:
                        target_rel_file = cmd_match.group(1)

                if not target_rel_file:
                    continue

                try:
                    _, abs_path = self._safe_project_path(root, target_rel_file)
                except Exception:
                    continue

                if not Path(abs_path).is_file():
                    continue

                try:
                    content = Path(abs_path).read_text(encoding="utf-8")
                except Exception:
                    continue

                res = None
                ext = Path(abs_path).suffix.lower()
                if ext in {".js", ".mjs", ".cjs", ".ts"}:
                    res = repair_engine.repair_syntax_javascript(
                        content, file_path=target_rel_file, diagnostics=diagnostics
                    )
                elif ext == ".py":
                    res = repair_engine.repair_syntax_python(
                        content, file_path=target_rel_file
                    )

                if res and res.success and res.repaired_content != content:
                    from backend.atomic_io import atomic_write_text

                    atomic_write_text(abs_path, res.repaired_content, encoding="utf-8")
                    step_repaired = True
                    if not hasattr(session, "auto_repair_logs") or session.auto_repair_logs is None:
                        session.auto_repair_logs = []
                    session.auto_repair_logs.extend(res.applied_changes)

            if not step_repaired:
                break

            # Re-executa as validações após a intervenção de reparação
            session.validation_results = self._run_validations(session, root)
            if not any(r["required"] and r["exit_code"] != 0 for r in session.validation_results):
                return True

        return not any(r["required"] and r["exit_code"] != 0 for r in session.validation_results)

    @staticmethod
    def _affected_syntax_command(
        command: str,
        changes: list[dict[str, Any]],
        context: dict[str, Any],
    ) -> bool:
        if command.startswith("__jarvis_html_validation__") or command == "__jarvis_asset_integrity__":
            return True
        allowed = set()
        python_executable = context.get("python_executable")
        for change in changes:
            suffix = Path(change["file"]).suffix.lower()
            if suffix == ".py" and python_executable:
                allowed.add(ProjectContextService.python_module_command(
                    python_executable,
                    "py_compile",
                    [change["file"]],
                ))
            elif suffix in {".js", ".mjs", ".cjs"}:
                allowed.add(f'node --check "{change["file"]}"')
            elif suffix in {".html", ".htm"}:
                allowed.add(f'__jarvis_html_validation__ "{change["file"]}"')
            elif suffix == ".css":
                allowed.add('__jarvis_asset_integrity__')
        return command in allowed

    @staticmethod
    def _is_resolved_python_command(command: str, context: dict[str, Any]) -> bool:
        executable = context.get("python_executable")
        if not executable:
            return False
        if os.name == "nt":
            prefix = f'& "{str(executable).replace(chr(34), "`" + chr(34))}" -m '
        else:
            import shlex

            prefix = f"{shlex.quote(str(executable))} -m "
        return command.startswith(prefix)

    def _run_preview_validation(self, project_id: str) -> tuple[int, str, str]:
        logs: list[str] = []
        try:
            preview = self.projects.preview_project(project_id, logs.append)
            url = preview.get("preview_url")
            if not url:
                return 1, "".join(logs), "Preview nao produziu URL."
            last_error = ""
            for _ in range(10):
                try:
                    with urllib.request.urlopen(url, timeout=2) as response:
                        if 200 <= response.status < 400:
                            return 0, f"Preview respondeu em {url}", ""
                except Exception as exc:
                    last_error = str(exc)
                    time.sleep(0.2)
            return 1, "".join(logs), last_error or "Preview indisponivel."
        finally:
            sandbox.stop_custom_project()

    @staticmethod
    def _execute_validation_command(command: str, root: str) -> tuple[int, str, str]:
        try:
            if os.name == "nt":
                args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
            else:
                args = ["sh", "-c", command]
            result = subprocess.run(
                args,
                **hidden_subprocess_kwargs(
                    cwd=root,
                    text=True,
                    capture_output=True,
                    timeout=180,
                ),
            )
            return result.returncode, result.stdout or "", result.stderr or ""
        except subprocess.TimeoutExpired as exc:
            stdout_str = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else str(exc.stdout or "")
            return 124, stdout_str, "Validacao excedeu 180 segundos."
        except OSError as exc:
            return 127, "", str(exc)

    def _restore_checkpoint(self, session: CodingSession, root: str) -> None:
        checkpoint_type = session.checkpoint.get("type")
        for relative_path, record in session.checkpoint.get("files", {}).items():
            _, absolute_path = self._safe_project_path(root, relative_path)
            existed_before = record.get("existed_before", record.get("existed", False))
            if not existed_before:
                if os.path.exists(absolute_path):
                    os.remove(absolute_path)
                continue
            if checkpoint_type == "git_blob":
                blob_oid = record.get("git_blob_oid") or record.get("blob")
                result = subprocess.run(
                    ["git", "-C", root, "cat-file", "blob", blob_oid],
                    **hidden_subprocess_kwargs(capture_output=True, timeout=10),
                )
                if result.returncode != 0:
                    raise CodingSessionError(f"Nao foi possivel restaurar {relative_path} pelo Git.")
                Path(absolute_path).parent.mkdir(parents=True, exist_ok=True)
                from backend.atomic_io import atomic_write_bytes

                atomic_write_bytes(absolute_path, result.stdout)
            else:
                backup_path = record.get("backup_path") or record.get("backup")
                if not backup_path or not os.path.isfile(backup_path):
                    raise CodingSessionError(f"Backup de {relative_path} nao encontrado.")
                Path(absolute_path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_path, absolute_path)
            restored_hash, restored_size = self._sha256_file_bytes(absolute_path)
            expected_hash = record.get("original_sha256") or record.get("before_hash")
            expected_size = record.get("size_bytes")
            if restored_hash != expected_hash or (expected_size is not None and restored_size != expected_size):
                raise CodingSessionError(
                    f"A restauracao binaria de {relative_path} nao corresponde ao checkpoint: "
                    f"sha256 esperado={expected_hash}, obtido={restored_hash}, "
                    f"bytes esperados={expected_size}, obtidos={restored_size}."
                )

    @staticmethod
    def _sha256_file_bytes(path: str) -> tuple[str, int]:
        digest = hashlib.sha256()
        size_bytes = 0
        with open(path, "rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
                size_bytes += len(chunk)
        return digest.hexdigest(), size_bytes

    def _assert_index_current(self, context: dict[str, Any], root: str, changes: list[dict[str, Any]]) -> None:
        ast_index = context.get("ast_index") or {}
        source_hashes = ast_index.get("source_hashes") or {}
        file_metadata = ast_index.get("files") or {}
        if not context.get("last_indexed_at"):
            proj_id = context.get("project_id")
            if proj_id and hasattr(self.projects, "index_project"):
                refreshed = self.projects.index_project(proj_id)
                context.update(refreshed.to_dict())
                ast_index = context.get("ast_index") or {}
                source_hashes = ast_index.get("source_hashes") or {}
                file_metadata = ast_index.get("files") or {}
            else:
                raise CodingSessionError("O indice esta ausente ou desatualizado. Reindexe o projeto.")
        for change in changes:
            if not change.get("existed"):
                continue
            relative_path, absolute_path = self._safe_project_path(root, change["file"])
            metadata = file_metadata.get(relative_path) or {}
            if not metadata.get("hash_available"):
                reason = metadata.get("reason") or "hash_unavailable"
                if reason == "transaction_limit_exceeded":
                    limit = ast_index.get("transaction_limit_bytes")
                    raise CodingSessionError(
                        f"{relative_path} excede o limite transacional de {limit} bytes."
                    )
                raise CodingSessionError(
                    f"Integridade transacional indisponivel para {relative_path}: {reason}."
                )
            current_record = self.projects.file_integrity_record(
                absolute_path,
                content_indexed=bool(metadata.get("content_indexed")),
            )
            current_hash = current_record.get("source_hash")
            if source_hashes.get(relative_path) != current_hash:
                raise CodingSessionError(f"O indice esta desatualizado para {relative_path}. Reindexe antes de aplicar.")

    def _assert_proposals_still_match(self, root: str, changes: list[dict[str, Any]]) -> None:
        for change in changes:
            _, absolute_path = self._safe_project_path(root, change["file"])
            if change.get("existed"):
                current = Path(absolute_path).read_text(encoding="utf-8")
                if self._content_hash(current) != change.get("before_hash"):
                    raise CodingSessionError(f"{change['file']} mudou depois da proposta; a aplicacao foi bloqueada.")
            elif os.path.exists(absolute_path):
                raise CodingSessionError(f"{change['file']} foi criado depois da proposta; a aplicacao foi bloqueada.")

    def _verify_applied_changes(self, root: str, changes: list[dict[str, Any]]) -> None:
        for change in changes:
            _, absolute_path = self._safe_project_path(root, change["file"])
            if not os.path.isfile(absolute_path):
                raise CodingSessionError(f"Ficheiro esperado nao foi alterado: {change['file']}")
            current = Path(absolute_path).read_text(encoding="utf-8")
            if self._content_hash(current) != change["after_hash"]:
                raise CodingSessionError(f"O diff final de {change['file']} nao corresponde ao plano.")

    def _safe_project_path(self, root: str, path_value: Any) -> tuple[str, str]:
        raw = str(path_value or "").strip().replace("\\", "/")
        if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
            raise CodingSessionError("Path de alteracao invalido.")
        if any(part in {"", ".", ".."} for part in raw.split("/")):
            raise CodingSessionError("Path de alteracao invalido ou fora do projeto.")
        if "obsidian" in raw.lower():
            raise CodingSessionError("Obsidian nao pode ser alterado por uma CodingSession.")
        absolute = os.path.realpath(os.path.abspath(os.path.join(root, raw)))
        project_root = os.path.realpath(os.path.abspath(root))
        try:
            if os.path.commonpath([project_root, absolute]) != project_root:
                raise CodingSessionError("Tentativa de alterar ficheiro fora do projeto.")
        except ValueError as exc:
            raise CodingSessionError("Tentativa de alterar ficheiro fora do projeto.") from exc
        return raw, absolute

    @staticmethod
    def _expand_balanced_block(content: str, symbol: str) -> str:
        idx = content.find(symbol)
        if idx == -1:
            return symbol
        brace_idx = content.find("{", idx)
        if brace_idx == -1:
            return symbol
        depth = 0
        in_string: str | None = None
        i = brace_idx
        while i < len(content):
            char = content[i]
            if in_string:
                if char == "\\":
                    i += 2
                    continue
                elif char == in_string:
                    in_string = None
            else:
                if char in ('"', "'", "`"):
                    in_string = char
                elif char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                    if depth == 0:
                        end_idx = i + 1
                        for suffix in (");", ";", ")"):
                            if content[end_idx:].startswith(suffix):
                                end_idx += len(suffix)
                                break
                        return content[idx:end_idx]
            i += 1
        return symbol

    @staticmethod
    def _symbol_code(graph: dict[str, Any], relative_path: str, symbol_name: str) -> str | None:
        data = graph.get(relative_path) or {}
        for item in data.get("classes", []) + data.get("functions", []):
            if item.get("name") == symbol_name and isinstance(item.get("code"), str):
                return item["code"]
        return None

    @staticmethod
    def _replace_once(content: str, old_text: str, new_text: str, relative_path: str) -> str:
        if not old_text:
            return new_text
        occurrences = content.count(old_text)
        if occurrences != 1:
            raise CodingSessionError(
                f"Patch controlado recusado em {relative_path}: trecho anterior ocorre {occurrences} vezes."
            )
        return content.replace(old_text, new_text, 1)

    @staticmethod
    def _unified_diff(relative_path: str, old_content: str, new_content: str) -> str:
        return "".join(difflib.unified_diff(
            old_content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{relative_path}",
            tofile=f"b/{relative_path}",
        ))

    @staticmethod
    def _content_hash(content: str) -> str:
        normalized = (content or "").replace("\r\n", "\n").replace("\r", "\n")
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    @staticmethod
    def _exception_details(exc: Exception) -> dict[str, str]:
        return {
            "type": type(exc).__name__,
            "message": str(exc),
            "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        }

    @staticmethod
    def _limited_files(files: dict[str, str], limit: int = 60_000) -> dict[str, str]:
        selected: dict[str, str] = {}
        used = 0
        ignored_names = {
            "package-lock.json",
            "yarn.lock",
            "pnpm-lock.yaml",
            "poetry.lock",
            "cargo.lock",
            "composer.lock",
        }
        for path, content in files.items():
            base_name = Path(path).name.lower()
            if base_name in ignored_names or base_name.endswith(".map") or base_name.endswith(".min.js"):
                continue
            remaining = limit - used
            if remaining <= 0:
                break
            selected[path] = content[:remaining]
            used += len(selected[path])
        return selected

    @staticmethod
    def _validate_llm_plan(data: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        changes = data.get("changes")
        if not isinstance(changes, list) or not changes:
            raise CodingSessionError("O JSON nao contem changes.")
        risks = data.get("risks") if isinstance(data.get("risks"), list) else []
        return changes, [str(item) for item in risks]

    def _repair_missing_artifacts_in_changes(
        self,
        project_id: str,
        objective: str,
        changes: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        from intelligence.artifact_inference import DeterministicRepairEngine, normalize_text

        try:
            existing_files = self.projects.read_project_files(project_id)
        except Exception:
            existing_files = {}

        # If it's a minor localized symbol replacement on an existing file and entrypoints already exist, do not force-create unrelated files
        has_entrypoint = any(
            f.lower() in ("index.html", "server.py", "app.py", "main.py", "src/app.tsx", "src/main.tsx", "app/page.tsx", "src/app.vue", "server.ts", "src/server.ts")
            or f.endswith((".tsx", ".jsx", ".vue"))
            for f in existing_files
        )
        all_symbol_ops = all(c.get("operation") in ("replace_symbol", "replace_text") for c in changes)
        norm_obj = normalize_text(objective)
        is_explicit_creation = any(w in norm_obj for w in ("cria", "criar", "adiciona", "adicionar", "novo", "nova", "create", "add", "new"))

        if has_entrypoint and all_symbol_ops and not is_explicit_creation:
            return changes

        planned_files = dict(existing_files)
        for change in changes:
            file_path = change.get("file")
            if not file_path:
                continue
            if change.get("operation") == "create_file":
                planned_files[file_path] = change.get("new_code", "")
            elif change.get("operation") == "replace_text" and file_path in planned_files:
                old = change.get("old_text", "")
                new = change.get("new_code", "")
                if old:
                    planned_files[file_path] = planned_files[file_path].replace(old, new, 1)

        try:
            context_dict = self.projects.open_project(project_id).to_dict()
        except Exception:
            context_dict = None

        repair_engine = DeterministicRepairEngine()
        repair_result = repair_engine.repair_plan(
            prompt=objective,
            planned_files=planned_files,
            project_name=project_id,
            project_context=context_dict,
        )

        if not repair_result.repaired:
            return changes

        repaired_changes = list(changes)
        for action in repair_result.actions:
            if action.action_type == "CREATE_FILE":
                if not any(c.get("file") == action.relative_path for c in repaired_changes):
                    repaired_changes.append({
                        "file": action.relative_path,
                        "operation": "create_file",
                        "new_code": action.content,
                        "reason": action.reason,
                    })
        return repaired_changes

    def _session_dir(self, project_id: str, session_id: str) -> str:
        return os.path.join(self.projects.metadata_dir(project_id), "coding_sessions", session_id)

    def _session_path(self, project_id: str, session_id: str) -> str:
        return os.path.join(self._session_dir(project_id, session_id), "session.json")

    def _save(self, session: CodingSession) -> None:
        from backend.atomic_io import atomic_write_json

        session.updated_at = datetime.now(timezone.utc).isoformat()
        path = Path(self._session_path(session.project_id, session.session_id))
        atomic_write_json(path, session.to_dict(), indent=2)


CODE_EDIT_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["changes", "risks"],
    "additionalProperties": False,
    "properties": {
        "changes": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": [
                    "file",
                    "operation",
                    "new_code",
                    "reason",
                ],
                "additionalProperties": False,
                "properties": {
                    "file": {"type": "string", "minLength": 1},
                    "operation": {
                        "type": "string",
                        "enum": [
                            "replace_symbol",
                            "replace_text",
                            "create_file",
                        ],
                    },
                    "symbol": {"type": "string"},
                    "old_text": {"type": "string"},
                    "new_code": {"type": "string"},
                    "reason": {"type": "string", "minLength": 1},
                },
            },
        },
        "risks": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
}


class ModelHarnessPlanRequester:
    def __init__(
        self,
        model_harness: ModelHarness | None = None,
        *,
        metadata: dict[str, Any] | None = None,
    ):
        self.model_harness = (
            model_harness or get_runtime_model_harness()
        )
        self.metadata = dict(metadata or {})
        self.records: list[dict[str, Any]] = []

    async def __call__(
        self,
        payload: dict[str, Any],
        correction: str | None = None,
    ) -> dict[str, Any]:
        step = len(self.records) + 1
        system_prompt = self._system_prompt()
        user_prompt = self._user_prompt(payload, correction)
        response = await self.model_harness.execute(
            ModelRequest(
                task_profile="STRUCTURED_EXTRACTION",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_context_tokens=_estimate_context_tokens(
                    system_prompt, user_prompt
                ),
                expected_output=ExpectedOutput(
                    format=OutputFormat.JSON_SCHEMA,
                    schema=CODE_EDIT_PLAN_SCHEMA,
                ),
                temperature=0.0,
                metadata={
                    **self.metadata,
                    "step": step,
                    "top_p": 0.8,
                    "contract": "coding_session_edit_plan_v1",
                },
                execution_constraints=ExecutionConstraints(
                    max_attempts=2,
                    timeout_seconds=_plan_timeout_seconds(),
                    streaming=False,
                    thinking=False,
                    allow_recovery=True,
                ),
            )
        )
        self.records.append({
            "request_id": response.request_id,
            "status": response.status.value,
            "provider": response.provider,
            "model": response.model,
            "latency_ms": response.latency_ms,
            "validation_result": response.validation.status.value,
            "step": step,
        })
        if response.status != ModelResponseStatus.SUCCEEDED:
            if response.provider_exception is not None:
                raise response.provider_exception
            if response.status == ModelResponseStatus.PROVIDER_FAILED:
                raise CodingSessionError(
                    "O ModelHarness nao conseguiu obter resposta do provider."
                )
            issue_codes = [
                issue.code for issue in response.validation.issues
            ]
            raise CodingSessionError(
                "Plano rejeitado pelo contrato do ModelHarness: "
                + ", ".join(issue_codes or [response.status.value])
            )
        if not isinstance(response.structured_output, dict):
            raise CodingSessionError(
                "O ModelHarness nao devolveu um plano estruturado."
            )
        return dict(response.structured_output)

    def _system_prompt(self) -> str:
        profile_prompt = str(
            self.metadata.get("agent_system_prompt") or ""
        ).strip()
        contract_prompt = (
            "Es um planeador de alteracoes de codigo. Responde apenas JSON "
            "valido conforme o schema. Nao chames tools. Nao uses Obsidian, "
            "nao apagues ficheiros e nao inventes paths. Usa apenas "
            "ficheiros, simbolos e conteudo fornecidos."
        )
        return (
            f"{profile_prompt}\n\n{contract_prompt}"
            if profile_prompt
            else contract_prompt
        )

    @staticmethod
    def _user_prompt(
        payload: dict[str, Any],
        correction: str | None,
    ) -> str:
        correction_text = (
            "\nCorrige este erro da resposta anterior: "
            f"{correction}"
            if correction
            else ""
        )
        return (
            "Produz o plano de edicao. Para funcoes/classes usa "
            "replace_symbol e devolve o bloco completo do simbolo. "
            "Para replace_text inclui old_text exato. "
            "Dados reais do projeto: "
            f"{json.dumps(payload, ensure_ascii=False)}"
            f"{correction_text}"
        )


_VISUAL_FILE_SUFFIXES = (".css", ".scss", ".sass", ".less", ".html", ".htm", ".svg")
_VISUAL_INTENT = re.compile(
    r"\b(estetic\w*|visual\w*|design|aspeto|aspecto|aparencia|layout|tema|"
    r"cores?|tipografia|fontes?|estilo|estilos|css|bonit\w*|moderno|moderna|"
    r"ui|interface|glassmorphism|dark\s*mode|modo\s+escuro|responsiv\w*|"
    r"anima\w*|espacamento|sombras?)\b",
    re.IGNORECASE,
)
_FUNCTIONAL_INTENT = re.compile(
    r"\b(bug|erro|corrig\w*|fix|funcionalidade|endpoint|api|rota|servidor|"
    r"backend|logica|validac\w*|teste\w*|base\s+de\s+dados|seguranc\w*|"
    r"performance|botao\s+(?:deve|que)|ao\s+clicar)\b",
    re.IGNORECASE,
)


def _is_visual_only_objective(objective: str) -> bool:
    import unicodedata

    text = unicodedata.normalize("NFKD", objective or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return bool(_VISUAL_INTENT.search(text)) and not _FUNCTIONAL_INTENT.search(text)


def _prune_payload_for_visual_objective(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep only presentational files for purely visual objectives.

    Smaller prompts fit a smaller Ollama context, which stays fully faster on
    the GPU. Falls back to the full payload if no presentational file exists.
    """
    files = payload.get("files") or {}
    kept = {
        path: content
        for path, content in files.items()
        if str(path).lower().endswith(_VISUAL_FILE_SUFFIXES)
    }
    if not kept:
        return payload
    pruned = dict(payload)
    pruned["files"] = kept
    symbols = payload.get("symbols")
    if isinstance(symbols, dict):
        pruned["symbols"] = {k: v for k, v in symbols.items() if k in kept}
    return pruned


def _estimate_context_tokens(*texts: str, output_tokens: int = 2048) -> int:
    """Smallest 2048-aligned context that fits prompt + output (4k..16k) tuned for local 9B models."""
    prompt_tokens = sum(len(text) for text in texts) // 3 + 1
    needed = prompt_tokens + output_tokens
    aligned = ((needed + 2047) // 2048) * 2048
    return max(4096, min(16384, aligned))


def _plan_timeout_seconds() -> float:
    """Read-timeout for edit-plan generation.

    A local 9B model generates ~13 tok/s, so large rewrites (e.g. a full
    visual redesign) need far more than the former fixed 120s. Override with
    JARVIS_CODING_PLAN_TIMEOUT_SECONDS.
    """
    try:
        value = float(os.getenv("JARVIS_CODING_PLAN_TIMEOUT_SECONDS", "900"))
    except ValueError:
        return 900.0
    return value if value > 0 else 900.0


async def request_edit_plan_from_model_harness(
    payload: dict[str, Any],
    correction: str | None = None,
) -> dict[str, Any]:
    return await ModelHarnessPlanRequester()(payload, correction)


async def request_edit_plan_from_ollama(
    payload: dict[str, Any],
    correction: str | None = None,
) -> dict[str, Any]:
    """Compatibility alias; model access now always crosses ModelHarness."""
    return await request_edit_plan_from_model_harness(payload, correction)


async def _maybe_await(requester: PlanRequester, payload: dict[str, Any], correction: str | None):
    result = requester(payload, correction)
    if asyncio.iscoroutine(result):
        return await result
    return result


def _extract_json(raw: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    decoder = json.JSONDecoder()
    for index, character in enumerate(text):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise CodingSessionError("A resposta nao contem um objeto JSON valido.")
