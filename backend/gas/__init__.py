"""Game Agent Studio — Local Game-Dev AI Agent with Visual-to-3D Spatial Grounding."""

import json
from pathlib import Path
import sys


def _package_version() -> str:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    try:
        return json.loads((root / "version.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return "0.10.3"


__version__ = _package_version()
