"""Frozen-safe resource and user-data path helpers for Smetchik."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

APP_VENDOR = "AI_Nikitka93"
APP_NAME = "Smetchik"


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller / frozen executable."""
    return bool(getattr(sys, "frozen", False))


def get_resource_dir() -> Path:
    """Return base directory containing bundled read-only assets (`models/`, `scripts/`)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if is_frozen() and meipass:
        return Path(meipass)
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_install_dir() -> Path:
    """Return directory containing the running executable (or repo root in dev)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_models_dir() -> Path:
    """Return default local ONNX models directory."""
    return get_resource_dir() / "models"


def get_user_data_dir() -> Path:
    """Return per-user writable data directory outside the install folder."""
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if local:
            return Path(local) / APP_VENDOR / APP_NAME
        return Path.home() / "AppData" / "Local" / APP_VENDOR / APP_NAME
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / APP_NAME.lower()
    return Path.home() / ".local" / "share" / APP_NAME.lower()


def get_prefs_file() -> Path:
    """Return path to persistent Studio preferences JSON."""
    return get_user_data_dir() / "settings.json"


def get_log_file() -> Path:
    """Return path to rotating application log file."""
    return get_user_data_dir() / "logs" / "smetchik.log"


def get_temp_base_dir() -> Path:
    """Return temporary directory base for per-session Studio artifacts."""
    return Path(tempfile.gettempdir())
