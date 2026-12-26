"""Read-only WeChat/Douyin Mini-Game target environment & project layout probe (E-03).

Strictly read-only:
- Checks local IDE installation paths, CLI presence, config layout, and placeholder/configured AppID.
- NEVER launches IDEs, NEVER triggers login/QR/upload/preview/publish, NEVER fabricates device pass.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
from typing import Any

_WX_PLACEHOLDER_APPIDS: frozenset[str] = frozenset({"", "touristappid", "wx_dev_appid", "your_appid"})
_TT_PLACEHOLDER_APPIDS: frozenset[str] = frozenset({"", "tt_dev_appid", "your_appid"})


def _candidate_ide_paths(platform: str) -> list[tuple[Path, Path | None]]:
    """Return candidate (install_or_exe_path, optional_cli_path) tuples for the host OS."""
    env = os.environ
    local_app_data = Path(env.get("LOCALAPPDATA", "")) if env.get("LOCALAPPDATA") else None
    prog_files = Path(env.get("PROGRAMFILES", "")) if env.get("PROGRAMFILES") else None
    prog_files_x86 = Path(env.get("PROGRAMFILES(X86)", "")) if env.get("PROGRAMFILES(X86)") else None
    candidates: list[tuple[Path, Path | None]] = []

    if platform == "mini_wx":
        override = env.get("GAMECRAFT_WX_DEVTOOLS_PATH")
        if override:
            p = Path(override)
            candidates.append((p, p / "cli.bat" if p.is_dir() else p.parent / "cli.bat"))
        if sys.platform == "win32":
            for base in (prog_files_x86, prog_files, local_app_data):
                if not base:
                    continue
                d = base / "Tencent" / "微信web开发者工具"
                candidates.append((d, d / "cli.bat"))
                d2 = base / "微信web开发者工具"
                candidates.append((d2, d2 / "cli.bat"))
        elif sys.platform == "darwin":
            app = Path("/Applications/wechatwebdevtools.app")
            candidates.append((app, app / "Contents" / "MacOS" / "cli"))
        else:
            for bin_name in ("wechatdevtools", "wechat-devtools"):
                found = shutil.which(bin_name)
                if found:
                    p = Path(found)
                    candidates.append((p, p))
        for bin_name in ("wechatdevtools", "cli.bat"):
            found = shutil.which(bin_name)
            if found:
                p = Path(found)
                if "微信" in str(p) or "wechat" in str(p).lower():
                    candidates.append((p, p))
    else:
        override = env.get("GAMECRAFT_TT_DEVTOOLS_PATH")
        if override:
            p = Path(override)
            candidates.append((p, p / "cli.bat" if p.is_dir() else p))
        if sys.platform == "win32":
            for base in (prog_files, prog_files_x86, local_app_data):
                if not base:
                    continue
                for sub in (
                    "bytedance-ide",
                    "ByteDance/DouyinDevTools",
                    "Programs/bytedance-ide",
                    "抖音开发者工具",
                ):
                    d = base / sub
                    candidates.append((d, d / "cli.bat"))
        elif sys.platform == "darwin":
            app = Path("/Applications/bytedanceide.app")
            candidates.append((app, app / "Contents" / "MacOS" / "cli"))
        else:
            for bin_name in ("bytedanceide", "tt-ide", "douyin-devtools"):
                found = shutil.which(bin_name)
                if found:
                    p = Path(found)
                    candidates.append((p, p))

    return candidates


def _read_ide_version(install_path: Path) -> str | None:
    """Best-effort read-only version inspection from package.json / Info.plist without launching IDE."""
    root = install_path if install_path.is_dir() else install_path.parent
    for pkg in (root / "package.json", root / "resources" / "app" / "package.json", root / "code" / "package.nw" / "package.json"):
        if pkg.is_file():
            try:
                data = json.loads(pkg.read_text(encoding="utf-8", errors="replace"))
                ver = data.get("version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()
            except (OSError, json.JSONDecodeError):
                continue
    return None


def _probe_ide(platform: str) -> dict[str, Any]:
    for install_path, cli_path in _candidate_ide_paths(platform):
        try:
            exists = install_path.exists()
        except OSError:
            continue
        if not exists:
            continue
        cli_ok = False
        cli_str: str | None = None
        if cli_path is not None:
            try:
                if cli_path.is_file():
                    cli_ok = True
                    cli_str = str(cli_path)
            except OSError:
                pass
        return {
            "installed": True,
            "path": str(install_path),
            "cliPath": cli_str,
            "cliAvailable": cli_ok,
            "version": _read_ide_version(install_path),
        }
    return {
        "installed": False,
        "path": None,
        "cliPath": None,
        "cliAvailable": False,
        "version": None,
    }


def _safe_load_json(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return (None, f"read_error:{exc.strerror or type(exc).__name__}")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return (None, f"invalid_json:line_{exc.lineno}")
    if not isinstance(parsed, dict):
        return (None, "json_not_object")
    return (parsed, None)


def _inspect_layout(project_root: Path, platform: str, export_dir: str | Path | None = None) -> dict[str, Any]:
    target_dir = Path(export_dir).resolve() if export_dir else project_root.resolve()
    files: dict[str, bool] = {}
    missing: list[str] = []
    issues: list[str] = []
    app_id = ""
    has_minigame_root = False
    subdir_layout = ""

    if not target_dir.exists() or not target_dir.is_dir():
        return {
            "valid": False,
            "checkedDir": str(target_dir),
            "layoutKind": "missing_dir",
            "files": {},
            "missing": ["directory"],
            "issues": ["Target directory does not exist."],
            "appIdConfigured": False,
            "accountStatus": "unknown",
        }

    # Verify target_dir stays inside project_root when export_dir is given
    if export_dir:
        try:
            target_dir.relative_to(project_root.resolve())
        except ValueError:
            return {
                "valid": False,
                "checkedDir": str(target_dir),
                "layoutKind": "out_of_scope",
                "files": {},
                "missing": [],
                "issues": ["Target export directory escapes project root."],
                "appIdConfigured": False,
                "accountStatus": "unknown",
            }

    required = ("game.json", "project.config.json", "game.js")
    for rel in required:
        ok = (target_dir / rel).is_file()
        files[rel] = ok

    if all(files[r] for r in required):
        has_minigame_root = True
        layout_kind = "root"
    else:
        # Check whether a valid minigameRoot subfolder is declared in project.config.json (common WeChat layout)
        pc_path = target_dir / "project.config.json"
        if pc_path.is_file():
            pc_data, pc_err = _safe_load_json(pc_path)
            if pc_err:
                issues.append(f"project.config.json:{pc_err}")
            elif pc_data:
                mr = str(pc_data.get("minigameRoot") or "").strip()
                if mr:
                    sub = (target_dir / mr).resolve()
                    try:
                        sub.relative_to(target_dir)
                        if (sub / "game.json").is_file() and (sub / "game.js").is_file():
                            has_minigame_root = True
                            subdir_layout = mr
                            layout_kind = "subdir"
                            files[f"{mr}/game.json"] = True
                            files[f"{mr}/game.js"] = True
                        else:
                            issues.append(f"minigameRoot `{mr}` missing game.json or game.js.")
                    except ValueError:
                        issues.append(f"minigameRoot `{mr}` escapes target directory.")

        if not has_minigame_root:
            # Source-only project (not exported yet)
            has_src_main = (target_dir / "src" / "main.js").is_file()
            files["src/main.js"] = has_src_main
            layout_kind = "source_only" if has_src_main else "incomplete"
            for rel in required:
                if not files[rel]:
                    missing.append(rel)

    cfg_dir = (target_dir / subdir_layout) if subdir_layout else target_dir
    if (cfg_dir / "game.json").is_file():
        _, gj_err = _safe_load_json(cfg_dir / "game.json")
        if gj_err:
            issues.append(f"game.json:{gj_err}")

    if (target_dir / "project.config.json").is_file():
        pc_data, pc_err = _safe_load_json(target_dir / "project.config.json")
        if pc_err:
            if f"project.config.json:{pc_err}" not in issues:
                issues.append(f"project.config.json:{pc_err}")
        elif pc_data:
            app_id = str(pc_data.get("appid") or "").strip()
            if platform == "mini_wx":
                ct = str(pc_data.get("compileType") or "").strip()
                if ct and ct != "game":
                    issues.append(f"compileType is `{ct}`, expected `game` for WeChat Mini-Game.")
            # Warn without leaking value if any private token-like key exists
            for k in pc_data:
                if k.lower() in ("token", "accesstoken", "secret", "privatekey", "sessionkey"):
                    issues.append(f"Unexpected sensitive key `{k}` found in project.config.json.")

    placeholders = _WX_PLACEHOLDER_APPIDS if platform == "mini_wx" else _TT_PLACEHOLDER_APPIDS
    app_id_configured = bool(app_id) and app_id.lower() not in placeholders
    account_status = "configured_unverified" if app_id_configured else ("placeholder" if app_id else "unconfigured")

    return {
        "valid": has_minigame_root and len(issues) == 0,
        "checkedDir": str(target_dir),
        "layoutKind": layout_kind,
        "minigameRoot": subdir_layout,
        "files": files,
        "missing": missing,
        "issues": issues,
        "appIdConfigured": app_id_configured,
        "accountStatus": account_status,
    }


def inspect_minigame_target(
    project_root: str | Path,
    *,
    platform: str,
    export_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Read-only probe for local WeChat (mini_wx) or Douyin (mini_tt) target readiness.

    Honesty guarantee:
    - Missing IDE -> status="blocked", reason="MISSING_IDE"
    - Missing/invalid config layout -> includes "PLATFORM_CONFIG_REQUIRED"
    - No real device evidence -> includes "DEVICE_REQUIRED", runtimeVerified=False, verifiedLevel="none"
    - NEVER logs in, scans QR codes, uploads, or publishes.
    """
    plat = str(platform or "").strip().lower()
    if plat not in ("mini_wx", "mini_tt"):
        return {
            "ok": False,
            "code": "UNSUPPORTED_PROFILE",
            "platform": plat,
            "status": "blocked",
            "reason": "UNSUPPORTED_PROFILE",
            "reasons": ["UNSUPPORTED_PROFILE"],
            "error": f"Unsupported mini-game platform: {platform}. Expected 'mini_wx' or 'mini_tt'.",
            "runtimeVerified": False,
            "verifiedLevel": "none",
        }

    root = Path(project_root).resolve()
    ide = _probe_ide(plat)
    layout = _inspect_layout(root, plat, export_dir=export_dir)

    reasons: list[str] = []
    if not ide["installed"]:
        reasons.append("MISSING_IDE")
    if not layout["valid"]:
        reasons.append("PLATFORM_CONFIG_REQUIRED")
    reasons.append("DEVICE_REQUIRED")

    primary_reason = reasons[0]
    next_actions: list[str] = []
    if not ide["installed"]:
        ide_label = "WeChat DevTools" if plat == "mini_wx" else "Douyin DevTools"
        next_actions.append(f"Install {ide_label} locally to enable simulator compilation and preview.")
    if not layout["valid"]:
        next_actions.append("Run mini.export to generate an isolated target directory with game.js, game.json, and project.config.json.")
    if not layout["appIdConfigured"]:
        next_actions.append("Configure a valid AppID locally inside the target project config before real-device testing.")
    next_actions.append("Connect a real device via official IDE to collect runtime verification evidence.")

    return {
        "ok": True,
        "platform": plat,
        "status": "blocked",
        "reason": primary_reason,
        "reasons": reasons,
        "ide": ide,
        "layout": layout,
        "account": {
            "status": layout["accountStatus"],
            "appIdConfigured": layout["appIdConfigured"],
            "loginChecked": False,
        },
        "simulator": {
            "status": "not_run",
            "available": bool(ide["installed"]),
        },
        "device": {
            "status": "not_run",
            "connected": False,
        },
        "runtimeVerified": False,
        "verifiedLevel": "none",
        "sideEffects": "none",
        "nextActions": next_actions,
    }
