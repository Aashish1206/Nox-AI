import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

import psutil

from backend import db

# Strict allowlist of Windows applications (no arbitrary shell execution).
ALLOWED_APPS: dict[str, list[str]] = {
    "vscode": [
        "code",
        r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
        r"%ProgramFiles%\Microsoft VS Code\Code.exe",
    ],
    "chrome": [
        "chrome",
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    ],
    "explorer": [
        "explorer.exe",
        r"%SystemRoot%\explorer.exe",
    ],
    "notepad": [
        "notepad.exe",
        r"%SystemRoot%\System32\notepad.exe",
    ],
    "terminal": [
        "wt.exe",
        r"%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe",
        "powershell.exe",
    ],
    "spotify": [
        "spotify",
        r"%APPDATA%\Spotify\Spotify.exe",
        r"%LOCALAPPDATA%\Microsoft\WindowsApps\Spotify.exe",
    ],
}


def _resolve_app_executable(app_name: str) -> str | None:
    candidates = ALLOWED_APPS.get(app_name, [])
    for candidate in candidates:
        expanded = os.path.expandvars(candidate)
        if Path(expanded).is_file():
            return expanded
        found = shutil.which(expanded)
        if found:
            return found
    return None


def _get_allowed_folders() -> dict[str, Path]:
    home = Path.home()
    defaults: dict[str, Path] = {
        "desktop": home / "Desktop",
        "downloads": home / "Downloads",
        "documents": home / "Documents",
        "spotless": home / "Desktop" / "spotless",
    }

    # Allow .env overrides via FOLDER_<ALIAS>=C:\path\to\dir
    for env_key, env_val in os.environ.items():
        if env_key.startswith("FOLDER_") and env_val.strip():
            alias = env_key[len("FOLDER_") :].strip().lower()
            if alias:
                defaults[alias] = Path(os.path.expandvars(env_val.strip()))

    return defaults


def get_system_stats() -> dict[str, Any]:
    """Return current CPU %, RAM usage, and battery status."""
    cpu_percent = psutil.cpu_percent(interval=0.1)
    vm = psutil.virtual_memory()
    gb = 1024 ** 3

    battery = psutil.sensors_battery()
    if battery is not None:
        battery_info: dict[str, Any] = {
            "percent": round(battery.percent, 1),
            "power_plugged": bool(battery.power_plugged),
            "status": "charging" if battery.power_plugged else "discharging",
        }
    else:
        battery_info = {
            "percent": None,
            "power_plugged": None,
            "status": "unavailable",
        }

    return {
        "cpu_percent": round(cpu_percent, 1),
        "ram_used_gb": round(vm.used / gb, 2),
        "ram_total_gb": round(vm.total / gb, 2),
        "ram_percent": round(vm.percent, 1),
        "battery": battery_info,
    }


def save_memory(key: str, value: str) -> dict[str, Any]:
    """Persist a fact or note in SQLite memories."""
    if not key.strip() or not value.strip():
        return {"error": "Both 'key' and 'value' must be non-empty."}
    record = db.upsert_memory(key=key, value=value)
    return {"saved": True, "memory": record}


def search_memory(query: str) -> dict[str, Any]:
    """Search saved facts and notes in SQLite memories."""
    matches = db.search_memories(query=query)
    return {"count": len(matches), "memories": matches}


def open_app(app_name: str) -> dict[str, Any]:
    """Launch an allowlisted Windows application safely without shell execution."""
    normalized = app_name.strip().lower()
    if normalized not in ALLOWED_APPS:
        return {
            "opened": False,
            "error": f"App '{app_name}' is not allowlisted. Allowed: {sorted(ALLOWED_APPS.keys())}",
        }

    exe_path = _resolve_app_executable(normalized)
    if not exe_path:
        return {
            "opened": False,
            "error": f"Allowlisted app '{normalized}' was not found on this machine.",
        }

    subprocess.Popen(
        [exe_path],
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return {"opened": True, "app": normalized, "executable": exe_path}


def open_folder(path_alias: str) -> dict[str, Any]:
    """Open an allowlisted folder shortcut in Windows Explorer."""
    normalized = path_alias.strip().lower()
    folders = _get_allowed_folders()
    if normalized not in folders:
        return {
            "opened": False,
            "error": f"Folder alias '{path_alias}' is not allowlisted. Allowed: {sorted(folders.keys())}",
        }

    target = folders[normalized]
    if not target.exists() or not target.is_dir():
        return {
            "opened": False,
            "error": f"Folder '{target}' for alias '{normalized}' does not exist.",
        }

    explorer = shutil.which("explorer.exe") or os.path.expandvars(r"%SystemRoot%\explorer.exe")
    subprocess.Popen(
        [explorer, str(target)],
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return {"opened": True, "alias": normalized, "path": str(target)}


TOOL_REGISTRY: dict[str, dict[str, Any]] = {
    "get_system_stats": {
        "name": "get_system_stats",
        "description": "Get current Windows system stats: CPU %, RAM used/total GB, and battery %/charging status.",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
        "fn": get_system_stats,
    },
    "save_memory": {
        "name": "save_memory",
        "description": "Save or update a persistent fact, preference, or note under a descriptive key in SQLite memory.",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "description": "Short unique identifier for the memory (e.g., 'laptop_primary', 'user_name').",
                },
                "value": {
                    "type": "string",
                    "description": "The fact or note content to remember.",
                },
            },
            "required": ["key", "value"],
        },
        "fn": save_memory,
    },
    "search_memory": {
        "name": "search_memory",
        "description": "Search saved facts and notes in SQLite memory by keyword.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keyword or phrase to search for in memory keys and values.",
                },
            },
            "required": ["query"],
        },
        "fn": search_memory,
    },
    "open_app": {
        "name": "open_app",
        "description": "Launch an allowlisted Windows application (vscode, chrome, explorer, notepad, terminal, spotify).",
        "parameters": {
            "type": "object",
            "properties": {
                "app_name": {
                    "type": "string",
                    "description": "Name of the allowlisted app to launch.",
                    "enum": sorted(ALLOWED_APPS.keys()),
                },
            },
            "required": ["app_name"],
        },
        "fn": open_app,
    },
    "open_folder": {
        "name": "open_folder",
        "description": "Open an allowlisted folder shortcut in Windows Explorer (e.g., desktop, downloads, documents, spotless, or custom FOLDER_<ALIAS> from .env).",
        "parameters": {
            "type": "object",
            "properties": {
                "path_alias": {
                    "type": "string",
                    "description": "Alias of the allowlisted folder to open.",
                },
            },
            "required": ["path_alias"],
        },
        "fn": open_folder,
    },
}


def list_tools() -> list[dict[str, str]]:
    return [
        {"name": spec["name"], "description": spec["description"]}
        for spec in TOOL_REGISTRY.values()
    ]


def execute_tool(tool_name: str, arguments: dict[str, Any] | None = None) -> tuple[dict[str, Any], bool]:
    spec = TOOL_REGISTRY.get(tool_name)
    if not spec:
        return {"error": f"Unknown tool '{tool_name}'."}, False

    fn: Callable[..., dict[str, Any]] = spec["fn"]
    kwargs = arguments or {}
    try:
        result = fn(**kwargs)
        success = "error" not in result
        return result, success
    except TypeError as exc:
        return {"error": f"Invalid arguments for '{tool_name}': {exc}"}, False
    except Exception as exc:
        return {"error": f"Tool '{tool_name}' failed: {exc}"}, False
