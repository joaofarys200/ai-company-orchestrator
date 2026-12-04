from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import unicodedata


LOCAL_APP_ACTION_WORDS = {
    "abre",
    "abrir",
    "abram",
    "inicia",
    "iniciar",
    "executa",
    "executar",
    "corre",
    "correr",
    "lanca",
    "lancar",
    "arranca",
    "arrancar",
    "open",
    "start",
    "run",
}
LOCAL_APP_OPEN_ACTION_WORDS = {
    "abre",
    "abrir",
    "abram",
    "inicia",
    "iniciar",
    "lanca",
    "lancar",
    "arranca",
    "arrancar",
    "open",
    "start",
}
LOCAL_APP_FILLER_WORDS = {
    "o",
    "a",
    "os",
    "as",
    "um",
    "uma",
    "uns",
    "umas",
    "de",
    "do",
    "da",
    "dos",
    "das",
    "no",
    "na",
    "nos",
    "nas",
    "por",
    "favor",
    "pf",
    "sff",
    "novamente",
    "outra",
    "vez",
    "app",
    "aplicacao",
    "programa",
}
LOCAL_APP_TARGETS = [
    {
        "id": "excel",
        "label": "Excel",
        "terms": [
            "excel",
            "microsoft excel",
            "folha de calculo",
            "folha calculo",
            "spreadsheet",
        ],
        "command": "Start-Process -FilePath excel.exe",
    },
    {
        "id": "word",
        "label": "Word",
        "terms": ["word", "microsoft word"],
        "command": "Start-Process -FilePath winword.exe",
    },
    {
        "id": "powerpoint",
        "label": "PowerPoint",
        "terms": [
            "powerpoint",
            "power point",
            "microsoft powerpoint",
        ],
        "command": "Start-Process -FilePath powerpnt.exe",
    },
    {
        "id": "outlook",
        "label": "Outlook",
        "terms": ["outlook", "microsoft outlook"],
        "command": "Start-Process -FilePath outlook.exe",
    },
    {
        "id": "notepad",
        "label": "Bloco de Notas",
        "terms": ["notepad", "bloco de notas", "bloco notas"],
        "command": "Start-Process -FilePath notepad.exe",
    },
    {
        "id": "calculator",
        "label": "Calculadora",
        "terms": ["calculadora", "calculator", "calc"],
        "command": "Start-Process -FilePath calc.exe",
    },
    {
        "id": "paint",
        "label": "Paint",
        "terms": ["paint", "mspaint"],
        "command": "Start-Process -FilePath mspaint.exe",
    },
    {
        "id": "explorer",
        "label": "Explorador de Ficheiros",
        "terms": [
            "explorador",
            "explorer",
            "ficheiros",
            "file explorer",
        ],
        "command": "Start-Process -FilePath explorer.exe",
    },
    {
        "id": "google",
        "label": "Google",
        "terms": [
            "google",
            "pagina do google",
            "site do google",
            "google com",
            "pesquisa do google",
        ],
        "command": "Start-Process 'https://www.google.com'",
    },
    {
        "id": "chrome",
        "label": "Chrome",
        "terms": [
            "chrome",
            "google chrome",
            "navegador chrome",
            "browser",
            "navegador",
        ],
        "command": "Start-Process -FilePath chrome.exe -ArgumentList 'https://www.google.com'",
    },
    {
        "id": "edge",
        "label": "Edge",
        "terms": [
            "edge",
            "microsoft edge",
            "navegador edge",
        ],
        "command": "Start-Process -FilePath msedge.exe",
    },
    {
        "id": "powershell",
        "label": "PowerShell",
        "terms": ["powershell", "power shell"],
        "command": "Start-Process -FilePath powershell.exe",
    },
    {
        "id": "cmd",
        "label": "Command Prompt",
        "terms": [
            "cmd",
            "command prompt",
            "linha de comandos",
        ],
        "command": "Start-Process -FilePath cmd.exe",
    },
    {
        "id": "vscode",
        "label": "Visual Studio Code",
        "terms": ["visual studio code", "vs code", "vscode"],
        "command": "Start-Process -FilePath code",
    },
]


def normalize_voice_command_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text or "")
    without_accents = "".join(
        character
        for character in decomposed
        if unicodedata.category(character) != "Mn"
    )
    lowered = without_accents.lower()
    lowered = re.sub(r"[^a-z0-9\s]", " ", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


def normalized_phrase_in_text(text: str, phrase: str) -> bool:
    normalized_phrase = normalize_voice_command_text(phrase)
    if not normalized_phrase:
        return False
    return (
        f" {normalized_phrase} "
        in f" {text} "
    )


def extract_local_app_query(prompt: str) -> str:
    normalized = normalize_voice_command_text(prompt)
    if not normalized:
        return ""
    words = normalized.split()
    action_index = next(
        (
            index
            for index, word in enumerate(words)
            if word in LOCAL_APP_ACTION_WORDS
        ),
        -1,
    )
    if action_index < 0:
        return ""
    target_words = words[action_index + 1 :]
    while (
        target_words
        and target_words[0] in LOCAL_APP_FILLER_WORDS
    ):
        target_words.pop(0)
    while (
        target_words
        and target_words[-1] in LOCAL_APP_FILLER_WORDS
    ):
        target_words.pop()
    return " ".join(target_words).strip()


def local_app_start_menu_roots() -> list[str]:
    roots = []
    program_data = os.getenv("PROGRAMDATA")
    app_data = os.getenv("APPDATA")
    if program_data:
        roots.append(
            os.path.join(
                program_data,
                "Microsoft",
                "Windows",
                "Start Menu",
                "Programs",
            )
        )
    if app_data:
        roots.append(
            os.path.join(
                app_data,
                "Microsoft",
                "Windows",
                "Start Menu",
                "Programs",
            )
        )
    return roots


def find_start_menu_shortcut(query: str):
    normalized_query = normalize_voice_command_text(query)
    if not normalized_query:
        return None
    query_words = normalized_query.split()
    best_match = None
    best_score = 0
    for root in local_app_start_menu_roots():
        if not os.path.isdir(root):
            continue
        for current_root, _, filenames in os.walk(root):
            for filename in filenames:
                if not filename.lower().endswith(
                    (".lnk", ".url")
                ):
                    continue
                label = os.path.splitext(filename)[0]
                normalized_label = (
                    normalize_voice_command_text(label)
                )
                score = 0
                if normalized_label == normalized_query:
                    score = 100
                elif normalized_label.startswith(normalized_query):
                    score = 85
                elif normalized_phrase_in_text(
                    normalized_label,
                    normalized_query,
                ):
                    score = 75
                elif all(
                    word in normalized_label
                    for word in query_words
                ):
                    score = 60 + len(query_words)
                if score > best_score:
                    best_score = score
                    best_match = {
                        "label": label,
                        "path": os.path.join(
                            current_root,
                            filename,
                        ),
                    }
    if best_score < 60:
        return None
    return best_match


def find_path_executable(query: str):
    normalized_query = normalize_voice_command_text(
        query
    ).replace(" ", "")
    if not re.fullmatch(
        r"[a-z0-9_.-]{2,64}",
        normalized_query or "",
    ):
        return None
    for candidate in (
        normalized_query,
        f"{normalized_query}.exe",
        f"{normalized_query}.cmd",
    ):
        found = shutil.which(candidate)
        if found:
            return {"label": query.strip(), "path": found}
    return None


def quote_powershell_single(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


FOLDER_TRIGGER_WORDS = {
    "pasta",
    "pastas",
    "diretorio",
    "diretorios",
    "directorio",
    "directorios",
    "folder",
    "folders",
    "directory",
    "directories",
}


def find_folder_request(prompt: str, working_directory: str | None = None) -> dict | None:
    normalized = normalize_voice_command_text(prompt)
    if not normalized:
        return None
    words = normalized.split()
    action_words = {word for word in words if word in LOCAL_APP_ACTION_WORDS}
    if not action_words and not any(
        word in words for word in ("mostra", "mostrar", "ver", "ve")
    ):
        return None

    idx = next((i for i, w in enumerate(words) if w in FOLDER_TRIGGER_WORDS), -1)
    if idx < 0:
        return None

    rest = words[idx + 1 :]
    filler = {
        "o",
        "a",
        "os",
        "as",
        "um",
        "uma",
        "de",
        "do",
        "da",
        "dos",
        "das",
        "projeto",
        "projetos",
        "project",
        "projects",
        "meu",
        "minha",
    }
    while rest and rest[0] in filler:
        rest.pop(0)
    while rest and rest[-1] in filler:
        rest.pop()
    target_query = " ".join(rest).strip()

    base_dir = working_directory or os.getcwd()
    user_home = os.path.expanduser("~")

    common_targets = {
        "downloads": os.path.join(user_home, "Downloads"),
        "transferencias": os.path.join(user_home, "Downloads"),
        "documentos": os.path.join(user_home, "Documents"),
        "documents": os.path.join(user_home, "Documents"),
        "desktop": os.path.join(user_home, "Desktop"),
        "ambiente de trabalho": os.path.join(user_home, "Desktop"),
        "imagens": os.path.join(user_home, "Pictures"),
        "pictures": os.path.join(user_home, "Pictures"),
        "fotos": os.path.join(user_home, "Pictures"),
        "musica": os.path.join(user_home, "Music"),
        "musicas": os.path.join(user_home, "Music"),
        "videos": os.path.join(user_home, "Videos"),
        "workspace": os.path.join(base_dir, "workspace"),
        "projetos": os.path.join(base_dir, "workspace", "projects"),
        "projects": os.path.join(base_dir, "workspace", "projects"),
        "jarvis": base_dir,
        "jarvisos": base_dir,
    }

    if not target_query:
        for key, path in common_targets.items():
            if key in normalized and os.path.isdir(path):
                return {
                    "id": f"folder_{key}",
                    "label": f"pasta '{key}'",
                    "path": path,
                    "command": (
                        "Start-Process explorer.exe -ArgumentList "
                        f"{quote_powershell_single(path)}"
                    ),
                    "source": "folder",
                }
        return None

    if target_query in common_targets and os.path.isdir(
        common_targets[target_query]
    ):
        path = common_targets[target_query]
        return {
            "id": f"folder_{target_query}",
            "label": f"pasta '{target_query}'",
            "path": path,
            "command": (
                "Start-Process explorer.exe -ArgumentList "
                f"{quote_powershell_single(path)}"
            ),
            "source": "folder",
        }

    # Search in workspace/projects/<target_query>
    projects_dir = os.path.join(base_dir, "workspace", "projects")
    if os.path.isdir(projects_dir):
        candidate = os.path.join(projects_dir, target_query)
        if os.path.isdir(candidate):
            return {
                "id": f"folder_{target_query}",
                "label": f"pasta '{os.path.basename(candidate)}'",
                "path": candidate,
                "command": (
                    "Start-Process explorer.exe -ArgumentList "
                    f"{quote_powershell_single(candidate)}"
                ),
                "source": "folder",
            }
        try:
            for entry in os.listdir(projects_dir):
                if entry.lower() == target_query:
                    matched = os.path.join(projects_dir, entry)
                    if os.path.isdir(matched):
                        return {
                            "id": f"folder_{target_query}",
                            "label": f"pasta '{entry}'",
                            "path": matched,
                            "command": (
                                "Start-Process explorer.exe -ArgumentList "
                                f"{quote_powershell_single(matched)}"
                            ),
                            "source": "folder",
                        }
        except OSError:
            pass

    # Search user folders & repo base
    for search_root in (
        os.path.join(user_home, "Desktop"),
        os.path.join(user_home, "Documents"),
        os.path.join(user_home, "Downloads"),
        user_home,
        base_dir,
    ):
        if not os.path.isdir(search_root):
            continue
        candidate = os.path.join(search_root, target_query)
        if os.path.isdir(candidate):
            return {
                "id": f"folder_{target_query}",
                "label": f"pasta '{os.path.basename(candidate)}'",
                "path": candidate,
                "command": (
                    "Start-Process explorer.exe -ArgumentList "
                    f"{quote_powershell_single(candidate)}"
                ),
                "source": "folder",
            }
        try:
            for entry in os.listdir(search_root):
                if entry.lower() == target_query:
                    matched = os.path.join(search_root, entry)
                    if os.path.isdir(matched):
                        return {
                            "id": f"folder_{target_query}",
                            "label": f"pasta '{entry}'",
                            "path": matched,
                            "command": (
                                "Start-Process explorer.exe -ArgumentList "
                                f"{quote_powershell_single(matched)}"
                            ),
                            "source": "folder",
                        }
        except OSError:
            pass

    return None


def find_local_app_request(prompt: str):
    normalized = normalize_voice_command_text(prompt)
    if not normalized:
        return None
    words = normalized.split()
    action_words = {
        word
        for word in words
        if word in LOCAL_APP_ACTION_WORDS
    }
    if not action_words:
        return None
    for app in LOCAL_APP_TARGETS:
        if any(
            normalized_phrase_in_text(normalized, term)
            for term in app["terms"]
        ):
            return app
    folder = find_folder_request(prompt)
    if folder:
        return folder
    query = extract_local_app_query(prompt)
    if not query:
        return None
    shortcut = find_start_menu_shortcut(query)
    if shortcut:
        return {
            "id": "start_menu_shortcut",
            "label": shortcut["label"],
            "path": shortcut["path"],
            "source": "start_menu",
        }
    if action_words & LOCAL_APP_OPEN_ACTION_WORDS:
        executable = find_path_executable(query)
        if executable:
            return {
                "id": "path_executable",
                "label": executable["label"],
                "path": executable["path"],
                "source": "path",
            }
    return None


def _is_trusted_normalized_command(command: str) -> bool:
    clean = str(command or "").strip()
    if not clean:
        return False
    allowed_commands = {item["command"] for item in LOCAL_APP_TARGETS if "command" in item}
    if clean in allowed_commands:
        return True
    prefix = "Start-Process explorer.exe -ArgumentList '"
    if clean.startswith(prefix) and clean.endswith("'"):
        inner_path = clean[len(prefix) : -1].replace("''", "'")
        return bool(inner_path) and os.path.isdir(inner_path)
    return False


def normalize_local_app_request(app_request: str | dict | None) -> dict | None:
    """Normalize string prompts, short app names, or dict specs into one canonical local-app dict."""
    if isinstance(app_request, str):
        raw = app_request.strip()
        if not raw:
            return None
        resolved = find_local_app_request(raw)
        if resolved is None:
            resolved = find_local_app_request(f"abrir {raw}")
        return dict(resolved) if isinstance(resolved, dict) else None

    if isinstance(app_request, dict):
        command = app_request.get("command")
        path = app_request.get("path")
        if isinstance(command, str) and _is_trusted_normalized_command(command):
            out = dict(app_request)
            out.setdefault("id", out.get("name") or "custom_app")
            out.setdefault("label", out.get("name") or out["id"])
            return out
        if isinstance(path, str) and path.strip() and os.path.exists(path.strip()):
            clean_path = path.strip()
            out = dict(app_request)
            out["path"] = clean_path
            out.setdefault("id", out.get("name") or "local_path")
            out.setdefault("label", out.get("name") or os.path.basename(clean_path) or clean_path)
            return out
        for lookup_key in ("prompt", "target", "name", "label", "id"):
            candidate = app_request.get(lookup_key)
            if isinstance(candidate, str) and candidate.strip():
                resolved = normalize_local_app_request(candidate)
                if resolved is not None:
                    return resolved
    return None


async def resolve_and_open_local_application(
    app_request: str | dict,
    *,
    working_directory: str,
) -> dict:
    """Normalize any local-app target/dict and execute it with structured verification output."""
    normalized = normalize_local_app_request(app_request)
    if normalized is None:
        return {
            "ok": False,
            "app_id": None,
            "label": None,
            "details": "Aplicacao local nao reconhecida ou bloqueada por politica de seguranca.",
        }
    ok, details = await open_local_application(
        normalized,
        working_directory=working_directory,
    )
    return {
        "ok": ok,
        "app_id": normalized.get("id"),
        "label": normalized.get("label"),
        "path": normalized.get("path"),
        "details": details,
    }


async def open_local_application(
    app_request: str | dict,
    *,
    working_directory: str,
) -> tuple[bool, str]:
    normalized = normalize_local_app_request(app_request)
    if normalized is None:
        return False, "Aplicacao local nao reconhecida ou sem comando seguro."
    if "command" in normalized:
        command = normalized["command"]
    elif "path" in normalized:
        command = (
            "Start-Process -FilePath "
            f"{quote_powershell_single(normalized['path'])}"
        )
    else:
        return False, "Aplicacao local nao resolvida."
    loop = asyncio.get_running_loop()

    def run_command() -> tuple[bool, str]:
        try:
            from backend.process_utils import hidden_subprocess_kwargs

            run_kwargs = hidden_subprocess_kwargs(
                {
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "capture_output": True,
                    "timeout": 10,
                    "cwd": working_directory,
                }
            )
            process = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    command,
                ],
                **run_kwargs,
            )
            output = "\n".join(
                part
                for part in (process.stdout, process.stderr)
                if part
            ).strip()
            if process.returncode == 0:
                return True, output
            return (
                False,
                output
                or (
                    "PowerShell terminou com codigo "
                    f"{process.returncode}."
                ),
            )
        except subprocess.TimeoutExpired:
            return (
                False,
                "O comando excedeu o tempo limite ao tentar "
                "abrir a aplicacao.",
            )
        except Exception as command_error:
            return False, str(command_error)

    return await loop.run_in_executor(None, run_command)
