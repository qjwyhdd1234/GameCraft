"""W4 Unified Engine Capability Manifest — single source of truth across all platforms.

Covers Roblox, Web, Godot, WeChat Mini Game (mini_wx), and Douyin Mini Game (mini_tt)
without confusing declared support, connection state, execution permission, or live verification level.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .scene_binding import load_scene_path


MANIFEST_VERSION = "1.0.0"

SUPPORTED_PLATFORM_IDS: tuple[str, ...] = ("roblox", "web", "godot", "mini_wx", "mini_tt")


def _norm_engine(engine_id: Any) -> str:
    raw = str(engine_id or "").strip().lower()
    aliases = {
        "roblox_studio": "roblox",
        "web_game": "web",
        "three": "web",
        "threejs": "web",
        "godot4": "godot",
        "wechat": "mini_wx",
        "wx": "mini_wx",
        "douyin": "mini_tt",
        "tt": "mini_tt",
        "bytedance": "mini_tt",
    }
    if raw in aliases:
        return aliases[raw]
    if raw in SUPPORTED_PLATFORM_IDS:
        return raw
    return raw or "roblox"


def build_engine_capability_manifest(
    engine_id: str,
    *,
    configured: bool | None = None,
    connected: bool = False,
    mode: str = "",
    allow_write: bool = True,
    project_root: str | Path | None = None,
    source_revision: str = "",
    verification_level: str = "",
    unavailable_reason: str = "",
    godot_scene_path: str | Path | None = None,
    web_preview_running: bool = False,
    web_preview_page_connected: bool = False,
) -> dict[str, Any]:
    """Build a standardized, honest capability manifest for a single engine platform."""
    eid = _norm_engine(engine_id)
    root_exists = bool(project_root and Path(project_root).is_dir())
    rev = str(source_revision or "")

    if eid == "roblox":
        is_configured = True if configured is None else bool(configured)
        is_connected = bool(connected)
        norm_mode = str(mode or ("Edit" if is_connected else "Disconnected"))
        is_edit = is_connected and norm_mode.lower() == "edit"
        is_play = is_connected and norm_mode.lower() == "play"
        can_write = bool(is_edit and allow_write)
        ver_lvl = str(verification_level or ("live_studio_edit" if is_edit else ("live_studio_play" if is_play else "none")))
        live_verified = bool(is_edit and ver_lvl == "live_studio_edit")
        reason = str(unavailable_reason or ("" if is_edit else ("studio_in_play_mode" if is_play else "studio_disconnected")))
        limitations: list[str] = []
        if not is_connected:
            limitations.append("Roblox Studio is not connected; Studio scene/script writes are hidden.")
        elif is_play:
            limitations.append("Roblox Studio is in Play mode; Edit-only scene/script writes are blocked.")
        return {
            "manifestVersion": MANIFEST_VERSION,
            "engineId": "roblox",
            "displayName": "Roblox Studio",
            "adapterKind": "roblox_studio_bridge",
            "configured": is_configured,
            "connected": is_connected,
            "ready": bool(is_connected),
            "executable": bool(is_connected),
            "mode": norm_mode,
            "verificationLevel": ver_lvl,
            "liveEngineVerified": live_verified,
            "capabilities": {
                "projectCreate": "supported",
                "sceneRead": "supported" if is_connected else "partial",
                "sceneWrite": "supported" if can_write else "unsupported",
                "viewport": "supported" if is_connected else "partial",
                "interactionVerify": "supported" if is_connected else "unsupported",
                "scriptEdit": "supported" if can_write else ("partial" if root_exists else "unsupported"),
                "playtest": "supported" if is_connected else "unsupported",
                "export": "partial",
                "deviceDebug": "unsupported",
            },
            "writeGuards": ["edit_mode", "identity_check", "transaction", "readback"],
            "unavailableReason": reason,
            "limitations": limitations,
            "sourceRevision": rev,
        }

    if eid == "web":
        is_configured = True if configured is None else bool(configured)
        is_connected = bool(connected or web_preview_running or root_exists)
        # W6 honesty: starting the preview HTTP server alone never proves browser_loaded.
        ver_lvl = str(verification_level or ("browser_loaded" if web_preview_page_connected else "none"))
        interaction_verified = ver_lvl == "interaction_verified"
        can_write = bool(allow_write and (root_exists or is_configured))
        return {
            "manifestVersion": MANIFEST_VERSION,
            "engineId": "web",
            "displayName": "Web 网页游戏",
            "adapterKind": "web_runtime",
            "configured": is_configured,
            "connected": is_connected,
            "ready": bool(is_configured),
            "executable": bool(is_configured),
            "mode": str(mode or ("Preview" if web_preview_running else "LocalRuntime")),
            "verificationLevel": ver_lvl,
            "liveEngineVerified": bool(interaction_verified),
            "capabilities": {
                "projectCreate": "supported",
                "sceneRead": "supported",
                "sceneWrite": "supported" if can_write else "unsupported",
                "viewport": "supported",
                "interactionVerify": "supported" if interaction_verified else "partial",
                "scriptEdit": "supported" if can_write else "unsupported",
                "playtest": "supported",
                "export": "supported",
                "deviceDebug": "unsupported",
            },
            "writeGuards": ["project_scope", "revision_check", "atomic_write", "isolated_verify"],
            "unavailableReason": str(unavailable_reason or ""),
            "limitations": [
                "Headless browser verification runs in an isolated browser lease separate from user preview.",
            ],
            "sourceRevision": rev,
        }

    if eid == "godot":
        scene = Path(godot_scene_path) if godot_scene_path else None
        if scene and project_root:
            root = Path(project_root).resolve()
            scene = (root / scene).resolve()
            if not scene.is_relative_to(root):
                scene = None
        scene_exists = bool(scene and scene.suffix.lower() == ".tscn" and scene.is_file())
        is_configured = bool(scene) if configured is None else bool(configured and scene)
        return {
            "manifestVersion": MANIFEST_VERSION,
            "engineId": "godot",
            "displayName": "Godot 4 (.tscn)",
            "adapterKind": "godot_tscn_file",
            "configured": is_configured,
            "connected": False,
            "ready": bool(scene_exists),
            "executable": bool(scene_exists),
            "mode": "LocalFile",
            "verificationLevel": "static" if scene_exists else "none",
            "liveEngineVerified": False,
            "capabilities": {
                "projectCreate": "partial",
                "sceneRead": "supported" if scene_exists else "partial",
                "sceneWrite": "partial" if (scene_exists and allow_write) else "unsupported",
                "viewport": "unsupported",
                "interactionVerify": "unsupported",
                "scriptEdit": "partial",
                "playtest": "unsupported",
                "export": "unsupported",
                "deviceDebug": "unsupported",
            },
            "writeGuards": ["exact_object_id", "expected_position", "atomic_write", "readback"],
            "unavailableReason": "" if scene_exists else "missing_tscn",
            "limitations": [
                "Local .tscn file adapter only; no live Godot editor viewport or runtime connection.",
            ],
            "sourceRevision": rev,
        }

    if eid in ("mini_wx", "mini_tt"):
        is_wx = eid == "mini_wx"
        display = "微信小游戏" if is_wx else "抖音小游戏"
        adapter_kind = "mini_wx_runtime" if is_wx else "mini_tt_runtime"
        devtools = "微信开发者工具" if is_wx else "抖音开发者工具"
        is_configured = True if configured is None else bool(configured)
        can_write = bool(allow_write and (root_exists or is_configured))
        ver_lvl = str(verification_level or "none")
        return {
            "manifestVersion": MANIFEST_VERSION,
            "engineId": eid,
            "displayName": display,
            "adapterKind": adapter_kind,
            "configured": is_configured,
            "connected": False,
            "ready": bool(is_configured),
            "executable": bool(is_configured),
            "mode": str(mode or "LocalPreview"),
            "verificationLevel": ver_lvl,
            "liveEngineVerified": False,
            "capabilities": {
                "projectCreate": "supported",
                "sceneRead": "supported",
                "sceneWrite": "supported" if can_write else "unsupported",
                "viewport": "partial",
                "interactionVerify": "partial",
                "scriptEdit": "supported" if can_write else "unsupported",
                "playtest": "partial",
                "export": "supported",
                "deviceDebug": "unsupported",
            },
            "writeGuards": ["project_scope", "revision_check", "static_export_gate"],
            "unavailableReason": str(unavailable_reason or ""),
            "limitations": [
                f"Local preview and package export only; real-device debugging requires official {devtools}.",
            ],
            "sourceRevision": rev,
        }

    return {
        "manifestVersion": MANIFEST_VERSION,
        "engineId": eid,
        "displayName": eid,
        "adapterKind": "unknown",
        "configured": False,
        "connected": False,
        "ready": False,
        "executable": False,
        "mode": "Unavailable",
        "verificationLevel": "none",
        "liveEngineVerified": False,
        "capabilities": {
            "projectCreate": "unsupported",
            "sceneRead": "unsupported",
            "sceneWrite": "unsupported",
            "viewport": "unsupported",
            "interactionVerify": "unsupported",
            "scriptEdit": "unsupported",
            "playtest": "unsupported",
            "export": "unsupported",
            "deviceDebug": "unsupported",
        },
        "writeGuards": [],
        "unavailableReason": "unsupported_engine",
        "limitations": [f"Engine '{eid}' is not registered in the unified capability manifest."],
        "sourceRevision": rev,
    }


def build_all_engine_manifests(
    *,
    active_engine: str = "roblox",
    project_root: str | Path | None = None,
    source_revision: str = "",
    allow_write: bool = True,
    roblox_configured: bool = True,
    roblox_connected: bool = False,
    roblox_mode: str = "Disconnected",
    roblox_reason: str = "",
    web_preview_running: bool = False,
    web_preview_page_connected: bool = False,
    web_verified_level: str = "",
    godot_scene_path: str | Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Build the unified manifest map across all five supported GameCraft platforms."""
    act = _norm_engine(active_engine)
    return {
        "roblox": build_engine_capability_manifest(
            "roblox",
            configured=roblox_configured,
            connected=roblox_connected,
            mode=roblox_mode,
            allow_write=allow_write,
            project_root=project_root if act == "roblox" else None,
            source_revision=source_revision if act == "roblox" else "",
            unavailable_reason=roblox_reason,
        ),
        "web": build_engine_capability_manifest(
            "web",
            configured=True,
            connected=web_preview_running or bool(act == "web" and project_root and Path(project_root).is_dir()),
            allow_write=allow_write,
            project_root=project_root if act == "web" else None,
            source_revision=source_revision if act == "web" else "",
            verification_level=web_verified_level if act == "web" else "",
            web_preview_running=web_preview_running,
            web_preview_page_connected=web_preview_page_connected,
        ),
        "godot": build_engine_capability_manifest(
            "godot",
            configured=True,
            allow_write=allow_write,
            project_root=project_root if act == "godot" else None,
            godot_scene_path=godot_scene_path,
            source_revision=source_revision if act == "godot" else "",
        ),
        "mini_wx": build_engine_capability_manifest(
            "mini_wx",
            configured=True,
            allow_write=allow_write,
            project_root=project_root if act == "mini_wx" else None,
            source_revision=source_revision if act == "mini_wx" else "",
        ),
        "mini_tt": build_engine_capability_manifest(
            "mini_tt",
            configured=True,
            allow_write=allow_write,
            project_root=project_root if act == "mini_tt" else None,
            source_revision=source_revision if act == "mini_tt" else "",
        ),
    }


def manifests_from_runtime_ctx(
    ctx: dict[str, Any], *, available_tools: set[str],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Project (active_manifest, all_manifests) directly from Agent runtime context."""
    ek = _norm_engine(ctx.get("engineKind") or "roblox")
    is_ro = bool(ctx.get("mode", "agent") != "agent" or ctx.get("previewOnly") is True)
    rbx_connected = bool(ek == "roblox" and ctx.get("allowStudio") and ctx.get("studioId"))
    rbx_mode = str(ctx.get("studioMode") or ("Edit" if rbx_connected else "Disconnected"))
    if rbx_connected and ctx.get("playtestCrossTurn"):
        rbx_mode = "Play"
    elif rbx_connected and ctx.get("studioEditBound") is False and rbx_mode.lower() == "edit":
        rbx_mode = "Unknown"
    rbx_reason = str(ctx.get("studioReason") or "")
    proj_root = ctx.get("projectRoot") or ctx.get("root")
    src_rev = str(ctx.get("sourceRevision") or "")
    web_running = bool(ctx.get("webPreviewRunning"))
    web_page_connected = bool(ctx.get("webPreviewPageConnected"))
    web_vlevel = str(ctx.get("webVerifiedLevel") or "")
    if ek == "web" and ctx.get("projectId") and "webPreviewRunning" not in ctx and "webVerifiedLevel" not in ctx:
        try:
            from ...agent.runtime.web import preview_capability_state

            live_web = preview_capability_state(
                str(ctx.get("projectId") or ""),
                project_root=proj_root,
                source_revision=src_rev,
            )
            web_running = bool(live_web.get("webPreviewRunning"))
            web_page_connected = bool(live_web.get("webPreviewPageConnected"))
            web_vlevel = str(live_web.get("webVerifiedLevel") or "")
            if not src_rev and live_web.get("sourceRevision"):
                src_rev = str(live_web["sourceRevision"])
        except Exception:
            pass
    manifests = build_all_engine_manifests(
        active_engine=ek,
        project_root=proj_root,
        source_revision=src_rev,
        allow_write=not is_ro,
        roblox_configured=True,
        roblox_connected=rbx_connected,
        roblox_mode=rbx_mode,
        roblox_reason=rbx_reason,
        web_preview_running=web_running,
        web_preview_page_connected=web_page_connected,
        web_verified_level=web_vlevel,
        godot_scene_path=ctx.get("godotScenePath") or load_scene_path(ctx.get("dataDir")),
    )
    active = manifests.get(ek) or build_engine_capability_manifest(ek, allow_write=not is_ro)
    # The active entry describes what this caller can do now. Static adapter
    # support alone cannot grant actions hidden by read-only or worker policy.
    required = {
        "web": {"export": "web.export", "playtest": "web.preview", "interactionVerify": "web.verify"},
        "mini_wx": {"export": "mini.export"},
        "mini_tt": {"export": "mini.export"},
        "roblox": {"sceneWrite": "scene.patch", "playtest": "playtest.control"},
    }
    for capability, tool in required.get(ek, {}).items():
        if tool not in available_tools:
            active["capabilities"][capability] = "unsupported"
    return active, manifests
