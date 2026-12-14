"""Orca-inspired live subscription quota & usage telemetry (Antigravity / Codex / Claude / CC Switch)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any

from ..agent.models import find_agy_bin, find_claude_bin, find_codex_bin
from .cc_switch import discover_cc_switch_providers

_USAGE_CACHE: tuple[float, dict[str, Any]] = (0.0, {})
_USAGE_LOCK = asyncio.Lock()


def _parse_agy_usage_output(stdout: str) -> list[dict[str, Any]]:
    """Parse tab-separated rows returned by `agy -p /usage --output-format text`."""
    rows: list[dict[str, Any]] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 3:
            m = re.match(r"^(.+?)\s{2,}(.+?)\s{2,}(\d{1,3})%(?:\s+(.+))?$", line)
            if not m:
                continue
            parts = [m.group(1), m.group(2), f"{m.group(3)}%", m.group(4) or ""]
        group = parts[0]
        window = parts[1]
        pct_match = re.search(r"(\d{1,3})\s*%", parts[2])
        if not pct_match:
            continue
        remaining = max(0, min(100, int(pct_match.group(1))))
        reset_at = parts[3] if len(parts) >= 4 else ""
        rows.append(
            {
                "group": group,
                "window": window,
                "remainingPct": remaining,
                "usedPct": 100 - remaining,
                "resetAt": reset_at,
                "status": "critical" if remaining <= 10 else ("warn" if remaining <= 20 else "ok"),
            }
        )
    return rows


def _query_agy_usage_sync(agy_bin: str = "") -> dict[str, Any]:
    try:
        exe = find_agy_bin(agy_bin)
    except FileNotFoundError:
        return {"installed": False, "rows": [], "error": ""}
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [exe, "-p", "/usage", "--output-format", "text"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=12,
            text=True,
            encoding="utf-8",
            errors="replace",
            **kwargs,
        )
        rows = _parse_agy_usage_output(proc.stdout)
        return {
            "installed": True,
            "ok": len(rows) > 0,
            "rows": rows,
            "raw": proc.stdout.strip()[:400],
            "error": "" if rows else proc.stderr.strip()[:160],
        }
    except Exception as exc:
        return {"installed": True, "ok": False, "rows": [], "error": str(exc)[:160]}


def _detect_codex_and_claude(codex_bin: str = "", claude_bin: str = "") -> dict[str, Any]:
    codex_ok = False
    codex_model = ""
    try:
        find_codex_bin(codex_bin)
        codex_ok = True
    except FileNotFoundError:
        pass
    cfg = Path.home() / ".codex" / "config.toml"
    if cfg.is_file():
        try:
            m = re.search(r'^\s*model\s*=\s*"([^"]+)"', cfg.read_text(encoding="utf-8", errors="replace"), re.M)
            if m:
                codex_model = m.group(1)
        except OSError:
            pass

    claude_ok = False
    try:
        find_claude_bin(claude_bin)
        claude_ok = True
    except FileNotFoundError:
        pass

    return {
        "codex": {"installed": codex_ok, "defaultModel": codex_model},
        "claude": {"installed": claude_ok},
    }


async def collect_usage_snapshot(
    engine_cfg: dict[str, Any],
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Return cached live subscription limits, reset timers, and installed CLI subscription health."""
    global _USAGE_CACHE
    now = time.time()
    if not force and _USAGE_CACHE[1] and (now - _USAGE_CACHE[0] < 45.0):
        return _USAGE_CACHE[1]

    async with _USAGE_LOCK:
        now = time.time()
        if not force and _USAGE_CACHE[1] and (now - _USAGE_CACHE[0] < 45.0):
            return _USAGE_CACHE[1]

        agy = await asyncio.to_thread(_query_agy_usage_sync, str(engine_cfg.get("agyBin") or ""))
        clis = await asyncio.to_thread(
            _detect_codex_and_claude,
            str(engine_cfg.get("codexBin") or ""),
            str(engine_cfg.get("claudeBin") or ""),
        )

        cc_providers: list[dict[str, Any]] = []
        if engine_cfg.get("autoSyncCcSwitch", True):
            try:
                cc_providers = await asyncio.to_thread(
                    discover_cc_switch_providers,
                    str(engine_cfg.get("ccSwitchDbPath") or ""),
                    include_secrets=False,
                )
            except Exception:
                cc_providers = []

        rows = agy.get("rows") or []
        min_remaining = min((int(r["remainingPct"]) for r in rows), default=100)
        warn_level = "critical" if min_remaining <= 10 else ("warn" if min_remaining <= 20 else "ok")

        # Compact headline summary for status pill
        gemini_5h = next((r for r in rows if "gemini" in r["group"].lower() and "five hour" in r["window"].lower()), None)
        gemini_wk = next((r for r in rows if "gemini" in r["group"].lower() and "weekly" in r["window"].lower()), None)
        claude_5h = next((r for r in rows if "claude" in r["group"].lower() and "five hour" in r["window"].lower()), None)

        headline = "额度正常"
        if gemini_5h:
            headline = f"Gem {gemini_5h['remainingPct']}%"
            if claude_5h:
                headline += f" · Cld {claude_5h['remainingPct']}%"
        elif gemini_wk:
            headline = f"Gem 周余 {gemini_wk['remainingPct']}%"
        elif cc_providers:
            headline = f"CC Switch · {len(cc_providers)} 通道"

        snap = {
            "ok": True,
            "updatedAt": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "warningLevel": warn_level,
            "minRemainingPct": min_remaining,
            "headline": headline,
            "antigravity": agy,
            "codex": clis["codex"],
            "claude": clis["claude"],
            "ccSwitchCount": len(cc_providers),
            "ccSwitchCurrent": next((p["name"] for p in cc_providers if p.get("isCurrent")), ""),
        }
        _USAGE_CACHE = (time.time(), snap)
        return snap
