import os
import re
import asyncio
import json
import subprocess
import httpx
import base64
import io
import yaml
import datetime
from pathlib import Path
from PIL import ImageGrab
from sandbox import SANDBOX_DIR

try:
    from crewai import Agent, Task, Crew, LLM
    from crewai.tools import tool
except ImportError:
    Agent = Task = Crew = LLM = None
    def tool(*args, **kwargs):
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]
        return lambda f: f

import agents.globals as glb
import agents.utils as utils
import agents.memory as memory
import agents.tools as ag_tools
import agents.obsidian_tools as obs_tools
import agents.swarm as swarm

BASE_DIR = os.path.abspath(
    os.environ.get("JARVIS_PROJECT_ROOT")
    or os.path.dirname(os.path.dirname(__file__))
)

CODE_ARTIFACT_NOTE_RE = re.compile(
    r"\.(?:py|js|jsx|ts|tsx|css|html?|json|ya?ml|toml|sql|sh|bat|ps1|env)(?:\.md)?$",
    re.IGNORECASE,
)


def obsidian_path_looks_like_code_artifact(filename: str) -> bool:
    normalized = str(filename or "").strip().replace("\\", "/").lstrip("/")
    lowered = normalized.lower()
    if not lowered:
        return False
    if lowered.startswith(("sandbox_dir/", "sandbox/")):
        return True
    leaf = lowered.rsplit("/", 1)[-1]
    return bool(CODE_ARTIFACT_NOTE_RE.search(leaf))


# --- is_external_vault_read_only ---
def is_external_vault_read_only() -> bool:
    """Checks if an external Obsidian Vault is bound in read-only mode (env flag or SQLite app_settings)."""
    if os.getenv("JARVIS_EXTERNAL_VAULT_READ_ONLY", "").strip() == "1":
        return True
    db_path = os.getenv("JARVIS_CANONICAL_DB_PATH", "").strip()
    if db_path and os.path.isfile(db_path):
        import sqlite3
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            try:
                has_tbl = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'app_settings'"
                ).fetchone()
                if has_tbl and has_tbl[0]:
                    row = conn.execute(
                        "SELECT value FROM app_settings WHERE key = 'obsidian.vault_path'"
                    ).fetchone()
                    if row and isinstance(row[0], str) and row[0].strip():
                        return True
            finally:
                conn.close()
        except Exception:
            # Fail closed on DB inspection error when DB file is present
            return True
    return False


# --- path_is_inside_configured_vault ---
def path_is_inside_configured_vault(candidate_path: str | Path) -> bool:
    """Checks if a path resolves inside the external configured Obsidian Vault (SQLite app_settings)."""
    db_path = os.getenv("JARVIS_CANONICAL_DB_PATH", "").strip()
    configured_raw = ""
    if db_path and os.path.isfile(db_path):
        import sqlite3
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            try:
                has_tbl = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'app_settings'"
                ).fetchone()
                if has_tbl and has_tbl[0]:
                    row = conn.execute(
                        "SELECT value FROM app_settings WHERE key = 'obsidian.vault_path'"
                    ).fetchone()
                    if row and isinstance(row[0], str):
                        configured_raw = row[0].strip()
            finally:
                conn.close()
        except Exception:
            return True
    if not configured_raw:
        configured_raw = os.getenv("OBSIDIAN_VAULT_PATH", "").strip()
    if not configured_raw:
        return False
    try:
        vault_real = os.path.realpath(os.path.abspath(configured_raw))
        cand_real = os.path.realpath(os.path.abspath(os.fspath(candidate_path)))
        return os.path.commonpath([vault_real, cand_real]) == vault_real
    except Exception:
        return True


# --- get_obsidian_vault_path ---
def get_obsidian_vault_path() -> str:
    """Resolve active Obsidian Vault: canonical DB app_settings first, then env var, then internal fallback."""
    from services.obsidian_rag_service import (
        OBSIDIAN_VAULT_SETTING_KEY,
        _read_app_setting_readonly,
        is_symlink_or_junction,
    )

    configured_db = _read_app_setting_readonly(OBSIDIAN_VAULT_SETTING_KEY)
    if configured_db:
        candidate = os.path.abspath(os.path.expanduser(configured_db))
        if not os.path.isdir(candidate) or is_symlink_or_junction(candidate):
            raise FileNotFoundError(
                f"Vault do Obsidian configurado indisponível ou inválido: {candidate}"
            )
        return os.path.realpath(candidate)

    vault_path = os.getenv("OBSIDIAN_VAULT_PATH", "").strip()
    if not vault_path:
        vault_path = os.path.join(BASE_DIR, "obsidian_vault")
        vault_path = os.path.abspath(vault_path)
        if not is_external_vault_read_only():
            os.makedirs(vault_path, exist_ok=True)
    else:
        vault_path = os.path.abspath(vault_path)
    return vault_path


# --- buscar_contexto_obsidian ---
def buscar_contexto_obsidian(prompt: str) -> str:
    """
    RAG Automático do Obsidian — analisa o prompt, pesquisa no Vault ativo via
    ObsidianRagService (FTS5 BM25 + vetores + grafo [[wikilinks]]) e devolve excertos citáveis.
    """
    try:
        from services.obsidian_rag_service import get_obsidian_rag_service

        rag_result = get_obsidian_rag_service().retrieve_for_chat(prompt)
        if rag_result.relevant and rag_result.formatted_context:
            return rag_result.formatted_context
        return ""
    except Exception as e:
        print(f"[RAG Obsidian] Erro ao buscar contexto: {e}")
        return ""


# --- safe_join_vault ---
def safe_join_vault(vault_path: str, filename: str) -> str:
    filename = filename.replace("\\", "/").lstrip("/")
    vault_root = os.path.realpath(os.path.abspath(vault_path))
    full_path = os.path.realpath(os.path.abspath(os.path.join(vault_root, filename)))
    try:
        outside_vault = os.path.commonpath([vault_root, full_path]) != vault_root
    except ValueError:
        outside_vault = True
    if outside_vault:
        raise ValueError("Acesso fora da pasta do Obsidian não permitido.")
    return full_path


# --- run_obsidian_list_notes ---
async def run_obsidian_list_notes() -> str:
    loop = asyncio.get_running_loop()
    def list_notes():
        try:
            vault_path = get_obsidian_vault_path()
            md_files = []
            for root, _, files in os.walk(vault_path):
                for f in files:
                    if f.lower().endswith(".md"):
                        full_path = os.path.join(root, f)
                        rel_path = os.path.relpath(full_path, vault_path).replace("\\", "/")
                        md_files.append(rel_path)
            return "\n".join(md_files) if md_files else "(Nenhuma nota encontrada no Obsidian)"
        except Exception as e:
            return f"Erro ao listar notas: {str(e)}"
    return await loop.run_in_executor(None, list_notes)


# --- run_obsidian_read_note ---
async def run_obsidian_read_note(filename: str) -> str:
    loop = asyncio.get_running_loop()
    def read_note():
        try:
            vault_path = get_obsidian_vault_path()
            if not filename.lower().endswith(".md"):
                fn = filename + ".md"
            else:
                fn = filename
            full_path = safe_join_vault(vault_path, fn)
            if not os.path.exists(full_path):
                return f"Erro: A nota '{filename}' não existe no Obsidian."
            with open(full_path, "r", encoding="utf-8") as f:
                content = f.read()
            return content
        except Exception as e:
            return f"Erro ao ler nota: {str(e)}"
    return await loop.run_in_executor(None, read_note)


# --- run_obsidian_write_note ---
async def run_obsidian_write_note(filename: str, content: str) -> str:
    loop = asyncio.get_running_loop()
    def write_note():
        try:
            if is_external_vault_read_only():
                return (
                    "[VAULT_READ_ONLY] Erro ao escrever nota: O Vault externo do Obsidian "
                    "está associado em modo estritamente só de leitura."
                )
            if not filename or not str(filename).strip():
                return "Erro ao escrever nota: filename em falta."
            if content is None:
                return "Erro ao escrever nota: content em falta."
            if obsidian_path_looks_like_code_artifact(filename):
                return (
                    "Erro ao escrever nota: caminho parece artefacto de codigo/sandbox. "
                    "Usa write_file para apps, frontend, backend e ficheiros da sandbox."
                )
            vault_path = get_obsidian_vault_path()
            if not filename.lower().endswith(".md"):
                fn = filename + ".md"
            else:
                fn = filename
            full_path = safe_join_vault(vault_path, fn)
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(content)
            return f"Nota '{filename}' guardada com sucesso no Obsidian ({len(content)} bytes)."
        except Exception as e:
            return f"Erro ao escrever nota: {str(e)}"
    return await loop.run_in_executor(None, write_note)


# --- run_obsidian_search_notes ---
async def run_obsidian_search_notes(query: str) -> str:
    loop = asyncio.get_running_loop()

    def search_notes():
        try:
            from services.obsidian_rag_service import get_obsidian_rag_service, resolve_active_vault_state

            clean_query = (query or "").strip()
            if not clean_query:
                return "Pesquisa vazia."
            active_state = resolve_active_vault_state()
            override = active_state.canonical_root if active_state.state == "connected" else get_obsidian_vault_path()
            search_out = get_obsidian_rag_service().search(
                clean_query,
                limit=10,
                vault_path_override=override,
                auto_sync=True,
                min_score=0.05,
            )
            hits = search_out.get("hits") or []
            if not hits:
                return f"Nenhuma nota correspondente a '{query}' encontrada."
            lines = []
            for h in hits:
                lines.append(
                    f"- **{h.rel_path}** ({h.section_heading}, score {h.score:.2f}, modo {h.match_kind}): {h.excerpt}"
                )
            return "\n".join(lines)
        except Exception as e:
            return f"Erro ao pesquisar notas: {str(e)}"

    return await loop.run_in_executor(None, search_notes)

