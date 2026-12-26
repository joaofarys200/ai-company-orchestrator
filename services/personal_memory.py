"""Continuous Personal Memory client & deterministic capture helper for JARVIS OS.

All persistence is owned exclusively by Rust (`SqliteDatabase` table `personal_memories`).
Python workers communicate strictly via Rust Reverse-RPC (`memory.recall`, `memory.save`,
`memory.list`, `memory.delete`) — never opening writable SQLite handles directly.
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger("jarvis.personal_memory")

_EXPLICIT_REMEMBER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^(?:jarvis[,:\s]+)?(?:lembra-te|lembra te|memoriza|guarda na mem[óo]ria|anota na mem[óo]ria|n[ãa]o te esque[çc]as|regista na mem[óo]ria)\s+(?:que\s+|de\s+que\s+)?(.+)$",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"^(?:jarvis[,:\s]+)?(?:remember|save to memory|memorize|keep in mind)\s+(?:that\s+)?(.+)$",
        re.IGNORECASE | re.DOTALL,
    ),
)

_CATEGORY_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "study",
        (
            "exame",
            "teste",
            "cadeira",
            "disciplina",
            "faculdade",
            "universidade",
            "estudo",
            "estudar",
            "aula",
            "tese",
            "frequência",
            "frequencia",
            "professor",
            "exam",
            "course",
            "lecture",
        ),
    ),
    (
        "project",
        (
            "projeto",
            "project",
            "repo",
            "repositório",
            "repositorio",
            "branch",
            "deploy",
            "github",
            "rust",
            "tauri",
            "react",
            "python",
            "código",
            "codigo",
            "sprint",
            "app",
        ),
    ),
    (
        "preference",
        (
            "prefiro",
            "gosto",
            "sempre",
            "nunca",
            "responde",
            "responder",
            "português",
            "portugues",
            "conciso",
            "curto",
            "formato",
            "prefer",
            "always",
            "style",
        ),
    ),
    (
        "workflow",
        (
            "workflow",
            "automação",
            "automacao",
            "rotina",
            "todos os dias",
            "diário",
            "diario",
            "briefing",
            "canva",
            "notion",
            "obsidian",
            "calendário",
            "calendario",
        ),
    ),
)


def infer_memory_category(text: str) -> str:
    lower = text.lower()
    for category, keywords in _CATEGORY_HINTS:
        if any(kw in lower for kw in keywords):
            return category
    return "fact"


def extract_memory_tags(text: str, category: str) -> list[str]:
    tags: list[str] = []
    for match in re.findall(r"#([a-zA-Z0-9_\-áàâãéêíóôõúçÁÀÂÃÉÊÍÓÔÕÚÇ]{2,28})", text):
        clean = match.strip().lower()
        if clean and clean not in tags:
            tags.append(clean)
    if category not in tags:
        tags.append(category)
    return tags[:6]


def build_memory_title(content: str, category: str) -> str:
    cleaned = re.sub(r"\s+", " ", content).strip(" .!?:;,-")
    if len(cleaned) <= 72:
        return cleaned
    clipped = cleaned[:72].rsplit(" ", 1)[0].strip()
    return clipped if len(clipped) >= 16 else cleaned[:72].strip()


def detect_explicit_memory_capture(prompt: str) -> dict[str, Any] | None:
    """Detects explicit user instructions to store a persistent personal memory."""
    raw = (prompt or "").strip()
    if len(raw) < 12 or len(raw) > 1200:
        return None
    for pattern in _EXPLICIT_REMEMBER_PATTERNS:
        m = pattern.match(raw)
        if not m:
            continue
        body = m.group(1).strip()
        if len(body) < 6:
            continue
        category = infer_memory_category(body)
        title = build_memory_title(body, category)
        tags = extract_memory_tags(body, category)
        return {
            "category": category,
            "title": title,
            "content": body,
            "tags": tags,
            "source": "chat_explicit",
            "importance": 4 if category in {"study", "project", "preference"} else 3,
            "pinned": category == "preference",
        }
    return None


def format_memories_for_prompt(memories: list[dict[str, Any]]) -> str:
    if not memories:
        return ""
    lines = [
        "### MEMÓRIA PESSOAL CONTÍNUA DO UTILIZADOR (SQLite local)",
        "Usa estes factos persistentes de sessões anteriores apenas quando forem relevantes para a resposta atual; nunca inventes memórias fora desta lista:",
    ]
    cat_labels = {
        "preference": "Preferência",
        "project": "Projeto",
        "study": "Estudo",
        "workflow": "Rotina",
        "fact": "Facto",
    }
    for mem in memories[:6]:
        cat = cat_labels.get(str(mem.get("category") or "fact"), "Facto")
        pin = " [FIXADA]" if mem.get("pinned") else ""
        title = str(mem.get("title") or "").strip()
        content = str(mem.get("content") or "").strip()
        if title and content and title.lower() != content.lower():
            lines.append(f"- [{cat}{pin}] **{title}**: {content}")
        elif content:
            lines.append(f"- [{cat}{pin}] {content}")
    return "\n".join(lines)


def _reverse_rpc_call(method: str, params: dict[str, Any], timeout: float = 4.0) -> Any:
    from workers.common.stdio_rpc import call_rust_reverse_rpc

    return call_rust_reverse_rpc(method, params, timeout=timeout)


def recall_personal_memories_sync(
    query: str,
    *,
    limit: int = 5,
    force: bool = False,
    record_hits: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Recalls top relevant personal memories via Rust Reverse-RPC (fail-soft if unavailable)."""
    try:
        res = _reverse_rpc_call(
            "memory.recall",
            {
                "query": query or "",
                "limit": max(1, min(int(limit), 12)),
                "force": bool(force),
                "record_hits": bool(record_hits),
            },
            timeout=4.0,
        )
        if isinstance(res, dict):
            memories = res.get("memories")
            settings = res.get("settings")
            return (
                list(memories) if isinstance(memories, list) else [],
                dict(settings) if isinstance(settings, dict) else {},
            )
    except Exception as exc:
        logger.debug("personal_memory.recall_unavailable: %s", exc)
    return ([], {})


def save_personal_memory_sync(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Persists a personal memory exclusively through Rust Reverse-RPC `memory.save`."""
    try:
        res = _reverse_rpc_call("memory.save", payload, timeout=5.0)
        return dict(res) if isinstance(res, dict) else None
    except Exception as exc:
        logger.debug("personal_memory.save_unavailable: %s", exc)
        return None


def recall_for_chat(prompt: str, *, limit: int = 5) -> dict[str, Any]:
    """Returns recalled memories plus local & cloud-safe formatted prompt sections."""
    memories, settings = recall_personal_memories_sync(prompt, limit=limit, record_hits=True)
    formatted = format_memories_for_prompt(memories)
    allow_cloud = bool(settings.get("allow_cloud_context", False))
    auto_capture = bool(settings.get("auto_capture_enabled", True))
    return {
        "memories": memories,
        "settings": settings,
        "local_block": formatted,
        "cloud_block": formatted if allow_cloud else "",
        "auto_capture_enabled": auto_capture,
    }


def capture_explicit_memory_if_applicable(
    prompt: str,
    *,
    auto_capture_enabled: bool = True,
) -> dict[str, Any] | None:
    """Captures an explicit 'lembra-te que...' memory when auto-capture is enabled."""
    if not auto_capture_enabled:
        return None
    candidate = detect_explicit_memory_capture(prompt)
    if not candidate:
        return None
    return save_personal_memory_sync(candidate)
