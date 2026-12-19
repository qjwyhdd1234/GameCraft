"""Roblox Studio Standard Engine Adapter (#1 reference plugin)."""
from __future__ import annotations
from pathlib import Path
from typing import Any

from ..base import EngineAdapter, EngineCapabilities


class RobloxEngineAdapter(EngineAdapter):
    engine_id = "roblox"
    display_name = "Roblox Studio"
    version = "1.0.0"

    def __init__(self, studio_bridge: Any = None, viewport_stream: Any = None, **_: Any) -> None:
        self._studio_bridge = studio_bridge
        self._viewport_stream = viewport_stream

    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(
            viewport_stream=True,
            camera_control=True,
            scene_tree=True,
            script_edit=True,
            asset_import=True,
            qa_scripts=True,
            qa_model=True,
            qa_security=True,
            qa_ui=True,
            playtest=True,
            voice_actions=[
                "direct_view", "camera_bookmark", "qa_scripts", "qa_model",
                "qa_security", "qa_ui", "playtest", "open_cloud_import",
            ],
        )

    def detect_status(self) -> dict[str, Any]:
        connected = False
        detail = "Roblox Studio bridge idle"
        if self._studio_bridge is not None:
            try:
                st = self._studio_bridge.status() if callable(getattr(self._studio_bridge, "status", None)) else {}
                connected = bool(st.get("connected") or st.get("studioConnected"))
                detail = str(st.get("detail") or ("Connected to Roblox Studio" if connected else "Waiting for Roblox Studio"))
            except Exception as exc:
                detail = f"Bridge probe error: {exc}"
        return {"installed": True, "connected": connected, "ready": True, "detail": detail}

    def viewport_status(self) -> dict[str, Any]:
        if self._viewport_stream is not None and callable(getattr(self._viewport_stream, "status", None)):
            try:
                return {"ok": True, "engine": self.engine_id, "supported": True, "stream": self._viewport_stream.status()}
            except Exception as exc:
                return {"ok": False, "engine": self.engine_id, "supported": True, "error": str(exc)}
        return {"ok": True, "engine": self.engine_id, "supported": True}

    def list_scene(self, project_root: Path) -> dict[str, Any]:
        st = self.detect_status()
        connected = bool(st.get("connected"))
        return {
            "ok": False, "engine": self.engine_id, "supported": True,
            "ready": connected, "executed": False,
            "status": "use_async_bridge" if connected else "studio_disconnected",
            "error": "实时场景树需通过异步 StudioBridge 读取" if connected else "Roblox Studio 未连接",
        }

    def run_qa(self, kind: str, project_root: Path, **kwargs: Any) -> dict[str, Any]:
        try:
            from ...platforms import get_platform_adapter
            pa = get_platform_adapter("roblox")
            return {
                "ok": False, "engine": self.engine_id, "kind": kind,
                "supported": True, "ready": True, "executed": False,
                "status": "not_executed", "platformAdapter": type(pa).__name__,
                "error": "统一适配器尚未执行实时 QA 探针",
            }
        except Exception as exc:
            return {"ok": False, "engine": self.engine_id, "kind": kind, "supported": True, "ready": False, "executed": False, "error": str(exc)}

    def import_asset(self, asset_path: Path, project_root: Path, **kwargs: Any) -> dict[str, Any]:
        """Preflight a 3D asset and check creator/type-scoped SHA-256 dedup cache."""
        p = Path(asset_path)
        if not p.is_absolute():
            p = (Path(project_root) / p).resolve()
        if not p.is_file():
            return {"ok": False, "engine": self.engine_id, "supported": True, "executed": False, "error": f"Asset not found: {p}"}
        from ...glb_preflight import inspect_glb_preflight
        from ...open_cloud import OpenCloudAssetCache

        preflight = inspect_glb_preflight(p) if p.suffix.lower() == ".glb" else {"passed": True, "skipped": True}
        if not preflight.get("passed", True) and not kwargs.get("skip_preflight"):
            return {"ok": False, "engine": self.engine_id, "supported": True, "executed": False, "stage": "preflight", "preflight": preflight, "error": "; ".join(preflight.get("errors") or ["GLB preflight failed"])}
        cache_dir = Path(kwargs["cache_dir"]) if kwargs.get("cache_dir") else (Path(project_root) / ".gas" / "open_cloud")
        cache = OpenCloudAssetCache(cache_dir)
        sha = cache.sha256_file(p)
        scope = OpenCloudAssetCache.compute_scope(
            creator_user_id=str(kwargs.get("creator_user_id") or ""),
            creator_group_id=str(kwargs.get("creator_group_id") or ""),
            asset_type=str(kwargs.get("asset_type") or "Model"),
        )
        cached = None if (kwargs.get("force_reupload") or not scope) else cache.lookup(sha, scope=scope)
        if cached:
            return {"ok": True, "engine": self.engine_id, "supported": True, "ready": True, "executed": True, "status": "cache_hit", "cacheHit": True, "cacheScope": scope, "sha256": sha, "assetId": cached.get("assetId"), "preflight": preflight, "cached": cached}
        return {"ok": False, "engine": self.engine_id, "supported": True, "ready": True, "executed": False, "status": "upload_required", "cacheHit": False, "cacheScope": scope, "sha256": sha, "preflight": preflight, "readyForUpload": True}


def create_adapter(**kwargs: Any) -> RobloxEngineAdapter:
    return RobloxEngineAdapter(**kwargs)
