"""Shared data location for desktop startup, recovery and the stdio bridge."""
from __future__ import annotations

import os
from pathlib import Path
import sys


def configured_data_dir() -> Path | None:
    for key in ("GAMECRAFT_DATA_DIR", "DREAMCRAFT_DATA_DIR", "GAME_AGENT_STUDIO_DATA_DIR"):
        value = os.environ.get(key)
        if value:
            return Path(value).expanduser()
    return None


def desktop_data_dir() -> Path:
    if sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share").expanduser()
    current, legacy = root / "GameCraft", root / "GameAgentStudio"
    # A new installer may already have created a directory for models or the executable.
    if legacy.is_dir() and not (current / "config.json").is_file():
        return legacy
    return current
