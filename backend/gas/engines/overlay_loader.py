"""GameCraft Phase 3 — Independent Evolution Overlay Layer (Zero-Conflict Base Upgrades)."""
from __future__ import annotations

import json, os, re, time
from pathlib import Path
from typing import Any

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
ALLOWED_KINDS = ("css", "json", "py")


class OverlayManager:
    def __init__(self, data_dir: Path) -> None:
        self.overlays_dir = Path(data_dir).resolve() / "evolution" / "overlays"
        self.overlays_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.overlays_dir / "manifest.json"
        self._manifest: dict[str, dict[str, Any]] = self._load_manifest()

    def _load_manifest(self) -> dict[str, dict[str, Any]]:
        if self.manifest_path.is_file():
            try:
                data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _save_manifest(self) -> None:
        tmp = self.manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.manifest_path)

    def _validate_id(self, overlay_id: str) -> str:
        oid = (overlay_id or "").strip()
        if not SAFE_ID_RE.match(oid):
            raise ValueError(f"Invalid overlay_id: {overlay_id!r}")
        return oid

    def list_overlays(self) -> list[dict[str, Any]]:
        items = list(self._manifest.values())
        items.sort(key=lambda x: float(x.get("updatedAt") or 0), reverse=True)
        return items

    def save_overlay(
        self, overlay_id: str, kind: str, content: str,
        title: str = "", enabled: bool = True, intent: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        oid = self._validate_id(overlay_id)
        if kind not in ALLOWED_KINDS:
            raise ValueError(f"Unsupported overlay kind: {kind}")
        fname = f"{oid}.{kind}"
        fpath = self.overlays_dir / fname
        fpath.write_text(content, encoding="utf-8")
        now = time.time()
        prev = self._manifest.get(oid) or {}
        entry = {
            "id": oid, "kind": kind, "file": fname,
            "title": title or prev.get("title") or oid,
            "enabled": bool(enabled),
            "intent": intent or prev.get("intent") or {"goal": title or oid, "layer": "overlay"},
            "createdAt": prev.get("createdAt") or now,
            "updatedAt": now, "size": fpath.stat().st_size,
        }
        self._manifest[oid] = entry
        self._save_manifest()
        return entry

    def toggle_overlay(self, overlay_id: str, enabled: bool) -> dict[str, Any]:
        oid = self._validate_id(overlay_id)
        if oid not in self._manifest:
            raise FileNotFoundError(f"Overlay not found: {oid}")
        self._manifest[oid]["enabled"] = bool(enabled)
        self._manifest[oid]["updatedAt"] = time.time()
        self._save_manifest()
        return self._manifest[oid]

    def delete_overlay(self, overlay_id: str) -> dict[str, Any]:
        oid = self._validate_id(overlay_id)
        entry = self._manifest.pop(oid, None)
        if not entry:
            raise FileNotFoundError(f"Overlay not found: {oid}")
        fpath = self.overlays_dir / entry["file"]
        if fpath.is_file():
            fpath.unlink()
        self._save_manifest()
        return {"ok": True, "deleted": oid}

    def get_combined_css(self) -> str:
        chunks: list[str] = []
        for entry in sorted(self._manifest.values(), key=lambda x: float(x.get("createdAt") or 0)):
            if entry.get("kind") == "css" and entry.get("enabled"):
                fpath = self.overlays_dir / entry["file"]
                if fpath.is_file():
                    chunks.append(f"/* overlay: {entry['id']} */\n" + fpath.read_text(encoding="utf-8"))
        return "\n\n".join(chunks)
