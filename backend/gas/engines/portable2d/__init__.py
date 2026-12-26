"""Batch 4.0 P1/Phase 2 Track E: Portable 2D runtime contract for Web, WeChat Mini-Game, and Douyin Mini-Game."""

from .contracts import (
    ADAPTER_VERSION_BASE,
    BROWSER_PORT_JS,
    PORTABLE_PORT_DTS,
    TT_ADAPTER_VERSION,
    TT_PORT_JS,
    WX_ADAPTER_VERSION,
    WX_PORT_JS,
    build_dependency_graph,
    export_minigame_project,
    inspect_portable_compatibility,
)
from .target_probe import inspect_minigame_target

__all__ = [
    "ADAPTER_VERSION_BASE",
    "BROWSER_PORT_JS",
    "PORTABLE_PORT_DTS",
    "TT_ADAPTER_VERSION",
    "TT_PORT_JS",
    "WX_ADAPTER_VERSION",
    "WX_PORT_JS",
    "build_dependency_graph",
    "export_minigame_project",
    "inspect_minigame_target",
    "inspect_portable_compatibility",
]
