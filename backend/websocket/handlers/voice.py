from __future__ import annotations

import inspect
from typing import Any

from backend.errors import safe_user_error
from backend.websocket.context import WebSocketSessionState
from backend.websocket.contracts import MessageHandler
from backend.websocket.gateway import ConnectionManager
from backend.websocket.handlers import bind_handler_methods
from backend.websocket.handlers.common import WebSocketRuntimeCallbacks


VOICE_HANDLERS = {
    "toggle_voice": "toggle_voice",
    "voice_set_mode": "voice_set_mode",
    "voice_set_language": "voice_set_language",
    "voice_cancel": "voice_cancel",
    "voice_speak": "voice_speak",
    "voice_stop_speaking": "voice_stop_speaking",
    "voice_resume_listening": "voice_resume_listening",
    "voice_get_status": "voice_get_status",
}


class VoiceWebSocketHandler:
    def __init__(
        self,
        connections: ConnectionManager,
        callbacks: WebSocketRuntimeCallbacks,
    ) -> None:
        self.connections = connections
        self.callbacks = callbacks

    def routes(self) -> dict[str, MessageHandler]:
        return bind_handler_methods(self, VOICE_HANDLERS)

    @staticmethod
    def _supports_kwargs(fn: Any, *names: str) -> bool:
        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            return has_var_kw or all(n in params for n in names)
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _status_payload(voice_service: Any, fallback_status: str) -> dict[str, Any]:
        if voice_service is not None and callable(
            getattr(voice_service, "get_status_payload", None)
        ):
            return voice_service.get_status_payload(status=fallback_status)
        return {"type": "voice_status", "status": fallback_status}

    async def toggle_voice(
        self,
        websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        voice_service = self.callbacks.get_voice_service()
        active = bool(message.get("active", False))
        mode = message.get("mode")
        language = message.get("language")

        if active:
            try:
                if voice_service:
                    start_fn = voice_service.start
                    start_kwargs: dict[str, Any] = {}
                    if mode is not None and self._supports_kwargs(start_fn, "mode"):
                        start_kwargs["mode"] = str(mode)
                    if language is not None and self._supports_kwargs(start_fn, "language"):
                        start_kwargs["language"] = str(language)
                    started = start_fn(**start_kwargs) if start_kwargs else start_fn()
                    if started is False:
                        payload = self._status_payload(voice_service, "error")
                        if not callable(getattr(voice_service, "get_status_payload", None)):
                            await self.connections.broadcast(
                                {"type": "voice_status", "status": "error"}
                            )
                        elif payload.get("status") != "error":
                            await self.connections.broadcast(
                                {**payload, "status": "error"}
                            )
                        return

                    await self.connections.send(
                        websocket,
                        {
                            "type": "system",
                            "content": "Gemini Live ativado em conversação contínua.",
                        },
                    )
                    if callable(getattr(voice_service, "get_status_payload", None)):
                        payload = voice_service.get_status_payload()
                    else:
                        payload = {"type": "voice_status", "status": "idle"}
                    await self.connections.broadcast(payload)
                else:
                    await self.connections.send(
                        websocket,
                        {
                            "type": "system",
                            "content": "Reconhecimento de Voz está desativado (VOICE_MODE=none).",
                        },
                    )
                    await self.connections.broadcast(
                        {
                            "type": "voice_status",
                            "status": "error",
                            "error_code": "VOICE_DISABLED",
                            "error": "Reconhecimento de Voz desativado (VOICE_MODE=none).",
                        }
                    )
            except Exception as voice_error:
                err_msg = safe_user_error("Erro ao ativar Gemini Live", voice_error)
                await self.connections.send(
                    websocket,
                    {"type": "system", "content": err_msg},
                )
                await self.connections.broadcast(
                    {
                        "type": "voice_status",
                        "status": "error",
                        "error_code": "VOICE_START_FAILED",
                        "error": err_msg,
                    }
                )
            return

        if voice_service:
            voice_service.stop()
        await self.connections.send(
            websocket,
            {
                "type": "system",
                "content": "Sessão Gemini Live desativada.",
            },
        )
        await self.connections.broadcast(self._status_payload(voice_service, "offline"))

    async def voice_set_mode(
        self,
        websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        voice_service = self.callbacks.get_voice_service()
        raw_mode = str(message.get("mode") or "hands_free").strip().lower()
        language = message.get("language")
        if voice_service is None:
            await self.connections.broadcast(
                {
                    "type": "voice_status",
                    "status": "error",
                    "error_code": "VOICE_DISABLED",
                    "error": "Serviço de voz desativado.",
                }
            )
            return
        if raw_mode == "off":
            voice_service.stop()
            await self.connections.broadcast(self._status_payload(voice_service, "offline"))
            return
        if callable(getattr(voice_service, "set_mode", None)):
            voice_service.set_mode(raw_mode)
        if language is not None and callable(getattr(voice_service, "set_language", None)):
            voice_service.set_language(str(language))
        if not getattr(voice_service, "is_running", False):
            start_fn = voice_service.start
            start_kwargs: dict[str, Any] = {}
            if self._supports_kwargs(start_fn, "mode"):
                start_kwargs["mode"] = raw_mode
            if language is not None and self._supports_kwargs(start_fn, "language"):
                start_kwargs["language"] = str(language)
            started = start_fn(**start_kwargs) if start_kwargs else start_fn()
            if started is False:
                return
        await self.connections.broadcast(
            voice_service.get_status_payload()
            if callable(getattr(voice_service, "get_status_payload", None))
            else {"type": "voice_status", "status": "listening"}
        )

    async def voice_set_language(
        self,
        _websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        voice_service = self.callbacks.get_voice_service()
        lang = str(message.get("language") or "auto").strip().lower()
        if voice_service is not None and callable(getattr(voice_service, "set_language", None)):
            payload = voice_service.set_language(lang)
            await self.connections.broadcast(payload)

    async def voice_cancel(
        self,
        _websocket: Any,
        _message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        voice_service = self.callbacks.get_voice_service()
        if voice_service is None:
            await self.connections.broadcast({"type": "voice_status", "status": "offline"})
            return
        if callable(getattr(voice_service, "cancel_current", None)):
            voice_service.cancel_current()
        else:
            voice_service.stop()
        if callable(getattr(voice_service, "get_status_payload", None)):
            await self.connections.broadcast(voice_service.get_status_payload())

    async def voice_speak(
        self,
        _websocket: Any,
        message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        voice_service = self.callbacks.get_voice_service()
        text = str(message.get("text") or "").strip()
        if not text or voice_service is None:
            return
        lang = str(message.get("language") or "auto")
        resume_listening = bool(message.get("resume_listening", True))
        if callable(getattr(voice_service, "speak", None)):
            voice_service.speak(
                text,
                language=lang,
                resume_listening=resume_listening,
                blocking=False,
            )

    async def voice_stop_speaking(
        self,
        _websocket: Any,
        _message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        voice_service = self.callbacks.get_voice_service()
        if voice_service is None:
            return
        if callable(getattr(voice_service, "stop_speaking", None)):
            voice_service.stop_speaking()
        if callable(getattr(voice_service, "get_status_payload", None)):
            await self.connections.broadcast(voice_service.get_status_payload())

    async def voice_resume_listening(
        self,
        _websocket: Any,
        _message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        voice_service = self.callbacks.get_voice_service()
        if voice_service is None:
            return
        if callable(getattr(voice_service, "resume_listening", None)):
            voice_service.resume_listening()
        if callable(getattr(voice_service, "get_status_payload", None)):
            await self.connections.broadcast(voice_service.get_status_payload())

    async def voice_get_status(
        self,
        websocket: Any,
        _message: dict,
        _session: WebSocketSessionState,
    ) -> None:
        voice_service = self.callbacks.get_voice_service()
        await self.connections.send(
            websocket,
            self._status_payload(
                voice_service,
                getattr(voice_service, "status", "offline") if voice_service else "offline",
            ),
        )
