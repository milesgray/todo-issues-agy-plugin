#!/usr/bin/env python3
"""
Namespaced core package for the Todo Issues Gravitron plugin.
Safely loads colocated sidecar/models.py without polluting sys.modules['models'].
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import shutil
import sys
import uuid
from pathlib import Path
from types import ModuleType

logger = logging.getLogger("todo_issues")

PLUGIN_DIR = Path(__file__).resolve().parent.parent
SIDECAR_DIR = PLUGIN_DIR / "sidecar"


def resolve_data_dir() -> Path:
    """
    Resolve the persistent runtime data directory outside the plugin install tree
    so plugin upgrades/reinstalls preserve SQLite issues, config, and diagrams.
    """
    explicit = (os.environ.get("TODO_ISSUES_DATA_DIR") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    sidecar_data = (os.environ.get("ANTIGRAVITY_SIDECAR_DATA_DIR") or "").strip()
    if sidecar_data:
        return Path(sidecar_data).expanduser()
    app_data = (os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or "").strip()
    if app_data:
        return Path(app_data).expanduser() / "sidecar_data" / "todo-issues"
    return Path.home() / ".gemini" / "antigravity" / "sidecar_data" / "todo-issues"


DATA_DIR = resolve_data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = DATA_DIR / "config.json"
STATE_FILE = DATA_DIR / "state.json"
IPC_SOCKET = DATA_DIR / "ipc.sock"
DB_PATH = DATA_DIR / "issues.db"
DIAGRAMS_DIR = DATA_DIR / "diagrams"
PORT_FILE = DATA_DIR / "runtime.json"


def migrate_legacy_data_if_needed() -> None:
    """One-time copy of legacy in-plugin `sidecar/` state into external DATA_DIR."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for filename in ("issues.db", "config.json"):
        src = SIDECAR_DIR / filename
        dst = DATA_DIR / filename
        if src.is_file() and not dst.exists():
            try:
                shutil.copy2(src, dst)
            except Exception as exc:
                logger.warning("Failed migrating legacy %s -> %s: %s", src, dst, exc)
    legacy_diag = SIDECAR_DIR / "diagrams"
    if legacy_diag.is_dir() and not DIAGRAMS_DIR.exists():
        try:
            shutil.copytree(legacy_diag, DIAGRAMS_DIR)
        except Exception as exc:
            logger.warning("Failed migrating legacy diagrams %s -> %s: %s", legacy_diag, DIAGRAMS_DIR, exc)


DEFAULT_WEB_PORT = 54124


def read_runtime_info(port_file: Path = PORT_FILE) -> dict:
    """Reads active sidecar/web runtime metadata (web_url, api_base, port, pid) if present."""
    if port_file.is_file():
        try:
            data = json.loads(port_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def write_runtime_info(info: dict, port_file: Path = PORT_FILE) -> bool:
    """Atomically persists active sidecar/web runtime metadata for CLI scripts and UI discovery."""
    tmp: Path | None = None
    try:
        port_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = port_file.with_name(f".{port_file.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        tmp.replace(port_file)
        return True
    except Exception as exc:
        if tmp and tmp.exists():
            tmp.unlink(missing_ok=True)
        logger.warning("Failed writing runtime info %s: %s", port_file, exc)
        return False


def get_runtime_web_url() -> str:
    """Resolves the active standalone web app URL from env, runtime.json, or default loopback port."""
    explicit = (os.environ.get("TODO_ISSUES_WEB_URL") or "").strip().rstrip("/")
    if explicit:
        return explicit
    info = read_runtime_info()
    url = str(info.get("web_url") or "").strip().rstrip("/")
    if url:
        return url
    port = int(os.environ.get("TODO_ISSUES_PORT") or DEFAULT_WEB_PORT)
    return f"http://127.0.0.1:{port}"


def get_runtime_api_base() -> str:
    """Resolves the active Todo Issues API base URL from env, runtime.json, or default loopback port."""
    explicit = (os.environ.get("TODO_ISSUES_API_BASE") or "").strip().rstrip("/")
    if explicit:
        return explicit
    info = read_runtime_info()
    api_base = str(info.get("api_base") or "").strip().rstrip("/")
    if api_base:
        return api_base
    return f"{get_runtime_web_url()}/api/plugins/todo-issues"

_MODELS_MODULE_NAME = "todo_issues_sidecar_models"


def load_models_module() -> ModuleType:
    """Loads plugins/todo-issues/sidecar/models.py under an isolated module name."""
    existing = sys.modules.get(_MODELS_MODULE_NAME)
    if existing is not None:
        return existing

    models_path = SIDECAR_DIR / "models.py"
    spec = importlib.util.spec_from_file_location(_MODELS_MODULE_NAME, str(models_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load models module from {models_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_MODELS_MODULE_NAME] = mod
    spec.loader.exec_module(mod)
    return mod


models = load_models_module()


def load_sidecar_config(config_path: Path = CONFIG_FILE) -> "models.SidecarConfig":
    """Reads and validates sidecar/config.json into SidecarConfig."""
    if config_path.exists():
        try:
            raw = config_path.read_text(encoding="utf-8")
            return models.SidecarConfig.model_validate_json(raw)
        except Exception as exc:
            logger.warning("Failed to parse %s, falling back to defaults: %s", config_path, exc)
    return models.SidecarConfig()


def save_sidecar_config(cfg: "models.SidecarConfig", config_path: Path = CONFIG_FILE) -> bool:
    """Atomically writes SidecarConfig to disk using a process-unique temp file."""
    tmp: Path | None = None
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = config_path.with_name(f".{config_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(cfg.model_dump_json(indent=2) + "\n", encoding="utf-8")
        tmp.replace(config_path)
        return True
    except Exception as exc:
        if tmp and tmp.exists():
            tmp.unlink(missing_ok=True)
        logger.error("Failed to write %s: %s", config_path, exc)
        return False


def load_sidecar_state(state_path: Path = STATE_FILE) -> "models.SidecarState":
    """Reads and validates sidecar/state.json into SidecarState."""
    if state_path.exists():
        try:
            raw = state_path.read_text(encoding="utf-8")
            return models.SidecarState.model_validate_json(raw)
        except Exception as exc:
            logger.warning("Failed to parse %s, using fallback state: %s", state_path, exc)
    return models.SidecarState()


def save_sidecar_state(state: "models.SidecarState", state_path: Path = STATE_FILE) -> bool:
    """Atomically writes SidecarState to disk using a process-unique temp file."""
    tmp: Path | None = None
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state.updated_at = models.utc_now_iso()
        tmp = state_path.with_name(f".{state_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8")
        tmp.replace(state_path)
        return True
    except Exception as exc:
        if tmp and tmp.exists():
            tmp.unlink(missing_ok=True)
        logger.error("Failed to write %s: %s", state_path, exc)
        return False
