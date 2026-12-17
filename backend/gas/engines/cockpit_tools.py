"""Documented local WebSocket client adapter for Cockpit Tools (jlcodes99/cockpit-tools).

Allows Dreamcraft Studio to view available Antigravity accounts and trigger account switching
via Cockpit Tools' official local WebSocket server (`~/.cockpit_tools/server.json`, default
port 19528) without ever reading raw OAuth tokens or modifying Antigravity credentials directly.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
import uuid

import websockets

DEFAULT_COCKPIT_WS_PORT = 19528


def _cockpit_server_json_candidates() -> list[Path]:
    home = Path.home()
    out: list[Path] = []
    env_dir = (os.environ.get("COCKPIT_TOOLS_DATA_DIR") or "").strip()
    if env_dir:
        out.append(Path(env_dir).expanduser() / "server.json")
    out.append(home / ".cockpit_tools" / "server.json")
    out.append(home / ".antigravity_cockpit" / "server.json")
    return out


def find_cockpit_app_path() -> str:
    if sys.platform == "darwin":
        for p in (
            Path("/Applications/Cockpit Tools.app"),
            Path.home() / "Applications" / "Cockpit Tools.app",
        ):
            if p.exists():
                return str(p)
    elif sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        for p in (
            Path(local_app) / "Programs" / "Cockpit Tools" / "Cockpit Tools.exe",
            Path(pf) / "Cockpit Tools" / "Cockpit Tools.exe",
        ):
            if p.is_file():
                return str(p)
    return ""


def discover_cockpit_server() -> dict[str, Any]:
    """Read public server status metadata (ws_port, version, pid) written by Cockpit Tools."""
    for p in _cockpit_server_json_candidates():
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                port = int(data.get("ws_port") or DEFAULT_COCKPIT_WS_PORT)
                if 1 <= port <= 65535:
                    return {
                        "found": True,
                        "statusPath": str(p),
                        "wsPort": port,
                        "version": str(data.get("version") or ""),
                        "pid": int(data.get("pid") or 0),
                    }
        except (OSError, ValueError, TypeError):
            continue
    return {
        "found": False,
        "statusPath": "",
        "wsPort": DEFAULT_COCKPIT_WS_PORT,
        "version": "",
        "pid": 0,
    }


def _normalize_account(raw: dict[str, Any], current_id: str) -> dict[str, Any]:
    acc_id = str(raw.get("id") or "").strip()
    email = str(raw.get("email") or "").strip()
    name = str(raw.get("name") or "").strip()
    is_cur = bool(raw.get("is_current")) or (bool(current_id) and acc_id == current_id)
    tier_raw = str(raw.get("subscription_tier") or "").strip()
    tier_label = ""
    tl = tier_raw.lower()
    if "ultra" in tl:
        tier_label = "ULTRA"
    elif "pro" in tl:
        tier_label = "PRO"
    elif "free" in tl or "standard" in tl:
        tier_label = "FREE"
    elif tier_raw:
        tier_label = tier_raw[:16]
    return {
        "id": acc_id,
        "email": email,
        "name": name,
        "isCurrent": is_cur,
        "disabled": bool(raw.get("disabled")),
        "lastUsed": int(raw.get("last_used") or 0),
        "subscriptionTier": tier_raw,
        "tierLabel": tier_label,
    }


async def cockpit_get_accounts(timeout: float = 4.0) -> dict[str, Any]:
    """Query Cockpit Tools' local WebSocket API for Antigravity accounts (no tokens requested)."""
    meta = discover_cockpit_server()
    port = int(meta["wsPort"])
    app_path = find_cockpit_app_path()
    base = {
        "ok": True,
        "installed": bool(app_path or meta["found"]),
        "appPath": app_path,
        "running": False,
        "version": meta["version"],
        "wsPort": port,
        "currentAccountId": "",
        "currentEmail": "",
        "accounts": [],
        "error": "",
    }
    uri = f"ws://127.0.0.1:{port}"
    try:
        async with websockets.connect(uri, open_timeout=min(timeout, 3.0), close_timeout=1.5, proxy=None) as ws:
            # Consume optional initial event.ready message
            rid = f"dc_{uuid.uuid4().hex[:10]}"
            await ws.send(json.dumps({"type": "request.get_accounts", "payload": {"request_id": rid}}))
            deadline = asyncio.get_running_loop().time() + timeout
            version = meta["version"]
            while True:
                rem = deadline - asyncio.get_running_loop().time()
                if rem <= 0:
                    base["error"] = "等待 Cockpit Tools 账号列表超时"
                    return base
                raw_msg = await asyncio.wait_for(ws.recv(), timeout=rem)
                if not isinstance(raw_msg, str):
                    continue
                try:
                    msg = json.loads(raw_msg)
                except ValueError:
                    continue
                mtype = str(msg.get("type") or "")
                pl = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
                if mtype == "event.ready":
                    if pl.get("version"):
                        version = str(pl["version"])
                    continue
                if mtype == "response.accounts" and (not pl.get("request_id") or pl.get("request_id") == rid):
                    cur_id = str(pl.get("current_account_id") or "")
                    accs = [
                        _normalize_account(a, cur_id)
                        for a in (pl.get("accounts") or [])
                        if isinstance(a, dict) and a.get("id")
                    ]
                    accs.sort(key=lambda a: (not a["isCurrent"], a["disabled"], -a["lastUsed"], a["email"]))
                    cur_email = next((a["email"] for a in accs if a["isCurrent"]), "")
                    return {
                        **base,
                        "running": True,
                        "version": version,
                        "currentAccountId": cur_id,
                        "currentEmail": cur_email,
                        "accounts": accs,
                    }
                if mtype == "response.error" and (not pl.get("request_id") or pl.get("request_id") == rid):
                    base["running"] = True
                    base["version"] = version
                    base["error"] = str(pl.get("error") or "获取账号失败")
                    return base
    except Exception:
        base["error"] = "Cockpit Tools 未运行（请先打开 Cockpit Tools）"
        return base


async def cockpit_switch_account(
    account_id: str,
    *,
    runtime_target: str = "antigravity",
    launch_on_switch: bool = False,
    timeout: float = 25.0,
) -> dict[str, Any]:
    """Request Cockpit Tools to switch the active Antigravity account via documented WS protocol."""
    aid = (account_id or "").strip()
    if not aid:
        raise ValueError("accountId 不能为空")
    target = (runtime_target or "antigravity").strip().lower()
    if target not in ("antigravity", "antigravity_ide"):
        target = "antigravity"

    meta = discover_cockpit_server()
    port = int(meta["wsPort"])
    uri = f"ws://127.0.0.1:{port}"
    rid = f"dc_sw_{uuid.uuid4().hex[:10]}"

    payload: dict[str, Any] = {
        "account_id": aid,
        "request_id": rid,
        "runtime_target": target,
    }
    if target == "antigravity":
        payload["launch_on_switch"] = bool(launch_on_switch)

    switched_email = ""
    success_msg = ""
    try:
        async with websockets.connect(uri, open_timeout=3.0, close_timeout=2.0, proxy=None) as ws:
            await ws.send(json.dumps({"type": "request.switch_account", "payload": payload}))
            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                rem = deadline - asyncio.get_running_loop().time()
                if rem <= 0:
                    raise TimeoutError("Cockpit Tools 切号超时，请检查 Cockpit Tools 状态")
                raw_msg = await asyncio.wait_for(ws.recv(), timeout=rem)
                if not isinstance(raw_msg, str):
                    continue
                try:
                    msg = json.loads(raw_msg)
                except ValueError:
                    continue
                mtype = str(msg.get("type") or "")
                pl = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
                if mtype == "event.account_switched":
                    if str(pl.get("account_id") or "") == aid:
                        switched_email = str(pl.get("email") or "")
                        success_msg = "切换账号成功"
                        break
                elif mtype == "response.success" and pl.get("request_id") == rid:
                    success_msg = str(pl.get("message") or "切换账号成功")
                    break
                elif mtype == "response.error" and pl.get("request_id") == rid:
                    raise RuntimeError(str(pl.get("error") or "Cockpit Tools 切号失败"))
                elif mtype == "event.switch_error":
                    raise RuntimeError(str(pl.get("message") or "Cockpit Tools 切号失败"))
    except (OSError, websockets.WebSocketException) as exc:
        raise RuntimeError(f"无法连接 Cockpit Tools 本地服务 (127.0.0.1:{port})：{exc}") from exc

    fresh = await cockpit_get_accounts(timeout=4.0)
    return {
        **fresh,
        "ok": True,
        "switchedAccountId": aid,
        "switchedEmail": switched_email or fresh.get("currentEmail") or "",
        "runtimeTarget": target,
        "message": success_msg or "切换账号成功",
    }


def cockpit_launch_app() -> dict[str, Any]:
    """Launch installed Cockpit Tools desktop app if not already running."""
    app_path = find_cockpit_app_path()
    if not app_path:
        return {"ok": False, "error": "本机未找到 Cockpit Tools 应用"}
    try:
        if sys.platform == "darwin":
            subprocess.Popen(
                ["open", "-a", app_path],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif sys.platform == "win32":
            subprocess.Popen(
                [app_path],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        return {"ok": True, "appPath": app_path}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
