"""Hybrid Computer Agent Surface Backends (Browser DOM/Playwright, Windows UIA, Win32 Desktop)."""

from __future__ import annotations

from dataclasses import dataclass
import asyncio
import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse

from services.computer_agent.perception import compute_frame_hashes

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

    async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.is_backend_available():
            return {
                "ok": False,
                "error": "BROWSER_BACKEND_UNAVAILABLE",
                "fallback_surfaces": ["windows_uia", "desktop_win32"],
            }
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
        return {"ok": False, "error": f"UNSUPPORTED_WIN32_OP: {op}"}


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

    def observe_sync(self, *, max_elements: int = 25) -> dict[str, Any]:
        script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$focused = $null
try { $focused = [System.Windows.Automation.AutomationElement]::FocusedElement } catch {}
$maxCount = [int]$env:JARVIS_UIA_MAX
if ($maxCount -le 0) { $maxCount = 25 }
$items = @()
if ($null -ne $focused) {
  $cond = [System.Windows.Automation.Condition]::TrueCondition
  $coll = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
  for ($i = 0; $i -lt $coll.Count -and $items.Count -lt $maxCount; $i++) {
    $el = $coll.Item($i)
    $rect = $el.Current.BoundingRectangle
    $items += [pscustomobject]@{
      name = [string]$el.Current.Name
      automation_id = [string]$el.Current.AutomationId
      control_type = [string]$el.Current.ControlType.ProgrammaticName
      bounds = @{
        x = [int]([double]::IsInfinity($rect.X) ? 0 : $rect.X)
        y = [int]([double]::IsInfinity($rect.Y) ? 0 : $rect.Y)
        width = [int]([double]::IsInfinity($rect.Width) ? 0 : $rect.Width)
        height = [int]([double]::IsInfinity($rect.Height) ? 0 : $rect.Height)
      }
    }
  }
}
$fg = $null
if ($null -ne $focused) {
  $fRect = $focused.Current.BoundingRectangle
  $fg = @{
    name = [string]$focused.Current.Name
    automation_id = [string]$focused.Current.AutomationId
    control_type = [string]$focused.Current.ControlType.ProgrammaticName
    bounds = @{
      x = [int]([double]::IsInfinity($fRect.X) ? 0 : $fRect.X)
      y = [int]([double]::IsInfinity($fRect.Y) ? 0 : $fRect.Y)
      width = [int]([double]::IsInfinity($fRect.Width) ? 0 : $fRect.Width)
      height = [int]([double]::IsInfinity($fRect.Height) ? 0 : $fRect.Height)
    }
  }
}
[pscustomobject]@{
  ok = ($null -ne $focused)
  focused_element = $fg
  ui_elements = $items
} | ConvertTo-Json -Depth 5 -Compress
"""
        res = self._run_ps_uia(script, {"JARVIS_UIA_MAX": str(max_elements)})
        has_tree = bool(res.get("ok"))
        elements = list(res.get("ui_elements") or []) if isinstance(res.get("ui_elements"), list) else []
        focused = res.get("focused_element") if isinstance(res.get("focused_element"), dict) else None
        return {
            "surface": self.surface,
            "capture_method": "windows_uia_tree" if has_tree else "windows_uia_unavailable",
            "capture_available": has_tree,
            "input_available": has_tree,
            "active_window_title": str((focused or {}).get("name") or ""),
            "focused_element": focused,
            "ui_elements": elements,
            "unavailable_reason": None if has_tree else str(res.get("error") or "UIA_FOCUSED_ELEMENT_UNAVAILABLE"),
        }

    async def observe(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.observe_sync)

    def invoke_or_set_value_sync(self, *, automation_id: str = "", control_name: str = "", text: str | None = None) -> dict[str, Any]:
        if not automation_id and not control_name:
            return {"ok": False, "error": "UIA_TARGET_REQUIRED"}
        script = r"""
$ErrorActionPreference = 'Stop'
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
$target = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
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
            },
        )

    async def execute(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.is_backend_available():
            return {
                "ok": False,
                "error": "BROWSER_BACKEND_UNAVAILABLE",
                "fallback_surfaces": ["windows_uia", "desktop_win32"],
            }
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
