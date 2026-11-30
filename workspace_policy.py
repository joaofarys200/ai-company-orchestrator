from __future__ import annotations

import ctypes
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote


_DEFAULT_BASE_DIR = os.path.abspath(
    os.environ.get("JARVIS_PROJECT_ROOT") or os.path.dirname(os.path.abspath(__file__))
)
BASE_DIR = _DEFAULT_BASE_DIR
WORKSPACE_ROOT = os.path.realpath(os.path.abspath(BASE_DIR))

COMMAND_BLOCKLIST = [
    (r"\b(remove-item|rm|rmdir|rd|del|erase)\b", "file deletion command"),
    (
        r"\b(set-content|add-content|out-file|clear-content|new-item|move-item|rename-item|copy-item|start-process)\b",
        "powershell file mutation or process launch command",
    ),
    (r"\b(mv|move|cp|copy|xcopy|robocopy|ren|rename|mkdir|md|touch|tee)\b", "filesystem mutation command"),
    (r"\[(system\.)?io\.(file|directory|path)\]\s*::", ".NET filesystem API invocation"),
    (r"\b(taskkill|stop-process)\b", "process termination command"),
    (r"\b(shutdown|restart-computer)\b", "system shutdown/restart command"),
    (r"\b(format|diskpart|bcdedit)\b", "disk/system modification command"),
    (r"\b(reg\s+delete|sc\s+delete)\b", "registry/service deletion command"),
    (r"\b(takeown|icacls|mklink|fsutil|attrib)\b", "permission/ownership/link command"),
    (r"\bgit\s+reset\s+--hard\b", "destructive git reset"),
    (r"\bgit\s+clean\b", "destructive git clean"),
    (r"\bdocker\s+system\s+prune\b", "destructive docker prune"),
]

_BLOCKED_SHELL_EXECUTABLES = {
    "cmd",
    "powershell",
    "pwsh",
    "wscript",
    "cscript",
    "mshta",
    "rundll32",
    "regsvr32",
    "certutil",
    "bitsadmin",
    "bash",
    "sh",
    "zsh",
    "fish",
}

ALLOWED_EXECUTABLES = frozenset(
    {
        "python",
        "python3",
        "pytest",
        "npm",
        "npx",
        "node",
        "tsc",
        "vite",
        "cargo",
        "rustc",
        "git",
        "get-childitem",
    }
)

SAFE_GIT_SUBCOMMANDS = frozenset(
    {"status", "diff", "log", "show", "branch", "rev-parse", "--version", "-v"}
)

_BLOCKED_PYTHON_MODULES = frozenset(
    {"runpy", "timeit", "code", "pdb", "cprofile", "profile", "trace", "doctest", "webbrowser", "pip"}
)

_SHELL_META_RE = re.compile(r"([|;&><`(){}$%]|\r|\n|\x00)")
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


def get_workspace_root() -> str:
    """Resolve the canonical workspace root dynamically from JARVIS_PROJECT_ROOT."""
    raw = (os.environ.get("JARVIS_PROJECT_ROOT") or "").strip() or _DEFAULT_BASE_DIR
    return os.path.realpath(os.path.abspath(raw))


def is_symlink_or_junction(path_value: str | os.PathLike[str]) -> bool:
    """Return True when the path is a symlink or redirected Windows NTFS junction."""
    path_str = os.fspath(path_value)
    if not path_str:
        return False
    try:
        if os.path.islink(path_str):
            return True
    except OSError:
        return True

    if os.name == "nt":
        try:
            attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path_str))
        except (AttributeError, OSError):
            return False
        if attrs != _INVALID_FILE_ATTRIBUTES and (attrs & _FILE_ATTRIBUTE_REPARSE_POINT) != 0:
            p = Path(path_str)
            parent = p.parent
            name = p.name
            if not name or str(parent) == str(p):
                return True
            try:
                canon_self = os.path.realpath(path_str)
                canon_parent = os.path.realpath(str(parent))
                expected = os.path.join(canon_parent, name)
                if os.path.normcase(canon_self) != os.path.normcase(expected):
                    return True
            except OSError:
                return True
    return False


def _canonicalize_with_nonexistent_tail(path_value: str) -> str:
    abs_path = os.path.abspath(path_value)
    p = Path(abs_path)
    missing_parts: list[str] = []
    probe = p
    while True:
        if probe.exists() or os.path.lexists(str(probe)):
            base_real = os.path.realpath(str(probe))
            if missing_parts:
                return os.path.abspath(os.path.join(base_real, *reversed(missing_parts)))
            return base_real
        parent = probe.parent
        if parent == probe:
            return abs_path
        if probe.name:
            missing_parts.append(probe.name)
        probe = parent


def _verify_no_symlinks_or_junctions(path_abs: str, anchor: str | None = None) -> None:
    p = Path(os.path.abspath(path_abs))
    if anchor:
        anchor_abs = os.path.abspath(anchor)
        try:
            if os.path.commonpath([os.path.normcase(anchor_abs), os.path.normcase(str(p))]) == os.path.normcase(anchor_abs):
                rel = os.path.relpath(str(p), anchor_abs)
                cursor = Path(anchor_abs)
                if rel != ".":
                    for part in Path(rel).parts:
                        cursor = cursor / part
                        if os.path.lexists(str(cursor)) and is_symlink_or_junction(cursor):
                            raise ValueError("Atalhos simbolicos e junctions nao sao permitidos.")
                return
        except ValueError:
            pass

    cursor = Path(p.anchor) if p.anchor else Path()
    for part in p.parts[1 if p.anchor else 0 :]:
        cursor = cursor / part
        if os.path.lexists(str(cursor)) and is_symlink_or_junction(cursor):
            raise ValueError("Atalhos simbolicos e junctions nao sao permitidos.")


def _canonical_db_candidate() -> str:
    explicit = (os.environ.get("JARVIS_CANONICAL_DB_PATH") or "").strip()
    if explicit:
        return explicit
    ws_root = get_workspace_root()
    candidate = os.path.join(ws_root, "database.db")
    if os.path.isfile(candidate):
        return candidate
    return ""


def get_configured_vault_paths() -> tuple[list[str], bool]:
    """Read associated Obsidian Vault paths dynamically from SQLite + env (fail-closed)."""
    raw_paths: list[str] = []
    fail_closed = False

    db_path_raw = _canonical_db_candidate()
    if db_path_raw:
        db_abs = os.path.abspath(db_path_raw)
        if os.path.isfile(db_abs):
            try:
                uri_path = quote(db_abs.replace("\\", "/"), safe=":/")
                conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=2.0)
                try:
                    cur = conn.execute(
                        "SELECT value FROM app_settings WHERE key = 'obsidian.vault_path' LIMIT 1"
                    )
                    row = cur.fetchone()
                    if row and row[0] and str(row[0]).strip():
                        raw_paths.append(str(row[0]).strip())
                finally:
                    conn.close()
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc).lower():
                    fail_closed = True
            except (sqlite3.Error, OSError):
                fail_closed = True

    env_vault = (os.environ.get("OBSIDIAN_VAULT_PATH") or "").strip()
    if env_vault:
        raw_paths.append(env_vault)

    if os.environ.get("JARVIS_EXTERNAL_VAULT_READ_ONLY", "").strip() == "1" and not raw_paths:
        raw_paths.append(os.path.join(get_workspace_root(), "obsidian_vault"))

    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        for variant in (os.path.abspath(raw), _canonicalize_with_nonexistent_tail(raw)):
            norm = os.path.normcase(os.path.normpath(variant))
            if norm not in seen:
                seen.add(norm)
                normalized.append(variant)

    return normalized, fail_closed


def is_vault_read_only() -> bool:
    """Return True when any external/persistent Vault binding or read-only lock is active."""
    vault_paths, fail_closed = get_configured_vault_paths()
    return bool(vault_paths or fail_closed or os.environ.get("JARVIS_EXTERNAL_VAULT_READ_ONLY", "").strip() == "1")


def path_overlaps_vault(candidate_path: str, *, include_ancestors: bool = False) -> bool:
    """Return True if candidate resolves inside, equals, or (optionally) encloses a configured Vault."""
    vault_paths, fail_closed = get_configured_vault_paths()
    if fail_closed:
        return True
    if not vault_paths:
        return False

    cand_variants = (
        os.path.normcase(os.path.normpath(os.path.abspath(candidate_path))),
        os.path.normcase(os.path.normpath(_canonicalize_with_nonexistent_tail(candidate_path))),
    )
    for vault_raw in vault_paths:
        vault_norm = os.path.normcase(os.path.normpath(vault_raw))
        for cand_norm in cand_variants:
            try:
                common = os.path.commonpath([vault_norm, cand_norm])
            except ValueError:
                continue
            if common == vault_norm:
                return True
            if include_ancestors and common == cand_norm:
                return True
    return False


def ensure_path_outside_readonly_vault(target_path: str | os.PathLike[str]) -> None:
    """Fail-closed guard for scripts/helpers writing toward obsidian_vault or configured Vaults."""
    raw = os.fspath(target_path)
    if is_vault_read_only() or path_overlaps_vault(raw):
        raise PermissionError(
            "[VAULT_READ_ONLY] O Vault do Obsidian esta protegido em modo so de leitura."
        )


def _has_unsafe_raw_path_syntax(raw_path: str) -> str | None:
    if "\x00" in raw_path:
        return "caracter nulo no caminho"
    normalized = raw_path.strip()
    if not normalized:
        return None
    if normalized.startswith(("\\\\", "//")):
        return "caminhos UNC ou de dispositivo nao sao permitidos"
    if re.match(r"^[a-zA-Z]:(?![\\/])", normalized):
        return "caminhos relativos a unidade nao sao permitidos"
    if normalized == "~" or normalized.startswith(("~/", "~\\")) or re.search(r"~\d+(?:$|[\\/])", normalized):
        return "expansao de diretorio ~ ou nomes curtos 8.3 nao sao permitidos"
    if re.search(r"(^|[\\/])\.\.([\\/]|$)", normalized):
        return "travessia de diretorio '..' nao permitida"
    colon_check = normalized[2:] if re.match(r"^[a-zA-Z]:[\\/]", normalized) else normalized
    if ":" in colon_check:
        return "fluxos ou esquemas com ':' nao sao permitidos no caminho"
    return None


def resolve_workspace_path(
    path_value: str,
    default: str = ".",
    *,
    forbid_vault: bool = False,
) -> str:
    """Resolve and confine a path inside the active workspace root, blocking symlinks/junctions."""
    ws_root = get_workspace_root()
    raw_path = path_value if path_value and isinstance(path_value, str) else default
    syntax_err = _has_unsafe_raw_path_syntax(raw_path)
    if syntax_err:
        raise ValueError(f"Acesso bloqueado: {syntax_err}.")

    joined_abs = os.path.abspath(os.path.join(ws_root, raw_path))
    _verify_no_symlinks_or_junctions(joined_abs, anchor=ws_root)
    candidate = _canonicalize_with_nonexistent_tail(joined_abs)

    if forbid_vault and (
        path_overlaps_vault(joined_abs) or path_overlaps_vault(candidate)
    ):
        raise ValueError(
            "[VAULT_READ_ONLY] Acesso bloqueado ao Vault do Obsidian em modo so de leitura."
        )

    ws_norm = os.path.normcase(ws_root)
    cand_norm = os.path.normcase(candidate)
    try:
        if os.path.commonpath([ws_norm, cand_norm]) != ws_norm:
            raise ValueError("Acesso fora do workspace nao permitido.")
    except ValueError as exc:
        if "[VAULT_READ_ONLY]" in str(exc):
            raise
        raise ValueError("Acesso fora do workspace nao permitido.") from exc

    return candidate


def _normalize_exe_stem(token: str) -> str:
    cleaned = token.strip().strip("\"'")
    base = os.path.basename(cleaned).lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1", ".com"):
        if base.endswith(ext):
            base = base[: -len(ext)]
            break
    return base


def tokenize_command_line(command: str) -> tuple[list[str] | None, str]:
    """Tokenize a command without shell interpretation, rejecting metacharacters and unclosed quotes."""
    if not command or not isinstance(command, str):
        return None, "Comando vazio ou invalido."

    stripped = command.strip()
    if not stripped:
        return None, "Comando vazio ou invalido."

    if _SHELL_META_RE.search(stripped):
        return (
            None,
            "Comando bloqueado por conter operadores, expansoes ou metacaracteres de shell.",
        )

    tokens: list[str] = []
    current: list[str] = []
    quote: str | None = None
    has_token_chars = False

    for ch in stripped:
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                current.append(ch)
            continue

        if ch in ("'", '"'):
            quote = ch
            has_token_chars = True
        elif ch.isspace():
            if has_token_chars:
                tokens.append("".join(current))
                current.clear()
                has_token_chars = False
        else:
            current.append(ch)
            has_token_chars = True

    if quote is not None:
        return None, "Comando bloqueado por aspas nao fechadas."

    if has_token_chars:
        tokens.append("".join(current))

    if not tokens:
        return None, "Comando vazio ou invalido."

    return tokens, ""


def _extract_candidate_values(token: str) -> list[str]:
    values = [token]
    if "=" in token:
        _, rhs = token.split("=", 1)
        rhs = rhs.strip().strip("\"'")
        if rhs:
            values.append(rhs)
    if token.startswith("-") and ":" in token:
        flag_part, rhs = token.split(":", 1)
        if re.match(r"^-{1,2}[A-Za-z][A-Za-z0-9_-]*$", flag_part):
            rhs = rhs.strip().strip("\"'")
            if rhs:
                values.append(rhs)
    return values


def _looks_like_path_candidate(value: str, ws_root: str) -> bool:
    if not value or value.startswith("-"):
        return False
    if "/" in value or "\\" in value or ":" in value or value in (".", ".."):
        return True
    if ".." in value or value.startswith("~") or re.search(r"~\d+", value):
        return True
    probe = os.path.abspath(os.path.join(ws_root, value))
    if os.path.lexists(probe):
        return True
    if path_overlaps_vault(probe):
        return True
    return False


def _validate_path_argument(value: str, ws_root: str) -> str | None:
    if value.lower().startswith(("http://", "https://")):
        return "URLs nao sao permitidas em comandos locais."

    syntax_err = _has_unsafe_raw_path_syntax(value)
    if syntax_err:
        return f"Comando bloqueado ({syntax_err}): {value}"

    probe_abs = os.path.abspath(os.path.join(ws_root, value))
    if path_overlaps_vault(probe_abs):
        return (
            f"[VAULT_READ_ONLY] Comando bloqueado: o caminho '{value}' aponta para o Vault externo do Obsidian."
        )

    try:
        resolved = resolve_workspace_path(value, forbid_vault=True)
    except ValueError as exc:
        msg = str(exc)
        if "[VAULT_READ_ONLY]" in msg:
            return msg
        return f"Comando bloqueado por referenciar path fora do workspace ou atalho inseguro: {value}"

    if path_overlaps_vault(resolved):
        return (
            f"[VAULT_READ_ONLY] Comando bloqueado: o caminho '{value}' resolve para o Vault externo do Obsidian."
        )
    return None


def prepare_local_command(command: str) -> tuple[bool, list[str], str]:
    """Validate and parse a local command into safe shell-free argv tokens."""
    tokens, tok_err = tokenize_command_line(command)
    if tokens is None:
        return False, [], tok_err

    ws_root = get_workspace_root()
    if path_overlaps_vault(ws_root):
        return (
            False,
            [],
            "[VAULT_READ_ONLY] Execucao bloqueada porque o workspace coincide com o Vault associado.",
        )

    normalized_cmd = " ".join(tokens).lower()
    for pattern, reason in COMMAND_BLOCKLIST:
        if re.search(pattern, normalized_cmd):
            return False, [], f"Comando bloqueado pela politica de seguranca: {reason}."

    raw_prog = tokens[0].strip()
    if "/" in raw_prog or "\\" in raw_prog or ":" in raw_prog:
        return (
            False,
            [],
            f"Comando bloqueado: caminhos explicitos de executavel nao sao permitidos ('{raw_prog}').",
        )

    exe_stem = _normalize_exe_stem(raw_prog)
    if exe_stem in _BLOCKED_SHELL_EXECUTABLES:
        return (
            False,
            [],
            f"Comando bloqueado por invocar interpretador de shell '{exe_stem}'.",
        )

    if exe_stem not in ALLOWED_EXECUTABLES:
        return (
            False,
            [],
            f"Comando bloqueado: executavel '{exe_stem}' fora da allowlist segura do workspace.",
        )

    args = tokens[1:]

    if exe_stem in ("python", "python3"):
        expect_module = False
        for arg in args:
            arg_clean = arg.strip().lower()
            if expect_module:
                expect_module = False
                mod_base = arg_clean.split(".", 1)[0]
                if mod_base in _BLOCKED_PYTHON_MODULES or "/" in arg_clean or "\\" in arg_clean:
                    return (
                        False,
                        [],
                        f"Comando bloqueado: modulo Python '{arg}' nao permitido.",
                    )
                continue
            if arg_clean == "-" or arg_clean == "-i" or arg_clean == "--interactive":
                return False, [], "Comando bloqueado por modo interativo/stdin Python."
            if arg_clean == "-c" or arg_clean.startswith("-c") or arg_clean == "--command" or arg_clean.startswith("--command="):
                return False, [], "Comando bloqueado por execucao inline 'python -c'."
            if (
                arg_clean.startswith("-")
                and not arg_clean.startswith("--")
                and not arg_clean.startswith(("-w", "-x"))
                and "c" in arg_clean[1:]
            ):
                return False, [], "Comando bloqueado por flag inline '-c' em Python."
            if arg_clean == "-m":
                expect_module = True

    elif exe_stem == "node":
        for arg in args:
            arg_clean = arg.strip().lower()
            if (
                arg_clean in ("-e", "--eval", "-p", "--print", "-i", "--interactive", "-")
                or arg_clean.startswith(("--eval=", "-e=", "--print=", "-p="))
            ):
                return False, [], "Comando bloqueado por execucao inline em Node."

    elif exe_stem == "git":
        if not args or args[0].lower() not in SAFE_GIT_SUBCOMMANDS:
            sub = args[0] if args else ""
            return (
                False,
                [],
                f"Comando bloqueado: subcomando Git '{sub}' restrito pela politica de seguranca.",
            )
        for arg in args:
            low = arg.lower()
            if low in ("-c", "--git-dir", "--work-tree", "--output") or low.startswith(
                ("-c=", "--git-dir=", "--work-tree=", "--output=")
            ):
                return (
                    False,
                    [],
                    f"Comando bloqueado: parametro Git '{arg}' nao permitido.",
                )

    elif exe_stem == "get-childitem":
        expect_literal_path = False
        path_count = 0
        for arg in args:
            low = arg.lower()
            if expect_literal_path:
                expect_literal_path = False
                path_count += 1
                err = _validate_path_argument(arg, ws_root)
                if err:
                    return False, [], err
                continue
            if low in ("-force", "-name"):
                continue
            if low in ("-literalpath", "-path"):
                expect_literal_path = True
                continue
            if low.startswith(("-literalpath:", "-path:", "-literalpath=", "-path=")):
                sep = ":" if ":" in arg else "="
                val = arg.split(sep, 1)[1].strip()
                if not val:
                    return False, [], "Caminho vazio em Get-ChildItem."
                path_count += 1
                err = _validate_path_argument(val, ws_root)
                if err:
                    return False, [], err
                continue
            if low.startswith("-"):
                return False, [], f"Flag '{arg}' nao permitida em Get-ChildItem."
            path_count += 1
            err = _validate_path_argument(arg, ws_root)
            if err:
                return False, [], err
        if expect_literal_path:
            return False, [], "Falta o caminho apos -LiteralPath."
        if path_count > 1:
            return False, [], "Apenas um caminho e permitido em Get-ChildItem."

    for raw_tok in args:
        if raw_tok.startswith("~") or "~/" in raw_tok or "~\\" in raw_tok or re.search(r"~\d+", raw_tok):
            return (
                False,
                [],
                f"Comando bloqueado por utilizar '~' ou caminho curto inseguro: {raw_tok}",
            )
        for candidate in _extract_candidate_values(raw_tok):
            if candidate is raw_tok and raw_tok.startswith("-"):
                if ".." in candidate:
                    return False, [], "Comando bloqueado por tentativa de travessia '..'."
                continue
            if _looks_like_path_candidate(candidate, ws_root):
                err = _validate_path_argument(candidate, ws_root)
                if err:
                    return False, [], err

    return True, tokens, ""


def validate_local_command(command: str) -> tuple[bool, str]:
    """Validate whether a local command adheres to the workspace read-only Vault policy."""
    allowed, _tokens, reason = prepare_local_command(command)
    return allowed, reason
