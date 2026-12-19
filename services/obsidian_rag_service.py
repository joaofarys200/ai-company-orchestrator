from __future__ import annotations

import hashlib
import heapq
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import yaml

try:
    from agents.workspace_policy import is_symlink_or_junction
except Exception:  # pragma: no cover - defensive standalone fallback
    def is_symlink_or_junction(path: str | Path) -> bool:
        p = Path(path)
        if p.is_symlink():
            return True
        if os.name == "nt":
            try:
                st = os.lstat(str(p))
                import stat as _stat
                attrs = getattr(st, "st_file_attributes", 0)
                return bool(attrs & getattr(_stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400))
            except OSError:
                return False
        return False


logger = logging.getLogger("jarvis.obsidian_rag")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAG_DB_PATH = PROJECT_ROOT / "data" / "obsidian" / "vault_rag.db"
OBSIDIAN_VAULT_SETTING_KEY = "obsidian.vault_path"
OBSIDIAN_CLOUD_RAG_SETTING_KEY = "obsidian.rag_allow_cloud"

IGNORED_DIR_NAMES = frozenset({
    ".obsidian",
    ".git",
    ".trash",
    ".makemd",
    "node_modules",
    "__pycache__",
})

MAX_NOTE_BYTES = 2 * 1024 * 1024  # 2 MiB safe cap per Markdown file
CHUNK_MAX_CHARS = 1100
CHUNK_OVERLAP_CHARS = 140
MAX_CHUNKS_PER_NOTE = 80
LOCAL_VECTOR_DIM = 384
LOCAL_EMBED_KIND = "local_ngram_v1"

PREFERRED_OLLAMA_EMBED_PREFIXES = (
    "nomic-embed-text",
    "bge-m3",
    "bge-large",
    "bge-base",
    "mxbai-embed",
    "snowflake-arctic-embed",
    "all-minilm",
    "embeddinggemma",
)

STOPWORDS = frozenset({
    "a", "as", "o", "os", "um", "uma", "uns", "umas", "de", "do", "da", "dos", "das",
    "em", "no", "na", "nos", "nas", "por", "para", "pra", "com", "sem", "sob", "sobre",
    "entre", "que", "quem", "qual", "quais", "onde", "quando", "como", "porque", "porquê",
    "se", "ou", "e", "mas", "nem", "ao", "aos", "às", "à", "é", "sao", "são", "era",
    "foi", "ser", "estar", "estao", "estão", "esta", "está", "este", "esta", "isto",
    "isso", "aquilo", "meu", "minha", "meus", "minhas", "teu", "tua", "seu", "sua",
    "tenho", "tens", "tem", "temos", "tinha", "há", "ha", "ter", "fazer", "faz", "fiz",
    "the", "and", "or", "for", "with", "about", "from", "into", "this", "that", "what",
    "which", "when", "where", "why", "how", "is", "are", "was", "were", "have", "has",
    "had", "can", "could", "would", "should", "will", "not", "but", "you", "your",
    "ola", "olá", "oi", "bom", "boa", "dia", "tarde", "noite", "obrigado", "obrigada",
    "por", "favor", "pf", "ok", "certo", "tudo", "bem",
})

GREETING_OR_TRIVIAL_RE = re.compile(
    r"^\s*(?:"
    r"ol[aá]|oi|hey|hi|hello|bom\s+dia|boa\s+tarde|boa\s+noite|"
    r"tudo\s+bem|como\s+est[aá]s|obrigad[oa]|valeu|thanks|thank\s+you|"
    r"ok(?:ay)?|certo|perfeito|entendido|fixe|bora|sim|n[aã]o|claro|"
    r"adeus|tchau|at[eé]\s+j[aá]|at[eé]\s+logo|"
    r"abre\s+(?:o|a)\s+(?:terminal|consola|editor|janela|browser)|"
    r"limpa\s+(?:o\s+)?chat|limpar\s+chat|ajuda|help"
    r")[!?.…\s]*$",
    re.IGNORECASE,
)

EXPLICIT_PERSONAL_VAULT_CUES = (
    "minhas notas",
    "as minhas notas",
    "nas minhas notas",
    "o meu vault",
    "meu vault",
    "no vault",
    "do vault",
    "obsidian",
    "documentada no obsidian",
    "documentado no obsidian",
    "tenho registado",
    "tenho anotado",
    "tenho escrito",
    "tenho guardado",
    "decisões tomei",
    "decisoes tomei",
    "que decisões",
    "que decisoes",
    "estive a estudar",
    "estive a rever",
    "baseado no que escrevi",
    "baseado nas notas",
    "segundo as notas",
    "de acordo com as notas",
    "notas sobre",
    "nota sobre",
)

_DB_LOCKS_GUARD = threading.Lock()
_DB_LOCKS: dict[str, threading.RLock] = {}
_CANCEL_EVENTS_GUARD = threading.Lock()
_CANCEL_EVENTS: dict[str, threading.Event] = {}
_OLLAMA_MODEL_CACHE: dict[str, Any] = {"ts": 0.0, "model": None}


def _get_db_lock(db_path: Path) -> threading.RLock:
    key = os.path.normcase(str(db_path.resolve()))
    with _DB_LOCKS_GUARD:
        lock = _DB_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _DB_LOCKS[key] = lock
        return lock


def _get_cancel_event(vault_key: str) -> threading.Event:
    with _CANCEL_EVENTS_GUARD:
        ev = _CANCEL_EVENTS.get(vault_key)
        if ev is None:
            ev = threading.Event()
            _CANCEL_EVENTS[vault_key] = ev
        return ev


def request_cancel_vault_indexing(vault_key: str | None = None) -> bool:
    """Signal cooperative cancellation for active Vault indexing tasks."""
    if vault_key:
        ev = _get_cancel_event(vault_key)
        ev.set()
        return True
    with _CANCEL_EVENTS_GUARD:
        if not _CANCEL_EVENTS:
            return False
        for ev in _CANCEL_EVENTS.values():
            ev.set()
        return True


def clear_cancel_vault_indexing(vault_key: str) -> None:
    with _CANCEL_EVENTS_GUARD:
        ev = _CANCEL_EVENTS.get(vault_key)
        if ev is not None:
            ev.clear()


def _fold_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return stripped.lower()


def _tokenize_terms(text: str, keep_stopwords: bool = False) -> list[str]:
    folded = _fold_text(text)
    raw_tokens = re.findall(r"[a-z0-9_]{2,}", folded)
    out: list[str] = []
    for tok in raw_tokens:
        if not keep_stopwords and tok in STOPWORDS:
            continue
        # Light Portuguese/English plural & verb suffix normalization for recall
        stem = tok
        if len(stem) > 5 and stem.endswith("coes"):
            stem = stem[:-4] + "cao"
        elif len(stem) > 4 and stem.endswith("s") and not stem.endswith(("ss", "us", "is")):
            stem = stem[:-1]
        out.append(tok)
        if stem != tok:
            out.append(stem)
    return out


def _compute_local_embedding(text: str) -> np.ndarray:
    """Compute a deterministic 384-dim unit L2 float32 feature vector offline."""
    vec = np.zeros(LOCAL_VECTOR_DIM, dtype=np.float32)
    folded = _fold_text(text)
    if not folded.strip():
        return vec

    words = _tokenize_terms(folded)
    for w in words:
        h = int.from_bytes(hashlib.blake2b(w.encode("utf-8"), digest_size=8).digest(), "little")
        idx = h % LOCAL_VECTOR_DIM
        sign = 1.0 if ((h >> 17) & 1) == 0 else -1.0
        vec[idx] += sign * 1.4

    # Word bigrams preserve multi-word technical phrases
    base_words = [w for w in re.findall(r"[a-z0-9_]{2,}", folded) if w not in STOPWORDS]
    for i in range(len(base_words) - 1):
        bg = f"{base_words[i]}::{base_words[i + 1]}"
        h = int.from_bytes(hashlib.blake2b(bg.encode("utf-8"), digest_size=8).digest(), "little")
        idx = h % LOCAL_VECTOR_DIM
        sign = 1.0 if ((h >> 19) & 1) == 0 else -1.0
        vec[idx] += sign * 1.1

    # Char 3-grams capture stems and slight spelling variation across PT/EN
    compact = re.sub(r"[^a-z0-9]+", " ", folded).strip()
    if len(compact) >= 3:
        for i in range(len(compact) - 2):
            gram = compact[i : i + 3]
            if gram.strip() == "":
                continue
            h = int.from_bytes(hashlib.blake2b(gram.encode("ascii"), digest_size=8).digest(), "little")
            idx = h % LOCAL_VECTOR_DIM
            sign = 1.0 if ((h >> 23) & 1) == 0 else -1.0
            vec[idx] += sign * 0.35

    norm = float(np.linalg.norm(vec))
    if norm > 1e-8:
        vec /= norm
    return vec


def _get_canonical_db_path() -> Path:
    override = (os.environ.get("JARVIS_CANONICAL_DB_PATH") or "").strip()
    if override:
        return Path(override)
    return PROJECT_ROOT / "database.db"


def _read_app_setting_readonly(key: str) -> str | None:
    db_path = _get_canonical_db_path()
    if not db_path.exists():
        return None
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        try:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?",
                (key,),
            ).fetchone()
            if row and row[0] is not None:
                val = str(row[0]).strip()
                return val or None
            return None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def is_cloud_rag_allowed() -> bool:
    """Gate sending Vault note excerpts to external cloud LLMs (off by default)."""
    env_flag = (os.environ.get("JARVIS_ALLOW_CLOUD_VAULT_RAG") or "").strip().lower()
    if env_flag in ("1", "true", "yes", "on"):
        return True
    if env_flag in ("0", "false", "no", "off"):
        return False
    setting = _read_app_setting_readonly(OBSIDIAN_CLOUD_RAG_SETTING_KEY)
    return bool(setting and setting.lower() in ("1", "true", "yes", "on"))


@dataclass(frozen=True, slots=True)
class ActiveVaultState:
    state: str  # "connected" | "unconfigured" | "error"
    source: str  # "app_settings" | "env" | "override" | "none"
    configured_path: str | None
    canonical_root: Path | None
    vault_name: str | None
    vault_key: str | None
    is_external: bool
    read_only: bool
    error_code: str | None = None
    error_message: str | None = None


def resolve_active_vault_state(vault_path_override: str | Path | None = None) -> ActiveVaultState:
    """Resolve the currently active Obsidian Vault without ever writing to it."""
    raw_path: str | None = None
    source = "none"

    if vault_path_override is not None:
        raw_path = str(vault_path_override).strip()
        source = "override"
    else:
        db_val = _read_app_setting_readonly(OBSIDIAN_VAULT_SETTING_KEY)
        if db_val:
            raw_path = db_val
            source = "app_settings"
        else:
            env_val = (os.environ.get("OBSIDIAN_VAULT_PATH") or "").strip()
            if env_val:
                raw_path = env_val
                source = "env"

    if not raw_path:
        return ActiveVaultState(
            state="unconfigured",
            source="none",
            configured_path=None,
            canonical_root=None,
            vault_name=None,
            vault_key=None,
            is_external=False,
            read_only=True,
        )

    candidate = Path(raw_path).expanduser()
    if not candidate.exists():
        return ActiveVaultState(
            state="error",
            source=source,
            configured_path=str(candidate),
            canonical_root=None,
            vault_name=candidate.name or None,
            vault_key=None,
            is_external=True,
            read_only=True,
            error_code="VAULT_NOT_FOUND",
            error_message=f"A pasta do Vault configurada não existe: {candidate}",
        )
    if is_symlink_or_junction(candidate):
        return ActiveVaultState(
            state="error",
            source=source,
            configured_path=str(candidate),
            canonical_root=None,
            vault_name=candidate.name or None,
            vault_key=None,
            is_external=True,
            read_only=True,
            error_code="VAULT_UNSAFE_LINK",
            error_message="A pasta raiz do Vault é um link simbólico ou junction não autorizado.",
        )
    if not candidate.is_dir():
        return ActiveVaultState(
            state="error",
            source=source,
            configured_path=str(candidate),
            canonical_root=None,
            vault_name=candidate.name or None,
            vault_key=None,
            is_external=True,
            read_only=True,
            error_code="VAULT_NOT_DIRECTORY",
            error_message="O caminho configurado para o Vault não é uma pasta válida.",
        )

    try:
        canon_root = candidate.resolve()
        # Probe read permission using os.scandir without touching anything
        with os.scandir(canon_root):
            pass
    except OSError as exc:
        return ActiveVaultState(
            state="error",
            source=source,
            configured_path=str(candidate),
            canonical_root=None,
            vault_name=candidate.name or None,
            vault_key=None,
            is_external=True,
            read_only=True,
            error_code="VAULT_UNREADABLE",
            error_message=f"Sem permissão de leitura no Vault: {exc}",
        )

    norm_key_input = os.path.normcase(str(canon_root))
    vault_key = hashlib.sha256(norm_key_input.encode("utf-8")).hexdigest()[:24]
    default_internal = (PROJECT_ROOT / "obsidian_vault").resolve()
    is_external = os.path.normcase(str(canon_root)) != os.path.normcase(str(default_internal))

    return ActiveVaultState(
        state="connected",
        source=source,
        configured_path=str(canon_root),
        canonical_root=canon_root,
        vault_name=canon_root.name or str(canon_root),
        vault_key=vault_key,
        is_external=is_external,
        read_only=True,
    )


def safe_resolve_vault_note_path(vault_root: Path, rel_or_path: str | Path) -> Path:
    """Validate strictly that a note path stays inside canon vault_root without symlink/junction traversal."""
    canon_root = vault_root.resolve()
    raw = str(rel_or_path or "").strip()
    if not raw:
        raise PermissionError("Caminho de nota vazio.")

    rel_norm = raw.replace("\\", "/")
    if raw.startswith(("/", "\\")) or ":" in rel_norm or ".." in Path(rel_norm).parts:
        # Also allow callers passing exact absolute path inside canon_root
        cand = Path(raw)
        if not cand.is_absolute():
            raise PermissionError(f"Path traversal rejeitado no Vault: {raw}")
    else:
        cand = canon_root / rel_norm

    # Reject symlinks/junctions on root and every intermediate component down to cand
    cur = canon_root
    try:
        rel_parts = cand.relative_to(canon_root).parts
    except ValueError:
        try:
            rel_parts = cand.resolve().relative_to(canon_root).parts
            cand = canon_root.joinpath(*rel_parts)
        except ValueError as exc:
            raise PermissionError(f"Caminho fora do Vault: {raw}") from exc

    if ".." in rel_parts:
        raise PermissionError(f"Path traversal rejeitado no Vault: {raw}")

    for part in rel_parts:
        cur = cur / part
        if is_symlink_or_junction(cur):
            raise PermissionError(f"Symlink ou junction proibido no Vault: {cur}")

    resolved = cand.resolve()
    if os.path.commonpath([str(canon_root), str(resolved)]) != str(canon_root):
        raise PermissionError(f"Ficheiro fora dos limites do Vault: {raw}")
    return resolved


@dataclass(slots=True)
class ParsedNote:
    rel_path: str
    title: str
    tags: list[str]
    links: list[str]
    frontmatter: dict[str, Any]
    body: str
    mtime_ns: int
    size_bytes: int
    content_sha256: str


@dataclass(slots=True)
class NoteChunk:
    chunk_index: int
    section_heading: str
    content: str
    line_start: int
    line_end: int


def parse_markdown_note(vault_root: Path, file_path: Path, raw_bytes: bytes, stat_res: os.stat_result) -> ParsedNote | None:
    """Parse Markdown frontmatter, wikilinks, tags, and normalized UTF-8 body; return None for binary files."""
    if b"\x00" in raw_bytes[:4096]:
        return None

    rel_path = file_path.relative_to(vault_root).as_posix()
    text = raw_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    frontmatter: dict[str, Any] = {}
    body = text

    if text.startswith("---\n") or text == "---":
        lines = text.split("\n")
        end_idx = None
        for idx in range(1, min(len(lines), 160)):
            if lines[idx].strip() in ("---", "..."):
                end_idx = idx
                break
        if end_idx is not None:
            yaml_block = "\n".join(lines[1:end_idx])
            try:
                loaded = yaml.safe_load(yaml_block)
                if isinstance(loaded, dict):
                    frontmatter = {
                        str(k): _json_safe(v)
                        for k, v in loaded.items()
                        if k is not None
                    }
            except Exception:
                frontmatter = {}
            body = "\n".join(lines[end_idx + 1 :])

    # Extract title: frontmatter.title -> first H1 heading -> stem
    title = ""
    if isinstance(frontmatter.get("title"), str) and frontmatter["title"].strip():
        title = frontmatter["title"].strip()
    if not title:
        m_h1 = re.search(r"(?m)^#\s+(.+?)\s*$", body)
        if m_h1:
            title = re.sub(r"\s*#+\s*$", "", m_h1.group(1)).strip()
    if not title:
        title = Path(rel_path).stem

    # Collect tags from frontmatter + inline #tag
    tag_set: list[str] = []
    seen_tags: set[str] = set()
    fm_tags = frontmatter.get("tags") or frontmatter.get("tag")
    if isinstance(fm_tags, str):
        for piece in re.split(r"[,\s]+", fm_tags):
            t = piece.strip().lstrip("#")
            if t and t.lower() not in seen_tags:
                seen_tags.add(t.lower())
                tag_set.append(t)
    elif isinstance(fm_tags, list):
        for item in fm_tags:
            t = str(item).strip().lstrip("#")
            if t and t.lower() not in seen_tags:
                seen_tags.add(t.lower())
                tag_set.append(t)

    # Strip fenced code blocks when scanning inline tags
    body_no_code = re.sub(r"```.*?```", " ", body, flags=re.DOTALL)
    for m_tag in re.finditer(r"(?<![A-Za-z0-9_/])#([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9_/-]{1,48})", body_no_code):
        t = m_tag.group(1).strip()
        if t and t.lower() not in seen_tags:
            seen_tags.add(t.lower())
            tag_set.append(t)

    # Extract Obsidian [[Wikilinks]] (target part before | and #)
    links: list[str] = []
    seen_links: set[str] = set()
    for m_link in re.finditer(r"!?\[\[([^\]]+)\]\]", body):
        raw_target = m_link.group(1).split("|", 1)[0].split("#", 1)[0].strip()
        if raw_target and raw_target.lower() not in seen_links:
            seen_links.add(raw_target.lower())
            links.append(raw_target)

    return ParsedNote(
        rel_path=rel_path,
        title=title,
        tags=tag_set,
        links=links,
        frontmatter=frontmatter,
        body=body.strip(),
        mtime_ns=int(getattr(stat_res, "st_mtime_ns", int(stat_res.st_mtime * 1e9))),
        size_bytes=int(stat_res.st_size),
        content_sha256=content_sha256,
    )


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [_json_safe(x) for x in value[:40]]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in list(value.items())[:40]}
    return str(value)


def chunk_markdown_note(
    note: ParsedNote,
    max_chars: int = CHUNK_MAX_CHARS,
    overlap_chars: int = CHUNK_OVERLAP_CHARS,
) -> list[NoteChunk]:
    """Split a Markdown note cleanly by heading hierarchy and paragraph boundaries."""
    if not note.body.strip():
        return []

    lines = note.body.split("\n")
    sections: list[tuple[str, int, int, str]] = []
    heading_stack: list[tuple[int, str]] = []
    buf: list[str] = []
    sec_start = 1
    current_heading = note.title

    heading_re = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
    in_fence = False

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            buf.append(line)
            continue

        m_h = heading_re.match(line) if not in_fence else None
        if m_h:
            sec_text = "\n".join(buf).strip()
            if sec_text:
                sections.append((current_heading, sec_start, idx - 1, sec_text))
            level = len(m_h.group(1))
            h_text = m_h.group(2).strip()
            heading_stack = [item for item in heading_stack if item[0] < level]
            heading_stack.append((level, h_text))
            current_heading = " > ".join(item[1] for item in heading_stack)
            buf = [line]
            sec_start = idx
        else:
            if not buf:
                sec_start = idx
            buf.append(line)

    tail_text = "\n".join(buf).strip()
    if tail_text:
        sections.append((current_heading, sec_start, len(lines), tail_text))

    chunks: list[NoteChunk] = []
    chunk_idx = 0

    for sec_heading, line_start, line_end, sec_text in sections:
        if len(chunks) >= MAX_CHUNKS_PER_NOTE:
            break

        if len(sec_text) <= max_chars:
            chunks.append(
                NoteChunk(
                    chunk_index=chunk_idx,
                    section_heading=sec_heading,
                    content=sec_text,
                    line_start=line_start,
                    line_end=line_end,
                )
            )
            chunk_idx += 1
            continue

        # Split oversized section by paragraphs, keeping small overlap between windows
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", sec_text) if p.strip()]
        if not paragraphs:
            paragraphs = [sec_text]

        cur_parts: list[str] = []
        cur_len = 0
        for para in paragraphs:
            if len(chunks) >= MAX_CHUNKS_PER_NOTE:
                break
            if len(para) > max_chars:
                if cur_parts:
                    chunks.append(
                        NoteChunk(
                            chunk_index=chunk_idx,
                            section_heading=sec_heading,
                            content="\n\n".join(cur_parts),
                            line_start=line_start,
                            line_end=line_end,
                        )
                    )
                    chunk_idx += 1
                    cur_parts = []
                    cur_len = 0
                step = max(200, max_chars - overlap_chars)
                for pos in range(0, len(para), step):
                    if len(chunks) >= MAX_CHUNKS_PER_NOTE:
                        break
                    slice_txt = para[pos : pos + max_chars].strip()
                    if slice_txt:
                        chunks.append(
                            NoteChunk(
                                chunk_index=chunk_idx,
                                section_heading=sec_heading,
                                content=slice_txt,
                                line_start=line_start,
                                line_end=line_end,
                            )
                        )
                        chunk_idx += 1
                continue

            added = len(para) + (2 if cur_parts else 0)
            if cur_len + added > max_chars and cur_parts:
                block = "\n\n".join(cur_parts)
                chunks.append(
                    NoteChunk(
                        chunk_index=chunk_idx,
                        section_heading=sec_heading,
                        content=block,
                        line_start=line_start,
                        line_end=line_end,
                    )
                )
                chunk_idx += 1
                overlap_seed = block[-overlap_chars:].strip() if overlap_chars > 0 and len(block) > overlap_chars else ""
                cur_parts = [overlap_seed, para] if overlap_seed else [para]
                cur_len = sum(len(x) for x in cur_parts) + 2
            else:
                cur_parts.append(para)
                cur_len += added

        if cur_parts and len(chunks) < MAX_CHUNKS_PER_NOTE:
            chunks.append(
                NoteChunk(
                    chunk_index=chunk_idx,
                    section_heading=sec_heading,
                    content="\n\n".join(cur_parts),
                    line_start=line_start,
                    line_end=line_end,
                )
            )
            chunk_idx += 1

    return chunks


def should_search_vault_prompt(prompt: str) -> tuple[bool, str]:
    """Fast relevance gate avoiding wasted Vault searches on greetings/trivial UI directives."""
    clean = (prompt or "").strip()
    if not clean or len(clean) < 3:
        return False, "empty_or_too_short"
    if GREETING_OR_TRIVIAL_RE.match(clean):
        return False, "trivial_greeting_or_ui"

    folded = _fold_text(clean)
    if any(cue in folded for cue in EXPLICIT_PERSONAL_VAULT_CUES):
        return True, "personal_knowledge_cue"

    tokens = _tokenize_terms(clean)
    if not tokens:
        return False, "no_meaningful_terms"
    if len(clean) < 12 and len(tokens) <= 1 and not clean.endswith("?"):
        return False, "single_short_fragment"
    return True, "semantic_candidate"


@dataclass(frozen=True, slots=True)
class VaultRagSearchHit:
    rel_path: str
    note_title: str
    section_heading: str
    excerpt: str
    score: float
    match_kind: str
    source_origin: str
    tags: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    line_start: int = 1
    line_end: int = 1
    embedding_mode: str = LOCAL_EMBED_KIND

    def to_citation_dict(self) -> dict[str, Any]:
        return {
            "note_title": self.note_title,
            "rel_path": self.rel_path,
            "section_heading": self.section_heading,
            "excerpt": self.excerpt,
            "score": round(float(self.score), 4),
            "match_kind": self.match_kind,
            "source_origin": self.source_origin,
            "tags": list(self.tags[:6]),
            "line_start": self.line_start,
            "line_end": self.line_end,
        }


@dataclass(frozen=True, slots=True)
class VaultRagStatus:
    vault_state: str
    vault_name: str | None
    display_location: str | None
    vault_key: str | None
    index_status: str  # "unconfigured" | "not_indexed" | "indexed" | "stale" | "error" | "cancelled"
    indexed_notes: int
    total_vault_notes: int
    indexed_chunks: int
    embedding_mode: str
    embedding_model: str | None
    last_sync_ts: float | None
    last_duration_ms: float | None
    needs_reindex: bool
    read_only: bool = True
    error_message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "vault_state": self.vault_state,
            "vault_name": self.vault_name,
            "display_location": self.display_location,
            "vault_key": self.vault_key,
            "index_status": self.index_status,
            "indexed_notes": self.indexed_notes,
            "total_vault_notes": self.total_vault_notes,
            "indexed_chunks": self.indexed_chunks,
            "embedding_mode": self.embedding_mode,
            "embedding_model": self.embedding_model,
            "last_sync_ts": self.last_sync_ts,
            "last_duration_ms": self.last_duration_ms,
            "needs_reindex": self.needs_reindex,
            "read_only": self.read_only,
            "error_message": self.error_message,
        }


@dataclass(slots=True)
class VaultRagRetrievalResult:
    searched: bool
    relevant: bool
    reason: str
    vault_status: VaultRagStatus
    hits: list[VaultRagSearchHit] = field(default_factory=list)
    formatted_context: str = ""
    latency_ms: float = 0.0

    def to_citation_dicts(self) -> list[dict[str, Any]]:
        return [hit.to_citation_dict() for hit in self.hits]


class ObsidianRagService:
    """Read-only Obsidian Vault indexer and hybrid RAG retrieval service."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        ollama_url: str | None = None,
        use_ollama_embed: bool | None = None,
    ) -> None:
        env_db = (os.environ.get("JARVIS_OBSIDIAN_RAG_DB_PATH") or "").strip()
        chosen_db = Path(db_path) if db_path is not None else (Path(env_db) if env_db else DEFAULT_RAG_DB_PATH)
        self.db_path = chosen_db.resolve()
        from backend.model_harness.providers.ollama import DEFAULT_OLLAMA_BASE_URL

        self.ollama_url = (ollama_url or os.environ.get("OLLAMA_URL") or DEFAULT_OLLAMA_BASE_URL).rstrip("/")
        if use_ollama_embed is None:
            flag = (os.environ.get("JARVIS_OBSIDIAN_USE_OLLAMA_EMBED") or "1").strip().lower()
            self.use_ollama_embed = flag not in ("0", "false", "no", "off")
        else:
            self.use_ollama_embed = use_ollama_embed
        self._lock = _get_db_lock(self.db_path)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _ensure_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS vaults (
                        vault_key TEXT PRIMARY KEY,
                        root_path TEXT NOT NULL,
                        last_sync_ts REAL,
                        total_notes INTEGER NOT NULL DEFAULT 0,
                        total_chunks INTEGER NOT NULL DEFAULT 0,
                        embedding_mode TEXT NOT NULL DEFAULT 'local_ngram_v1',
                        embedding_model TEXT,
                        last_error TEXT,
                        last_duration_ms REAL
                    );

                    CREATE TABLE IF NOT EXISTS notes (
                        note_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        vault_key TEXT NOT NULL,
                        rel_path TEXT NOT NULL,
                        title TEXT NOT NULL,
                        tags_json TEXT NOT NULL,
                        links_json TEXT NOT NULL,
                        frontmatter_json TEXT NOT NULL,
                        mtime_ns INTEGER NOT NULL,
                        size_bytes INTEGER NOT NULL,
                        content_sha256 TEXT NOT NULL,
                        char_count INTEGER NOT NULL DEFAULT 0,
                        updated_ts REAL NOT NULL,
                        UNIQUE(vault_key, rel_path)
                    );

                    CREATE INDEX IF NOT EXISTS idx_notes_vault_rel
                        ON notes(vault_key, rel_path);

                    CREATE TABLE IF NOT EXISTS chunks (
                        chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        vault_key TEXT NOT NULL,
                        note_id INTEGER NOT NULL REFERENCES notes(note_id) ON DELETE CASCADE,
                        rel_path TEXT NOT NULL,
                        note_title TEXT NOT NULL,
                        chunk_index INTEGER NOT NULL,
                        section_heading TEXT NOT NULL,
                        tags_json TEXT NOT NULL,
                        links_json TEXT NOT NULL,
                        content TEXT NOT NULL,
                        char_len INTEGER NOT NULL,
                        line_start INTEGER NOT NULL,
                        line_end INTEGER NOT NULL,
                        embedding BLOB,
                        embedding_dim INTEGER NOT NULL DEFAULT 384,
                        embedding_kind TEXT NOT NULL DEFAULT 'local_ngram_v1',
                        UNIQUE(note_id, chunk_index)
                    );

                    CREATE INDEX IF NOT EXISTS idx_chunks_vault
                        ON chunks(vault_key, note_id);

                    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                        title,
                        section_heading,
                        tags,
                        rel_path,
                        content,
                        tokenize='unicode61 remove_diacritics 2'
                    );

                    CREATE TABLE IF NOT EXISTS note_links (
                        vault_key TEXT NOT NULL,
                        source_note_id INTEGER NOT NULL REFERENCES notes(note_id) ON DELETE CASCADE,
                        source_rel_path TEXT NOT NULL,
                        target_norm TEXT NOT NULL,
                        raw_target TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_note_links_target
                        ON note_links(vault_key, target_norm);
                    CREATE INDEX IF NOT EXISTS idx_note_links_source
                        ON note_links(vault_key, source_rel_path);
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def _assert_db_outside_vault(self, vault_root: Path) -> None:
        canon_root = vault_root.resolve()
        try:
            common = os.path.commonpath([str(canon_root), str(self.db_path)])
            if common == str(canon_root):
                raise RuntimeError(
                    "Bloqueio de segurança VAULT_READ_ONLY: vault_rag.db nunca pode ficar dentro do Vault."
                )
        except ValueError:
            pass

    def _detect_local_ollama_embed_model(self) -> str | None:
        """Detect an installed loopback Ollama embedding model without delaying chat."""
        if not self.use_ollama_embed:
            return None
        explicit = (os.environ.get("JARVIS_OLLAMA_EMBED_MODEL") or "").strip()
        if explicit:
            return explicit
        now = time.monotonic()
        if now - float(_OLLAMA_MODEL_CACHE.get("ts", 0.0)) < 30.0:
            return _OLLAMA_MODEL_CACHE.get("model")

        detected: str | None = None
        try:
            resp = httpx.get(f"{self.ollama_url}/api/tags", timeout=0.35)
            if resp.status_code == 200:
                payload = resp.json()
                models = [
                    str(item.get("name", "")).strip()
                    for item in (payload.get("models") or [])
                    if isinstance(item, dict)
                ]
                for prefix in PREFERRED_OLLAMA_EMBED_PREFIXES:
                    for name in models:
                        if name.lower().startswith(prefix):
                            detected = name
                            break
                    if detected:
                        break
        except Exception:
            detected = None

        _OLLAMA_MODEL_CACHE["ts"] = now
        _OLLAMA_MODEL_CACHE["model"] = detected
        return detected

    def _embed_via_ollama_batch(self, texts: list[str], model: str) -> list[np.ndarray] | None:
        if not texts:
            return []
        try:
            resp = httpx.post(
                f"{self.ollama_url}/api/embed",
                json={"model": model, "input": texts},
                timeout=8.0,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            raw_vecs = data.get("embeddings")
            if not isinstance(raw_vecs, list) or len(raw_vecs) != len(texts):
                return None
            out: list[np.ndarray] = []
            for rv in raw_vecs:
                arr = np.asarray(rv, dtype=np.float32)
                norm = float(np.linalg.norm(arr))
                if norm > 1e-8:
                    arr /= norm
                out.append(arr)
            return out
        except Exception:
            return None

    def _scan_vault_files(self, canon_root: Path) -> list[tuple[str, Path, os.stat_result]]:
        """Safely scan read-only Markdown files in canon_root skipping symlinks & junctions."""
        results: list[tuple[str, Path, os.stat_result]] = []
        canon_root_str = str(canon_root)
        visited_dirs: set[str] = {os.path.normcase(canon_root_str)}

        for current_root, dirnames, filenames in os.walk(canon_root, topdown=True, followlinks=False):
            # Prune hidden/system/symlink/junction/escaping directories strictly
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                if d in IGNORED_DIR_NAMES or d.startswith("."):
                    continue
                sub = Path(current_root) / d
                if is_symlink_or_junction(sub):
                    continue
                try:
                    resolved_sub = str(sub.resolve())
                    if os.path.commonpath([canon_root_str, resolved_sub]) != canon_root_str:
                        continue
                    norm_sub = os.path.normcase(resolved_sub)
                    if norm_sub in visited_dirs:
                        continue
                    visited_dirs.add(norm_sub)
                    kept_dirs.append(d)
                except OSError:
                    continue
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                if not fname.lower().endswith(".md"):
                    continue
                fpath = Path(current_root) / fname
                if is_symlink_or_junction(fpath):
                    continue
                try:
                    resolved_file = fpath.resolve()
                    if os.path.commonpath([canon_root_str, str(resolved_file)]) != canon_root_str:
                        continue
                    st = os.lstat(str(resolved_file))
                    rel_path = resolved_file.relative_to(canon_root).as_posix()
                    results.append((rel_path, resolved_file, st))
                except OSError:
                    continue

        return results

    def _delete_note_chunks_fts(self, conn: sqlite3.Connection, note_id: int) -> None:
        chunk_rows = conn.execute(
            "SELECT chunk_id FROM chunks WHERE note_id = ?",
            (note_id,),
        ).fetchall()
        for row in chunk_rows:
            conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (row["chunk_id"],))

    def get_status(
        self,
        vault_path_override: str | Path | None = None,
        scan_disk: bool = True,
    ) -> VaultRagStatus:
        vault = resolve_active_vault_state(vault_path_override)
        if vault.state == "unconfigured":
            return VaultRagStatus(
                vault_state="unconfigured",
                vault_name=None,
                display_location=None,
                vault_key=None,
                index_status="unconfigured",
                indexed_notes=0,
                total_vault_notes=0,
                indexed_chunks=0,
                embedding_mode=LOCAL_EMBED_KIND,
                embedding_model=None,
                last_sync_ts=None,
                last_duration_ms=None,
                needs_reindex=False,
                read_only=True,
                error_message=None,
            )
        if vault.state == "error" or vault.canonical_root is None or vault.vault_key is None:
            return VaultRagStatus(
                vault_state="error",
                vault_name=vault.vault_name,
                display_location=vault.configured_path,
                vault_key=vault.vault_key,
                index_status="error",
                indexed_notes=0,
                total_vault_notes=0,
                indexed_chunks=0,
                embedding_mode=LOCAL_EMBED_KIND,
                embedding_model=None,
                last_sync_ts=None,
                last_duration_ms=None,
                needs_reindex=False,
                read_only=True,
                error_message=vault.error_message,
            )

        with self._lock:
            conn = self._connect()
            try:
                vrow = conn.execute(
                    "SELECT * FROM vaults WHERE vault_key = ?",
                    (vault.vault_key,),
                ).fetchone()
                note_rows = conn.execute(
                    "SELECT rel_path, mtime_ns, size_bytes FROM notes WHERE vault_key = ?",
                    (vault.vault_key,),
                ).fetchall()
                chunk_cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM chunks WHERE vault_key = ?",
                    (vault.vault_key,),
                ).fetchone()
            finally:
                conn.close()

        indexed_map = {
            r["rel_path"]: (int(r["mtime_ns"]), int(r["size_bytes"]))
            for r in note_rows
        }
        indexed_notes = len(indexed_map)
        indexed_chunks = int(chunk_cnt_row["cnt"] if chunk_cnt_row else 0)
        total_vault_notes = indexed_notes
        needs_reindex = vrow is None

        if scan_disk:
            scanned = self._scan_vault_files(vault.canonical_root)
            total_vault_notes = len(scanned)
            if vrow is None and total_vault_notes > 0:
                needs_reindex = True
            else:
                disk_map = {
                    rel: (
                        int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                        int(st.st_size),
                    )
                    for rel, _p, st in scanned
                }
                if set(disk_map.keys()) != set(indexed_map.keys()):
                    needs_reindex = True
                else:
                    for rel, meta in disk_map.items():
                        if indexed_map.get(rel) != meta:
                            needs_reindex = True
                            break

        if vrow is None:
            index_status = "not_indexed"
            embedding_mode = LOCAL_EMBED_KIND
            embedding_model = None
            last_sync_ts = None
            last_duration_ms = None
            last_error = None
        else:
            embedding_mode = str(vrow["embedding_mode"] or LOCAL_EMBED_KIND)
            embedding_model = vrow["embedding_model"]
            last_sync_ts = float(vrow["last_sync_ts"]) if vrow["last_sync_ts"] is not None else None
            last_duration_ms = float(vrow["last_duration_ms"]) if vrow["last_duration_ms"] is not None else None
            last_error = vrow["last_error"]
            if last_error == "CANCELLED":
                index_status = "cancelled"
            elif needs_reindex:
                index_status = "stale"
            else:
                index_status = "indexed"

        return VaultRagStatus(
            vault_state="connected",
            vault_name=vault.vault_name,
            display_location=vault.configured_path,
            vault_key=vault.vault_key,
            index_status=index_status,
            indexed_notes=indexed_notes,
            total_vault_notes=total_vault_notes,
            indexed_chunks=indexed_chunks,
            embedding_mode=embedding_mode,
            embedding_model=embedding_model,
            last_sync_ts=last_sync_ts,
            last_duration_ms=last_duration_ms,
            needs_reindex=needs_reindex,
            read_only=True,
            error_message=None if last_error in (None, "CANCELLED") else str(last_error),
        )

    def sync_vault(
        self,
        vault_path_override: str | Path | None = None,
        force: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Incrementally (or fully when force=True) index the active read-only Obsidian Vault."""
        started = time.perf_counter()
        vault = resolve_active_vault_state(vault_path_override)
        if vault.state != "connected" or vault.canonical_root is None or vault.vault_key is None:
            status = self.get_status(vault_path_override=vault_path_override, scan_disk=False)
            return {
                "ok": False,
                "cancelled": False,
                "added": 0,
                "updated": 0,
                "unchanged": 0,
                "deleted": 0,
                "skipped_invalid": 0,
                "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "status": status.to_dict(),
                "error": vault.error_message or "Nenhum Vault associado.",
            }

        self._assert_db_outside_vault(vault.canonical_root)
        vault_key = vault.vault_key
        if cancel_event is not None:
            ev = cancel_event
        else:
            ev = _get_cancel_event(vault_key)
            ev.clear()

        ollama_model = self._detect_local_ollama_embed_model()
        embedding_kind = f"ollama:{ollama_model}" if ollama_model else LOCAL_EMBED_KIND

        scanned = self._scan_vault_files(vault.canonical_root)
        disk_paths = {rel for rel, _p, _st in scanned}

        added = 0
        updated = 0
        unchanged = 0
        deleted = 0
        skipped_invalid = 0
        cancelled = False

        with self._lock:
            conn = self._connect()
            try:
                if force:
                    # Clean full rebuild strictly for this vault_key
                    chunk_rows = conn.execute(
                        "SELECT chunk_id FROM chunks WHERE vault_key = ?",
                        (vault_key,),
                    ).fetchall()
                    for r in chunk_rows:
                        conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (r["chunk_id"],))
                    conn.execute("DELETE FROM note_links WHERE vault_key = ?", (vault_key,))
                    conn.execute("DELETE FROM chunks WHERE vault_key = ?", (vault_key,))
                    conn.execute("DELETE FROM notes WHERE vault_key = ?", (vault_key,))
                    conn.commit()

                existing_rows = conn.execute(
                    """
                    SELECT note_id, rel_path, mtime_ns, size_bytes, content_sha256
                    FROM notes WHERE vault_key = ?
                    """,
                    (vault_key,),
                ).fetchall()
                existing_by_rel = {row["rel_path"]: dict(row) for row in existing_rows}

                # Remove notes that no longer exist on disk
                for rel, old_row in existing_by_rel.items():
                    if rel not in disk_paths:
                        self._delete_note_chunks_fts(conn, int(old_row["note_id"]))
                        conn.execute("DELETE FROM notes WHERE note_id = ?", (old_row["note_id"],))
                        deleted += 1

                for rel_path, full_path, st in scanned:
                    if ev.is_set():
                        cancelled = True
                        break

                    mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                    size_bytes = int(st.st_size)

                    if size_bytes > MAX_NOTE_BYTES:
                        skipped_invalid += 1
                        continue

                    old_row = existing_by_rel.get(rel_path)
                    if (
                        not force
                        and old_row is not None
                        and int(old_row["mtime_ns"]) == mtime_ns
                        and int(old_row["size_bytes"]) == size_bytes
                    ):
                        unchanged += 1
                        continue

                    try:
                        with open(full_path, "rb") as f:
                            raw_bytes = f.read(MAX_NOTE_BYTES + 1)
                        if len(raw_bytes) > MAX_NOTE_BYTES:
                            skipped_invalid += 1
                            continue
                    except OSError:
                        skipped_invalid += 1
                        continue

                    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
                    if (
                        not force
                        and old_row is not None
                        and old_row["content_sha256"] == content_sha256
                    ):
                        conn.execute(
                            "UPDATE notes SET mtime_ns = ?, size_bytes = ?, updated_ts = ? WHERE note_id = ?",
                            (mtime_ns, size_bytes, time.time(), old_row["note_id"]),
                        )
                        unchanged += 1
                        continue

                    parsed = parse_markdown_note(vault.canonical_root, full_path, raw_bytes, st)
                    if parsed is None:
                        if old_row is not None:
                            self._delete_note_chunks_fts(conn, int(old_row["note_id"]))
                            conn.execute("DELETE FROM notes WHERE note_id = ?", (old_row["note_id"],))
                            deleted += 1
                        skipped_invalid += 1
                        continue

                    note_chunks = chunk_markdown_note(parsed)
                    tags_json = json.dumps(parsed.tags, ensure_ascii=False)
                    links_json = json.dumps(parsed.links, ensure_ascii=False)
                    fm_json = json.dumps(parsed.frontmatter, ensure_ascii=False)
                    now_ts = time.time()

                    if old_row is not None:
                        note_id = int(old_row["note_id"])
                        self._delete_note_chunks_fts(conn, note_id)
                        conn.execute("DELETE FROM chunks WHERE note_id = ?", (note_id,))
                        conn.execute("DELETE FROM note_links WHERE source_note_id = ?", (note_id,))
                        conn.execute(
                            """
                            UPDATE notes
                            SET title = ?, tags_json = ?, links_json = ?, frontmatter_json = ?,
                                mtime_ns = ?, size_bytes = ?, content_sha256 = ?, char_count = ?, updated_ts = ?
                            WHERE note_id = ?
                            """,
                            (
                                parsed.title,
                                tags_json,
                                links_json,
                                fm_json,
                                parsed.mtime_ns,
                                parsed.size_bytes,
                                parsed.content_sha256,
                                len(parsed.body),
                                now_ts,
                                note_id,
                            ),
                        )
                        updated += 1
                    else:
                        cur = conn.execute(
                            """
                            INSERT INTO notes (
                                vault_key, rel_path, title, tags_json, links_json, frontmatter_json,
                                mtime_ns, size_bytes, content_sha256, char_count, updated_ts
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                vault_key,
                                parsed.rel_path,
                                parsed.title,
                                tags_json,
                                links_json,
                                fm_json,
                                parsed.mtime_ns,
                                parsed.size_bytes,
                                parsed.content_sha256,
                                len(parsed.body),
                                now_ts,
                            ),
                        )
                        note_id = int(cur.lastrowid)
                        added += 1

                    # Populate outgoing wikilink targets for 1-hop graph expansion
                    for raw_target in parsed.links:
                        target_norm = _fold_text(Path(raw_target).stem or raw_target)
                        if target_norm:
                            conn.execute(
                                """
                                INSERT INTO note_links (vault_key, source_note_id, source_rel_path, target_norm, raw_target)
                                VALUES (?, ?, ?, ?, ?)
                                """,
                                (vault_key, note_id, parsed.rel_path, target_norm, raw_target),
                            )

                    # Compute embeddings (optional loopback Ollama or local 384-dim vectors)
                    embed_inputs = [
                        f"{parsed.title}\n{c.section_heading}\n{' '.join(parsed.tags)}\n{c.content}"
                        for c in note_chunks
                    ]
                    ollama_vecs = (
                        self._embed_via_ollama_batch(embed_inputs, ollama_model)
                        if ollama_model and embed_inputs
                        else None
                    )
                    if ollama_model and ollama_vecs is None:
                        # Fall back cleanly to local vectors if Ollama fails mid-run
                        chunk_embed_kind = LOCAL_EMBED_KIND
                    else:
                        chunk_embed_kind = embedding_kind if ollama_vecs is not None else LOCAL_EMBED_KIND

                    tags_text = " ".join(parsed.tags)
                    for idx_c, chunk in enumerate(note_chunks):
                        vec = (
                            ollama_vecs[idx_c]
                            if ollama_vecs is not None
                            else _compute_local_embedding(embed_inputs[idx_c])
                        )
                        c_cur = conn.execute(
                            """
                            INSERT INTO chunks (
                                vault_key, note_id, rel_path, note_title, chunk_index, section_heading,
                                tags_json, links_json, content, char_len, line_start, line_end,
                                embedding, embedding_dim, embedding_kind
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                vault_key,
                                note_id,
                                parsed.rel_path,
                                parsed.title,
                                chunk.chunk_index,
                                chunk.section_heading,
                                tags_json,
                                links_json,
                                chunk.content,
                                len(chunk.content),
                                chunk.line_start,
                                chunk.line_end,
                                vec.astype(np.float32).tobytes(),
                                int(vec.shape[0]),
                                chunk_embed_kind,
                            ),
                        )
                        chunk_id = int(c_cur.lastrowid)
                        conn.execute(
                            """
                            INSERT INTO chunks_fts (rowid, title, section_heading, tags, rel_path, content)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (
                                chunk_id,
                                parsed.title,
                                chunk.section_heading,
                                tags_text,
                                parsed.rel_path,
                                chunk.content,
                            ),
                        )

                duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
                n_cnt = conn.execute(
                    "SELECT COUNT(*) FROM notes WHERE vault_key = ?",
                    (vault_key,),
                ).fetchone()[0]
                c_cnt = conn.execute(
                    "SELECT COUNT(*) FROM chunks WHERE vault_key = ?",
                    (vault_key,),
                ).fetchone()[0]
                kind_row = conn.execute(
                    "SELECT embedding_kind FROM chunks WHERE vault_key = ? LIMIT 1",
                    (vault_key,),
                ).fetchone()
                actual_kind = str(kind_row[0]) if kind_row else LOCAL_EMBED_KIND
                actual_model = actual_kind.split(":", 1)[1] if actual_kind.startswith("ollama:") else None

                conn.execute(
                    """
                    INSERT INTO vaults (
                        vault_key, root_path, last_sync_ts, total_notes, total_chunks,
                        embedding_mode, embedding_model, last_error, last_duration_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(vault_key) DO UPDATE SET
                        root_path = excluded.root_path,
                        last_sync_ts = excluded.last_sync_ts,
                        total_notes = excluded.total_notes,
                        total_chunks = excluded.total_chunks,
                        embedding_mode = excluded.embedding_mode,
                        embedding_model = excluded.embedding_model,
                        last_error = excluded.last_error,
                        last_duration_ms = excluded.last_duration_ms
                    """,
                    (
                        vault_key,
                        vault.configured_path or "",
                        time.time(),
                        int(n_cnt),
                        int(c_cnt),
                        actual_kind,
                        actual_model,
                        "CANCELLED" if cancelled else None,
                        duration_ms,
                    ),
                )
                conn.commit()
            finally:
                conn.close()

        status = self.get_status(vault_path_override=vault_path_override, scan_disk=False)
        logger.info(
            "[OBSIDIAN RAG] sync vault_key=%s mode=%s added=%d updated=%d unchanged=%d deleted=%d skipped=%d cancelled=%s duration_ms=%.2f",
            vault_key[:8],
            status.embedding_mode,
            added,
            updated,
            unchanged,
            deleted,
            skipped_invalid,
            cancelled,
            duration_ms,
        )
        return {
            "ok": not cancelled,
            "cancelled": cancelled,
            "added": added,
            "updated": updated,
            "unchanged": unchanged,
            "deleted": deleted,
            "skipped_invalid": skipped_invalid,
            "duration_ms": duration_ms,
            "status": status.to_dict(),
        }

    def _build_fts_queries(self, query: str) -> tuple[str, str]:
        """Build safe (AND-preferred, OR-recall) FTS5 MATCH strings."""
        raw_terms = []
        seen: set[str] = set()
        for tok in _tokenize_terms(query, keep_stopwords=False):
            if tok not in seen and len(tok) >= 2:
                seen.add(tok)
                raw_terms.append(tok)
        if not raw_terms:
            for tok in re.findall(r"[a-z0-9_]{2,}", _fold_text(query)):
                if tok not in seen:
                    seen.add(tok)
                    raw_terms.append(tok)
        if not raw_terms:
            return "", ""
        terms = [f'"{t}"*' if len(t) >= 4 else f'"{t}"' for t in raw_terms[:10]]
        and_q = " AND ".join(terms[:6]) if len(terms) > 1 else terms[0]
        or_q = " OR ".join(terms)
        return and_q, or_q

    def _extract_best_excerpt(self, content: str, query_terms: list[str], max_chars: int = 340) -> str:
        text = re.sub(r"\n{3,}", "\n\n", (content or "").strip())
        if len(text) <= max_chars:
            return text
        folded = _fold_text(text)
        best_pos = -1
        for term in query_terms:
            if len(term) < 3:
                continue
            pos = folded.find(term)
            if pos >= 0:
                best_pos = pos
                break
        if best_pos <= 0:
            return text[:max_chars].rsplit(" ", 1)[0].strip() + "..."
        start = max(0, best_pos - max_chars // 3)
        end = min(len(text), start + max_chars)
        snippet = text[start:end].strip()
        if start > 0:
            snippet = "..." + snippet
        if end < len(text):
            snippet = snippet + "..."
        return snippet

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        vault_path_override: str | Path | None = None,
        auto_sync: bool = True,
        min_score: float = 0.0,
        max_per_note: int = 2,
    ) -> dict[str, Any]:
        """Run hybrid FTS5 BM25 + vector cosine + 1-hop [[Wikilink]] graph search."""
        started = time.perf_counter()
        vault = resolve_active_vault_state(vault_path_override)
        if vault.state != "connected" or vault.vault_key is None or vault.canonical_root is None:
            status = self.get_status(vault_path_override=vault_path_override, scan_disk=False)
            return {
                "hits": [],
                "status": status.to_dict(),
                "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
            }

        vault_key = vault.vault_key
        if auto_sync:
            cur_status = self.get_status(vault_path_override=vault_path_override, scan_disk=True)
            if cur_status.needs_reindex or cur_status.index_status in ("not_indexed", "stale"):
                self.sync_vault(vault_path_override=vault_path_override, force=False)

        clean_query = (query or "").strip()
        if not clean_query:
            status = self.get_status(vault_path_override=vault_path_override, scan_disk=False)
            return {
                "hits": [],
                "status": status.to_dict(),
                "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
            }

        query_terms = _tokenize_terms(clean_query, keep_stopwords=False)
        query_folded = _fold_text(clean_query)
        and_q, or_q = self._build_fts_queries(clean_query)
        local_q_vec = _compute_local_embedding(clean_query)

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT chunk_id, note_id, rel_path, note_title, chunk_index, section_heading,
                           tags_json, links_json, content, line_start, line_end,
                           embedding, embedding_dim, embedding_kind
                    FROM chunks
                    WHERE vault_key = ?
                    """,
                    (vault_key,),
                ).fetchall()
                if not rows:
                    status = self.get_status(vault_path_override=vault_path_override, scan_disk=False)
                    return {
                        "hits": [],
                        "status": status.to_dict(),
                        "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                    }

                fts_scores: dict[int, float] = {}
                for q_idx, fts_q in enumerate((and_q, or_q)):
                    if not fts_q:
                        continue
                    try:
                        fts_rows = conn.execute(
                            """
                            SELECT c.chunk_id, bm25(chunks_fts, 4.0, 2.5, 2.0, 1.5, 1.0) AS rank_score
                            FROM chunks_fts
                            JOIN chunks c ON c.chunk_id = chunks_fts.rowid
                            WHERE c.vault_key = ? AND chunks_fts MATCH ?
                            ORDER BY rank_score
                            LIMIT 60
                            """,
                            (vault_key, fts_q),
                        ).fetchall()
                        for fr in fts_rows:
                            cid = int(fr["chunk_id"])
                            bm25_mag = max(0.0, -float(fr["rank_score"]))
                            # Normalize monotonically into (0, 1]; AND query gets a precision boost
                            norm_bm25 = bm25_mag / (bm25_mag + 3.5)
                            weighted = norm_bm25 * (1.0 if q_idx == 0 else 0.78)
                            if weighted > fts_scores.get(cid, 0.0):
                                fts_scores[cid] = weighted
                    except sqlite3.Error:
                        continue

                links_rows = conn.execute(
                    "SELECT source_note_id, source_rel_path, target_norm FROM note_links WHERE vault_key = ?",
                    (vault_key,),
                ).fetchall()
            finally:
                conn.close()

        # Optional Ollama query vector ONLY when chunks actually carry Ollama embeddings
        ollama_q_vec: np.ndarray | None = None
        first_kind = str(rows[0]["embedding_kind"] or LOCAL_EMBED_KIND)
        if first_kind.startswith("ollama:") and self.use_ollama_embed:
            embed_model = first_kind.split(":", 1)[1]
            vecs = self._embed_via_ollama_batch([clean_query], embed_model)
            if vecs:
                ollama_q_vec = vecs[0]

        # Vectorized cosine similarity across compatible vectors
        vec_scores: dict[int, float] = {}
        target_kind = first_kind if ollama_q_vec is not None else LOCAL_EMBED_KIND
        target_q_vec = ollama_q_vec if ollama_q_vec is not None else local_q_vec

        compatible_cids: list[int] = []
        compatible_vecs: list[np.ndarray] = []
        for r in rows:
            blob = r["embedding"]
            if not blob:
                continue
            r_kind = str(r["embedding_kind"] or LOCAL_EMBED_KIND)
            r_dim = int(r["embedding_dim"] or 0)
            if r_kind == target_kind and r_dim == int(target_q_vec.shape[0]):
                arr = np.frombuffer(blob, dtype=np.float32)
                if arr.shape[0] == target_q_vec.shape[0]:
                    compatible_cids.append(int(r["chunk_id"]))
                    compatible_vecs.append(arr)
            elif target_kind == LOCAL_EMBED_KIND and r_kind != LOCAL_EMBED_KIND:
                # Recompute on-the-fly fallback vector if chunk was Ollama-indexed offline
                compatible_cids.append(int(r["chunk_id"]))
                compatible_vecs.append(
                    _compute_local_embedding(f"{r['note_title']}\n{r['section_heading']}\n{r['content']}")
                )

        if compatible_vecs:
            mat = np.vstack(compatible_vecs)
            sims = mat @ target_q_vec
            for cid, sim in zip(compatible_cids, sims.tolist()):
                vec_scores[cid] = max(0.0, float(sim))

        # Score base candidates before 1-hop [[Wikilink]] graph expansion
        note_stem_to_ids: dict[str, set[int]] = {}
        chunks_by_cid: dict[int, sqlite3.Row] = {}
        base_scores: dict[int, tuple[float, str, int]] = {}

        for r in rows:
            cid = int(r["chunk_id"])
            chunks_by_cid[cid] = r
            nid = int(r["note_id"])
            rel_path = str(r["rel_path"])
            stem_norm = _fold_text(Path(rel_path).stem)
            rel_no_ext = _fold_text(rel_path[:-3] if rel_path.lower().endswith(".md") else rel_path)
            note_stem_to_ids.setdefault(stem_norm, set()).add(nid)
            note_stem_to_ids.setdefault(rel_no_ext, set()).add(nid)

            bm25_s = fts_scores.get(cid, 0.0)
            vec_s = vec_scores.get(cid, 0.0)

            title_fold = _fold_text(str(r["note_title"]))
            head_fold = _fold_text(str(r["section_heading"]))
            tags_fold = _fold_text(str(r["tags_json"]))
            content_fold = _fold_text(str(r["content"]))

            term_hits = 0
            meta_hits = 0
            for t in query_terms:
                if len(t) < 2:
                    continue
                if t in title_fold or t in head_fold or t in tags_fold:
                    meta_hits += 1
                    term_hits += 1
                elif t in content_fold:
                    term_hits += 1

            meta_bonus = min(0.28, meta_hits * 0.10)
            phrase_bonus = 0.18 if len(query_folded) >= 5 and query_folded in content_fold else 0.0
            combined = (0.48 * bm25_s) + (0.40 * vec_s) + meta_bonus + phrase_bonus

            if bm25_s > 0.05 and vec_s > 0.14:
                kind = "hybrid"
            elif bm25_s > 0.05:
                kind = "fts5_bm25"
            elif vec_s > 0.18:
                kind = "vector_semantic"
            else:
                kind = "metadata"

            base_scores[cid] = (combined, kind, term_hits)

        # 1-hop [[Wikilink]] graph expansion around top-3 seeded notes
        top_seed_cids = heapq.nlargest(3, base_scores.keys(), key=lambda c: base_scores[c][0])
        seed_note_ids = {int(chunks_by_cid[c]["note_id"]) for c in top_seed_cids if base_scores[c][0] >= 0.22}
        linked_note_ids: set[int] = set()
        if seed_note_ids and links_rows:
            for lr in links_rows:
                src_nid = int(lr["source_note_id"])
                tgt_norm = str(lr["target_norm"])
                tgt_nids = note_stem_to_ids.get(tgt_norm, set())
                if src_nid in seed_note_ids:
                    linked_note_ids.update(tgt_nids - seed_note_ids)
                if tgt_nids & seed_note_ids:
                    linked_note_ids.add(src_nid)

        final_candidates: list[tuple[float, int, str, int]] = []
        for cid, (score, kind, term_hits) in base_scores.items():
            nid = int(chunks_by_cid[cid]["note_id"])
            boosted = score
            final_kind = kind
            if nid in linked_note_ids and score >= 0.08:
                boosted = min(1.0, score + 0.12)
                if kind == "metadata":
                    final_kind = "wikilink_graph"
            if boosted >= min_score and (term_hits > 0 or vec_scores.get(cid, 0.0) >= 0.24 or nid in linked_note_ids):
                final_candidates.append((boosted, cid, final_kind, term_hits))

        final_candidates.sort(key=lambda item: item[0], reverse=True)

        # Diversity filter across notes + near-duplicate content guard
        hits: list[VaultRagSearchHit] = []
        per_note_counts: dict[str, int] = {}
        seen_signatures: set[str] = set()
        status = self.get_status(vault_path_override=vault_path_override, scan_disk=False)

        for score, cid, match_kind, _term_hits in final_candidates:
            row = chunks_by_cid[cid]
            rel_path = str(row["rel_path"])
            if per_note_counts.get(rel_path, 0) >= max_per_note:
                continue
            sig = hashlib.sha1(str(row["content"])[:220].encode("utf-8", errors="ignore")).hexdigest()[:12]
            if sig in seen_signatures:
                continue
            seen_signatures.add(sig)
            per_note_counts[rel_path] = per_note_counts.get(rel_path, 0) + 1

            try:
                tags = json.loads(row["tags_json"] or "[]")
            except Exception:
                tags = []
            try:
                links = json.loads(row["links_json"] or "[]")
            except Exception:
                links = []

            origin = "vault_associado" if vault.is_external else "vault_interno"
            hits.append(
                VaultRagSearchHit(
                    rel_path=rel_path,
                    note_title=str(row["note_title"]),
                    section_heading=str(row["section_heading"]),
                    excerpt=self._extract_best_excerpt(str(row["content"]), query_terms),
                    score=float(score),
                    match_kind=match_kind,
                    source_origin=origin,
                    tags=[str(x) for x in tags],
                    links=[str(x) for x in links],
                    line_start=int(row["line_start"] or 1),
                    line_end=int(row["line_end"] or 1),
                    embedding_mode=status.embedding_mode,
                )
            )
            if len(hits) >= limit:
                break

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        logger.info(
            "[OBSIDIAN RAG] search vault_key=%s mode=%s hits=%d top_score=%.3f latency_ms=%.2f",
            vault_key[:8],
            status.embedding_mode,
            len(hits),
            hits[0].score if hits else 0.0,
            latency_ms,
        )
        return {
            "hits": hits,
            "status": status.to_dict(),
            "latency_ms": latency_ms,
        }

    def retrieve_for_chat(
        self,
        prompt: str,
        *,
        limit: int = 5,
        max_context_chars: int = 4800,
        min_relevance_score: float = 0.24,
        vault_path_override: str | Path | None = None,
    ) -> VaultRagRetrievalResult:
        """Relevance-gated RAG retrieval specifically shaped for natural JARVIS chat prompts."""
        started = time.perf_counter()
        should_search, gate_reason = should_search_vault_prompt(prompt)
        status = self.get_status(vault_path_override=vault_path_override, scan_disk=False)

        if not should_search:
            return VaultRagRetrievalResult(
                searched=False,
                relevant=False,
                reason=gate_reason,
                vault_status=status,
                hits=[],
                formatted_context="",
                latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            )

        if status.vault_state != "connected":
            return VaultRagRetrievalResult(
                searched=False,
                relevant=False,
                reason=f"vault_{status.vault_state}",
                vault_status=status,
                hits=[],
                formatted_context="",
                latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            )

        search_res = self.search(
            prompt,
            limit=limit,
            vault_path_override=vault_path_override,
            auto_sync=True,
            min_score=min_relevance_score,
            max_per_note=2,
        )
        raw_hits: list[VaultRagSearchHit] = list(search_res.get("hits") or [])
        updated_status_dict = search_res.get("status") or status.to_dict()
        updated_status = VaultRagStatus(**updated_status_dict)

        # Require either strong top score OR explicit personal-notes intent with a modest score
        threshold = 0.16 if gate_reason == "personal_knowledge_cue" else min_relevance_score
        filtered_hits = [h for h in raw_hits if h.score >= threshold]

        # Meta-vault fallback: e.g. "Que novidades existem sobre uma tecnologia documentada no Obsidian?"
        if not filtered_hits and gate_reason == "personal_knowledge_cue":
            folded_q = _fold_text(prompt)
            meta_vault_ref = any(
                cue in folded_q
                for cue in (
                    "uma tecnologia",
                    "alguma tecnologia",
                    "ja tenho documentad",
                    "tenho documentad",
                    "documentado no obsidian",
                    "documentada no obsidian",
                    "no meu vault",
                    "nas minhas notas",
                )
            )
            if meta_vault_ref and updated_status.vault_key:
                with self._lock:
                    conn = self._connect()
                    try:
                        meta_rows = conn.execute(
                            """
                            SELECT c.rel_path, c.note_title, c.section_heading, c.tags_json,
                                   c.links_json, c.content, c.line_start, c.line_end
                            FROM chunks c
                            JOIN notes n ON n.note_id = c.note_id
                            WHERE c.vault_key = ? AND c.chunk_index = 0
                            ORDER BY n.char_count DESC, n.updated_ts DESC
                            LIMIT ?
                            """,
                            (updated_status.vault_key, min(limit, 3)),
                        ).fetchall()
                    finally:
                        conn.close()
                for mr in meta_rows:
                    try:
                        m_tags = json.loads(mr["tags_json"] or "[]")
                    except Exception:
                        m_tags = []
                    try:
                        m_links = json.loads(mr["links_json"] or "[]")
                    except Exception:
                        m_links = []
                    origin = "vault_associado"
                    filtered_hits.append(
                        VaultRagSearchHit(
                            rel_path=str(mr["rel_path"]),
                            note_title=str(mr["note_title"]),
                            section_heading=str(mr["section_heading"]),
                            excerpt=str(mr["content"] or "")[:340],
                            score=0.45,
                            match_kind="metadata",
                            source_origin=origin,
                            tags=[str(x) for x in m_tags],
                            links=[str(x) for x in m_links],
                            line_start=int(mr["line_start"] or 1),
                            line_end=int(mr["line_end"] or 1),
                            embedding_mode=updated_status.embedding_mode,
                        )
                    )

        if not filtered_hits:
            return VaultRagRetrievalResult(
                searched=True,
                relevant=False,
                reason="below_relevance_threshold",
                vault_status=updated_status,
                hits=[],
                formatted_context="",
                latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            )

        blocks: list[str] = []
        used_chars = 0
        kept_hits: list[VaultRagSearchHit] = []
        for idx, hit in enumerate(filtered_hits, start=1):
            tags_str = f" | tags: {', '.join(hit.tags[:5])}" if hit.tags else ""
            header = (
                f"[{idx}] Nota: {hit.note_title} ({hit.rel_path})\n"
                f"Secção: {hit.section_heading} (L{hit.line_start}-L{hit.line_end}) | "
                f"relevância: {hit.score:.2f} | modo: {hit.match_kind}{tags_str}\n"
            )
            block = header + hit.excerpt.strip()
            if kept_hits and used_chars + len(block) + 4 > max_context_chars:
                break
            blocks.append(block)
            kept_hits.append(hit)
            used_chars += len(block) + 4

        context_text = (
            f"### CONTEXTO RECUPERADO DO VAULT OBSIDIAN ({updated_status.vault_name or 'Vault'})\n"
            "As passagens abaixo foram recuperadas em modo só-leitura diretamente das notas do utilizador.\n"
            "Distingue sempre explicitamente factos presentes nestas notas (citando título e caminho) "
            "de qualquer inferência, resumo ou extrapolação tua. Não inventes conteúdo nem ligações que não estejam aqui.\n\n"
            + "\n\n---\n\n".join(blocks)
        )
        return VaultRagRetrievalResult(
            searched=True,
            relevant=True,
            reason=gate_reason,
            vault_status=updated_status,
            hits=kept_hits,
            formatted_context=context_text,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
        )


_DEFAULT_SERVICE: ObsidianRagService | None = None


def get_obsidian_rag_service() -> ObsidianRagService:
    global _DEFAULT_SERVICE
    env_db = (os.environ.get("JARVIS_OBSIDIAN_RAG_DB_PATH") or "").strip()
    if _DEFAULT_SERVICE is None or (env_db and Path(env_db).resolve() != _DEFAULT_SERVICE.db_path):
        _DEFAULT_SERVICE = ObsidianRagService()
    return _DEFAULT_SERVICE
