"""Surgical AST Context Slicing & Search-Replace Patch Loop for local 9B models (qwen3.5:9b).

Extracts ONLY the target function/class + module imports + direct sibling signatures
(~100-250 lines) via the existing AST/Tree-sitter index, applies strict SEARCH/REPLACE
blocks atomically, validates syntax (`ast.parse` / `node --check` / `tsc`), runs
targeted tests, and feeds back only the last 25 error lines (max 3 attempts, fail-closed).
"""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass, field
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Awaitable, Callable

from backend.atomic_io import atomic_write_text
from backend.process_utils import hidden_subprocess_kwargs
from intelligence.project_intelligence import ProjectIntelligenceEngine

SEARCH_REPLACE_REGEX = re.compile(
    r"<{5,7}\s*SEARCH\r?\n(.*?)\r?\n={5,7}\r?\n(.*?)\r?\n>{5,7}\s*REPLACE",
    re.DOTALL,
)

DEFAULT_MAX_CONTEXT_LINES = 240
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_ERROR_TAIL_LINES = 25


@dataclass(slots=True)
class SearchReplaceBlock:
    search: str
    replace: str


@dataclass(slots=True)
class SurgicalContextSlice:
    relative_path: str
    target_symbol: str | None
    context_text: str
    context_lines: int
    original_file_lines: int
    estimated_context_tokens: int
    included_signatures: list[str] = field(default_factory=list)
    used_ast_slicing: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SurgicalPatchResult:
    ok: bool
    status: str  # SUCCEEDED | FAILED | SYNTAX_ERROR | TEST_FAILED | PATCH_REJECTED
    relative_path: str
    target_symbol: str | None
    attempts_used: int
    max_attempts: int
    context_tokens_estimated: int
    context_lines: int
    original_file_lines: int
    lines_added: int
    lines_removed: int
    syntax_valid: bool
    test_passed: bool | None = None
    test_exit_code: int | None = None
    last_error_tail: str = ""
    unified_diff: str = ""
    rollback_performed: bool = False
    attempt_history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_tokens(text: str) -> int:
    """Deterministic ~4 chars/token estimate for compact 9B context budgeting."""
    clean = text or ""
    return max(1, (len(clean) + 3) // 4) if clean else 0


def tail_error_lines(output: str, max_lines: int = DEFAULT_ERROR_TAIL_LINES) -> str:
    """Return strictly the last `max_lines` non-empty lines of a syntax or test error."""
    limit = max(1, int(max_lines))
    lines = [line.rstrip() for line in (output or "").replace("\r\n", "\n").splitlines() if line.strip()]
    if not lines:
        return ""
    return "\n".join(lines[-limit:])


def compute_diff_line_counts(old_content: str, new_content: str) -> tuple[int, int]:
    """Return real `(lines_added, lines_removed)` counts between old and new text."""
    old_lines = (old_content or "").replace("\r\n", "\n").splitlines()
    new_lines = (new_content or "").replace("\r\n", "\n").splitlines()
    added = 0
    removed = 0
    for line in difflib.unified_diff(old_lines, new_lines, lineterm="", n=0):
        if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def parse_search_replace_blocks(raw_response: str | dict[str, Any]) -> list[SearchReplaceBlock]:
    """Parse strict `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` blocks or structured JSON patches."""
    if isinstance(raw_response, dict):
        raw_patches = raw_response.get("patches") or raw_response.get("changes") or []
        blocks: list[SearchReplaceBlock] = []
        for item in raw_patches:
            if not isinstance(item, dict):
                continue
            search = item.get("search", item.get("old_text"))
            replace = item.get("replace", item.get("new_code", item.get("new_text")))
            if isinstance(search, str) and isinstance(replace, str):
                blocks.append(
                    SearchReplaceBlock(
                        search=search.replace("\r\n", "\n"),
                        replace=replace.replace("\r\n", "\n"),
                    )
                )
        return blocks

    text = str(raw_response or "")
    matches = SEARCH_REPLACE_REGEX.findall(text)
    if matches:
        return [
            SearchReplaceBlock(
                search=search.replace("\r\n", "\n"),
                replace=replace.replace("\r\n", "\n"),
            )
            for search, replace in matches
        ]

    # Fallback: accept JSON object embedded in fenced or plain text.
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parse_search_replace_blocks(parsed)
    except Exception:
        pass
    return []


def apply_search_replace_blocks(
    source: str,
    blocks: list[SearchReplaceBlock],
) -> tuple[str, int, int]:
    """Atomically apply unique SEARCH/REPLACE blocks in memory; raises ValueError on ambiguity/miss."""
    if not blocks:
        raise ValueError("Nenhum bloco SEARCH/REPLACE valido encontrado na resposta do modelo.")
    normalized = (source or "").replace("\r\n", "\n")
    working = normalized
    for idx, block in enumerate(blocks, start=1):
        search = block.search.replace("\r\n", "\n")
        replace = block.replace.replace("\r\n", "\n")
        if not search:
            raise ValueError(f"Bloco SEARCH #{idx} vazio nao e permitido em ficheiros existentes.")
        count = working.count(search)
        if count != 1:
            raise ValueError(
                f"Bloco SEARCH #{idx} falhou correspondencia unica (encontrado {count} vez(es))."
            )
        working = working.replace(search, replace, 1)
    added, removed = compute_diff_line_counts(normalized, working)
    return working, added, removed


def _extract_symbol_signature(item: dict[str, Any]) -> str:
    code = str(item.get("code") or "").replace("\r\n", "\n")
    first_line = next((ln.strip() for ln in code.splitlines() if ln.strip()), "")
    if first_line:
        return first_line[:160]
    name = str(item.get("name") or "")
    line = item.get("line")
    return f"{name} (L{line})" if line else name


def _select_target_symbol(
    file_symbols: dict[str, Any],
    symbol_name: str | None,
    objective: str,
) -> dict[str, Any] | None:
    all_symbols = list(file_symbols.get("functions") or []) + list(file_symbols.get("classes") or [])
    if not all_symbols:
        return None
    if symbol_name:
        clean_sym = symbol_name.strip()
        for item in all_symbols:
            if str(item.get("name") or "") == clean_sym:
                return item
        for item in all_symbols:
            if str(item.get("name") or "").lower() == clean_sym.lower():
                return item

    obj_tokens = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", objective or ""))
    obj_lower = {t.lower() for t in obj_tokens}
    best: tuple[int, dict[str, Any]] | None = None
    for item in all_symbols:
        name = str(item.get("name") or "")
        if not name:
            continue
        score = 0
        if name in obj_tokens:
            score += 10
        elif name.lower() in obj_lower:
            score += 6
        elif name.lower() in (objective or "").lower():
            score += 4
        if score > 0 and (best is None or score > best[0]):
            best = (score, item)
    return best[1] if best is not None else None


def extract_surgical_context(
    project_root: str,
    relative_path: str,
    *,
    symbol_name: str | None = None,
    objective: str = "",
    graph: dict[str, Any] | None = None,
    max_lines: int = DEFAULT_MAX_CONTEXT_LINES,
) -> SurgicalContextSlice:
    """Extract only target symbol + imports + sibling signatures (~100-250 lines) for 9B models."""
    norm_rel = relative_path.strip().replace("\\", "/")
    abs_path = os.path.realpath(os.path.join(project_root, norm_rel))
    proj_root_real = os.path.realpath(project_root)
    if os.path.commonpath([proj_root_real, abs_path]) != proj_root_real:
        raise ValueError(f"Path fora da raiz do projeto: {relative_path}")
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Ficheiro nao encontrado: {relative_path}")

    source = Path(abs_path).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    all_lines = source.splitlines()
    original_line_count = len(all_lines)
    cap_lines = max(40, int(max_lines))

    file_symbols: dict[str, Any] | None = None
    if isinstance(graph, dict):
        file_symbols = graph.get(norm_rel)
        if file_symbols is None:
            for k, v in graph.items():
                if str(k).replace("\\", "/") == norm_rel:
                    file_symbols = v
                    break

    if file_symbols is None and norm_rel.lower().endswith((".py", ".js", ".jsx", ".ts", ".tsx")):
        engine = ProjectIntelligenceEngine(proj_root_real)
        try:
            if norm_rel.lower().endswith(".py"):
                file_symbols = engine._parse_python(abs_path)
            else:
                file_symbols = engine._parse_javascript(abs_path)
        except Exception:
            file_symbols = None

    if not file_symbols:
        # Small non-AST file or fallback: cap cleanly to max_lines
        trimmed = "\n".join(all_lines[:cap_lines])
        return SurgicalContextSlice(
            relative_path=norm_rel,
            target_symbol=symbol_name,
            context_text=trimmed,
            context_lines=min(original_line_count, cap_lines),
            original_file_lines=original_line_count,
            estimated_context_tokens=estimate_tokens(trimmed),
            included_signatures=[],
            used_ast_slicing=False,
        )

    target = _select_target_symbol(file_symbols, symbol_name, objective)
    if original_line_count <= cap_lines and target is None:
        return SurgicalContextSlice(
            relative_path=norm_rel,
            target_symbol=None,
            context_text=source,
            context_lines=original_line_count,
            original_file_lines=original_line_count,
            estimated_context_tokens=estimate_tokens(source),
            included_signatures=[
                _extract_symbol_signature(item)
                for item in (file_symbols.get("classes") or []) + (file_symbols.get("functions") or [])
            ][:20],
            used_ast_slicing=False,
        )

    sections: list[str] = [f"# File: {norm_rel} (total_lines={original_line_count})"]
    imports = [str(imp).strip() for imp in (file_symbols.get("imports") or []) if str(imp).strip()]
    if imports:
        sections.append("# Imports:\n" + "\n".join(imports[:25]))

    all_symbols = list(file_symbols.get("classes") or []) + list(file_symbols.get("functions") or [])
    sibling_sigs: list[str] = []
    for item in all_symbols:
        if target is not None and item.get("name") == target.get("name") and item.get("line") == target.get("line"):
            continue
        sig = _extract_symbol_signature(item)
        if sig:
            sibling_sigs.append(f"L{item.get('line', '?')}: {sig}")
    if sibling_sigs:
        sections.append("# Direct Signatures:\n" + "\n".join(sibling_sigs[:24]))

    target_name: str | None = None
    if target is not None:
        target_name = str(target.get("name") or "") or symbol_name
        start_line = max(1, int(target.get("line") or 1))
        end_line = int(target.get("end_line") or start_line)
        # Include 5 lines of surrounding context before/after target symbol
        slice_start = max(1, start_line - 5)
        slice_end = min(original_line_count, max(end_line + 5, slice_start + 10))
        code_lines = all_lines[slice_start - 1 : slice_end]
        used_so_far = sum(len(s.splitlines()) for s in sections) + 2
        budget_for_body = max(30, cap_lines - used_so_far)
        if len(code_lines) > budget_for_body:
            code_lines = code_lines[:budget_for_body]
        sections.append(
            f"# Target Symbol `{target_name}` (L{slice_start}-L{slice_start + len(code_lines) - 1}):\n"
            + "\n".join(code_lines)
        )
    else:
        used_so_far = sum(len(s.splitlines()) for s in sections) + 2
        budget_for_body = max(30, cap_lines - used_so_far)
        sections.append("# Excerpt:\n" + "\n".join(all_lines[:budget_for_body]))

    context_text = "\n\n".join(sections)
    ctx_lines = len(context_text.splitlines())
    return SurgicalContextSlice(
        relative_path=norm_rel,
        target_symbol=target_name,
        context_text=context_text,
        context_lines=ctx_lines,
        original_file_lines=original_line_count,
        estimated_context_tokens=estimate_tokens(context_text),
        included_signatures=sibling_sigs[:24],
        used_ast_slicing=True,
    )


def build_surgical_file_context_map(
    project_root: str,
    files: dict[str, str],
    *,
    objective: str,
    graph: dict[str, Any] | None = None,
    max_lines_per_file: int = DEFAULT_MAX_CONTEXT_LINES,
    max_total_chars: int = 24_000,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Shrink large files in a CodingSession payload using AST symbol slices for fast 9B inference."""
    sliced_files: dict[str, str] = {}
    used_chars = 0
    total_lines = 0
    sliced_count = 0

    for rel_path, content in files.items():
        if used_chars >= max_total_chars:
            break
        line_count = len((content or "").splitlines())
        snippet = content
        if line_count > max_lines_per_file and rel_path.lower().endswith((".py", ".js", ".jsx", ".ts", ".tsx")):
            try:
                ctx_slice = extract_surgical_context(
                    project_root,
                    rel_path,
                    objective=objective,
                    graph=graph,
                    max_lines=max_lines_per_file,
                )
                snippet = ctx_slice.context_text
                if ctx_slice.used_ast_slicing:
                    sliced_count += 1
            except Exception:
                snippet = "\n".join((content or "").splitlines()[:max_lines_per_file])
        remaining = max_total_chars - used_chars
        if len(snippet) > remaining:
            snippet = snippet[:remaining]
        sliced_files[rel_path] = snippet
        used_chars += len(snippet)
        total_lines += len(snippet.splitlines())

    metrics = {
        "context_tokens_estimated": estimate_tokens("".join(sliced_files.values())),
        "context_lines": total_lines,
        "files_included": len(sliced_files),
        "ast_sliced_files": sliced_count,
        "surgical_context_used": sliced_count > 0,
    }
    return sliced_files, metrics


def validate_file_syntax(abs_path: str, content: str, *, project_root: str | None = None) -> tuple[bool, str]:
    """Validate syntax deterministically for Python, JS/MJS/CJS, TS/TSX, and JSON."""
    suffix = Path(abs_path).suffix.lower()
    if suffix == ".py":
        try:
            ast.parse(content, filename=abs_path)
            return True, ""
        except SyntaxError as exc:
            return False, f"SyntaxError in {Path(abs_path).name}:{exc.lineno}:{exc.offset}: {exc.msg}"

    if suffix == ".json":
        try:
            json.loads(content)
            return True, ""
        except ValueError as exc:
            return False, f"JSONDecodeError in {Path(abs_path).name}: {exc}"

    if suffix in {".js", ".mjs", ".cjs"}:
        node_bin = shutil.which("node")
        if not node_bin:
            return True, ""
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                suffix=suffix,
                delete=False,
            ) as tmp:
                tmp.write(content)
                tmp_path = tmp.name
            proc = subprocess.run(
                [node_bin, "--check", tmp_path],
                **hidden_subprocess_kwargs(capture_output=True, text=True, timeout=15),
            )
            if proc.returncode == 0:
                return True, ""
            return False, tail_error_lines((proc.stderr or proc.stdout or "node --check failed"))
        except Exception as exc:
            return False, f"node --check error: {exc}"
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    if suffix in {".ts", ".tsx"}:
        root = project_root or str(Path(abs_path).parent)
        tsconfig = Path(root, "tsconfig.json")
        tsc_bin = shutil.which("tsc")
        if tsconfig.is_file() and tsc_bin:
            try:
                proc = subprocess.run(
                    [tsc_bin, "--noEmit", "-p", str(tsconfig)],
                    cwd=root,
                    **hidden_subprocess_kwargs(capture_output=True, text=True, timeout=30),
                )
                if proc.returncode == 0:
                    return True, ""
                return False, tail_error_lines((proc.stderr or proc.stdout or "tsc --noEmit failed"))
            except Exception as exc:
                return False, f"tsc validation error: {exc}"
        return True, ""

    return True, ""


PatchRequester = Callable[[str, str], Awaitable[str | dict[str, Any]] | str | dict[str, Any]]
TestRunner = Callable[[str], Awaitable[tuple[bool, int, str]] | tuple[bool, int, str]]


class SurgicalPatchEngine:
    """Bounded AST-scoped SEARCH/REPLACE patch loop with syntax + test verification & fail-closed rollback."""

    def __init__(
        self,
        project_root: str,
        *,
        model_harness: Any | None = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        error_tail_lines: int = DEFAULT_ERROR_TAIL_LINES,
    ) -> None:
        self.project_root = os.path.realpath(os.path.abspath(project_root))
        self.model_harness = model_harness
        self.max_attempts = max(1, min(int(max_attempts), 3))
        self.error_tail_lines = max(5, min(int(error_tail_lines), 40))

    async def _default_request_patch(self, system_prompt: str, user_prompt: str) -> str:
        from backend.model_harness import (
            ExecutionConstraints,
            ExpectedOutput,
            ModelRequest,
            ModelResponseStatus,
            OutputFormat,
        )
        from backend.model_harness.runtime import get_model_harness

        harness = self.model_harness or get_model_harness()
        resp = await harness.execute(
            ModelRequest(
                task_profile="CODE_REASONING",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                expected_output=ExpectedOutput(format=OutputFormat.TEXT),
                temperature=0.0,
                max_context_tokens=8_192,
                max_output_tokens=2_048,
                metadata={
                    "operation": "surgical_ast_patch",
                    "skip_harness_rules": True,
                },
                execution_constraints=ExecutionConstraints(
                    max_attempts=1,
                    timeout_seconds=120.0,
                    streaming=False,
                    thinking=False,
                ),
            )
        )
        if resp.status != ModelResponseStatus.SUCCEEDED:
            if resp.provider_exception is not None:
                raise resp.provider_exception
            raise RuntimeError(f"ModelHarness falhou no patch cirurgico ({resp.status.value}).")
        return resp.raw_text

    async def _run_test_command(self, test_command: list[str] | str) -> tuple[bool, int, str]:
        if isinstance(test_command, str):
            if os.name == "nt":
                args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", test_command]
            else:
                args = ["sh", "-c", test_command]
        else:
            args = list(test_command)

        proc = subprocess.run(
            args,
            cwd=self.project_root,
            **hidden_subprocess_kwargs(capture_output=True, text=True, timeout=60),
        )
        combined = "\n".join(p for p in (proc.stdout, proc.stderr) if p)
        return proc.returncode == 0, int(proc.returncode), combined

    async def run_surgical_patch_loop(
        self,
        *,
        relative_path: str,
        objective: str,
        symbol_name: str | None = None,
        graph: dict[str, Any] | None = None,
        requester: PatchRequester | None = None,
        test_runner: TestRunner | None = None,
        test_command: list[str] | str | None = None,
        max_context_lines: int = DEFAULT_MAX_CONTEXT_LINES,
    ) -> SurgicalPatchResult:
        """Execute up to 3 atomic SEARCH/REPLACE attempts; fail-closed and restore file on non-convergence."""
        norm_rel = relative_path.strip().replace("\\", "/")
        abs_path = os.path.realpath(os.path.join(self.project_root, norm_rel))
        if os.path.commonpath([self.project_root, abs_path]) != self.project_root:
            raise ValueError(f"Path fora do projeto: {relative_path}")
        if not os.path.isfile(abs_path):
            raise FileNotFoundError(f"Ficheiro alvo nao encontrado: {relative_path}")

        original_content = Path(abs_path).read_text(encoding="utf-8").replace("\r\n", "\n")
        ctx_slice = extract_surgical_context(
            self.project_root,
            norm_rel,
            symbol_name=symbol_name,
            objective=objective,
            graph=graph,
            max_lines=max_context_lines,
        )

        system_prompt = (
            "És um engenheiro de software cirúrgico. "
            "Responde APENAS com um ou mais blocos SEARCH/REPLACE exatos no formato:\n"
            "<<<<<<< SEARCH\n"
            "<código exato atual>\n"
            "=======\n"
            "<código corrigido>\n"
            ">>>>>>> REPLACE\n"
            "Não reescrevas o ficheiro inteiro. Mantém o patch mínimo, limpo e sintaticamente válido."
        )

        call_model = requester or self._default_request_patch
        last_error_tail = ""
        attempt_history: list[dict[str, Any]] = []
        last_status = "FAILED"
        last_syntax_valid = False
        last_test_passed: bool | None = None
        last_test_exit_code: int | None = None

        for attempt in range(1, self.max_attempts + 1):
            if attempt == 1:
                user_prompt = (
                    f"Objetivo: {objective}\n"
                    f"Ficheiro: {norm_rel}\n"
                    f"Símbolo alvo: {ctx_slice.target_symbol or '(automático)'}\n\n"
                    f"Contexto AST compacto ({ctx_slice.context_lines}/{ctx_slice.original_file_lines} linhas):\n"
                    f"{ctx_slice.context_text}\n"
                )
            else:
                user_prompt = (
                    f"Tentativa {attempt}/{self.max_attempts} — corrige o erro abaixo mantendo o patch mínimo.\n"
                    f"Objetivo: {objective}\n"
                    f"Ficheiro: {norm_rel}\n\n"
                    f"Últimas {self.error_tail_lines} linhas do erro:\n"
                    f"{last_error_tail}\n\n"
                    f"Contexto AST compacto:\n"
                    f"{ctx_slice.context_text}\n"
                )

            raw_output = call_model(system_prompt, user_prompt)
            if hasattr(raw_output, "__await__"):
                raw_output = await raw_output

            blocks = parse_search_replace_blocks(raw_output)
            try:
                patched_content, added, removed = apply_search_replace_blocks(original_content, blocks)
            except ValueError as exc:
                last_status = "PATCH_REJECTED"
                last_syntax_valid = False
                last_error_tail = tail_error_lines(str(exc), self.error_tail_lines)
                attempt_history.append({
                    "attempt": attempt,
                    "status": last_status,
                    "error_tail": last_error_tail,
                })
                continue

            syntax_ok, syntax_err = validate_file_syntax(
                abs_path,
                patched_content,
                project_root=self.project_root,
            )
            last_syntax_valid = syntax_ok
            if not syntax_ok:
                last_status = "SYNTAX_ERROR"
                last_error_tail = tail_error_lines(syntax_err, self.error_tail_lines)
                attempt_history.append({
                    "attempt": attempt,
                    "status": last_status,
                    "lines_added": added,
                    "lines_removed": removed,
                    "error_tail": last_error_tail,
                })
                continue

            # Write atomically so test runners execute against the real file on disk
            atomic_write_text(abs_path, patched_content, encoding="utf-8")

            if test_runner is not None or test_command is not None:
                if test_runner is not None:
                    tr_res = test_runner(abs_path)
                    if hasattr(tr_res, "__await__"):
                        tr_res = await tr_res
                    passed, exit_code, raw_test_out = tr_res
                else:
                    passed, exit_code, raw_test_out = await self._run_test_command(test_command)  # type: ignore[arg-type]
                last_test_passed = bool(passed)
                last_test_exit_code = int(exit_code)
                if not passed:
                    # Restore clean baseline immediately on failed attempt
                    atomic_write_text(abs_path, original_content, encoding="utf-8")
                    last_status = "TEST_FAILED"
                    last_error_tail = tail_error_lines(raw_test_out, self.error_tail_lines)
                    attempt_history.append({
                        "attempt": attempt,
                        "status": last_status,
                        "lines_added": added,
                        "lines_removed": removed,
                        "test_exit_code": exit_code,
                        "error_tail": last_error_tail,
                    })
                    continue

            diff_text = "".join(
                difflib.unified_diff(
                    original_content.splitlines(keepends=True),
                    patched_content.splitlines(keepends=True),
                    fromfile=f"a/{norm_rel}",
                    tofile=f"b/{norm_rel}",
                )
            )
            attempt_history.append({
                "attempt": attempt,
                "status": "SUCCEEDED",
                "lines_added": added,
                "lines_removed": removed,
                "test_exit_code": last_test_exit_code,
            })
            return SurgicalPatchResult(
                ok=True,
                status="SUCCEEDED",
                relative_path=norm_rel,
                target_symbol=ctx_slice.target_symbol,
                attempts_used=attempt,
                max_attempts=self.max_attempts,
                context_tokens_estimated=ctx_slice.estimated_context_tokens,
                context_lines=ctx_slice.context_lines,
                original_file_lines=ctx_slice.original_file_lines,
                lines_added=added,
                lines_removed=removed,
                syntax_valid=True,
                test_passed=last_test_passed,
                test_exit_code=last_test_exit_code,
                last_error_tail="",
                unified_diff=diff_text,
                rollback_performed=False,
                attempt_history=attempt_history,
            )

        # Fail-closed: ensure original content is restored intact when loop does not converge
        atomic_write_text(abs_path, original_content, encoding="utf-8")
        return SurgicalPatchResult(
            ok=False,
            status=last_status,
            relative_path=norm_rel,
            target_symbol=ctx_slice.target_symbol,
            attempts_used=self.max_attempts,
            max_attempts=self.max_attempts,
            context_tokens_estimated=ctx_slice.estimated_context_tokens,
            context_lines=ctx_slice.context_lines,
            original_file_lines=ctx_slice.original_file_lines,
            lines_added=0,
            lines_removed=0,
            syntax_valid=last_syntax_valid,
            test_passed=last_test_passed,
            test_exit_code=last_test_exit_code,
            last_error_tail=last_error_tail,
            unified_diff="",
            rollback_performed=True,
            attempt_history=attempt_history,
        )
