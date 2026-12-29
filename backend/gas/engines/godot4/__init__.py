"""Pure-Python Godot 4 project/scene/script IO, static linter, headless CLI runner, and MCP probe."""

from __future__ import annotations

from .cli_runner import (
    detect_godot4_cli,
    detect_godot_mcp_integration,
    run_godot4_headless_check,
)
from .project_io import (
    inspect_godot_project,
    lint_godot_project_static,
    parse_tscn,
    patch_tscn_scene,
    read_tscn_scene,
)

__all__ = [
    "detect_godot4_cli",
    "detect_godot_mcp_integration",
    "inspect_godot_project",
    "lint_godot_project_static",
    "parse_tscn",
    "patch_tscn_scene",
    "read_tscn_scene",
    "run_godot4_headless_check",
]
