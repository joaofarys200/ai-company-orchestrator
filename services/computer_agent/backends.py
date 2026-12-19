"""Hybrid Computer Agent Surface Backends (Browser DOM/Playwright/CDP, Windows UIA, Win32 Desktop)."""

from __future__ import annotations

from dataclasses import dataclass
import asyncio
import base64
import ctypes
from ctypes import wintypes
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Callable, Iterable
from urllib.parse import urlparse
import urllib.request

from services.computer_agent.perception import (
    compute_frame_hashes,
    encode_bounded_preview_data_url,
)

_DANGEROUS_HOTKEYS = {
    "alt+f4",
    "ctrl+alt+del",
    "ctrl+alt+delete",
    "win+r",
    "win+x",
    "ctrl+shift+esc",
}

_DANGEROUS_INPUT_SUBSTRINGS = (
    "rm -rf",
    "rmdir /s /q",
    "del /s /q",
    "format ",
    "diskpart",
    "powershell -enc",
    "invoke-expression",
    "reg delete",
    "cipher /w",
)


def detect_dangerous_computer_input(operation: str, params: dict[str, Any]) -> str | None:
    """Fail-closed detection of destructive or privileged OS shortcut inputs."""
    op = str(operation or "").strip().lower()
    if op == "hotkey":
        raw_keys = params.get("keys") or params.get("hotkey") or params.get("text") or ""
        if isinstance(raw_keys, list):
            combo = "+".join(str(k).strip().lower() for k in raw_keys if str(k).strip())
        else:
            combo = "+".join(part.strip().lower() for part in str(raw_keys).replace("-", "+").split("+") if part.strip())
        if combo in _DANGEROUS_HOTKEYS:
            return f"Atalho crítico do sistema bloqueado por política: `{combo}`."

    if op == "navigate":
        raw_url = str(params.get("url") or "").strip()
        if raw_url:
            parsed = urlparse(raw_url)
            if parsed.scheme.lower() not in {"http", "https", "file", "about"}:
                return f"Esquema de URL não permitido para navegação segura: `{parsed.scheme or raw_url}`."

    for key in ("text", "target", "selector", "window_title", "automation_id", "control_name"):
        val = str(params.get(key) or "").strip().lower()
        for needle in _DANGEROUS_INPUT_SUBSTRINGS:
            if needle in val:
                return f"Conteúdo destrutivo bloqueado por política (`{needle}`)."
    return None


def classify_computer_action_risk(operation: str, params: dict[str, Any]) -> str:
    """Authoritative minimum risk level for Computer Agent operations."""
    if detect_dangerous_computer_input(operation, params):
        return "CRITICAL_MUTATION"
    op = str(operation or "").strip().lower()
    if op in {"perceive", "observe", "wait_for_change", "query"}:
        return "READ_ONLY"
    if op in {"hotkey", "type", "invoke_control", "focus_window"}:
        return "HIGH_RISK_MUTATION"
    if op in {"click", "double_click", "right_click", "move", "scroll", "navigate"}:
        # Typing/shortcuts/invoking desktop controls stay strictly high-risk or approval-gated;
        # desktop click/navigate require at least HIGH/LOW grant (policy engine enforces approval).
        surface = str(params.get("surface") or "").strip().lower()
        if surface == "desktop_win32" or op == "navigate":
            return "HIGH_RISK_MUTATION"
        return "LOW_RISK_MUTATION"
    return "HIGH_RISK_MUTATION"


@dataclass(slots=True)
class BackendCapabilities:
    surface: str
    capture_available: bool
    input_available: bool
    structural_tree_available: bool
    unavailable_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "surface": self.surface,
            "capture_available": self.capture_available,
            "input_available": self.input_available,
            "structural_tree_available": self.structural_tree_available,
            "unavailable_reason": self.unavailable_reason,
        }


class DesktopWin32Backend:
    """Real Windows desktop observer & controlled SendInput actuator (no silent fakes in headless sessions)."""

    surface = "desktop_win32"

    def _get_screen_size(self) -> tuple[int, int]:
        if sys.platform != "win32":
            return 0, 0
        try:
            user32 = ctypes.windll.user32
            return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
        except Exception:
            return 0, 0

    def _enum_visible_windows(self) -> list[str]:
        if sys.platform != "win32":
            return []
        try:
            from agents.tools import get_window_titles_observation

            obs = get_window_titles_observation()
            if not isinstance(obs, dict) or not obs.get("ok"):
                return []
            titles = obs.get("window_titles") or []
            return [str(t) for t in titles if str(t).strip()][:30]
        except Exception:
            return []

    def _foreground_window_info(self) -> tuple[int, str, dict[str, int] | None]:
        if sys.platform != "win32":
            return 0, "", None
        try:
            user32 = ctypes.windll.user32
            hwnd = int(user32.GetForegroundWindow())
            if hwnd == 0:
                return 0, "", None
            length = int(user32.GetWindowTextLengthW(hwnd))
            buf = ctypes.create_unicode_buffer(max(1, length + 2))
            user32.GetWindowTextW(hwnd, buf, len(buf))
            rect = wintypes.RECT()
            bounds = None
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                bounds = {
                    "left": int(rect.left),
                    "top": int(rect.top),
                    "width": max(0, int(rect.right - rect.left)),
                    "height": max(0, int(rect.bottom - rect.top)),
                }
            return hwnd, buf.value.strip(), bounds
        except Exception:
            return 0, "", None

    def observe_sync(self) -> dict[str, Any]:
        width, height = self._get_screen_size()
        hwnd, fg_title, fg_bounds = self._foreground_window_info()
        windows = self._enum_visible_windows()
        capture_available = False
        unavailable_reason: str | None = None
        image_bytes = b""
        frame_sha256: str | None = None
        frame_dhash: str | None = None

        try:
            from PIL import ImageGrab
            import io

            img = ImageGrab.grab()
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            image_bytes = buf.getvalue()
            frame_sha256, frame_dhash, gw, gh = compute_frame_hashes(image_bytes)
            if gw > 0 and gh > 0:
                width, height = gw, gh
            capture_available = bool(image_bytes)
        except Exception as exc:
            unavailable_reason = f"DESKTOP_SURFACE_UNAVAILABLE: {exc}"

        input_available = sys.platform == "win32" and hwnd != 0 and width > 0 and height > 0 and capture_available
        if not input_available and not unavailable_reason:
            if sys.platform != "win32":
                unavailable_reason = "WIN32_UNSUPPORTED_PLATFORM"
            elif hwnd == 0:
                unavailable_reason = "NO_INTERACTIVE_FOREGROUND_WINDOW"

        return {
            "surface": self.surface,
            "capture_method": "pil_imagegrab_win32" if capture_available else "win32_metadata_only",
            "capture_available": capture_available,
            "input_available": input_available,
            "active_window_title": fg_title,
            "active_window_bounds": fg_bounds,
            "visible_windows": windows,
            "screen_size": {"width": width, "height": height},
            "image_bytes": image_bytes,
            "frame_sha256": frame_sha256,
            "frame_dhash": frame_dhash,
            "unavailable_reason": unavailable_reason,
        }

    async def observe(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.observe_sync)

    async def capabilities(self) -> BackendCapabilities:
        obs = await self.observe()
        return BackendCapabilities(
            surface=self.surface,
            capture_available=bool(obs.get("capture_available")),
            input_available=bool(obs.get("input_available")),
            structural_tree_available=False,
            unavailable_reason=obs.get("unavailable_reason"),
        )

    def _send_mouse_click_sync(self, x: int, y: int, *, button: str = "left", clicks: int = 1) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "WIN32_UNSUPPORTED_PLATFORM"}
        w, h = self._get_screen_size()
        hwnd, _, _ = self._foreground_window_info()
        if w <= 0 or h <= 0 or hwnd == 0:
            return {"ok": False, "error": "DESKTOP_INPUT_SURFACE_UNAVAILABLE"}
        if x < 0 or y < 0 or x >= w or y >= h:
            return {"ok": False, "error": f"COORDINATES_OUT_OF_BOUNDS: ({x}, {y}) fora de ({w}x{h})"}

        user32 = ctypes.windll.user32
        if not user32.SetCursorPos(int(x), int(y)):
            return {"ok": False, "error": "WIN32_SET_CURSOR_FAILED"}

        down_flag = 0x0002 if button == "left" else 0x0008
        up_flag = 0x0004 if button == "left" else 0x0010

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

        for _ in range(max(1, min(clicks, 2))):
            events = (INPUT * 2)(
                INPUT(type=0, union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, down_flag, 0, 0))),
                INPUT(type=0, union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, up_flag, 0, 0))),
            )
            sent = int(user32.SendInput(2, events, ctypes.sizeof(INPUT)))
            if sent != 2:
                return {"ok": False, "error": f"WIN32_SENDINPUT_PARTIAL: sent={sent}"}
        return {"ok": True, "x": int(x), "y": int(y), "button": button, "clicks": clicks}

    def _send_unicode_text_sync(self, text: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "WIN32_UNSUPPORTED_PLATFORM"}
        hwnd, _, _ = self._foreground_window_info()
        if hwnd == 0:
            return {"ok": False, "error": "DESKTOP_INPUT_SURFACE_UNAVAILABLE"}

        user32 = ctypes.windll.user32
        KEYEVENTF_UNICODE = 0x0004
        KEYEVENTF_KEYUP = 0x0002

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

        for ch in text:
            code = ord(ch)
            events = (INPUT * 2)(
                INPUT(type=1, union=_INPUT_UNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0))),
                INPUT(type=1, union=_INPUT_UNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0))),
            )
            sent = int(user32.SendInput(2, events, ctypes.sizeof(INPUT)))
            if sent != 2:
                return {"ok": False, "error": "WIN32_KEYBOARD_SENDINPUT_FAILED"}
        return {"ok": True, "typed_length": len(text)}

    def _focus_window_sync(self, window_title: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "WIN32_UNSUPPORTED_PLATFORM"}
        needle = str(window_title or "").strip().lower()
        if not needle:
            return {"ok": False, "error": "WINDOW_TITLE_REQUIRED"}

        user32 = ctypes.windll.user32
        matches: list[tuple[int, str]] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = int(user32.GetWindowTextLengthW(hwnd))
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 2)
                user32.GetWindowTextW(hwnd, buf, len(buf))
                title = buf.value.strip()
                if title and needle in title.lower():
                    matches.append((int(hwnd), title))
            except Exception:
                pass
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not matches:
            return {"ok": False, "error": f"WINDOW_NOT_FOUND: nenhuma janela visível corresponde a '{window_title}'."}

        # Prefer exact match or shortest matching title (avoid matching browser tab mentioning app name if real window exists).
        matches.sort(key=lambda item: (0 if item[1].lower() == needle else 1, len(item[1])))
        hwnd, matched_title = matches[0]
        SW_RESTORE = 9
        SW_SHOW = 5
        try:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOW)
            user32.BringWindowToTop(hwnd)
            # Attach thread input briefly if Windows blocks SetForegroundWindow from background process.
            fg_hwnd = int(user32.GetForegroundWindow())
            cur_tid = int(ctypes.windll.kernel32.GetCurrentThreadId())
            fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
            try:
                ok = bool(user32.SetForegroundWindow(hwnd))
            finally:
                if attached:
                    user32.AttachThreadInput(fg_tid, cur_tid, False)
            if not ok:
                user32.SetActiveWindow(hwnd)
            return {"ok": True, "hwnd": hwnd, "window_title": matched_title}
        except Exception as exc:
            return {"ok": False, "error": f"WIN32_FOCUS_WINDOW_FAILED: {exc}"}

    def _send_hotkey_sync(self, keys_spec: Any) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "WIN32_UNSUPPORTED_PLATFORM"}
        hwnd, _, _ = self._foreground_window_info()
        if hwnd == 0:
            return {"ok": False, "error": "DESKTOP_INPUT_SURFACE_UNAVAILABLE"}

        if isinstance(keys_spec, list):
            parts = [str(k).strip().lower() for k in keys_spec if str(k).strip()]
        else:
            parts = [p.strip().lower() for p in str(keys_spec or "").replace("-", "+").split("+") if p.strip()]
        if not parts:
            return {"ok": False, "error": "EMPTY_HOTKEY"}

        vk_map: dict[str, int] = {
            "ctrl": 0x11,
            "control": 0x11,
            "alt": 0x12,
            "shift": 0x10,
            "win": 0x5B,
            "meta": 0x5B,
            "enter": 0x0D,
            "return": 0x0D,
            "tab": 0x09,
            "esc": 0x1B,
            "escape": 0x1B,
            "space": 0x20,
            "backspace": 0x08,
            "delete": 0x2E,
            "del": 0x2E,
            "up": 0x26,
            "down": 0x28,
            "left": 0x25,
            "right": 0x27,
            "home": 0x24,
            "end": 0x23,
            "pageup": 0x21,
            "pagedown": 0x22,
        }
        for i in range(1, 13):
            vk_map[f"f{i}"] = 0x6F + i

        vks: list[int] = []
        for token in parts:
            if token in vk_map:
                vks.append(vk_map[token])
            elif len(token) == 1 and token.isalnum():
                vks.append(ord(token.upper()))
            else:
                return {"ok": False, "error": f"UNKNOWN_HOTKEY_TOKEN: {token}"}

        KEYEVENTF_KEYUP = 0x0002

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

        events_list = [
            INPUT(type=1, union=_INPUT_UNION(ki=KEYBDINPUT(vk, 0, 0, 0, 0)))
            for vk in vks
        ] + [
            INPUT(type=1, union=_INPUT_UNION(ki=KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP, 0, 0)))
            for vk in reversed(vks)
        ]
        arr = (INPUT * len(events_list))(*events_list)
        sent = int(ctypes.windll.user32.SendInput(len(events_list), arr, ctypes.sizeof(INPUT)))
        if sent != len(events_list):
            return {"ok": False, "error": f"WIN32_HOTKEY_SENDINPUT_PARTIAL: sent={sent}/{len(events_list)}"}
        return {"ok": True, "keys": "+".join(parts)}

    def _send_scroll_sync(self, delta_y: int, *, x: int | None = None, y: int | None = None) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "WIN32_UNSUPPORTED_PLATFORM"}
        user32 = ctypes.windll.user32
        w, h = self._get_screen_size()
        hwnd, _, _ = self._foreground_window_info()
        if w <= 0 or h <= 0 or hwnd == 0:
            return {"ok": False, "error": "DESKTOP_INPUT_SURFACE_UNAVAILABLE"}
        if x is not None and y is not None and 0 <= x < w and 0 <= y < h:
            user32.SetCursorPos(int(x), int(y))

        MOUSEEVENTF_WHEEL = 0x0800
        # Standard wheel delta is 120 per notch; positive scrolls up, negative scrolls down.
        wheel_data = int(delta_y) if abs(int(delta_y)) >= 60 else int(delta_y) * 120
        if wheel_data == 0:
            wheel_data = -360

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

        ev = (INPUT * 1)(
            INPUT(type=0, union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, wheel_data & 0xFFFFFFFF, MOUSEEVENTF_WHEEL, 0, 0)))
        )
        sent = int(user32.SendInput(1, ev, ctypes.sizeof(INPUT)))
        if sent != 1:
            return {"ok": False, "error": "WIN32_SCROLL_SENDINPUT_FAILED"}
        return {"ok": True, "wheel_delta": wheel_data}

    async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        op = str(operation or "").strip().lower()
        if op in {"click", "double_click", "right_click"}:
            x = int(params.get("x") or 0)
            y = int(params.get("y") or 0)
            button = "right" if op == "right_click" else str(params.get("button") or "left")
            clicks = 2 if op == "double_click" else int(params.get("clicks") or 1)
            return await asyncio.to_thread(self._send_mouse_click_sync, x, y, button=button, clicks=clicks)
        if op == "type":
            text = str(params.get("text") or "")
            if not text:
                return {"ok": False, "error": "EMPTY_INPUT_TEXT"}
            return await asyncio.to_thread(self._send_unicode_text_sync, text)
        if op == "focus_window":
            title = str(params.get("window_title") or params.get("target") or params.get("text") or "").strip()
            return await asyncio.to_thread(self._focus_window_sync, title)
        if op == "hotkey":
            keys_spec = params.get("keys") or params.get("hotkey") or params.get("text") or ""
            return await asyncio.to_thread(self._send_hotkey_sync, keys_spec)
        if op == "scroll":
            delta_y = int(params.get("delta_y") or params.get("amount") or -360)
            x_val = int(params["x"]) if params.get("x") is not None else None
            y_val = int(params["y"]) if params.get("y") is not None else None
            return await asyncio.to_thread(self._send_scroll_sync, delta_y, x=x_val, y=y_val)
        return {"ok": False, "error": f"UNSUPPORTED_WIN32_OP: {op}"}


_UIA_INTERACTIVE_TYPES: frozenset[str] = frozenset(
    {
        "ControlType.Button",
        "ControlType.Edit",
        "ControlType.MenuItem",
        "ControlType.TabItem",
        "ControlType.ListItem",
        "ControlType.TreeItem",
        "ControlType.Hyperlink",
        "ControlType.CheckBox",
        "ControlType.RadioButton",
        "ControlType.ComboBox",
        "ControlType.SplitButton",
        "ControlType.Slider",
        "ControlType.DataItem",
        "ControlType.Document",
    }
)

_UIA_QUERY_STOPWORDS: frozenset[str] = frozenset(
    {
        # Portuguese stop-words & generic UI verbs/nouns
        "para", "com", "sem", "por", "uma", "uns", "umas", "dos", "das", "nos", "nas",
        "aos", "que", "qual", "quais", "este", "esta", "estes", "estas", "esse", "essa",
        "esses", "essas", "isto", "isso", "aquilo", "meu", "minha", "teu", "tua", "seu",
        "sua", "ele", "ela", "eles", "elas", "mas", "nem", "como", "mais", "menos",
        "muito", "muita", "ainda", "tambem", "também", "aqui", "ali", "agora", "depois",
        "antes", "onde", "quando", "porque", "favor", "podes", "pode", "podias",
        "poderias", "consegues", "quero", "preciso", "faz", "fazer", "vai", "clica",
        "clicar", "carrega", "carregar", "seleciona", "selecionar", "abre", "abrir",
        "ecra", "ecrã", "janela", "botao", "botão", "elemento", "alvo", "atual",
        "está", "estao", "estão", "sobre", "entre", "ate", "até", "pelo", "pela",
        "pelos", "pelas", "num", "numa", "deste", "desta", "desse", "dessa", "neste",
        "nesta", "nesse", "nessa", "porfavor", "usuario", "usuário", "utilizador",
        # English stop-words & generic UI verbs/nouns
        "the", "and", "for", "with", "from", "into", "onto", "that", "this", "these",
        "those", "your", "our", "their", "his", "her", "its", "are", "was", "were",
        "been", "being", "have", "has", "had", "can", "could", "would", "should", "will",
        "please", "pls", "just", "now", "then", "here", "there", "window", "screen",
        "button", "click", "double", "right", "press", "tap", "select", "open", "current",
        "active", "element", "target", "user",
    }
)

_UIA_ACTION_SYNONYMS: dict[str, tuple[str, ...]] = {
    "muta": ("mute", "silenciar"),
    "mutar": ("mute", "silenciar"),
    "desmuta": ("unmute", "mute", "silenciar"),
    "desmutar": ("unmute", "mute", "silenciar"),
    "silencia": ("silenciar", "mute"),
    "silenciar": ("mute",),
    "mute": ("silenciar",),
    "unmute": ("desmutar", "silenciar", "mute"),
    "pesquisa": ("search", "procurar"),
    "pesquisar": ("search", "procurar"),
    "search": ("pesquisar", "procurar"),
    "enviar": ("send", "submit"),
    "send": ("enviar",),
    "guardar": ("save", "salvar"),
    "salvar": ("save", "guardar"),
    "save": ("guardar", "salvar"),
    "fechar": ("close",),
    "close": ("fechar",),
    "definicoes": ("settings", "configuracoes"),
    "definições": ("settings", "configurações"),
    "settings": ("definições", "configurações"),
}


def _normalize_uia_query_terms(
    query_terms: Iterable[str] | None,
    *,
    max_terms: int = 16,
) -> list[str]:
    if not query_terms:
        return []
    out: list[str] = []
    seen: set[str] = set()
    cap = max(1, min(int(max_terms), 24))
    for raw in query_terms:
        term = str(raw or "").strip().lower()[:64]
        if len(term) < 2 or term in seen:
            continue
        seen.add(term)
        out.append(term)
        if len(out) >= cap:
            break
    return out


def extract_uia_query_terms(goal: str, *, max_terms: int = 10) -> list[str]:
    """Extract clean normalized lowercase UIA search terms from a PT/EN user goal."""
    raw_goal = str(goal or "").strip()
    if not raw_goal:
        return []
    # Strip injected UI context brackets such as "[Janela: JARVIS OS]" or "[Alvo selecionado #2]".
    cleaned = re.sub(
        r"\[(?:janela|alvo\s+selecionado)[^\]]*\]",
        " ",
        raw_goal,
        flags=re.IGNORECASE,
    )
    tokens = re.findall(r"[0-9A-Za-zÀ-ÿ_-]+", cleaned.lower())
    primary: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        tok = tok.strip("_-")
        if len(tok) < 3 or tok.isdigit():
            continue
        if tok in _UIA_QUERY_STOPWORDS:
            continue
        if tok not in seen:
            seen.add(tok)
            primary.append(tok)

    expanded = list(primary)
    for tok in primary:
        for alias in _UIA_ACTION_SYNONYMS.get(tok, ()):
            if alias not in seen:
                seen.add(alias)
                expanded.append(alias)

    return _normalize_uia_query_terms(expanded, max_terms=max_terms)


class WindowsUiaBackend:
    """Structured Windows UI Automation backend via .NET System.Windows.Automation."""

    surface = "windows_uia"

    def _run_ps_uia(self, script: str, extra_env: dict[str, str] | None = None, timeout: float = 6.0) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "UIA_WINDOWS_ONLY"}
        env = os.environ.copy()
        if extra_env:
            env.update(extra_env)
        try:
            from backend.process_utils import hidden_subprocess_kwargs

            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                **hidden_subprocess_kwargs(
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    env=env,
                ),
            )
        except Exception as exc:
            return {"ok": False, "error": f"UIA_SUBPROCESS_FAILED: {exc}"}
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip()}
        raw = (proc.stdout or "").strip()
        if not raw:
            return {"ok": False, "error": "UIA_EMPTY_OUTPUT"}
        try:
            return json.loads(raw)
        except Exception as exc:
            return {"ok": False, "error": f"UIA_INVALID_JSON: {exc}", "raw": raw[:300]}

    def _get_foreground_hwnd(self) -> int:
        if sys.platform != "win32":
            return 0
        try:
            return int(ctypes.windll.user32.GetForegroundWindow())
        except Exception:
            return 0

    def observe_sync(
        self,
        *,
        max_elements: int = 30,
        query_terms: list[str] | None = None,
    ) -> dict[str, Any]:
        # Strictly PowerShell 5.1 compatible (no PS 7+ `? :` ternary operators).
        norm_terms = _normalize_uia_query_terms(query_terms)
        script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
function SafeInt($v) {
  if ([double]::IsInfinity($v) -or [double]::IsNaN($v)) { return 0 }
  return [int][math]::Round($v)
}
$root = [System.Windows.Automation.AutomationElement]::RootElement
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$focused = $null
try { $focused = [System.Windows.Automation.AutomationElement]::FocusedElement } catch {}
$fgWin = $null
try {
  $hwndVal = [Int64]$env:JARVIS_UIA_HWND
  if ($hwndVal -gt 0) {
    $fgWin = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwndVal)
  }
} catch {}
if ($null -eq $fgWin -and $null -ne $focused) {
  try {
    $anc = $focused
    $hops = 0
    while ($null -ne $anc -and $hops -lt 24) {
      $parent = $walker.GetParent($anc)
      if ($null -eq $parent -or $parent -eq $root) {
        $fgWin = $anc
        break
      }
      $anc = $parent
      $hops++
    }
  } catch {}
}
$maxCount = [int]$env:JARVIS_UIA_MAX
if ($maxCount -le 0) { $maxCount = 30 }
$queryTerms = New-Object System.Collections.ArrayList
$rawTerms = [string]$env:JARVIS_UIA_QUERY_TERMS
if ($rawTerms -ne '') {
  try {
    $parsedTerms = $rawTerms | ConvertFrom-Json
    foreach ($qtRaw in @($parsedTerms)) {
      $qtNorm = ([string]$qtRaw).Trim().ToLowerInvariant()
      if ($qtNorm.Length -ge 2) { [void]$queryTerms.Add($qtNorm) }
    }
  } catch {
    foreach ($qtRaw in ($rawTerms -split '\|')) {
      $qtNorm = ([string]$qtRaw).Trim().ToLowerInvariant()
      if ($qtNorm.Length -ge 2) { [void]$queryTerms.Add($qtNorm) }
    }
  }
}
$hasQuery = ($queryTerms.Count -gt 0)
$maxVisited = 450
$maxBudgetMs = 2200
if ($hasQuery) {
  $maxVisited = 1200
  $maxBudgetMs = 2400
}
$matchedItems = New-Object System.Collections.ArrayList
$generalItems = New-Object System.Collections.ArrayList
$seenKeys = New-Object 'System.Collections.Generic.HashSet[string]'
$interactiveTypes = @(
  'ControlType.Button','ControlType.Edit','ControlType.MenuItem','ControlType.TabItem',
  'ControlType.ListItem','ControlType.TreeItem','ControlType.Hyperlink','ControlType.CheckBox',
  'ControlType.RadioButton','ControlType.ComboBox','ControlType.SplitButton','ControlType.Slider',
  'ControlType.DataItem','ControlType.Document'
)
$matchableTypes = @(
  'ControlType.Button','ControlType.Edit','ControlType.MenuItem','ControlType.TabItem',
  'ControlType.ListItem','ControlType.TreeItem','ControlType.Hyperlink','ControlType.CheckBox',
  'ControlType.RadioButton','ControlType.ComboBox','ControlType.SplitButton','ControlType.Slider',
  'ControlType.DataItem','ControlType.Document','ControlType.Text','ControlType.Group',
  'ControlType.Custom','ControlType.Image'
)
$matchCap = $maxCount * 2
$budgetSw = [System.Diagnostics.Stopwatch]::StartNew()
if ($null -ne $fgWin) {
  $queue = New-Object 'System.Collections.Generic.Queue[System.Windows.Automation.AutomationElement]'
  $queue.Enqueue($fgWin)
  $visited = 0
  while ($queue.Count -gt 0 -and $visited -lt $maxVisited -and $budgetSw.ElapsedMilliseconds -lt $maxBudgetMs) {
    if (-not $hasQuery -and $generalItems.Count -ge $maxCount) { break }
    if ($hasQuery -and $matchedItems.Count -ge $matchCap -and $generalItems.Count -ge $maxCount) { break }
    $cur = $queue.Dequeue()
    try {
      $child = $walker.GetFirstChild($cur)
      while ($null -ne $child -and $visited -lt $maxVisited -and $budgetSw.ElapsedMilliseconds -lt $maxBudgetMs) {
        if (-not $hasQuery -and $generalItems.Count -ge $maxCount) { break }
        if ($hasQuery -and $matchedItems.Count -ge $matchCap -and $generalItems.Count -ge $maxCount) { break }
        $visited++
        try {
          $ct = [string]$child.Current.ControlType.ProgrammaticName
          $name = ([string]$child.Current.Name).Trim()
          $aid = ([string]$child.Current.AutomationId).Trim()
          $off = $false
          try { $off = [bool]$child.Current.IsOffscreen } catch {}
          $rect = $child.Current.BoundingRectangle
          $x = SafeInt $rect.X
          $y = SafeInt $rect.Y
          $w = SafeInt $rect.Width
          $h = SafeInt $rect.Height
          if (-not $off -and $w -gt 4 -and $h -gt 4 -and ($name -ne '' -or $aid -ne '')) {
            $isInteractive = ($interactiveTypes -contains $ct)
            $matchScore = 0
            if ($hasQuery -and ($matchableTypes -contains $ct)) {
              $nameLower = $name.ToLowerInvariant()
              $aidLower = $aid.ToLowerInvariant()
              foreach ($qt in $queryTerms) {
                if (($nameLower -ne '' -and $nameLower.Contains($qt)) -or ($aidLower -ne '' -and $aidLower.Contains($qt))) {
                  $matchScore += 10
                }
              }
              if ($matchScore -gt 0 -and $isInteractive) {
                $matchScore += 3
              }
            }
            if ($matchScore -gt 0 -and $matchedItems.Count -lt $matchCap) {
              $dedup = "$ct|$name|$aid|$x|$y"
              if ($seenKeys.Add($dedup)) {
                [void]$matchedItems.Add([pscustomobject]@{
                  name = $name
                  automation_id = $aid
                  control_type = $ct
                  matched_query = $true
                  match_score = $matchScore
                  bounds = @{ x = $x; y = $y; width = $w; height = $h }
                })
              }
            } elseif ($isInteractive -and $generalItems.Count -lt $maxCount) {
              $dedup = "$ct|$name|$aid|$x|$y"
              if ($seenKeys.Add($dedup)) {
                [void]$generalItems.Add([pscustomobject]@{
                  name = $name
                  automation_id = $aid
                  control_type = $ct
                  bounds = @{ x = $x; y = $y; width = $w; height = $h }
                })
              }
            }
          }
          if (-not $off) { $queue.Enqueue($child) }
        } catch {}
        try { $child = $walker.GetNextSibling($child) } catch { $child = $null }
      }
    } catch {}
  }
}
$items = New-Object System.Collections.ArrayList
if ($matchedItems.Count -gt 0) {
  $sortedMatches = @($matchedItems | Sort-Object -Property @{ Expression = { $_.match_score }; Descending = $true })
  foreach ($m in $sortedMatches) {
    if ($items.Count -ge $maxCount) { break }
    [void]$items.Add([pscustomobject]@{
      name = $m.name
      automation_id = $m.automation_id
      control_type = $m.control_type
      matched_query = $true
      bounds = $m.bounds
    })
  }
}
foreach ($g in $generalItems) {
  if ($items.Count -ge $maxCount) { break }
  [void]$items.Add($g)
}
if ($items.Count -eq 0 -and $null -ne $root) {
  $cond = [System.Windows.Automation.Condition]::TrueCondition
  $coll = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
  for ($i = 0; $i -lt $coll.Count -and $items.Count -lt $maxCount; $i++) {
    $el = $coll.Item($i)
    try {
      $rect = $el.Current.BoundingRectangle
      $nm = ([string]$el.Current.Name).Trim()
      $aid = ([string]$el.Current.AutomationId).Trim()
      if ($nm -ne '' -or $aid -ne '') {
        [void]$items.Add([pscustomobject]@{
          name = $nm
          automation_id = $aid
          control_type = [string]$el.Current.ControlType.ProgrammaticName
          bounds = @{
            x = (SafeInt $rect.X)
            y = (SafeInt $rect.Y)
            width = (SafeInt $rect.Width)
            height = (SafeInt $rect.Height)
          }
        })
      }
    } catch {}
  }
}
$winName = ''
if ($null -ne $fgWin) { try { $winName = ([string]$fgWin.Current.Name).Trim() } catch {} }
$fg = $null
if ($null -ne $focused) {
  try {
    $fRect = $focused.Current.BoundingRectangle
    $fg = @{
      name = ([string]$focused.Current.Name).Trim()
      automation_id = ([string]$focused.Current.AutomationId).Trim()
      control_type = [string]$focused.Current.ControlType.ProgrammaticName
      bounds = @{
        x = (SafeInt $fRect.X)
        y = (SafeInt $fRect.Y)
        width = (SafeInt $fRect.Width)
        height = (SafeInt $fRect.Height)
      }
    }
  } catch {}
}
[pscustomobject]@{
  ok = (($null -ne $focused) -or ($null -ne $fgWin))
  window_name = $winName
  focused_element = $fg
  ui_elements = @($items)
} | ConvertTo-Json -Depth 5 -Compress
"""
        hwnd = self._get_foreground_hwnd()
        extra_env = {
            "JARVIS_UIA_MAX": str(max_elements),
            "JARVIS_UIA_HWND": str(hwnd),
            "JARVIS_UIA_QUERY_TERMS": json.dumps(norm_terms, ensure_ascii=False) if norm_terms else "",
        }
        res = self._run_ps_uia(script, extra_env)
        has_tree = bool(res.get("ok"))
        raw_elements = res.get("ui_elements")
        if isinstance(raw_elements, dict):
            elements = [raw_elements]
        elif isinstance(raw_elements, list):
            elements = list(raw_elements)
        else:
            elements = []
        if norm_terms and elements:
            def _match_score(el: Any) -> int:
                if not isinstance(el, dict):
                    return 0
                nm = str(el.get("name") or "").lower()
                aid = str(el.get("automation_id") or "").lower()
                ct = str(el.get("control_type") or "")
                hits = sum(
                    1 for qt in norm_terms if (nm and qt in nm) or (aid and qt in aid)
                )
                if hits <= 0:
                    return 0
                return hits * 10 + (3 if ct in _UIA_INTERACTIVE_TYPES else 0)

            elements = sorted(elements, key=_match_score, reverse=True)[:max_elements]
        focused = res.get("focused_element") if isinstance(res.get("focused_element"), dict) else None
        win_title = str(res.get("window_name") or (focused or {}).get("name") or "")
        return {
            "surface": self.surface,
            "capture_method": "windows_uia_tree" if has_tree else "windows_uia_unavailable",
            "capture_available": has_tree,
            "input_available": has_tree,
            "active_window_title": win_title,
            "focused_element": focused,
            "ui_elements": elements,
            "query_terms": norm_terms,
            "unavailable_reason": None if has_tree else str(res.get("error") or "UIA_FOCUSED_ELEMENT_UNAVAILABLE"),
        }

    async def observe(
        self,
        *,
        max_elements: int = 30,
        query_terms: list[str] | None = None,
    ) -> dict[str, Any]:
        if query_terms:
            return await asyncio.to_thread(
                self.observe_sync,
                max_elements=max_elements,
                query_terms=query_terms,
            )
        if max_elements != 30:
            return await asyncio.to_thread(self.observe_sync, max_elements=max_elements)
        return await asyncio.to_thread(self.observe_sync)

    def invoke_or_set_value_sync(self, *, automation_id: str = "", control_name: str = "", text: str | None = None) -> dict[str, Any]:
        if not automation_id and not control_name:
            return {"ok": False, "error": "UIA_TARGET_REQUIRED"}
        script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$aid = [string]$env:JARVIS_UIA_ID
$cname = [string]$env:JARVIS_UIA_NAME
$val = $env:JARVIS_UIA_VALUE
if ($aid) {
  $cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, $aid)
} else {
  $cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, $cname)
}
$target = $null
try {
  $hwndVal = [Int64]$env:JARVIS_UIA_HWND
  if ($hwndVal -gt 0) {
    $fgWin = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwndVal)
    if ($null -ne $fgWin) {
      $target = $fgWin.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
    }
  }
} catch {}
if ($null -eq $target) {
  $target = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
}
if ($null -eq $target) {
  @{ ok = $false; error = "UIA_CONTROL_NOT_FOUND" } | ConvertTo-Json -Compress
  exit 0
}
$invoked = $false
if ($null -ne $val -and $val -ne "") {
  $vp = $null
  if ($target.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
    $vp.SetValue($val)
    $invoked = $true
  }
} else {
  $ip = $null
  if ($target.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
    $ip.Invoke()
    $invoked = $true
  }
}
@{
  ok = $invoked
  error = $(if ($invoked) { $null } else { "UIA_PATTERN_UNSUPPORTED" })
  name = [string]$target.Current.Name
  automation_id = [string]$target.Current.AutomationId
} | ConvertTo-Json -Compress
"""
        return self._run_ps_uia(
            script,
            {
                "JARVIS_UIA_ID": automation_id,
                "JARVIS_UIA_NAME": control_name,
                "JARVIS_UIA_VALUE": "" if text is None else str(text),
                "JARVIS_UIA_HWND": str(self._get_foreground_hwnd()),
            },
        )

    async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        op = str(operation or "").strip().lower()
        if op not in {"invoke_control", "type", "click"}:
            return {"ok": False, "error": f"UNSUPPORTED_UIA_OP: {op}"}
        aid = str(params.get("automation_id") or "").strip()
        cname = str(params.get("control_name") or params.get("target") or "").strip()
        txt = str(params.get("text")) if op == "type" and params.get("text") is not None else None
        return await asyncio.to_thread(
            self.invoke_or_set_value_sync,
            automation_id=aid,
            control_name=cname,
            text=txt,
        )


class PlaywrightDomBackend:
    """Real Playwright browser DOM + screenshot perception and interaction backend."""

    surface = "browser_dom"

    def __init__(self, *, headless: bool = True) -> None:
        self.headless = headless
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._lock = asyncio.Lock()

    @property
    def has_active_page(self) -> bool:
        return self._page is not None and not self._page.is_closed()

    @staticmethod
    def is_backend_available() -> bool:
        import importlib.util

        try:
            return (
                importlib.util.find_spec("playwright") is not None
                and importlib.util.find_spec("playwright.async_api") is not None
            )
        except Exception:
            return False

    async def capabilities(self) -> BackendCapabilities:
        available = self.is_backend_available()
        return BackendCapabilities(
            surface=self.surface,
            capture_available=available and self.has_active_page,
            input_available=available and self.has_active_page,
            structural_tree_available=available,
            unavailable_reason=None if available else "BROWSER_BACKEND_UNAVAILABLE",
        )

    async def ensure_page(self, url: str | None = None) -> Any:
        if not self.is_backend_available():
            raise RuntimeError(
                "BROWSER_BACKEND_UNAVAILABLE: Playwright não incluído neste runtime empacotado; use fallback explícito `windows_uia` ou `desktop_win32`."
            )
        async with self._lock:
            if self._playwright is None:
                from playwright.async_api import async_playwright

                self._playwright = await async_playwright().start()
            if self._browser is None:
                self._browser = await self._playwright.chromium.launch(headless=self.headless)
            if self._context is None:
                self._context = await self._browser.new_context(viewport={"width": 1280, "height": 720})
            if self._page is None or self._page.is_closed():
                self._page = await self._context.new_page()
            if url:
                parsed = urlparse(url)
                if parsed.scheme.lower() not in {"http", "https", "file", "about"}:
                    raise ValueError(f"Esquema de URL não permitido: {url}")
                await self._page.goto(url, wait_until="domcontentloaded", timeout=15_000)
            return self._page

    async def observe(self, *, url: str | None = None, auto_start: bool = False) -> dict[str, Any]:
        if not self.is_backend_available():
            return {
                "surface": self.surface,
                "capture_method": "playwright_dom",
                "capture_available": False,
                "input_available": False,
                "unavailable_reason": "BROWSER_BACKEND_UNAVAILABLE",
                "fallback_surfaces": ["windows_uia", "desktop_win32"],
            }
        if not self.has_active_page and not url and not auto_start:
            return {
                "surface": self.surface,
                "capture_method": "playwright_dom",
                "capture_available": False,
                "input_available": False,
                "unavailable_reason": "BROWSER_SESSION_NOT_OPEN",
            }
        try:
            page = await self.ensure_page(url)
            png_bytes = await page.screenshot(type="png")
            frame_sha256, frame_dhash, width, height = compute_frame_hashes(png_bytes)
            title = await page.title()
            current_url = page.url
            dom_snapshot = await page.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll('a,button,input,textarea,select,[role="button"],[role="textbox"]'));
                    const visible = [];
                    for (const el of els.slice(0, 40)) {
                        const r = el.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) continue;
                        const idSel = el.id ? '#' + el.id : '';
                        visible.push({
                            tag: el.tagName.toLowerCase(),
                            id: el.id || '',
                            name: el.getAttribute('name') || el.getAttribute('aria-label') || '',
                            text: (el.innerText || el.value || '').trim().slice(0, 100),
                            selector: idSel || (el.getAttribute('name') ? `${el.tagName.toLowerCase()}[name="${el.getAttribute('name')}"]` : el.tagName.toLowerCase()),
                            bounds: { x: Math.round(r.x), y: Math.round(r.y), width: Math.round(r.width), height: Math.round(r.height) },
                        });
                    }
                    const bodyText = (document.body && document.body.innerText ? document.body.innerText : '').trim().slice(0, 800);
                    return { elements: visible, bodyText };
                }"""
            )
            return {
                "surface": self.surface,
                "capture_method": "playwright_dom_and_screenshot",
                "capture_available": True,
                "input_available": True,
                "active_window_title": title,
                "browser_title": title,
                "browser_url": current_url,
                "dom_elements": list((dom_snapshot or {}).get("elements") or []),
                "dom_text_excerpt": str((dom_snapshot or {}).get("bodyText") or ""),
                "screen_size": {"width": width, "height": height},
                "image_bytes": png_bytes,
                "frame_sha256": frame_sha256,
                "frame_dhash": frame_dhash,
                "unavailable_reason": None,
            }
        except Exception as exc:
            return {
                "surface": self.surface,
                "capture_method": "playwright_dom",
                "capture_available": False,
                "input_available": False,
                "unavailable_reason": f"BROWSER_OBSERVE_FAILED: {exc}",
            }

    async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.is_backend_available():
            return {
                "ok": False,
                "error": "BROWSER_BACKEND_UNAVAILABLE",
                "fallback_surfaces": ["windows_uia", "desktop_win32"],
            }
        op = str(operation or "").strip().lower()
        target_url = str(params.get("url") or "").strip() or None
        page = await self.ensure_page(target_url if op == "navigate" else None)

        if op == "navigate":
            if not target_url:
                return {"ok": False, "error": "URL_REQUIRED"}
            return {"ok": True, "url": page.url, "title": await page.title()}

        if op in {"click", "double_click"}:
            selector = str(params.get("selector") or params.get("target") or "").strip()
            if selector:
                loc = page.locator(selector).first
                if op == "double_click":
                    await loc.dblclick(timeout=5_000)
                else:
                    await loc.click(timeout=5_000)
                return {"ok": True, "selector": selector, "url": page.url}
            if params.get("x") is not None and params.get("y") is not None:
                x, y = float(params["x"]), float(params["y"])
                if op == "double_click":
                    await page.mouse.dblclick(x, y)
                else:
                    await page.mouse.click(x, y)
                return {"ok": True, "x": x, "y": y, "url": page.url}
            return {"ok": False, "error": "SELECTOR_OR_COORDINATES_REQUIRED"}

        if op == "type":
            selector = str(params.get("selector") or params.get("target") or "").strip()
            text = str(params.get("text") or "")
            if not selector or not text:
                return {"ok": False, "error": "SELECTOR_AND_TEXT_REQUIRED"}
            loc = page.locator(selector).first
            await loc.fill(text, timeout=5_000)
            return {"ok": True, "selector": selector, "typed_length": len(text)}

        if op == "hotkey":
            raw_keys = str(params.get("keys") or params.get("hotkey") or params.get("text") or "").strip()
            if not raw_keys:
                return {"ok": False, "error": "KEY_REQUIRED"}
            pw_key = "+".join(p.strip().capitalize() for p in raw_keys.split("+") if p.strip())
            await page.keyboard.press(pw_key)
            return {"ok": True, "hotkey": pw_key}

        if op == "scroll":
            dy = int(params.get("delta_y") or 300)
            dx = int(params.get("delta_x") or 0)
            await page.mouse.wheel(dx, dy)
            return {"ok": True, "delta_x": dx, "delta_y": dy}

        return {"ok": False, "error": f"UNSUPPORTED_BROWSER_OP: {op}"}

    async def close(self) -> None:
        async with self._lock:
            for obj, method in (
                (self._page, "close"),
                (self._context, "close"),
                (self._browser, "close"),
                (self._playwright, "stop"),
            ):
                if obj is not None:
                    try:
                        await getattr(obj, method)()
                    except Exception:
                        pass
            self._page = None
            self._context = None
            self._browser = None
            self._playwright = None


_CDP_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

_CDP_DOM_SNAPSHOT_JS = r"""(() => {
    const selectors = 'a,button,input,textarea,select,[role="button"],[role="textbox"],[role="link"],[role="menuitem"],[role="tab"],[contenteditable="true"]';
    const els = Array.from(document.querySelectorAll(selectors));
    const visible = [];
    for (const el of els) {
        if (visible.length >= 40) break;
        const r = el.getBoundingClientRect();
        if (!r || r.width <= 0 || r.height <= 0) continue;
        const idSel = el.id ? '#' + el.id : '';
        const nameAttr = el.getAttribute('name') || el.getAttribute('aria-label') || '';
        visible.push({
            tag: (el.tagName || '').toLowerCase(),
            id: el.id || '',
            name: nameAttr,
            text: (el.innerText || el.value || '').trim().slice(0, 100),
            selector: idSel || (el.getAttribute('name') ? `${(el.tagName || '').toLowerCase()}[name="${el.getAttribute('name')}"]` : (el.tagName || '').toLowerCase()),
            bounds: {
                x: Math.round(r.x),
                y: Math.round(r.y),
                width: Math.round(r.width),
                height: Math.round(r.height),
            },
        });
    }
    const bodyText = (document.body && document.body.innerText ? document.body.innerText : '').trim().slice(0, 800);
    return {
        url: window.location ? String(window.location.href || '') : '',
        title: String(document.title || ''),
        elements: visible,
        bodyText,
    };
})()"""


def validate_cdp_loopback_url(
    raw_url: str,
    *,
    allowed_schemes: tuple[str, ...] = ("http", "https"),
) -> str:
    """Strictly enforce loopback-only CDP endpoints (127.0.0.1, localhost, ::1)."""
    cleaned = str(raw_url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("CDP_NON_LOOPBACK_BLOCKED: endpoint CDP vazio.")
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in allowed_schemes:
        raise ValueError(
            f"CDP_NON_LOOPBACK_BLOCKED: esquema não permitido para CDP (`{scheme or raw_url}`)."
        )
    if parsed.username or parsed.password:
        raise ValueError(
            "CDP_NON_LOOPBACK_BLOCKED: credenciais embutidas no endpoint CDP não são permitidas."
        )
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"CDP_NON_LOOPBACK_BLOCKED: porta inválida no endpoint CDP ({exc}).") from exc
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host not in _CDP_LOOPBACK_HOSTS:
        raise ValueError(
            f"CDP_NON_LOOPBACK_BLOCKED: host `{parsed.hostname or ''}` rejeitado; apenas 127.0.0.1, localhost ou ::1."
        )
    return cleaned


class CdpBrowserBackend:
    """Lightweight loopback-only Chrome DevTools Protocol browser backend (stdlib + bundled websockets)."""

    surface = "browser_dom"
    capture_method = "cdp_loopback_dom"

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        base_url: str | None = None,
        probe_timeout_seconds: float = 0.35,
        command_timeout_seconds: float = 8.0,
        ws_connect: Callable[..., Any] | None = None,
    ) -> None:
        chosen = endpoint if endpoint is not None else base_url
        self._explicit_endpoint: str | None = str(chosen).strip() if chosen is not None else None
        self._probe_timeout = max(0.05, min(float(probe_timeout_seconds), 2.0))
        self._command_timeout = max(1.0, min(float(command_timeout_seconds), 30.0))
        self._ws_connect = ws_connect
        self._has_active_page = False
        self._msg_id = 0
        self._lock = asyncio.Lock()

    @property
    def base_url(self) -> str:
        if self._explicit_endpoint is not None:
            return self._explicit_endpoint
        return os.getenv("JARVIS_CDP_URL", "http://127.0.0.1:9222")

    @property
    def has_active_page(self) -> bool:
        return self._has_active_page

    @staticmethod
    def validate_loopback_endpoint(
        raw_url: str,
        *,
        allowed_schemes: tuple[str, ...] = ("http", "https"),
    ) -> str:
        return validate_cdp_loopback_url(raw_url, allowed_schemes=allowed_schemes)

    def _http_get_json_sync(self, path: str, *, timeout: float) -> Any:
        base = self.validate_loopback_endpoint(self.base_url, allowed_schemes=("http", "https"))
        target_url = f"{base}{path}"
        req = urllib.request.Request(target_url, headers={"Accept": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None and hasattr(resp, "getcode"):
                status = resp.getcode()
            if status is not None and int(status) != 200:
                raise RuntimeError(f"CDP_HTTP_STATUS_{status}")
            raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)

    def is_backend_available(self) -> bool:
        try:
            self.validate_loopback_endpoint(self.base_url, allowed_schemes=("http", "https"))
        except ValueError:
            return False
        if self._ws_connect is None:
            try:
                if importlib.util.find_spec("websockets") is None:
                    return False
            except Exception:
                return False
        try:
            payload = self._http_get_json_sync("/json/version", timeout=self._probe_timeout)
            return isinstance(payload, dict) and bool(payload)
        except Exception:
            return False

    async def capabilities(self) -> BackendCapabilities:
        try:
            self.validate_loopback_endpoint(self.base_url, allowed_schemes=("http", "https"))
        except ValueError:
            return BackendCapabilities(
                surface=self.surface,
                capture_available=False,
                input_available=False,
                structural_tree_available=False,
                unavailable_reason="CDP_NON_LOOPBACK_BLOCKED",
            )
        available = await asyncio.to_thread(self.is_backend_available)
        return BackendCapabilities(
            surface=self.surface,
            capture_available=available,
            input_available=available,
            structural_tree_available=available,
            unavailable_reason=None if available else "BROWSER_BACKEND_UNAVAILABLE",
        )

    def _resolve_page_ws_url_sync(self) -> tuple[str, dict[str, Any]]:
        targets = self._http_get_json_sync("/json/list", timeout=min(2.0, self._command_timeout))
        if not isinstance(targets, list):
            raise RuntimeError("CDP_INVALID_TARGET_LIST")
        pages = [
            t
            for t in targets
            if isinstance(t, dict)
            and str(t.get("type") or "").strip().lower() == "page"
            and str(t.get("webSocketDebuggerUrl") or "").strip()
        ]
        if not pages:
            raise RuntimeError("CDP_PAGE_NOT_FOUND")
        chosen = next(
            (
                p
                for p in pages
                if not str(p.get("url") or "").startswith(
                    ("devtools://", "chrome-extension://", "extension://")
                )
            ),
            pages[0],
        )
        ws_url = self.validate_loopback_endpoint(
            str(chosen.get("webSocketDebuggerUrl") or ""),
            allowed_schemes=("ws", "wss"),
        )
        return ws_url, chosen

    def _open_ws(self, ws_url: str) -> Any:
        validated = self.validate_loopback_endpoint(ws_url, allowed_schemes=("ws", "wss"))
        if self._ws_connect is not None:
            return self._ws_connect(validated)
        import websockets

        return websockets.connect(
            validated,
            open_timeout=min(2.0, self._command_timeout),
            close_timeout=1.0,
            max_size=16 * 1024 * 1024,
            proxy=None,
        )

    async def _cdp_send(
        self,
        ws: Any,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._msg_id += 1
        req_id = self._msg_id
        await ws.send(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + self._command_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"CDP_TIMEOUT: {method}")
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="replace")
            data = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(data, dict):
                continue
            if data.get("id") == req_id:
                if data.get("error"):
                    err = data["error"]
                    msg = err.get("message") if isinstance(err, dict) else str(err)
                    raise RuntimeError(f"CDP_ERROR ({method}): {msg}")
                res = data.get("result")
                return dict(res) if isinstance(res, dict) else {}

    @staticmethod
    def _validate_http_navigation_url(raw_url: str) -> str:
        clean_url = str(raw_url or "").strip()
        if not clean_url:
            raise ValueError("URL_REQUIRED")
        parsed = urlparse(clean_url)
        if (parsed.scheme or "").lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError(
                f"CDP_INVALID_URL_SCHEME: apenas esquemas http/https são permitidos (`{clean_url}`)."
            )
        return clean_url

    async def observe(
        self,
        *,
        url: str | None = None,
        auto_start: bool = False,
    ) -> dict[str, Any]:
        _ = auto_start
        try:
            self.validate_loopback_endpoint(self.base_url, allowed_schemes=("http", "https"))
        except ValueError:
            return {
                "surface": self.surface,
                "capture_method": self.capture_method,
                "capture_available": False,
                "input_available": False,
                "unavailable_reason": "CDP_NON_LOOPBACK_BLOCKED",
            }

        target_nav_url: str | None = None
        if url:
            try:
                target_nav_url = self._validate_http_navigation_url(url)
            except ValueError as exc:
                return {
                    "surface": self.surface,
                    "capture_method": self.capture_method,
                    "capture_available": False,
                    "input_available": False,
                    "unavailable_reason": str(exc),
                }

        async with self._lock:
            try:
                ws_url, page_meta = await asyncio.to_thread(self._resolve_page_ws_url_sync)
            except ValueError as exc:
                self._has_active_page = False
                reason = (
                    "CDP_NON_LOOPBACK_BLOCKED"
                    if "CDP_NON_LOOPBACK_BLOCKED" in str(exc)
                    else str(exc)
                )
                return {
                    "surface": self.surface,
                    "capture_method": self.capture_method,
                    "capture_available": False,
                    "input_available": False,
                    "unavailable_reason": reason,
                }
            except Exception as exc:
                self._has_active_page = False
                return {
                    "surface": self.surface,
                    "capture_method": self.capture_method,
                    "capture_available": False,
                    "input_available": False,
                    "unavailable_reason": f"CDP_OBSERVE_UNAVAILABLE: {exc}",
                    "fallback_surfaces": ["windows_uia", "desktop_win32"],
                }

            try:
                async with self._open_ws(ws_url) as ws:
                    if target_nav_url:
                        nav_res = await self._cdp_send(ws, "Page.navigate", {"url": target_nav_url})
                        if nav_res.get("errorText"):
                            raise RuntimeError(f"CDP_NAVIGATE_FAILED: {nav_res['errorText']}")
                        await asyncio.sleep(0.05)

                    shot_res = await self._cdp_send(ws, "Page.captureScreenshot", {"format": "png"})
                    b64_png = str(shot_res.get("data") or "")
                    png_bytes = base64.b64decode(b64_png) if b64_png else b""

                    eval_res = await self._cdp_send(
                        ws,
                        "Runtime.evaluate",
                        {"expression": _CDP_DOM_SNAPSHOT_JS, "returnByValue": True},
                    )
                    val = (eval_res.get("result") or {}).get("value") if isinstance(eval_res.get("result"), dict) else {}
                    dom_snapshot = val if isinstance(val, dict) else {}
            except ValueError as exc:
                self._has_active_page = False
                reason = (
                    "CDP_NON_LOOPBACK_BLOCKED"
                    if "CDP_NON_LOOPBACK_BLOCKED" in str(exc)
                    else str(exc)
                )
                return {
                    "surface": self.surface,
                    "capture_method": self.capture_method,
                    "capture_available": False,
                    "input_available": False,
                    "unavailable_reason": reason,
                }
            except Exception as exc:
                self._has_active_page = False
                return {
                    "surface": self.surface,
                    "capture_method": self.capture_method,
                    "capture_available": False,
                    "input_available": False,
                    "unavailable_reason": f"CDP_OBSERVE_FAILED: {exc}",
                }

            frame_sha256, frame_dhash, width, height = compute_frame_hashes(png_bytes)
            preview_url = encode_bounded_preview_data_url(png_bytes) if png_bytes else None
            title = str(dom_snapshot.get("title") or page_meta.get("title") or "")
            current_url = str(dom_snapshot.get("url") or page_meta.get("url") or target_nav_url or "")
            raw_els = dom_snapshot.get("elements")
            dom_elements = list(raw_els[:40]) if isinstance(raw_els, list) else []
            body_text = str(dom_snapshot.get("bodyText") or "")[:800]
            cap_ok = bool(png_bytes)
            self._has_active_page = cap_ok or bool(current_url)

            return {
                "surface": self.surface,
                "capture_method": self.capture_method,
                "capture_available": cap_ok,
                "input_available": cap_ok,
                "active_window_title": title,
                "browser_title": title,
                "browser_url": current_url,
                "dom_elements": dom_elements,
                "dom_text_excerpt": body_text,
                "screen_size": {"width": width, "height": height},
                "image_bytes": png_bytes,
                "frame_sha256": frame_sha256,
                "frame_dhash": frame_dhash,
                "screenshot_data_url": preview_url,
                "unavailable_reason": None if cap_ok else "CDP_SCREENSHOT_EMPTY",
            }

    async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            self.validate_loopback_endpoint(self.base_url, allowed_schemes=("http", "https"))
        except ValueError:
            return {"ok": False, "error": "CDP_NON_LOOPBACK_BLOCKED"}

        op = str(operation or "").strip().lower()
        if op not in {"navigate", "click", "double_click", "right_click", "type", "scroll"}:
            return {"ok": False, "error": f"UNSUPPORTED_CDP_OP: {op}"}

        target_nav_url: str | None = None
        if op == "navigate":
            try:
                target_nav_url = self._validate_http_navigation_url(str(params.get("url") or ""))
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

        if op == "type":
            text_val = str(params.get("text") or "")
            if not text_val:
                return {"ok": False, "error": "EMPTY_INPUT_TEXT"}

        async with self._lock:
            try:
                ws_url, _ = await asyncio.to_thread(self._resolve_page_ws_url_sync)
            except ValueError as exc:
                err = (
                    "CDP_NON_LOOPBACK_BLOCKED"
                    if "CDP_NON_LOOPBACK_BLOCKED" in str(exc)
                    else str(exc)
                )
                return {"ok": False, "error": err}
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"CDP_CONNECT_FAILED: {exc}",
                    "fallback_surfaces": ["windows_uia", "desktop_win32"],
                }

            try:
                async with self._open_ws(ws_url) as ws:
                    if op == "navigate" and target_nav_url is not None:
                        res = await self._cdp_send(ws, "Page.navigate", {"url": target_nav_url})
                        if res.get("errorText"):
                            return {"ok": False, "error": f"CDP_NAVIGATE_FAILED: {res['errorText']}"}
                        self._has_active_page = True
                        return {
                            "ok": True,
                            "url": target_nav_url,
                            "frame_id": res.get("frameId"),
                            "capture_method": self.capture_method,
                        }

                    if op in {"click", "double_click", "right_click"}:
                        x_val = params.get("x")
                        y_val = params.get("y")
                        selector = str(params.get("selector") or params.get("target") or "").strip()
                        if x_val is None or y_val is None:
                            if not selector:
                                return {"ok": False, "error": "SELECTOR_OR_COORDINATES_REQUIRED"}
                            expr = (
                                f"(() => {{ const el = document.querySelector({json.dumps(selector)}); "
                                "if (!el) return null; const r = el.getBoundingClientRect(); "
                                "return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()"
                            )
                            eval_res = await self._cdp_send(
                                ws,
                                "Runtime.evaluate",
                                {"expression": expr, "returnByValue": True},
                            )
                            coords = (
                                (eval_res.get("result") or {}).get("value")
                                if isinstance(eval_res.get("result"), dict)
                                else None
                            )
                            if not isinstance(coords, dict) or coords.get("x") is None or coords.get("y") is None:
                                return {"ok": False, "error": f"CDP_SELECTOR_NOT_FOUND: {selector}"}
                            x_f, y_f = float(coords["x"]), float(coords["y"])
                        else:
                            x_f, y_f = float(x_val), float(y_val)

                        button = "right" if op == "right_click" else str(params.get("button") or "left")
                        clicks = 2 if op == "double_click" else 1
                        await self._cdp_send(
                            ws,
                            "Input.dispatchMouseEvent",
                            {"type": "mouseMoved", "x": x_f, "y": y_f, "button": "none", "clickCount": 0},
                        )
                        for click_num in range(1, clicks + 1):
                            await self._cdp_send(
                                ws,
                                "Input.dispatchMouseEvent",
                                {
                                    "type": "mousePressed",
                                    "x": x_f,
                                    "y": y_f,
                                    "button": button,
                                    "clickCount": click_num,
                                },
                            )
                            await self._cdp_send(
                                ws,
                                "Input.dispatchMouseEvent",
                                {
                                    "type": "mouseReleased",
                                    "x": x_f,
                                    "y": y_f,
                                    "button": button,
                                    "clickCount": click_num,
                                },
                            )
                        return {
                            "ok": True,
                            "x": x_f,
                            "y": y_f,
                            "button": button,
                            "clicks": clicks,
                            "capture_method": self.capture_method,
                        }

                    if op == "type":
                        text_val = str(params.get("text") or "")
                        selector = str(params.get("selector") or params.get("target") or "").strip()
                        if selector:
                            focus_expr = (
                                f"(() => {{ const el = document.querySelector({json.dumps(selector)}); "
                                "if (!el) return false; el.focus(); return true; })()"
                            )
                            await self._cdp_send(
                                ws,
                                "Runtime.evaluate",
                                {"expression": focus_expr, "returnByValue": True},
                            )
                        elif params.get("x") is not None and params.get("y") is not None:
                            x_f, y_f = float(params["x"]), float(params["y"])
                            await self._cdp_send(
                                ws,
                                "Input.dispatchMouseEvent",
                                {"type": "mousePressed", "x": x_f, "y": y_f, "button": "left", "clickCount": 1},
                            )
                            await self._cdp_send(
                                ws,
                                "Input.dispatchMouseEvent",
                                {"type": "mouseReleased", "x": x_f, "y": y_f, "button": "left", "clickCount": 1},
                            )
                        await self._cdp_send(ws, "Input.insertText", {"text": text_val})
                        return {
                            "ok": True,
                            "typed_length": len(text_val),
                            "capture_method": self.capture_method,
                        }

                    if op == "scroll":
                        dx = float(params.get("delta_x") or 0)
                        dy = float(
                            params["delta_y"]
                            if params.get("delta_y") is not None
                            else (params.get("amount") or 300)
                        )
                        x_f = float(params["x"]) if params.get("x") is not None else 640.0
                        y_f = float(params["y"]) if params.get("y") is not None else 360.0
                        await self._cdp_send(
                            ws,
                            "Input.dispatchMouseEvent",
                            {
                                "type": "mouseWheel",
                                "x": x_f,
                                "y": y_f,
                                "deltaX": dx,
                                "deltaY": dy,
                            },
                        )
                        return {
                            "ok": True,
                            "x": x_f,
                            "y": y_f,
                            "delta_x": dx,
                            "delta_y": dy,
                            "capture_method": self.capture_method,
                        }
            except ValueError as exc:
                err = (
                    "CDP_NON_LOOPBACK_BLOCKED"
                    if "CDP_NON_LOOPBACK_BLOCKED" in str(exc)
                    else str(exc)
                )
                return {"ok": False, "error": err}
            except Exception as exc:
                return {"ok": False, "error": f"CDP_EXEC_FAILED: {exc}"}

        return {"ok": False, "error": f"UNSUPPORTED_CDP_OP: {op}"}

    async def close(self) -> None:
        self._has_active_page = False
