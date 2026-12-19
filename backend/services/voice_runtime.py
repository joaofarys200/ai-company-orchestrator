from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from backend.application_services import ApplicationServices
from backend.logging_config import log_event
from backend.server_helpers import env_bool, env_int
from backend.services.local_app_service import (
    find_local_app_request,
    normalize_voice_command_text,
)
from backend.websocket.gateway import ConnectionManager
# Stateless deny-only pre-check (never grants authorization and never bypasses authoritative Rust PermissionGateway).
from security.permission_gateway.policy_engine import PermissionPolicyEngine
from security.safety_classifier import SafetyClassifier, SafetyStatus
from workers.common.action_bus import ActionBusClient, ActionResult, ActionState
from workers.common.permission_client import (
    PermissionBridgeClient,
    PermissionBridgeDeniedError,
)


VOICE_CONFIRMATION_WORDS = {
    "confirma",
    "confirmo",
    "confirmar",
    "executa",
    "executar",
    "avanca",
    "arranca",
    "podes avancar",
    "sim confirma",
    "sim executa",
}
VOICE_CANCEL_WORDS = {
    "cancela",
    "cancelar",
    "anula",
    "para",
    "esquece",
    "ignora",
    "nao executes",
    "nao executar",
}
VOICE_READ_ONLY_REQUEST_TERMS = (
    "pesquisa",
    "pesquisar",
    "procura",
    "procurar",
    "vagas",
    "emprego",
    "oportunidades",
    "noticias",
    "fontes",
    "ver o meu ambiente",
    "ve o meu ambiente",
    "mostra o meu ecra",
    "ve o que esta aberto",
    "ver o que esta aberto",
    "janelas abertas",
    "captura o ecra",
    "tira uma captura",
    "screenshot",
)
VOICE_MUTATION_DISQUALIFIERS = {
    "abre",
    "abrir",
    "abram",
    "executa",
    "executar",
    "corre",
    "correr",
    "cria",
    "criar",
    "escreve",
    "escrever",
    "apaga",
    "apagar",
    "elimina",
    "eliminar",
    "remove",
    "remover",
    "delete",
    "modifica",
    "modificar",
    "altera",
    "alterar",
    "instala",
    "instalar",
    "edita",
    "editar",
    "write",
    "create",
    "install",
    "modify",
    "launch",
    "terminal",
    "powershell",
    "cmd",
    "regedit",
    "diskpart",
    "format",
    "mkfs",
}


def normalize_voice_prompt(text: str) -> str:
    """Normaliza variantes faladas comuns de pedidos de abertura para forma canónica."""
    clean = text.strip()
    lower = clean.lower()

    replacements = [
        ("ok, abro o ", "abre o "),
        ("ok, abro a ", "abre a "),
        ("ok, abro um ", "abre um "),
        ("ok, abro uma ", "abre uma "),
        ("ok abro o ", "abre o "),
        ("ok abro a ", "abre a "),
        ("ok abro um ", "abre um "),
        ("ok abro uma ", "abre uma "),
        ("abro o ", "abre o "),
        ("abro a ", "abre a "),
        ("abro um ", "abre um "),
        ("abro uma ", "abre uma "),
        ("avas o ", "abras o "),
        ("avas um ", "abras um "),
        ("avas ", "abre "),
        ("avas o", "abre o"),
        ("que tu avas ", "que tu abras "),
    ]

    for old, new in replacements:
        if lower.startswith(old):
            clean = clean[len(old) :]
            clean = new.capitalize() + clean
            break

    return clean


def _compute_pending_integrity_hash(prompt: str, action: str, resource: str) -> str:
    raw = f"{action.strip()}|{resource.strip()}|{prompt.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class VoiceRuntimeState:
    service: Any = None
    pending_directive: dict | None = None
    consumed_operation_ids: set[str] = field(default_factory=set)
    expired_operation_ids: set[str] = field(default_factory=set)
    cancelled_operation_ids: set[str] = field(default_factory=set)


@dataclass(slots=True)
class VoiceRuntimeCallbacks:
    run_in_main_loop: Callable[..., Any]
    broadcast_state: Callable[..., Any]
    run_orchestration_task: Callable[..., Any]
    open_local_application: Callable[..., Any]


class VoiceDirectiveService:
    def __init__(
        self,
        *,
        services: ApplicationServices,
        connections: ConnectionManager,
        callbacks: VoiceRuntimeCallbacks,
        conversation_history: list[dict],
        logger: Any,
    ) -> None:
        self.services = services
        self.connections = connections
        self.callbacks = callbacks
        self.conversation_history = conversation_history
        self.logger = logger
        self.state = VoiceRuntimeState()

    @property
    def voice_service(self) -> Any:
        return self.state.service

    @property
    def pending_directive(self) -> dict | None:
        return self.state.pending_directive

    def confirmation_enabled(self) -> bool:
        return env_bool("VOICE_CONFIRMATION_MODE", True)

    def is_confirmation(self, text: str, *, source: str = "voice") -> bool:
        normalized = normalize_voice_command_text(text)
        if normalized in VOICE_CONFIRMATION_WORDS:
            return True
        if source == "gemini_live" and normalized in {
            "sim",
            "yes",
            "ok",
            "okay",
            "podes",
            "pode ser",
            "sim pode",
            "sim faz isso",
            "claro",
        }:
            return True
        return False

    def is_cancel(self, text: str) -> bool:
        return (
            normalize_voice_command_text(text)
            in VOICE_CANCEL_WORDS
        )

    def is_read_only_request(self, text: str) -> bool:
        if not env_bool("VOICE_AUTO_READONLY", True):
            return False
        raw = (text or "").strip()
        if not raw:
            return False
        # Separação estrita: palavras de pesquisa nunca ultrapassam política destrutiva ou verbos mutantes
        if SafetyClassifier.evaluate(raw).status == SafetyStatus.BLOCKED:
            return False
        if PermissionPolicyEngine.is_command_blocklisted(raw):
            return False
        if find_local_app_request(raw) is not None:
            return False
        normalized = normalize_voice_command_text(raw)
        if not normalized:
            return False
        tokens = set(re.findall(r"[a-z0-9_-]+", normalized))
        if tokens & VOICE_MUTATION_DISQUALIFIERS:
            return False
        return any(
            re.search(rf"\b{re.escape(term)}\b", normalized) is not None
            for term in VOICE_READ_ONLY_REQUEST_TERMS
        )

    async def _evaluate_action_policy(
        self,
        *,
        action: str,
        prompt: str,
        params: dict[str, Any],
        risk_level: str = "LOW_RISK_MUTATION",
    ) -> tuple[bool, str, str]:
        """Avalia política local + Rust Reverse-RPC fail-closed; retorna (allowed, code, message)."""
        safety = SafetyClassifier.evaluate(prompt)
        if safety.status == SafetyStatus.BLOCKED:
            return False, "PERMISSION_BLOCKED_BY_POLICY", safety.reason or "Diretiva bloqueada por segurança."
        if PermissionPolicyEngine.is_command_blocklisted(prompt):
            return (
                False,
                "PERMISSION_BLOCKED_BY_POLICY",
                PermissionPolicyEngine.POLICY_BLOCKED_EXPLANATION,
            )
        local_eval = PermissionPolicyEngine.evaluate_action(action, params, risk_level)
        if local_eval.is_blocked_by_policy:
            return False, "PERMISSION_BLOCKED_BY_POLICY", local_eval.reason

        if PermissionBridgeClient.is_available():
            try:
                rust_eval = await PermissionBridgeClient.evaluate_policy(
                    tool_name=action,
                    requested_operation=prompt,
                    risk_level=risk_level,
                    action=action,
                    params=params,
                )
            except PermissionBridgeDeniedError as exc:
                return (
                    False,
                    "PERMISSION_BLOCKED_BY_POLICY",
                    f"Operação recusada pelo PermissionGateway Rust: {exc}",
                )
            except Exception as exc:
                return (
                    False,
                    "PERMISSION_GATEWAY_UNAVAILABLE",
                    f"PermissionGateway Rust indisponível (fail-closed): {exc}",
                )
            if (
                bool(rust_eval.get("is_blocked_by_policy"))
                or str(rust_eval.get("initial_status") or "").strip().upper() == "BLOCKED_BY_POLICY"
            ):
                return (
                    False,
                    "PERMISSION_BLOCKED_BY_POLICY",
                    str(rust_eval.get("reason") or "Operação bloqueada pelo PermissionGateway Rust."),
                )
        return True, "OK", local_eval.reason

    def initialize(self) -> Any:
        mode = (os.getenv("VOICE_MODE", "gemini_live") or "gemini_live").strip().lower()
        if mode == "none":
            log_event(
                self.logger,
                "voice.disabled",
                mode=mode,
            )
            self.state.service = None
            return None
        from gemini_live import GeminiLiveService

        api_key = str(os.getenv("GEMINI_API_KEY") or "").strip()
        if not api_key:
            log_event(
                self.logger,
                "voice.gemini_live_missing_key",
                level="warning",
            )

        def on_status_change(payload: dict[str, Any]) -> None:
            self._schedule(self.connections.broadcast(payload))

        def on_transcript(item: dict[str, Any]) -> None:
            text = str(item.get("text") or "").strip()
            if not text:
                return
            role_kind = str(item.get("role") or "").strip().lower()
            sender = "CLIENTE" if role_kind == "user" else "JARVIS"
            role_label = "Voz" if role_kind == "user" else "Gemini Live"
            self._schedule(
                self.connections.broadcast(
                    {
                        "type": "chat",
                        "sender": sender,
                        "role": role_label,
                        "content": text,
                    }
                )
            )
            self._append_history("user" if role_kind == "user" else "assistant", text)

        async def on_voice_directive(prompt: str) -> ActionResult:
            normalized = normalize_voice_prompt(prompt)
            return await self.handle_candidate_result(
                normalized,
                source="gemini_live",
            )

        async def on_voice_confirm(confirmation: str) -> ActionResult:
            return await self.confirm_result(
                confirmation,
                source="gemini_live",
            )

        async def on_voice_cancel(cancel: str) -> ActionResult:
            return await self.cancel_result(
                cancel,
                source="gemini_live",
            )

        voice_name = os.getenv(
            "GEMINI_LIVE_VOICE",
            "Puck",
        )
        self.state.service = GeminiLiveService(
            api_key=api_key,
            voice_name=voice_name,
            mode=os.getenv("VOICE_CAPTURE_MODE", "hands_free"),
            language=os.getenv("VOICE_LANGUAGE", "auto"),
            on_status_change=on_status_change,
            on_transcript=on_transcript,
            on_system_event=lambda ev: self._schedule(self.connections.broadcast(ev)),
            on_voice_directive=on_voice_directive,
            on_voice_confirm=on_voice_confirm,
            on_voice_cancel=on_voice_cancel,
        )
        log_event(
            self.logger,
            "voice.gemini_live.initialized",
            voice=voice_name,
        )
        return self.state.service

    @staticmethod
    def is_workflow_request(text: str) -> bool:
        normalized = normalize_voice_command_text(text)
        if not normalized or "workflow" not in normalized.split():
            return False
        triggers = (
            "cria",
            "criar",
            "faz",
            "fazer",
            "gera",
            "gerar",
            "executa",
            "executar",
            "corre",
            "correr",
            "abre",
            "novo",
        )
        words = set(normalized.split())
        return bool(words & set(triggers))

    async def _dispatch_local_app(
        self,
        prompt: str,
        local_app: dict[str, Any],
        *,
        permission_request_id: str | None = None,
    ) -> tuple[bool, str, ActionResult]:
        if ActionBusClient.is_available():
            if not permission_request_id:
                rej = ActionResult.rejected(
                    "app.open_local",
                    "Abertura de aplicação local exige permissão explícita aprovada no PermissionGateway.",
                    code="PERMISSION_REQUIRED",
                    target_role="ai",
                    caller_role="voice",
                )
                return False, rej.error_message(), rej
            action_res = await ActionBusClient.dispatch_action(
                "app.open_local",
                {"prompt": prompt, "app_request": dict(local_app)},
                timeout_ms=15_000,
                permission_request_id=permission_request_id,
            )
            details = action_res.error_message("")
            if isinstance(action_res.result, dict) and not details:
                details = str(action_res.result.get("details") or "")
            return action_res.ok, details, action_res

        res = await self.callbacks.open_local_application(local_app)
        if isinstance(res, tuple) and len(res) == 2:
            ok, details = bool(res[0]), str(res[1] or "")
        else:
            ok, details = bool(res), ""
        synthetic = ActionResult(
            request_id=f"local-{int(time.time() * 1000)}",
            action="app.open_local",
            state=ActionState.SUCCEEDED if ok else ActionState.FAILED,
            target_role="local_callback",
            caller_role="voice",
            result={"app_id": local_app.get("id"), "label": local_app.get("label"), "details": details},
            error=None if ok else {"code": "LOCAL_APP_OPEN_FAILED", "message": details or "Falha ao abrir aplicacao."},
        )
        return ok, details, synthetic

    async def start_orchestration_result(
        self,
        prompt: str,
        *,
        permission_request_id: str | None = None,
        read_only_verified: bool = False,
    ) -> ActionResult:
        prompt = prompt.strip()
        if not prompt:
            return ActionResult.rejected(
                "ai.orchestrate",
                "Sem diretiva para orquestrar.",
                code="EMPTY_PROMPT",
                caller_role="voice",
            )

        # Verificação local fail-closed antes de qualquer ação (inclui stubs de workflow)
        if SafetyClassifier.evaluate(prompt).status == SafetyStatus.BLOCKED or PermissionPolicyEngine.is_command_blocklisted(prompt):
            reason = PermissionPolicyEngine.POLICY_BLOCKED_EXPLANATION
            await self.callbacks.broadcast_state("idle")
            await self.connections.broadcast({"type": "system", "content": f"⛔ {reason}"})
            return ActionResult.rejected(
                "ai.orchestrate",
                reason,
                code="PERMISSION_BLOCKED_BY_POLICY",
                caller_role="voice",
            )

        if self.is_workflow_request(prompt):
            self._append_history("user", prompt)
            from services.gemini_tool_hub import (
                GeminiToolHub,
                build_conversational_workflow_steps_from_prompt,
            )

            planned_steps = build_conversational_workflow_steps_from_prompt(prompt)
            if ActionBusClient.is_available():
                if planned_steps:
                    hub = GeminiToolHub(caller_role="voice")
                    hub_res = await hub.execute_tool(
                        "workflow_create",
                        {
                            "name": prompt[:80],
                            "description": prompt,
                            "steps": planned_steps,
                        },
                    )
                    if hub_res.status == "WAITING_APPROVAL":
                        res = ActionResult.rejected(
                            "workflow.create",
                            hub_res.message,
                            code="PERMISSION_REQUIRED",
                            caller_role="voice",
                            target_role="workflow",
                        )
                        res.result = hub_res.to_dict()
                    elif hub_res.status == "OK":
                        res = ActionResult(
                            request_id=hub_res.request_id or "wf-create",
                            action="workflow.create",
                            state=ActionState.SUCCEEDED,
                            target_role="workflow",
                            caller_role="voice",
                            operation_id=hub_res.operation_id,
                            result=hub_res.data or hub_res.to_dict(),
                        )
                    else:
                        res = ActionResult.rejected(
                            "workflow.create",
                            hub_res.message,
                            code=hub_res.error_code or "WORKFLOW_CREATE_FAILED",
                            caller_role="voice",
                            target_role="workflow",
                        )
                else:
                    res = await ActionBusClient.dispatch_action(
                        "workflow.create",
                        {"prompt": prompt},
                        timeout_ms=5_000,
                    )
            else:
                res = ActionResult.unavailable(
                    "workflow.create",
                    "O Action Bus Rust não está ativo para criar workflows.",
                    code="ACTION_BUS_UNAVAILABLE",
                    target_role="workflow",
                    caller_role="voice",
                )
            await self.callbacks.broadcast_state("idle")
            await self.connections.broadcast(
                {
                    "type": "system",
                    "content": (
                        f"Workflow preparado: {(res.result or {}).get('workflow_id') or prompt}"
                        if res.state == ActionState.SUCCEEDED
                        else res.error_message(
                            "Define passos concretos ou aprova o pedido no PermissionGateway para criar o workflow."
                        )
                    ),
                }
            )
            return res

        allowed, code, reason = await self._evaluate_action_policy(
            action="ai.orchestrate",
            prompt=prompt,
            params={"prompt": prompt},
            risk_level="READ_ONLY" if read_only_verified else "LOW_RISK_MUTATION",
        )
        if not allowed:
            await self.callbacks.broadcast_state("idle")
            await self.connections.broadcast({"type": "system", "content": f"⛔ {reason}"})
            if code == "PERMISSION_GATEWAY_UNAVAILABLE":
                return ActionResult.unavailable("ai.orchestrate", reason, code=code, caller_role="voice")
            return ActionResult.rejected("ai.orchestrate", reason, code=code, caller_role="voice")

        self._append_history("user", prompt)
        log_event(
            self.logger,
            "voice.directive.received",
            prompt_length=len(prompt),
        )

        if ActionBusClient.is_available():
            effective_perm_id = permission_request_id
            if not effective_perm_id and read_only_verified and self.is_read_only_request(prompt):
                if PermissionBridgeClient.is_available():
                    try:
                        ro_rec = await PermissionBridgeClient.create_request(
                            action="ai.orchestrate",
                            tool_name="ai.orchestrate",
                            resource=prompt[:128],
                            reason="Consulta de voz read-only validada",
                            risk_level="READ_ONLY",
                            params={"prompt": prompt},
                        )
                    except PermissionBridgeDeniedError as exc:
                        await self.callbacks.broadcast_state("idle")
                        return ActionResult.rejected(
                            "ai.orchestrate",
                            f"Consulta recusada pelo PermissionGateway Rust: {exc}",
                            code="PERMISSION_BLOCKED_BY_POLICY",
                            caller_role="voice",
                        )
                    except Exception as exc:
                        await self.callbacks.broadcast_state("idle")
                        return ActionResult.unavailable(
                            "ai.orchestrate",
                            f"Falha ao obter permissão READ_ONLY no PermissionGateway: {exc}",
                            code="PERMISSION_GATEWAY_UNAVAILABLE",
                            caller_role="voice",
                        )
                    ro_status = str(ro_rec.get("status") or "").strip().upper()
                    if ro_status in {"BLOCKED_BY_POLICY", "DENIED"}:
                        await self.callbacks.broadcast_state("idle")
                        return ActionResult.rejected(
                            "ai.orchestrate",
                            str(ro_rec.get("policy_reason") or "Consulta bloqueada pelo PermissionGateway Rust."),
                            code="PERMISSION_BLOCKED_BY_POLICY",
                            caller_role="voice",
                        )
                    if ro_status and ro_status not in {"AVAILABLE", "APPROVED", "EXECUTION_READY"}:
                        await self.callbacks.broadcast_state("idle")
                        return ActionResult.rejected(
                            "ai.orchestrate",
                            (
                                f"PermissionGateway Rust exigiu aprovação humana explícita "
                                f"(estado={ro_status}, request_id={ro_rec.get('request_id')})."
                            ),
                            code="PERMISSION_REQUIRED",
                            caller_role="voice",
                        )
                    effective_perm_id = str(ro_rec.get("request_id") or "").strip() or None
            if not effective_perm_id:
                await self.callbacks.broadcast_state("idle")
                return ActionResult.rejected(
                    "ai.orchestrate",
                    "Ação protegida requer `permission_request_id` autorizado pelo PermissionGateway.",
                    code="PERMISSION_REQUIRED",
                    caller_role="voice",
                )
            await self.callbacks.broadcast_state("processing")
            res = await ActionBusClient.dispatch_action(
                "ai.orchestrate",
                {"prompt": prompt},
                async_mode=True,
                timeout_ms=120_000,
                permission_request_id=effective_perm_id,
            )
            if res.state in {ActionState.ACCEPTED, ActionState.RUNNING, ActionState.SUCCEEDED}:
                await self.connections.broadcast(
                    {
                        "type": "system",
                        "content": (
                            f"Orquestração encaminhada via Action Bus (id={res.operation_id or res.request_id}): "
                            f"{prompt}"
                        ),
                    }
                )
            else:
                await self.callbacks.broadcast_state("idle")
                await self.connections.broadcast(
                    {
                        "type": "system",
                        "content": res.error_message(
                            f"Não foi possível iniciar a orquestração ({res.state.value})."
                        ),
                    }
                )
            return res

        run_task_fn = getattr(self.callbacks, "run_orchestration_task", None)
        if not callable(run_task_fn):
            return ActionResult.unavailable(
                "ai.orchestrate",
                "Não existe executor de orquestração nem Action Bus ativo.",
                caller_role="voice",
            )

        session_id = 1
        db_obj = getattr(self.services, "database", None) if self.services else None
        if db_obj is not None and callable(getattr(db_obj, "create_session", None)):
            session = db_obj.create_session(prompt)
            session_id = int(getattr(session, "id", 1) or 1)
        await self.callbacks.broadcast_state("processing")
        await self.connections.broadcast(
            {
                "type": "system",
                "content": (
                    "Orquestração iniciada via Voz: "
                    f"{prompt}"
                ),
            }
        )
        asyncio.create_task(run_task_fn(prompt, session_id))
        return ActionResult(
            request_id=f"voice-orch-{int(time.time() * 1000)}",
            action="ai.orchestrate",
            state=ActionState.ACCEPTED,
            target_role="local_callback",
            caller_role="voice",
            operation_id=f"local-op-{session_id}",
            result={"session_id": session_id, "prompt": prompt},
        )

    async def start_orchestration(self, prompt: str) -> None:
        await self.start_orchestration_result(prompt)

    def pending_expired(self) -> bool:
        pending = self.state.pending_directive
        if not pending:
            return False
        now = time.time()
        explicit_exp = pending.get("expires_at")
        if isinstance(explicit_exp, (int, float)) and explicit_exp > 0:
            return now > float(explicit_exp)
        ttl = env_int(
            "VOICE_CONFIRMATION_TTL_SECONDS",
            600,
            30,
            3600,
        )
        return (now - pending.get("created_at", 0)) > ttl

    async def clear_expired(self) -> dict | None:
        if not self.pending_expired():
            return None
        pending = dict(self.state.pending_directive or {})
        prompt = pending.get("prompt", "")
        self.state.pending_directive = None
        for key in ("operation_id", "confirmation_id", "permission_request_id"):
            val = str(pending.get(key) or "").strip()
            if val:
                self.state.expired_operation_ids.add(val)
        perm_req_id = str(pending.get("permission_request_id") or "").strip()
        if perm_req_id and PermissionBridgeClient.is_available():
            try:
                await PermissionBridgeClient.deny_request(
                    perm_req_id,
                    user="ttl_sweep",
                    reason="Diretiva de voz expirada.",
                )
            except Exception:
                pass
        await self.connections.broadcast(
            {"type": "voice_status", "status": "idle"}
        )
        await self.connections.broadcast(
            {
                "type": "system",
                "content": (
                    "Diretiva de voz expirada e descartada: "
                    f"{prompt}"
                ),
            }
        )
        return pending

    async def handle_candidate_result(
        self,
        prompt: str,
        source: str = "voice",
    ) -> ActionResult:
        prompt = (prompt or "").strip()
        if not prompt:
            return ActionResult.rejected(
                "voice.prepare_directive",
                "Sem texto de voz para processar.",
                code="EMPTY_PROMPT",
                caller_role="voice",
            )
        await self.clear_expired()
        if self.is_confirmation(prompt, source=source):
            return await self.confirm_result(prompt, source=source)
        if self.is_cancel(prompt):
            return await self.cancel_result(prompt, source=source)
        if self.is_workflow_request(prompt):
            res = await self.start_orchestration_result(prompt)
            return res

        local_app = find_local_app_request(prompt)
        target_action = "app.open_local" if local_app else "ai.orchestrate"
        target_resource = (
            str(local_app.get("id") or local_app.get("label") or prompt)
            if local_app
            else prompt[:128]
        )
        target_params: dict[str, Any] = (
            {"prompt": prompt, "app_request": dict(local_app)}
            if local_app
            else {"prompt": prompt}
        )
        is_ro = (not local_app) and self.is_read_only_request(prompt)
        risk_level = "READ_ONLY" if is_ro else "LOW_RISK_MUTATION"

        allowed, code, reason = await self._evaluate_action_policy(
            action=target_action,
            prompt=prompt,
            params=target_params,
            risk_level=risk_level,
        )
        if not allowed:
            await self.callbacks.broadcast_state("idle")
            await self.connections.broadcast({"type": "system", "content": f"⛔ {reason}"})
            if code == "PERMISSION_GATEWAY_UNAVAILABLE":
                return ActionResult.unavailable("voice.prepare_directive", reason, code=code, caller_role="voice")
            return ActionResult.rejected("voice.prepare_directive", reason, code=code, caller_role="voice")

        if is_ro:
            if "start_orchestration" in self.__dict__:
                await self.start_orchestration(prompt)
                return ActionResult(
                    request_id=f"voice-ro-{int(time.time() * 1000)}",
                    action="ai.orchestrate",
                    state=ActionState.ACCEPTED,
                    target_role="local_callback",
                    caller_role="voice",
                    operation_id=f"ro-{int(time.time() * 1000)}",
                    result={"status": "started", "read_only": True, "prompt": prompt},
                )
            return await self.start_orchestration_result(prompt, read_only_verified=True)

        # Modo legado sem ActionBus/PermissionBridge só para unidade isolada quando confirmação está desligada ou auto-app local explicitado
        if (
            not self.confirmation_enabled()
            and not ActionBusClient.is_available()
            and not PermissionBridgeClient.is_available()
        ):
            if local_app:
                ok, details, action_res = await self._dispatch_local_app(prompt, local_app)
                await self.callbacks.broadcast_state("idle")
                if ok:
                    label = str(local_app.get("label") or "")
                    article = "a" if label.lower().startswith("pasta") else "o"
                    await self.connections.broadcast(
                        {
                            "type": "chat",
                            "sender": "JARVIS",
                            "role": "Voz",
                            "content": f"Abri {article} {label}.",
                        }
                    )
                return action_res
            return await self.start_orchestration_result(prompt)

        if (
            env_bool("VOICE_AUTO_EXECUTE_LOCAL_APPS", False)
            and not ActionBusClient.is_available()
            and not PermissionBridgeClient.is_available()
        ):
            if local_app:
                ok, details, action_res = await self._dispatch_local_app(prompt, local_app)
                await self.callbacks.broadcast_state("idle")
                if ok:
                    label = str(local_app.get("label") or "")
                    article = "a" if label.lower().startswith("pasta") else "o"
                    await self.connections.broadcast(
                        {
                            "type": "chat",
                            "sender": "JARVIS",
                            "role": "Voz",
                            "content": f"Abri {article} {label}.",
                        }
                    )
                return action_res

        ttl = env_int("VOICE_CONFIRMATION_TTL_SECONDS", 600, 30, 3600)
        created_at = time.time()
        operation_id = f"pending-{uuid.uuid4().hex[:12]}"
        confirmation_id = f"conf-{uuid.uuid4().hex[:12]}"
        integrity_hash = _compute_pending_integrity_hash(prompt, target_action, target_resource)
        permission_request_id: str | None = None

        if PermissionBridgeClient.is_available():
            try:
                created_rec = await PermissionBridgeClient.create_request(
                    action=target_action,
                    tool_name=target_action,
                    resource=target_resource,
                    reason=f"Confirmação de voz pendente: {prompt[:160]}",
                    risk_level="LOW_RISK_MUTATION",
                    affected_resources=[target_resource],
                    operation_id=operation_id,
                    confirmation_id=confirmation_id,
                    params=target_params,
                    ttl_seconds=float(ttl),
                )
                permission_request_id = str(created_rec.get("request_id") or "").strip() or None
            except Exception as exc:
                await self.callbacks.broadcast_state("idle")
                return ActionResult.unavailable(
                    "voice.prepare_directive",
                    f"PermissionGateway indisponível ao preparar confirmação: {exc}",
                    code="PERMISSION_GATEWAY_UNAVAILABLE",
                    caller_role="voice",
                )

        self.state.pending_directive = {
            "prompt": prompt,
            "source": source,
            "created_at": created_at,
            "expires_at": created_at + float(ttl),
            "operation_id": operation_id,
            "confirmation_id": confirmation_id,
            "permission_request_id": permission_request_id,
            "action": target_action,
            "resource": target_resource,
            "integrity_hash": integrity_hash,
            "consumed": False,
        }
        await self.connections.broadcast(
            {
                "type": "voice_status",
                "status": "pending_confirmation",
                "text": prompt,
                "operation_id": operation_id,
                "confirmation_id": confirmation_id,
                "request_id": permission_request_id,
                "action": target_action,
                "resource": target_resource,
                "expires_at": created_at + float(ttl),
            }
        )
        await self.connections.broadcast(
            {
                "type": "system",
                "content": (
                    "Diretiva de voz preparada. Diz 'confirma' "
                    "ou 'executa' para iniciar, ou 'cancela' "
                    "para descartar."
                ),
            }
        )
        await self.connections.broadcast(
            {
                "type": "chat",
                "sender": "JARVIS",
                "role": "Voz",
                "content": f"Entendi esta tarefa: {prompt}. Diz 'confirma' para executar.",
            }
        )
        log_event(
            self.logger,
            "voice.directive.pending",
            source=source,
            prompt_length=len(prompt),
            operation_id=operation_id,
            request_id=permission_request_id,
        )
        return ActionResult(
            request_id=permission_request_id or f"voice-prep-{int(created_at * 1000)}",
            action="voice.prepare_directive",
            state=ActionState.ACCEPTED,
            target_role="voice",
            caller_role="voice",
            operation_id=operation_id,
            result={
                "status": "pending_confirmation",
                "prompt": prompt,
                "operation_id": operation_id,
                "confirmation_id": confirmation_id,
                "permission_request_id": permission_request_id,
                "action": target_action,
                "resource": target_resource,
                "expires_at": created_at + float(ttl),
                "message": "Diretiva preparada e a aguardar confirmacao explicita.",
            },
        )

    async def handle_candidate(
        self,
        prompt: str,
        source: str = "voice",
    ) -> str:
        res = await self.handle_candidate_result(prompt, source=source)
        if res.action == "app.open_local" and res.ok:
            return "Aplicacao aberta."
        if res.action == "voice.prepare_directive" and res.state == ActionState.ACCEPTED:
            return "Diretiva preparada e a aguardar confirmacao."
        if res.action == "voice.confirm_directive":
            return res.error_message(str((res.result or {}).get("message") or "Confirmacao processada."))
        if res.action == "voice.cancel_directive":
            return res.error_message(str((res.result or {}).get("message") or "Diretiva cancelada."))
        if res.state == ActionState.NOT_IMPLEMENTED:
            return res.error_message("Funcionalidade ainda não implementada.")
        if res.action == "ai.orchestrate" and self.is_read_only_request(prompt):
            return "Consulta read-only iniciada." if res.state in {ActionState.ACCEPTED, ActionState.RUNNING, ActionState.SUCCEEDED} else res.error_message("Falha ao iniciar consulta.")
        if not self.confirmation_enabled() and res.state in {ActionState.ACCEPTED, ActionState.RUNNING, ActionState.SUCCEEDED}:
            return "Orquestracao iniciada sem confirmacao."
        return res.error_message(str((res.result or {}).get("message") or res.state.value))

    async def confirm_result(
        self,
        spoken_confirmation: str = "confirma",
        source: str = "voice",
        *,
        operation_id: str | None = None,
        request_id: str | None = None,
        confirmation_id: str | None = None,
    ) -> ActionResult:
        expired_now = await self.clear_expired()
        supplied_refs = [
            ref.strip()
            for ref in (operation_id, request_id, confirmation_id)
            if isinstance(ref, str) and ref.strip()
        ]
        for ref in supplied_refs:
            if ref in self.state.consumed_operation_ids:
                return ActionResult.rejected(
                    "voice.confirm_directive",
                    f"Confirmação '{ref}' já foi consumida (single-use) e não pode ser reutilizada.",
                    code="CONFIRMATION_ALREADY_USED",
                    caller_role="voice",
                )
            if ref in self.state.expired_operation_ids:
                return ActionResult.rejected(
                    "voice.confirm_directive",
                    f"Diretiva '{ref}' expirou e foi descartada.",
                    code="DIRECTIVE_EXPIRED",
                    caller_role="voice",
                )
            if ref in self.state.cancelled_operation_ids:
                return ActionResult.rejected(
                    "voice.confirm_directive",
                    f"Diretiva '{ref}' foi cancelada e não pode ser executada.",
                    code="DIRECTIVE_CANCELLED",
                    caller_role="voice",
                )

        if expired_now is not None and not self.state.pending_directive:
            return ActionResult.rejected(
                "voice.confirm_directive",
                "Diretiva de voz expirada e descartada (TTL ultrapassado).",
                code="DIRECTIVE_EXPIRED",
                caller_role="voice",
            )

        pending = self.state.pending_directive
        if not pending:
            await self.connections.broadcast(
                {
                    "type": "system",
                    "content": (
                        "Nao ha diretiva de voz pendente "
                        "para confirmar."
                    ),
                }
            )
            return ActionResult.rejected(
                "voice.confirm_directive",
                "Nao ha diretiva pendente.",
                code="NO_PENDING_DIRECTIVE",
                caller_role="voice",
            )

        if pending.get("consumed"):
            self.state.pending_directive = None
            return ActionResult.rejected(
                "voice.confirm_directive",
                "Confirmação já foi utilizada anteriormente.",
                code="CONFIRMATION_ALREADY_USED",
                caller_role="voice",
            )

        bound_op_id = str(pending.get("operation_id") or "").strip()
        bound_req_id = str(pending.get("permission_request_id") or "").strip()
        bound_conf_id = str(pending.get("confirmation_id") or "").strip()
        if (
            (operation_id and bound_op_id and operation_id.strip() != bound_op_id)
            or (operation_id and not bound_op_id)
            or (request_id and bound_req_id and request_id.strip() != bound_req_id)
            or (request_id and not bound_req_id)
            or (confirmation_id and bound_conf_id and confirmation_id.strip() != bound_conf_id)
            or (confirmation_id and not bound_conf_id)
        ):
            return ActionResult.rejected(
                "voice.confirm_directive",
                "O identificador fornecido não corresponde à operação pendente atual.",
                code="OPERATION_MISMATCH",
                caller_role="voice",
            )

        if (
            self.confirmation_enabled()
            and not self.is_confirmation(spoken_confirmation, source=source)
        ):
            await self.connections.broadcast(
                {
                    "type": "system",
                    "content": (
                        "Confirmacao de voz ignorada porque "
                        "nao foi uma frase explicita de "
                        "confirmacao."
                    ),
                }
            )
            return ActionResult.rejected(
                "voice.confirm_directive",
                "Confirmacao ignorada.",
                code="CONFIRMATION_NOT_EXPLICIT",
                caller_role="voice",
            )

        prompt = str(pending.get("prompt") or "").strip()
        local_app = find_local_app_request(prompt)
        expected_action = str(pending.get("action") or ("app.open_local" if local_app else "ai.orchestrate"))
        expected_resource = str(
            pending.get("resource")
            or (str(local_app.get("id") or local_app.get("label") or prompt) if local_app else prompt[:128])
        )
        expected_hash = pending.get("integrity_hash")
        if expected_hash and expected_hash != _compute_pending_integrity_hash(
            prompt, expected_action, expected_resource
        ):
            self.state.pending_directive = None
            return ActionResult.rejected(
                "voice.confirm_directive",
                "A diretiva pendente foi alterada após a preparação e foi invalidada.",
                code="DIRECTIVE_MODIFIED",
                caller_role="voice",
            )

        # Single-use consumption guard BEFORE execution
        pending["consumed"] = True
        self.state.pending_directive = None
        for key_id in (bound_op_id, bound_req_id, bound_conf_id):
            if key_id:
                self.state.consumed_operation_ids.add(key_id)

        allowed, code, reason = await self._evaluate_action_policy(
            action=expected_action,
            prompt=prompt,
            params={"prompt": prompt, "app_request": dict(local_app)} if local_app else {"prompt": prompt},
            risk_level="LOW_RISK_MUTATION",
        )
        if not allowed:
            await self.callbacks.broadcast_state("idle")
            return ActionResult.rejected(
                "voice.confirm_directive",
                reason,
                code=code,
                caller_role="voice",
            )

        if PermissionBridgeClient.is_available():
            if not bound_req_id:
                await self.callbacks.broadcast_state("idle")
                return ActionResult.rejected(
                    "voice.confirm_directive",
                    "Diretiva pendente sem permission_request_id vinculado ao PermissionGateway Rust.",
                    code="PERMISSION_REQUIRED",
                    caller_role="voice",
                )
            try:
                await PermissionBridgeClient.approve_request(
                    bound_req_id,
                    user=f"voice_{source}",
                    expected_action=expected_action,
                    expected_operation_id=bound_op_id or None,
                    user_confirmation=spoken_confirmation,
                )
            except Exception as exc:
                await self.callbacks.broadcast_state("idle")
                return ActionResult.rejected(
                    "voice.confirm_directive",
                    f"Aprovação rejeitada pelo PermissionGateway Rust: {exc}",
                    code="PERMISSION_APPROVAL_FAILED",
                    caller_role="voice",
                )
            if bound_op_id in self.state.cancelled_operation_ids or bound_req_id in self.state.cancelled_operation_ids:
                return ActionResult(
                    request_id=bound_req_id,
                    action="voice.confirm_directive",
                    state=ActionState.CANCELLED,
                    target_role="voice",
                    caller_role="voice",
                    operation_id=bound_op_id or None,
                    error={"code": "DIRECTIVE_CANCELLED", "message": "Diretiva cancelada durante a autorização."},
                )

        await self.connections.broadcast(
            {
                "type": "voice_status",
                "status": "confirmed",
                "text": prompt,
                "operation_id": bound_op_id or None,
                "request_id": bound_req_id or None,
            }
        )
        log_event(
            self.logger,
            "voice.directive.confirmed",
            source=source,
            prompt_length=len(prompt),
            operation_id=bound_op_id or None,
            request_id=bound_req_id or None,
        )
        if local_app:
            ok, details, action_res = await self._dispatch_local_app(
                prompt,
                local_app,
                permission_request_id=bound_req_id or None,
            )
            await self.callbacks.broadcast_state("idle")
            if ok:
                log_event(
                    self.logger,
                    "local_app.opened",
                    app=local_app["id"],
                    source="voice",
                )
                label = str(local_app.get("label") or "")
                article = "a" if label.lower().startswith("pasta") else "o"
                await self.connections.broadcast(
                    {
                        "type": "chat",
                        "sender": "JARVIS",
                        "role": "Voz",
                        "content": (
                            f"Abri {article} {label}."
                        ),
                    }
                )
                return action_res
            log_event(
                self.logger,
                "local_app.open_error",
                level="error",
                app=local_app["id"],
                error=details,
            )
            label = str(local_app.get("label") or "")
            article = "a" if label.lower().startswith("pasta") else "o"
            await self.connections.broadcast(
                {
                    "type": "chat",
                    "sender": "JARVIS",
                    "role": "Voz",
                    "content": (
                        f"Tentei abrir {article} {label}, "
                        "mas o Windows devolveu erro: "
                        f"{details}"
                    ),
                }
            )
            return action_res
        return await self.start_orchestration_result(
            prompt,
            permission_request_id=bound_req_id or None,
        )

    async def confirm(
        self,
        spoken_confirmation: str = "confirma",
        source: str = "voice",
    ) -> str:
        res = await self.confirm_result(spoken_confirmation, source=source)
        if res.action == "app.open_local":
            if res.ok:
                return "Aplicacao aberta."
            return f"Nao foi possivel abrir a aplicacao: {res.error_message('erro desconhecido')}"
        if res.state in {ActionState.ACCEPTED, ActionState.RUNNING, ActionState.SUCCEEDED}:
            return "Diretiva confirmada e orquestracao iniciada."
        return res.error_message(f"Falha ao executar diretiva ({res.state.value}).")

    async def cancel_result(
        self,
        spoken_cancel: str = "cancela",
        source: str = "voice",
    ) -> ActionResult:
        await self.clear_expired()
        pending = self.state.pending_directive
        if not pending:
            await self.connections.broadcast(
                {
                    "type": "system",
                    "content": (
                        "Nao ha diretiva de voz pendente "
                        "para cancelar."
                    ),
                }
            )
            return ActionResult.rejected(
                "voice.cancel_directive",
                "Nao ha diretiva pendente.",
                code="NO_PENDING_DIRECTIVE",
                caller_role="voice",
            )
        if (
            self.confirmation_enabled()
            and not self.is_cancel(spoken_cancel)
        ):
            await self.connections.broadcast(
                {
                    "type": "system",
                    "content": (
                        "Cancelamento de voz ignorado porque "
                        "nao foi uma frase explicita de "
                        "cancelamento."
                    ),
                }
            )
            return ActionResult.rejected(
                "voice.cancel_directive",
                "Cancelamento ignorado.",
                code="CANCEL_NOT_EXPLICIT",
                caller_role="voice",
            )
        prompt = str(pending.get("prompt") or "")
        self.state.pending_directive = None
        for key_id in (
            pending.get("operation_id"),
            pending.get("permission_request_id"),
            pending.get("confirmation_id"),
        ):
            s = str(key_id or "").strip()
            if s:
                self.state.cancelled_operation_ids.add(s)
        perm_req_id = str(pending.get("permission_request_id") or "").strip()
        if perm_req_id and PermissionBridgeClient.is_available():
            try:
                await PermissionBridgeClient.deny_request(
                    perm_req_id,
                    user=f"voice_{source}",
                    reason="Cancelado por voz pelo utilizador.",
                )
            except Exception:
                pass
        await self.connections.broadcast(
            {
                "type": "voice_status",
                "status": "cancelled",
                "text": prompt,
            }
        )
        await self.connections.broadcast(
            {
                "type": "system",
                "content": (
                    f"Diretiva de voz cancelada: {prompt}"
                ),
            }
        )
        log_event(
            self.logger,
            "voice.directive.cancelled",
            source=source,
            prompt_length=len(prompt),
        )
        return ActionResult(
            request_id=f"voice-cancel-{int(time.time() * 1000)}",
            action="voice.cancel_directive",
            state=ActionState.SUCCEEDED,
            target_role="voice",
            caller_role="voice",
            result={"cancelled_prompt": prompt, "message": "Diretiva cancelada."},
        )

    async def cancel(
        self,
        spoken_cancel: str = "cancela",
        source: str = "voice",
    ) -> str:
        res = await self.cancel_result(spoken_cancel, source=source)
        if res.ok:
            return "Diretiva cancelada."
        return res.error_message("Cancelamento rejeitado.")

    def _schedule(self, coroutine: Any) -> None:
        self.callbacks.run_in_main_loop(coroutine)

    def _append_history(
        self,
        role: str,
        content: str,
    ) -> None:
        self.conversation_history.append(
            {"role": role, "content": content}
        )
        if len(self.conversation_history) > 100:
            self.conversation_history.pop(0)
