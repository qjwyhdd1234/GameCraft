"""Standard Game Engine Adapter Contract & Validator (Batch 3)."""
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class EngineCapabilities:
    viewport_stream: bool = False
    camera_control: bool = False
    scene_tree: bool = False
    script_edit: bool = False
    asset_import: bool = False
    qa_scripts: bool = False
    qa_model: bool = False
    qa_security: bool = False
    qa_ui: bool = False
    playtest: bool = False
    voice_actions: list[str] = field(default_factory=list)


class EngineAdapter(ABC):
    """Standard pluggable interface for target game engines (Roblox, Godot, Unity, Unreal, Web)."""
    engine_id: str = ""
    display_name: str = ""
    version: str = "1.0.0"

    @abstractmethod
    def capabilities(self) -> EngineCapabilities:
        raise NotImplementedError

    @abstractmethod
    def detect_status(self) -> dict[str, Any]:
        raise NotImplementedError

    def list_scene(self, project_root: Path) -> dict[str, Any]:
        return {"ok": False, "engine": self.engine_id, "error": "scene_tree not implemented"}

    def run_qa(self, kind: str, project_root: Path, **kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "engine": self.engine_id, "kind": kind, "error": "qa not implemented"}

    def viewport_status(self) -> dict[str, Any]:
        return {"ok": True, "engine": self.engine_id, "supported": False}

    def import_asset(self, asset_path: Path, project_root: Path, **kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "engine": self.engine_id, "error": "asset_import not implemented"}

    def voice_manifest(self) -> dict[str, Any]:
        return {
            "engineId": self.engine_id, "displayName": self.display_name, "version": self.version,
            "capabilities": asdict(self.capabilities()), "status": self.detect_status(),
        }


REQUIRED_ADAPTER_METHODS: tuple[str, ...] = (
    "capabilities", "detect_status", "list_scene", "run_qa", "viewport_status", "import_asset", "voice_manifest",
)


def validate_adapter_contract(adapter: Any) -> tuple[bool, list[str]]:
    errors: list[str] = []
    if not isinstance(adapter, EngineAdapter):
        return False, ["Adapter must subclass EngineAdapter"]
    if not str(getattr(adapter, "engine_id", "")).strip():
        errors.append("Missing non-empty engine_id")
    if not str(getattr(adapter, "display_name", "")).strip():
        errors.append("Missing non-empty display_name")
    for m in REQUIRED_ADAPTER_METHODS:
        if not callable(getattr(adapter, m, None)):
            errors.append(f"Missing callable method: {m}")
    try:
        if not isinstance(adapter.capabilities(), EngineCapabilities):
            errors.append("capabilities() must return EngineCapabilities")
    except Exception as exc:
        errors.append(f"capabilities() raised: {exc}")
    try:
        st = adapter.detect_status()
        if not isinstance(st, dict) or not {"installed", "connected", "ready"}.issubset(st.keys()):
            errors.append("detect_status() must return dict with installed/connected/ready")
    except Exception as exc:
        errors.append(f"detect_status() raised: {exc}")
    try:
        vm = adapter.voice_manifest()
        if not isinstance(vm, dict) or "engineId" not in vm or "capabilities" not in vm:
            errors.append("voice_manifest() must return dict with engineId and capabilities")
    except Exception as exc:
        errors.append(f"voice_manifest() raised: {exc}")
    return (len(errors) == 0), errors
