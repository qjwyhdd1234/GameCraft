"""Batch 4.0 W1-W6: Web Game Engine (inspect, initialize, immutable build, loopback preview, browser verify, export)."""

from .builder import (
    build_web_project,
    export_web_project,
    initialize_web_project,
    inspect_web_project,
)
from .preview import WebPreviewManager, verify_web_preview

__all__ = [
    "inspect_web_project",
    "initialize_web_project",
    "build_web_project",
    "export_web_project",
    "WebPreviewManager",
    "verify_web_preview",
]
