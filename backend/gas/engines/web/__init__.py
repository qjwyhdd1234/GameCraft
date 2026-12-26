"""Batch 4.0 W1-W6 & Phase 2 Track D: Web Game Engine (inspect, initialize, immutable build, loopback preview, frame observe/input, browser verify, diagnostics, export)."""

from .builder import (
    build_web_project,
    export_web_project,
    initialize_web_project,
    inspect_web_project,
)
from .diagnostics import (
    check_phaser_restart_cycles,
    check_three_disposal_trend,
    diagnose_phaser_project,
    diagnose_three_project,
    inspect_phaser_lifecycle_leaks,
)
from .preview import (
    WebPreviewManager,
    evaluate_verify_verdict,
    map_client_point_to_logical,
    verify_web_preview,
)

__all__ = [
    "inspect_web_project",
    "initialize_web_project",
    "build_web_project",
    "export_web_project",
    "WebPreviewManager",
    "verify_web_preview",
    "evaluate_verify_verdict",
    "map_client_point_to_logical",
    "inspect_phaser_lifecycle_leaks",
    "diagnose_phaser_project",
    "check_phaser_restart_cycles",
    "diagnose_three_project",
    "check_three_disposal_trend",
]
