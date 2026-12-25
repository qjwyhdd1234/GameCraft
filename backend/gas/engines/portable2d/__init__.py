"""Batch 4.0 P1: Portable 2D runtime contract for Web, WeChat Mini-Game, and Douyin Mini-Game."""

from .contracts import (
    BROWSER_PORT_JS,
    PORTABLE_PORT_DTS,
    inspect_portable_compatibility,
)

__all__ = [
    "BROWSER_PORT_JS",
    "PORTABLE_PORT_DTS",
    "inspect_portable_compatibility",
]
