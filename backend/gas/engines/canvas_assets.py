"""Read-only project assets. Never copy build output or expose private workbench state."""
from __future__ import annotations

from pathlib import Path
import os
from typing import Any

from .visual_parser import classify_visual_asset

_IMAGE = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
_MODEL = {".glb", ".gltf", ".fbx", ".obj", ".blend"}
_MEDIA = _IMAGE | _MODEL | {".wav", ".mp3", ".ogg", ".m4a"}
_DIRECTORIES = {"art", "images", "img", "textures", "models", "audio", "sounds", "music",
                "sprites", "assets", "public", "static", "resources", "media", "generated", "src"}
_SKIP = {"node_modules", "dist", "exports", "build", "builds", "vendor", "coverage", "__pycache__"}


def canvas_files(root: Path, *, limit: int = 2000) -> list[dict[str, Any]]:
    """Scan media roots only. The sole private tree allowed is published .gamecraft/assets."""
    root = root.resolve()
    files = {}
    for directory, folders, names in os.walk(root, followlinks=False):
        base = Path(directory)
        rel = base.relative_to(root)
        if not rel.parts:
            folders[:] = [d for d in folders if d.lower() in _DIRECTORIES or d == ".gamecraft"]
        elif rel.as_posix() == ".gamecraft":
            folders[:] = [d for d in folders if d == "assets"]
            continue
        else:
            folders[:] = [d for d in folders if not d.startswith(".") and d.lower() not in _SKIP]
        folders[:] = [d for d in folders if not (base / d).is_symlink()
                      and not getattr(base / d, "is_junction", lambda: False)()]
        for name in names:
            if name.startswith("."):
                continue
            path = base / name
            ext = path.suffix.lower()
            if ext not in _MEDIA and not (ext == ".html" and rel.parts[:1] == ("assets",)):
                continue
            try:
                if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
                    continue
                stat = path.stat()
            except (OSError, RuntimeError):
                continue
            key = path.relative_to(root).as_posix()
            internal = rel.parts[:2] == (".gamecraft", "assets")
            group = "生成的素材" if internal else "/".join(rel.parts[1:] if rel.parts[:1] == ("assets",) else rel.parts)
            files[key] = dict(path=key, name=name, group=group or "root", ext=ext,
                              bytes=stat.st_size, mtime=int(stat.st_mtime), revision=str(stat.st_mtime_ns))

    covers = set()
    for item in files.values():
        if item["ext"] not in _MODEL:
            continue
        path = Path(item["path"])
        stem = path.stem.removesuffix("_preview")
        for name in (f"{stem}_quad.png", f"{stem}_quad.webp", f"{stem}_cycles.png",
                     f"{stem}_preview.png", f"{path.stem}_preview.png", f"{stem}.png",
                     f"{path.stem}.png", "preview.png"):
            cover = (path.parent / name).as_posix()
            if cover in files:
                item["previewImage"] = cover
                item["coverRevision"] = files[cover]["revision"]
                if cover.startswith(".gamecraft/assets/") and name == "preview.png":
                    covers.add(cover)
                break
    items = sorted((v for k, v in files.items() if k not in covers),
                   key=lambda v: (-int(v["revision"]), v["path"]))[:limit]
    for item in items:
        item["contentClass"] = classify_visual_asset(item["path"], title=item["name"])
    return items
