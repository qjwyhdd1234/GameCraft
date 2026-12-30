"""Local Godot scene binding shared by the command router and capability views."""

from __future__ import annotations

import json
from pathlib import Path

from .._io import atomic_write_json


def load_scene_path(data_dir: Path | str | None) -> Path | None:
    if not data_dir:
        return None
    try:
        config = json.loads((Path(data_dir) / "multi_engine.json").read_text(encoding="utf-8"))
        raw = config.get("godotScenePath") if isinstance(config, dict) else None
        if isinstance(raw, str) and "\0" not in raw:
            path = Path(raw)
            if path.is_absolute() and path.suffix.lower() == ".tscn":
                return path
    except (FileNotFoundError, ValueError):
        pass
    return None


def bind_scene_path(data_dir: Path, scene: Path) -> Path:
    path = scene.resolve()
    if path.suffix.lower() != ".tscn":
        raise ValueError("Expected a .tscn scene")
    atomic_write_json(data_dir / "multi_engine.json", {"godotScenePath": str(path)})
    return path
