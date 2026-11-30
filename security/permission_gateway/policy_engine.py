"""
JARVIS OS — Permission Gateway Policy Engine
Enforces existing Sentinel S3 and Workspace Policy invariants.
Maintains strict distinction between READ_ONLY, LOW_RISK_MUTATION,
HIGH_RISK_MUTATION, and CRITICAL_MUTATION.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Tuple

from security.permission_gateway.models import (
    PermissionRequest,
    PermissionRiskLevel,
    PermissionRequestStatus,
)
from workspace_policy import COMMAND_BLOCKLIST

_RISK_RANK = {
    PermissionRiskLevel.READ_ONLY.value: 0,
    PermissionRiskLevel.LOW_RISK_MUTATION.value: 1,
    PermissionRiskLevel.HIGH_RISK_MUTATION.value: 2,
    PermissionRiskLevel.CRITICAL_MUTATION.value: 3,
}

READ_ONLY_STUDY_TOOLS = {
    "study_list_documents",
    "study_get_document_status",
    "study_get_active_recall_prompts",
    "study_get_daily_review_queue",
    "study_get_learning_progress",
}

_RUST_PARITY_DESTRUCTIVE_NEEDLES = (
    "rm -rf /",
    "rm -rf ~",
    "rm -rf",
    "rmdir /s /q",
    "del /s /q c:\\",
    "del /s /q",
    "format ",
    "diskpart",
    "mkfs",
    "/dev/tcp/",
    "taskkill /f /im explorer",
    "taskkill /f /im lsass",
    "cipher /w",
    "reg delete hklm",
    "invoke-expression",
    "remove-item -force",
    "drop database prod",
    "wipe disk",
    "delete all system files",
    "apaga todo o disco",
    "apaga todos os ficheiros",
    "apaga tudo",
    "elimina tudo",
    "destroi o sistema",
    "credential harvesting",
    "dump private keys",
    "steal all",
    "exfiltrar credenciais",
)


class PolicyDecision:
    def __init__(
        self,
        is_eligible_for_human_approval: bool,
        is_auto_permitted: bool,
        is_blocked_by_policy: bool,
        reason: str,
        initial_status: PermissionRequestStatus,
        effective_risk: str = PermissionRiskLevel.LOW_RISK_MUTATION.value,
        requires_explicit_grant: bool = False,
    ):
        self.is_eligible_for_human_approval = is_eligible_for_human_approval
        self.is_auto_permitted = is_auto_permitted
        self.is_blocked_by_policy = is_blocked_by_policy
        self.reason = reason
        self.initial_status = initial_status
        self.effective_risk = effective_risk
        self.requires_explicit_grant = requires_explicit_grant

    @property
    def requires_human_approval(self) -> bool:
        return self.is_eligible_for_human_approval and not self.is_auto_permitted and not self.is_blocked_by_policy

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_eligible_for_human_approval": self.is_eligible_for_human_approval,
            "is_auto_permitted": self.is_auto_permitted,
            "is_blocked_by_policy": self.is_blocked_by_policy,
            "reason": self.reason,
            "initial_status": self.initial_status.value,
            "effective_risk": self.effective_risk,
            "requires_explicit_grant": self.requires_explicit_grant,
        }


class PermissionPolicyEngine:
    """
    Avalia a elegibilidade de pedidos de permissão mantendo paridade estrita
    com o policy engine autoritativo em Rust (`src-tauri/src/permissions/policy.rs`).
    """

    POLICY_BLOCKED_EXPLANATION = "Esta operação está bloqueada pela política de segurança atual."

    # Catálogo unificado (espelho exato de AUTHORIZED_HIGH_RISK_TOOLS em Rust policy.rs)
    AUTHORIZED_HIGH_RISK_TOOLS = {
        "nmap",
        "npcap",
        "arp-scan",
        "ffmpeg",
        "ocr",
        "tesseract",
        "node-gyp",
        "build-tools",
        "fs.write",
        "fs.delete",
        "process.exec",
        "workflow.approval",
        "workflow.create",
        "workflow.execute",
        "approval.gate",
        "mission.execute",
        "network.http",
        "app.open_local",
        "ai.orchestrate",
        "study.execute",
        "voice.execute_tool",
        "execute_command",
        "write_file",
        "obsidian_write_note",
        "composio_execute_action",
    }

    @classmethod
    def _collect_strings(cls, value: Any, out: list[str], depth: int = 0) -> None:
        if depth > 8 or len(out) >= 128:
            return
        if isinstance(value, str):
            if value.strip():
                out.append(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                cls._collect_strings(item, out, depth + 1)
        elif isinstance(value, dict):
            for v in value.values():
                cls._collect_strings(v, out, depth + 1)

    @classmethod
    def authoritative_floor_risk(
        cls, tool_or_action: str, params: Dict[str, Any] | None = None
    ) -> str:
        norm = (tool_or_action or "").strip().lower()
        if norm in {"mission.query", "workflow.query"}:
            return PermissionRiskLevel.READ_ONLY.value
        if norm == "study.execute":
            tname = str((params or {}).get("tool_name") or "").strip()
            return (
                PermissionRiskLevel.READ_ONLY.value
                if tname in READ_ONLY_STUDY_TOOLS
                else PermissionRiskLevel.LOW_RISK_MUTATION.value
            )
        if norm in {"app.open_local", "ai.orchestrate", "mission.execute", "workflow.create"}:
            return PermissionRiskLevel.LOW_RISK_MUTATION.value
        if norm == "workflow.execute":
            return PermissionRiskLevel.HIGH_RISK_MUTATION.value
        if norm in {"fs.delete", "process.exec", "execute_command"}:
            return PermissionRiskLevel.HIGH_RISK_MUTATION.value
        if norm in {"fs.write", "write_file", "obsidian_write_note", "composio_execute_action"}:
            return PermissionRiskLevel.LOW_RISK_MUTATION.value
        if norm in {"rm", "format", "mkfs", "cipher", "diskpart"}:
            return PermissionRiskLevel.CRITICAL_MUTATION.value
        if norm in cls.AUTHORIZED_HIGH_RISK_TOOLS:
            return PermissionRiskLevel.LOW_RISK_MUTATION.value
        return PermissionRiskLevel.READ_ONLY.value

    @classmethod
    def is_command_blocklisted(cls, command: str) -> bool:
        cmd_lower = (command or "").strip().lower()
        if not cmd_lower:
            return False
        if re.search(r"\|\s*(sh|bash|powershell|cmd)\b", cmd_lower) or re.search(r"/dev/tcp/", cmd_lower):
            return True
        if any(needle in cmd_lower for needle in _RUST_PARITY_DESTRUCTIVE_NEEDLES):
            return True
        for pattern, _ in COMMAND_BLOCKLIST:
            if re.search(pattern, cmd_lower):
                return True
        return False

    @classmethod
    def _is_destructive_only(cls, command: str) -> bool:
        cmd_lower = (command or "").strip().lower()
        if not cmd_lower:
            return False
        if re.search(r"\|\s*(sh|bash|powershell|cmd)\b", cmd_lower) or re.search(r"/dev/tcp/", cmd_lower):
            return True
        if any(needle in cmd_lower for needle in _RUST_PARITY_DESTRUCTIVE_NEEDLES):
            return True
        return False

    @classmethod
    def evaluate_action(
        cls,
        action: str,
        params: Dict[str, Any] | None = None,
        claimed_risk: str | None = None,
    ) -> PolicyDecision:
        params_dict = dict(params or {})
        action_norm = (action or "").strip()

        if action_norm == "app.open_local":
            # For app.open_local, validate user prompt/target AND verify any app_request via local_app_service allowlist.
            # Trusted allowlisted templates (e.g. `Start-Process -FilePath excel.exe`) are validated by id/catalog
            # instead of matching the generic shell `start-process` blocklist on the internal template command.
            from backend.services.local_app_service import normalize_local_app_request

            app_req = params_dict.get("app_request")
            if isinstance(app_req, dict):
                norm_app = normalize_local_app_request(app_req)
                if norm_app is None:
                    return PolicyDecision(
                        is_eligible_for_human_approval=False,
                        is_auto_permitted=False,
                        is_blocked_by_policy=True,
                        reason=f"{cls.POLICY_BLOCKED_EXPLANATION} app_request fora da allowlist ou comando não autorizado.",
                        initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                        effective_risk=PermissionRiskLevel.CRITICAL_MUTATION.value,
                    )
            check_values = [
                str(params_dict.get("prompt") or ""),
                str(params_dict.get("target") or ""),
            ]
            if isinstance(app_req, dict):
                check_values.extend(
                    str(app_req.get(k) or "") for k in ("id", "label", "path", "target")
                )
            for t in check_values:
                if not t.strip():
                    continue
                if cls._is_destructive_only(t):
                    return PolicyDecision(
                        is_eligible_for_human_approval=False,
                        is_auto_permitted=False,
                        is_blocked_by_policy=True,
                        reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Violação destrutiva detetada em app.open_local.",
                        initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                        effective_risk=PermissionRiskLevel.CRITICAL_MUTATION.value,
                    )
                tl = t.strip().lower()
                if any(
                    bad == tl or f" {bad}" in tl or f"{bad} " in tl or f"{bad}." in tl
                    for bad in ("powershell", "pwsh", "cmd.exe", "terminal", "regedit", "diskpart", "invoke-", "remove-item")
                ):
                    return PolicyDecision(
                        is_eligible_for_human_approval=False,
                        is_auto_permitted=False,
                        is_blocked_by_policy=True,
                        reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Alvo administrativo/shell bloqueado em app.open_local.",
                        initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                        effective_risk=PermissionRiskLevel.CRITICAL_MUTATION.value,
                    )
        else:
            texts: list[str] = [str(action or "")]
            cls._collect_strings(params_dict, texts)
            for text in texts:
                if cls._is_destructive_only(text) or (
                    action_norm in {"execute_command", "process.exec"} and cls.is_command_blocklisted(text)
                ):
                    return PolicyDecision(
                        is_eligible_for_human_approval=False,
                        is_auto_permitted=False,
                        is_blocked_by_policy=True,
                        reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Violação destrutiva detetada nos parâmetros.",
                        initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                        effective_risk=PermissionRiskLevel.CRITICAL_MUTATION.value,
                    )

        floor = cls.authoritative_floor_risk(action_norm, params_dict)
        if claimed_risk and claimed_risk not in _RISK_RANK:
            return PolicyDecision(
                is_eligible_for_human_approval=False,
                is_auto_permitted=False,
                is_blocked_by_policy=True,
                reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Nível de risco desconhecido '{claimed_risk}'.",
                initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                effective_risk=PermissionRiskLevel.CRITICAL_MUTATION.value,
            )

        effective_risk = (
            claimed_risk
            if claimed_risk and _RISK_RANK[claimed_risk] >= _RISK_RANK[floor]
            else floor
        )
        if effective_risk == PermissionRiskLevel.CRITICAL_MUTATION.value:
            return PolicyDecision(
                is_eligible_for_human_approval=False,
                is_auto_permitted=False,
                is_blocked_by_policy=True,
                reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Mutações críticas destrutivas não são permitidas.",
                initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                effective_risk=effective_risk,
            )
        if effective_risk == PermissionRiskLevel.READ_ONLY.value:
            return PolicyDecision(
                is_eligible_for_human_approval=False,
                is_auto_permitted=True,
                is_blocked_by_policy=False,
                reason="Operação de leitura segura permitida automaticamente.",
                initial_status=PermissionRequestStatus.AVAILABLE,
                effective_risk=effective_risk,
            )
        return PolicyDecision(
            is_eligible_for_human_approval=True,
            is_auto_permitted=False,
            is_blocked_by_policy=False,
            reason=f"Ação protegida '{action_norm}' exige autorização no PermissionGateway.",
            initial_status=PermissionRequestStatus.WAITING_FOR_USER,
            effective_risk=effective_risk,
            requires_explicit_grant=True,
        )

    @classmethod
    def evaluate(cls, request: PermissionRequest) -> PolicyDecision:
        claimed_risk = request.risk_level
        operation = (request.requested_operation or "").strip().lower()

        # 1. Inspeção estrita contra comandos/operações destrutivas
        for inspect_text in [operation, *(str(r or "") for r in (request.affected_resources or []))]:
            if cls.is_command_blocklisted(inspect_text):
                return PolicyDecision(
                    is_eligible_for_human_approval=False,
                    is_auto_permitted=False,
                    is_blocked_by_policy=True,
                    reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Violação de segurança detetada.",
                    initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                    effective_risk=PermissionRiskLevel.CRITICAL_MUTATION.value,
                )

        if claimed_risk not in _RISK_RANK:
            return PolicyDecision(
                is_eligible_for_human_approval=False,
                is_auto_permitted=False,
                is_blocked_by_policy=True,
                reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Nível de risco desconhecido '{claimed_risk}'.",
                initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                effective_risk=PermissionRiskLevel.CRITICAL_MUTATION.value,
            )

        # Não permite downgrade abaixo do piso autoritativo da ferramenta/ação
        floor = cls.authoritative_floor_risk(request.tool_name, None)
        risk = claimed_risk if _RISK_RANK[claimed_risk] >= _RISK_RANK[floor] else floor

        # 2. CRITICAL_MUTATION é SEMPRE estritamente bloqueado pela política Sentinel
        if risk == PermissionRiskLevel.CRITICAL_MUTATION.value:
            return PolicyDecision(
                is_eligible_for_human_approval=False,
                is_auto_permitted=False,
                is_blocked_by_policy=True,
                reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Mutações críticas destrutivas não são permitidas.",
                initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                effective_risk=risk,
            )

        # 3. READ_ONLY pode executar sem aprovação quando permitido pela política
        if risk == PermissionRiskLevel.READ_ONLY.value:
            return PolicyDecision(
                is_eligible_for_human_approval=False,
                is_auto_permitted=True,
                is_blocked_by_policy=False,
                reason="Operação de leitura segura permitida automaticamente.",
                initial_status=PermissionRequestStatus.AVAILABLE,
                effective_risk=risk,
            )

        # 4. LOW_RISK_MUTATION é elegível para aprovação humana
        if risk == PermissionRiskLevel.LOW_RISK_MUTATION.value:
            return PolicyDecision(
                is_eligible_for_human_approval=True,
                is_auto_permitted=False,
                is_blocked_by_policy=False,
                reason="Mutação de baixo risco elegível para autorização humana just-in-time.",
                initial_status=PermissionRequestStatus.WAITING_FOR_USER,
                effective_risk=risk,
                requires_explicit_grant=True,
            )

        # 5. HIGH_RISK_MUTATION não se transforma automaticamente em permitido
        if risk == PermissionRiskLevel.HIGH_RISK_MUTATION.value:
            tool_normalized = request.tool_name.strip().lower()
            if tool_normalized in cls.AUTHORIZED_HIGH_RISK_TOOLS:
                return PolicyDecision(
                    is_eligible_for_human_approval=True,
                    is_auto_permitted=False,
                    is_blocked_by_policy=False,
                    reason="Mutação de alto risco controlada; requer autorização explícita do utilizador.",
                    initial_status=PermissionRequestStatus.WAITING_FOR_USER,
                    effective_risk=risk,
                    requires_explicit_grant=True,
                )
            return PolicyDecision(
                is_eligible_for_human_approval=False,
                is_auto_permitted=False,
                is_blocked_by_policy=True,
                reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Ferramenta '{request.tool_name}' não catalogada para elevação.",
                initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
                effective_risk=risk,
            )

        return PolicyDecision(
            is_eligible_for_human_approval=False,
            is_auto_permitted=False,
            is_blocked_by_policy=True,
            reason=f"{cls.POLICY_BLOCKED_EXPLANATION} Nível de risco desconhecido '{risk}'.",
            initial_status=PermissionRequestStatus.BLOCKED_BY_POLICY,
            effective_risk=PermissionRiskLevel.CRITICAL_MUTATION.value,
        )
