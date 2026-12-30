"""Fault-Isolated Multi-Engine Plugin Registry & Voice Capability Discovery (Batch 3)."""
from __future__ import annotations
import importlib.util, json
from pathlib import Path
from typing import Any

from .base import EngineAdapter, validate_adapter_contract
from .roblox import RobloxEngineAdapter
from .scene_binding import load_scene_path


class EngineRegistry:
    """Manages standard EngineAdapter plugins with per-plugin fault isolation."""

    def __init__(
        self, *, studio_bridge: Any = None, viewport_stream: Any = None,
        adapters_dir: Path | None = None, auto_discover: bool = True, data_dir: Path | None = None,
    ) -> None:
        if data_dir is None:
            # The application constructs the multi-engine router in this same directory.
            from ...config import APP_DATA_DIR

            data_dir = APP_DATA_DIR
        self.data_dir = data_dir
        self._deps: dict[str, Any] = {"studio_bridge": studio_bridge, "viewport_stream": viewport_stream}
        self._adapters: dict[str, EngineAdapter] = {}
        self._disabled: dict[str, dict[str, Any]] = {}
        self.active_engine_id: str = "roblox"
        self.adapters_dir = Path(adapters_dir) if adapters_dir else Path(__file__).resolve().parent
        self.register(RobloxEngineAdapter(**self._deps))
        if auto_discover:
            self.discover_plugins(self.adapters_dir)

    def register(self, adapter: EngineAdapter) -> tuple[bool, list[str]]:
        ok, errs = validate_adapter_contract(adapter)
        eid = str(getattr(adapter, "engine_id", "") or "unknown").strip().lower()
        if not ok:
            self._disabled[eid] = {"engineId": eid, "status": "disabled", "errors": errs}
            return False, errs
        self._adapters[eid] = adapter
        self._disabled.pop(eid, None)
        return True, []

    def discover_plugins(self, root_dir: Path) -> dict[str, Any]:
        loaded: list[str] = []
        failed: dict[str, str] = {}
        root = Path(root_dir)
        if not root.is_dir():
            return {"loaded": loaded, "failed": failed}
        for sub in sorted(root.iterdir()):
            if not sub.is_dir() or sub.name.startswith("_"):
                continue
            manifest_path = sub / "manifest.json"
            if not manifest_path.is_file():
                continue
            eid = sub.name.lower()
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                eid = str(manifest.get("engine_id") or sub.name).strip().lower()
                if eid == "roblox" and "roblox" in self._adapters:
                    continue
                entry_mod = str(manifest.get("entry_module") or "adapter.py")
                factory_name = str(manifest.get("entry_factory") or "create_adapter")
                mod_path = (sub / entry_mod).resolve()
                if not mod_path.is_file():
                    raise FileNotFoundError(f"Entry module not found: {entry_mod}")
                spec = importlib.util.spec_from_file_location(f"gas_engine_plugin_{eid}", str(mod_path))
                if not spec or not spec.loader:
                    raise ImportError(f"Cannot load spec for {mod_path}")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                factory = getattr(mod, factory_name, None)
                if not callable(factory):
                    raise AttributeError(f"Missing callable {factory_name} in {entry_mod}")
                ok, errs = self.register(factory(**self._deps))
                if ok:
                    loaded.append(eid)
                else:
                    failed[eid] = "; ".join(errs)
            except Exception as exc:
                self._disabled[eid] = {"engineId": eid, "status": "disabled", "errors": [str(exc)]}
                failed[eid] = str(exc)
        return {"loaded": loaded, "failed": failed}

    def get(self, engine_id: str) -> EngineAdapter | None:
        return self._adapters.get(str(engine_id or "").strip().lower())

    def get_active(self) -> EngineAdapter | None:
        return self._adapters.get(self.active_engine_id) or self._adapters.get("roblox")

    def set_active(self, engine_id: str) -> dict[str, Any]:
        eid = str(engine_id or "").strip().lower()
        if eid not in self._adapters:
            return {
                "ok": False, "error": f"Engine '{eid}' is not available",
                "availableEngines": list(self._adapters.keys()),
                "disabledEngines": list(self._disabled.keys()),
            }
        self.active_engine_id = eid
        return {"ok": True, "activeEngine": eid, "manifest": self._adapters[eid].voice_manifest()}

    def voice_capabilities_catalog(self) -> dict[str, Any]:
        from .capability_manifest import build_all_engine_manifests

        active = self.get_active()
        engines: dict[str, Any] = {}
        for eid, ad in list(self._adapters.items()):
            try:
                engines[eid] = ad.voice_manifest()
            except Exception as exc:
                self._disabled[eid] = {"engineId": eid, "status": "disabled", "errors": [str(exc)]}
        rbx_status = (engines.get("roblox") or {}).get("status") or {}
        rbx_connected = bool(rbx_status.get("connected"))
        active_id = active.engine_id if active else self.active_engine_id
        manifests = build_all_engine_manifests(
            active_engine=active_id or "roblox",
            godot_scene_path=load_scene_path(self.data_dir),
            roblox_configured="roblox" in self._adapters,
            roblox_connected=rbx_connected,
            roblox_mode="Edit" if rbx_connected else "Disconnected",
        )
        return {
            "activeEngine": active.engine_id if active else None,
            "activeCapabilities": (engines.get(active.engine_id, {}) or {}).get("capabilities", {}) if active else {},
            "activeManifest": manifests.get(active_id or "roblox"),
            "manifests": manifests,
            "engines": engines,
            "disabledEngines": dict(self._disabled),
        }
