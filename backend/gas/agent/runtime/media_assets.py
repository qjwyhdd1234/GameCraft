"""Read-only local media asset inventory & validation runtime tools (2D, Audio, Animation).

Strictly read-only (`mutated=False`), deterministic, project-scoped, and symlink/traversal safe.
Reuses `gas.engines.glb_preflight._parse_glb_json` for GLB animation/skin inspection.
Wired into `tools.py` / `authz.py` / `contracts.py` across all four platforms.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import struct
from typing import Any
import wave

from ...engines.glb_preflight import _parse_glb_json

TOOLS: list[tuple[str, str]] = [
    (
        "media.inspect_2d",
        "{path?:str,subdir?:str,offset?:int,limit?:int,extensions?:str[]} "
        "read-only 2D image/UI asset check (dims/channels/alpha/corrupt) in projectRoot",
    ),
    (
        "media.inspect_audio",
        "{path?:str,subdir?:str,offset?:int,limit?:int,extensions?:str[]} "
        "read-only audio asset check (WAV/OGG/MP3/FLAC/M4A header/rate/dur) in projectRoot",
    ),
    (
        "media.inspect_animation",
        "{path?:str,subdir?:str,offset?:int,limit?:int,extensions?:str[]} "
        "read-only animation/rig asset check (GLB/GLTF/BVH/JSON tracks/bones/dur) in projectRoot",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "media.inspect_2d": {
        "description": (
            "Read-only inventory and integrity check for 2D textures, sprites, and UI images "
            "(PNG/JPG/WEBP/SVG/GIF/BMP) strictly inside projectRoot."
        ),
        "properties": {
            "path": {"type": "string", "description": "Optional single file relative to projectRoot."},
            "subdir": {"type": "string", "description": "Optional subdirectory relative to projectRoot."},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            "extensions": {"type": "array", "items": {"type": "string"}},
        },
        "required": [],
    },
    "media.inspect_audio": {
        "description": (
            "Read-only inventory and header/metadata validation for local audio files "
            "(WAV/OGG/MP3/FLAC/M4A) strictly inside projectRoot."
        ),
        "properties": {
            "path": {"type": "string", "description": "Optional single file relative to projectRoot."},
            "subdir": {"type": "string", "description": "Optional subdirectory relative to projectRoot."},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            "extensions": {"type": "array", "items": {"type": "string"}},
        },
        "required": [],
    },
    "media.inspect_animation": {
        "description": (
            "Read-only inventory and metadata validation for local animation/rig files "
            "(GLB/GLTF/BVH/JSON keyframe tracks) strictly inside projectRoot."
        ),
        "properties": {
            "path": {"type": "string", "description": "Optional single file relative to projectRoot."},
            "subdir": {"type": "string", "description": "Optional subdirectory relative to projectRoot."},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            "extensions": {"type": "array", "items": {"type": "string"}},
        },
        "required": [],
    },
}

READS: frozenset[str] = frozenset({"media.inspect_2d", "media.inspect_audio", "media.inspect_animation"})

LABELS: dict[str, str] = {
    "media.inspect_2d": "只读盘点与校验工程内 2D 图片资产",
    "media.inspect_audio": "只读盘点与校验工程内音频资产",
    "media.inspect_animation": "只读盘点与校验工程内动画与骨骼片段",
}

EFFECTS: dict[str, str] = {
    "media.inspect_2d": "read",
    "media.inspect_audio": "read",
    "media.inspect_animation": "read",
}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": name,
        "description": desc,
        "detailedSchema": DETAILED_SCHEMAS[name],
        "label": LABELS[name],
        "group": "media",
        "effect": EFFECTS[name],
        "readOnly": True,
        "platforms": ["roblox", "web", "mini_wx", "mini_tt"],
    }
    for name, desc in TOOLS
]

_DEFAULT_EXT_2D: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif", ".bmp"})
_DEFAULT_EXT_AUDIO: frozenset[str] = frozenset({".wav", ".ogg", ".mp3", ".flac", ".m4a"})
_DEFAULT_EXT_ANIM: frozenset[str] = frozenset({".glb", ".gltf", ".bvh", ".json"})
_SKIP_DIRS: frozenset[str] = frozenset({".git", ".gamecraft", "node_modules", "__pycache__", "exports", "dist", "build"})

_MAX_LIMIT = 200
_MAX_SCAN_FILES = 2000
_MAX_JSON_BYTES = 16 * 1024 * 1024
_MAX_SVG_BYTES = 4 * 1024 * 1024

_MPEG_SR_TABLE: dict[int, tuple[int, ...]] = {
    3: (44100, 48000, 32000),  # MPEG1
    2: (22050, 24000, 16000),  # MPEG2
    0: (11025, 12000, 8000),   # MPEG2.5
}

_SVG_DIM_RE = re.compile(r"""\b(width|height)\s*=\s*["']\s*([0-9]+(?:\.[0-9]+)?)""", re.IGNORECASE)
_SVG_VIEWBOX_RE = re.compile(r"""\bviewBox\s*=\s*["']\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)""", re.IGNORECASE)
_BVH_JOINT_RE = re.compile(r"^\s*(?:ROOT|JOINT)\s+\S+", re.MULTILINE)
_BVH_FRAMES_RE = re.compile(r"^\s*Frames:\s*(\d+)", re.MULTILINE)
_BVH_FRAMETIME_RE = re.compile(r"^\s*Frame\s+Time:\s*([0-9.eE+-]+)", re.MULTILINE)


def _err(code: str, message: str, *, data: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = dict(data or {})
    payload.setdefault("ok", False)
    payload.setdefault("code", code)
    payload.setdefault("error", message)
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "code": code,
        "error": message,
        "summary": message,
        "data": payload,
    }


def _ok(summary: str, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "status": "verified",
        "summary": summary,
        "data": data,
    }


def _iso_mtime(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        return ""


def _resolve_root(ctx: dict[str, Any]) -> tuple[Path | None, str, dict[str, Any] | None]:
    pid = str(ctx.get("projectId") or "").strip()
    root_raw = ctx.get("projectRoot") or ctx.get("root")
    if not pid or not root_raw:
        return (None, pid, _err("SCOPE_CHANGED", "Active projectId and projectRoot are required."))
    try:
        root = Path(str(root_raw)).resolve()
    except OSError as exc:
        return (None, pid, _err("SCOPE_CHANGED", f"Invalid projectRoot: {exc}"))
    if not root.exists() or not root.is_dir():
        return (None, pid, _err("MISSING_ROOT", f"Project root does not exist: {root}"))
    return (root, pid, None)


def _check_inside_root(root: Path, raw_rel: str) -> tuple[Path | None, dict[str, Any] | None]:
    """Validate relative path stays inside `root`, rejecting `..`, absolute escapes, and escaping symlinks."""
    cleaned = raw_rel.strip().replace("\\", "/")
    if not cleaned:
        return (root, None)
    if cleaned.startswith("/") or re.match(r"^[a-zA-Z]:", cleaned):
        return (None, _err("PATH_OUTSIDE_PROJECT", f"Absolute path is not permitted: {raw_rel}"))
    candidate = root / cleaned
    # Check intermediate symlinks first
    cur = root
    for part in Path(cleaned).parts:
        if part in ("", "."):
            continue
        if part == "..":
            return (None, _err("PATH_OUTSIDE_PROJECT", f"Path traversal is not permitted: {raw_rel}"))
        cur = cur / part
        if cur.is_symlink():
            try:
                cur.resolve().relative_to(root)
            except ValueError:
                return (None, _err("PATH_OUTSIDE_PROJECT", f"Symlink escapes project root: {raw_rel}"))
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        return (None, _err("PATH_OUTSIDE_PROJECT", f"Path escapes project root: {raw_rel}"))
    return (resolved, None)


def _normalize_exts(raw_exts: Any, allowed: frozenset[str]) -> frozenset[str]:
    if not isinstance(raw_exts, list) or not raw_exts:
        return allowed
    out: set[str] = set()
    for item in raw_exts:
        if not isinstance(item, str):
            continue
        ext = item.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        if ext in allowed:
            out.add(ext)
    return frozenset(out) if out else allowed


def _clamp_paging(args: dict[str, Any]) -> tuple[int, int]:
    try:
        offset = max(0, int(args.get("offset", 0)))
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = int(args.get("limit", 50))
    except (TypeError, ValueError):
        limit = 50
    limit = max(1, min(_MAX_LIMIT, limit))
    return (offset, limit)


def _collect_targets(
    root: Path,
    args: dict[str, Any],
    allowed_exts: frozenset[str],
) -> tuple[list[Path], int, bool, dict[str, Any] | None]:
    """Return (sorted_files, skipped_out_of_scope_symlinks, scan_truncated, optional_error)."""
    exts = _normalize_exts(args.get("extensions"), allowed_exts)
    raw_path = str(args.get("path") or "").strip()
    raw_subdir = str(args.get("subdir") or "").strip()

    if raw_path:
        target, err = _check_inside_root(root, raw_path)
        if err:
            return ([], 0, False, err)
        assert target is not None
        if not target.is_file():
            return ([], 0, False, _err("NOT_FOUND", f"File not found in project: {raw_path}"))
        return ([target], 0, False, None)

    base, err = _check_inside_root(root, raw_subdir)
    if err:
        return ([], 0, False, err)
    assert base is not None
    if not base.exists() or not base.is_dir():
        return ([], 0, False, None)

    files: list[Path] = []
    skipped_symlinks = 0
    truncated = False

    def _walk(folder: Path) -> None:
        nonlocal skipped_symlinks, truncated
        if truncated:
            return
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for entry in entries:
            if entry.is_symlink():
                try:
                    entry.resolve().relative_to(root)
                except ValueError:
                    skipped_symlinks += 1
                    continue
                # Skip symlink directories to avoid cycles
                if entry.is_dir():
                    continue
            if entry.is_dir():
                if entry.name in _SKIP_DIRS:
                    continue
                _walk(entry)
                continue
            if entry.is_file() and entry.suffix.lower() in exts:
                try:
                    entry.resolve().relative_to(root)
                except ValueError:
                    skipped_symlinks += 1
                    continue
                files.append(entry)
                if len(files) >= _MAX_SCAN_FILES:
                    truncated = True
                    return

    _walk(base)
    return (files, skipped_symlinks, truncated, None)


# ---------------------------------------------------------------------------
# 2D Image / UI Inspector
# ---------------------------------------------------------------------------

def _mode_channels_alpha(mode: str) -> tuple[int | None, bool]:
    m = mode.upper()
    if m == "RGBA":
        return (4, True)
    if m == "RGB":
        return (3, False)
    if m == "LA":
        return (2, True)
    if m in ("L", "1", "I", "F"):
        return (1, False)
    if m == "P":
        return (1, False)
    if m == "CMYK":
        return (4, False)
    return (None, "A" in m)


def _inspect_svg(path: Path, size: int) -> dict[str, Any]:
    if size == 0:
        return {"valid": False, "format": "svg", "error": "empty_file"}
    if size > _MAX_SVG_BYTES:
        return {"valid": False, "format": "svg", "error": "svg_too_large"}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {"valid": False, "format": "svg", "error": f"invalid_utf8:{exc}"}
    lower = text.lower()
    if "<!doctype" in lower and "<!entity" in lower:
        return {"valid": False, "format": "svg", "error": "unsafe_entity_declaration"}
    if "<svg" not in lower or "</svg>" not in lower:
        return {"valid": False, "format": "svg", "error": "malformed_svg"}
    width: float | None = None
    height: float | None = None
    vb = _SVG_VIEWBOX_RE.search(text)
    if vb:
        try:
            width = float(vb.group(1))
            height = float(vb.group(2))
        except ValueError:
            pass
    for attr, val in _SVG_DIM_RE.findall(text[:2048]):
        try:
            num = float(val)
        except ValueError:
            continue
        if attr.lower() == "width" and width is None:
            width = num
        elif attr.lower() == "height" and height is None:
            height = num
    return {
        "valid": True,
        "format": "svg",
        "width": int(round(width)) if width is not None else None,
        "height": int(round(height)) if height is not None else None,
        "mode": "VECTOR",
        "channels": None,
        "hasAlpha": True,
    }


def _inspect_one_2d(root: Path, path: Path) -> dict[str, Any]:
    rel = path.relative_to(root).as_posix()
    try:
        st = path.stat()
    except OSError as exc:
        return {"path": rel, "valid": False, "sizeBytes": 0, "mtime": "", "error": f"stat_failed:{exc}"}

    base: dict[str, Any] = {"path": rel, "sizeBytes": st.st_size, "mtime": _iso_mtime(path)}
    ext = path.suffix.lower()
    if ext == ".svg":
        base.update(_inspect_svg(path, st.st_size))
        return base

    if st.st_size == 0:
        base.update({"valid": False, "format": ext.lstrip("."), "error": "empty_file"})
        return base

    try:
        from PIL import Image

        with Image.open(path) as im:
            fmt = str(im.format or ext.lstrip(".")).lower()
            w, h = im.size
            mode = str(im.mode or "")
            channels, has_alpha = _mode_channels_alpha(mode)
            if mode == "P" and "transparency" in im.info:
                has_alpha = True
            im.verify()
        base.update(
            {
                "valid": True,
                "format": fmt,
                "width": w,
                "height": h,
                "mode": mode,
                "channels": channels,
                "hasAlpha": has_alpha,
            }
        )
    except Exception as exc:
        base.update({"valid": False, "format": ext.lstrip("."), "error": f"corrupt_image:{type(exc).__name__}"})
    return base


# ---------------------------------------------------------------------------
# Audio Inspector (WAV/OGG/MP3/FLAC/M4A)
# ---------------------------------------------------------------------------

def _inspect_wav(path: Path) -> dict[str, Any]:
    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        nf = wf.getnframes()
    if ch <= 0 or sr <= 0 or sw <= 0:
        return {"valid": False, "format": "wav", "error": "invalid_wav_params"}
    dur = round(nf / float(sr), 4) if sr > 0 else 0.0
    return {
        "valid": True,
        "format": "wav",
        "channels": ch,
        "sampleRate": sr,
        "bitDepth": sw * 8,
        "frameCount": nf,
        "durationSec": dur,
    }


def _inspect_ogg(head: bytes) -> dict[str, Any]:
    if len(head) < 27 or head[:4] != b"OggS" or head[4] != 0:
        return {"valid": False, "format": "ogg", "error": "invalid_ogg_header"}
    out: dict[str, Any] = {"valid": True, "format": "ogg"}
    vi = head.find(b"\x01vorbis")
    if vi != -1 and len(head) >= vi + 16:
        out["channels"] = int(head[vi + 11])
        out["sampleRate"] = int(struct.unpack("<I", head[vi + 12 : vi + 16])[0])
        return out
    oi = head.find(b"OpusHead")
    if oi != -1 and len(head) >= oi + 16:
        out["channels"] = int(head[oi + 9])
        out["sampleRate"] = int(struct.unpack("<I", head[oi + 12 : oi + 16])[0])
    return out


def _inspect_flac(head: bytes) -> dict[str, Any]:
    if len(head) < 42 or head[:4] != b"fLaC":
        return {"valid": False, "format": "flac", "error": "invalid_flac_header"}
    btype = head[4] & 0x7F
    blen = int.from_bytes(head[5:8], "big")
    if btype != 0 or blen < 34:
        return {"valid": True, "format": "flac"}
    si = head[8:42]
    bits = int.from_bytes(si[10:18], "big")
    sr = (bits >> 44) & 0xFFFFF
    ch = ((bits >> 41) & 0x7) + 1
    bps = ((bits >> 36) & 0x1F) + 1
    total_samples = bits & ((1 << 36) - 1)
    dur = round(total_samples / float(sr), 4) if sr > 0 else None
    return {
        "valid": True,
        "format": "flac",
        "sampleRate": sr or None,
        "channels": ch,
        "bitDepth": bps,
        "durationSec": dur,
    }


def _inspect_mp3(path: Path, size: int) -> dict[str, Any]:
    if size < 4:
        return {"valid": False, "format": "mp3", "error": "truncated_mp3"}
    with path.open("rb") as fh:
        prefix = fh.read(10)
        offset = 0
        if prefix[:3] == b"ID3" and len(prefix) == 10:
            tag_sz = (
                ((prefix[6] & 0x7F) << 21)
                | ((prefix[7] & 0x7F) << 14)
                | ((prefix[8] & 0x7F) << 7)
                | (prefix[9] & 0x7F)
            )
            offset = 10 + tag_sz
            if offset >= size:
                return {"valid": False, "format": "mp3", "error": "id3_only_no_audio"}
            fh.seek(offset)
            scan = fh.read(4096)
        else:
            fh.seek(0)
            scan = fh.read(4096)
    for i in range(len(scan) - 3):
        b0, b1, b2, b3 = scan[i], scan[i + 1], scan[i + 2], scan[i + 3]
        if b0 == 0xFF and (b1 & 0xE0) == 0xE0:
            ver_bits = (b1 >> 3) & 0x3
            layer_bits = (b1 >> 1) & 0x3
            br_idx = (b2 >> 4) & 0xF
            sr_idx = (b2 >> 2) & 0x3
            if ver_bits == 1 or layer_bits == 0 or br_idx in (0, 0xF) or sr_idx == 3:
                continue
            sr = _MPEG_SR_TABLE.get(ver_bits, (0, 0, 0))[sr_idx]
            ch = 1 if ((b3 >> 6) & 0x3) == 3 else 2
            return {"valid": True, "format": "mp3", "sampleRate": sr, "channels": ch}
    return {"valid": False, "format": "mp3", "error": "invalid_mp3_frame_sync"}


def _inspect_m4a(head: bytes) -> dict[str, Any]:
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return {"valid": True, "format": "m4a"}
    return {"valid": False, "format": "m4a", "error": "invalid_m4a_header"}


def _inspect_one_audio(root: Path, path: Path) -> dict[str, Any]:
    rel = path.relative_to(root).as_posix()
    try:
        st = path.stat()
    except OSError as exc:
        return {"path": rel, "valid": False, "sizeBytes": 0, "mtime": "", "error": f"stat_failed:{exc}"}
    base: dict[str, Any] = {"path": rel, "sizeBytes": st.st_size, "mtime": _iso_mtime(path)}
    ext = path.suffix.lower()
    if st.st_size == 0:
        base.update({"valid": False, "format": ext.lstrip("."), "error": "empty_file"})
        return base
    try:
        if ext == ".wav":
            base.update(_inspect_wav(path))
        elif ext == ".mp3":
            base.update(_inspect_mp3(path, st.st_size))
        else:
            with path.open("rb") as fh:
                head = fh.read(256)
            if ext == ".ogg":
                base.update(_inspect_ogg(head))
            elif ext == ".flac":
                base.update(_inspect_flac(head))
            elif ext == ".m4a":
                base.update(_inspect_m4a(head))
            else:
                base.update({"valid": False, "format": ext.lstrip("."), "error": "unsupported_audio_ext"})
    except Exception as exc:
        base.update({"valid": False, "format": ext.lstrip("."), "error": f"corrupt_audio:{type(exc).__name__}"})
    return base


# ---------------------------------------------------------------------------
# Animation / Rig Inspector (GLB/GLTF/BVH/JSON)
# ---------------------------------------------------------------------------

def _extract_gltf_animations(gltf: dict[str, Any], fmt: str) -> dict[str, Any]:
    accs = gltf.get("accessors") or []
    skins = gltf.get("skins") or []
    joints: set[int] = set()
    for sk in skins:
        if isinstance(sk, dict):
            for ji in sk.get("joints") or []:
                if isinstance(ji, int):
                    joints.add(ji)

    clips: list[dict[str, Any]] = []
    max_dur = 0.0
    for idx, anim in enumerate(gltf.get("animations") or []):
        if not isinstance(anim, dict):
            continue
        samplers = anim.get("samplers") or []
        channels = anim.get("channels") or []
        clip_dur = 0.0
        for sp in samplers:
            if not isinstance(sp, dict):
                continue
            inp = sp.get("input")
            if isinstance(inp, int) and 0 <= inp < len(accs) and isinstance(accs[inp], dict):
                mx = accs[inp].get("max")
                if isinstance(mx, list) and mx and isinstance(mx[0], (int, float)) and math.isfinite(mx[0]):
                    clip_dur = max(clip_dur, float(mx[0]))
        clip_dur = round(clip_dur, 4)
        max_dur = max(max_dur, clip_dur)
        clips.append(
            {
                "name": str(anim.get("name") or f"clip_{idx}"),
                "channelCount": len(channels),
                "samplerCount": len(samplers),
                "durationSec": clip_dur,
            }
        )

    return {
        "valid": True,
        "format": fmt,
        "skinCount": len(skins),
        "boneCount": len(joints),
        "clipCount": len(clips),
        "durationSec": round(max_dur, 4),
        "clips": clips,
    }


def _inspect_bvh(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    if "HIERARCHY" not in text or "MOTION" not in text:
        return {"valid": False, "format": "bvh", "error": "invalid_bvh_missing_sections"}
    bones = len(_BVH_JOINT_RE.findall(text))
    fm = _BVH_FRAMES_RE.search(text)
    ftm = _BVH_FRAMETIME_RE.search(text)
    if not fm or not ftm:
        return {"valid": False, "format": "bvh", "error": "invalid_bvh_missing_motion_header"}
    frames = int(fm.group(1))
    frame_time = float(ftm.group(1))
    if not math.isfinite(frame_time) or frame_time <= 0:
        return {"valid": False, "format": "bvh", "error": "invalid_bvh_frame_time"}
    return {
        "valid": True,
        "format": "bvh",
        "boneCount": bones,
        "frameCount": frames,
        "frameTimeSec": frame_time,
        "durationSec": round(frames * frame_time, 4),
        "clipCount": 1,
    }


def _inspect_json_anim(path: Path, explicit: bool) -> dict[str, Any] | None:
    st_size = path.stat().st_size
    if st_size > _MAX_JSON_BYTES:
        return {"valid": False, "format": "json", "error": "json_too_large"} if explicit else None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"valid": False, "format": "json", "error": f"invalid_json:{type(exc).__name__}"} if explicit else None
    if not isinstance(parsed, dict):
        return {"valid": False, "format": "json", "error": "json_not_object"} if explicit else None

    anim_keys = {"animations", "keyframes", "tracks", "poses", "clips"}
    is_anim = bool(anim_keys & set(parsed.keys())) or "durationSec" in parsed and ("bones" in parsed or "joints" in parsed)
    if not is_anim:
        return {"valid": False, "format": "json", "error": "not_animation_json"} if explicit else None

    tracks = parsed.get("tracks") if isinstance(parsed.get("tracks"), list) else (parsed.get("keyframes") if isinstance(parsed.get("keyframes"), list) else [])
    clips = parsed.get("clips") if isinstance(parsed.get("clips"), list) else (parsed.get("animations") if isinstance(parsed.get("animations"), list) else [])
    bones = parsed.get("bones") if isinstance(parsed.get("bones"), list) else (parsed.get("joints") if isinstance(parsed.get("joints"), list) else [])
    dur = parsed.get("durationSec") or parsed.get("duration") or 0.0
    if not isinstance(dur, (int, float)) or not math.isfinite(dur):
        dur = 0.0
    return {
        "valid": True,
        "format": "json",
        "boneCount": len(bones),
        "trackCount": len(tracks),
        "clipCount": len(clips) if clips else (1 if tracks else 0),
        "durationSec": round(float(dur), 4),
    }


def _inspect_one_animation(root: Path, path: Path, *, explicit: bool = False) -> dict[str, Any] | None:
    rel = path.relative_to(root).as_posix()
    try:
        st = path.stat()
    except OSError as exc:
        return {"path": rel, "valid": False, "sizeBytes": 0, "mtime": "", "error": f"stat_failed:{exc}"}
    base: dict[str, Any] = {"path": rel, "sizeBytes": st.st_size, "mtime": _iso_mtime(path)}
    ext = path.suffix.lower()
    if st.st_size == 0:
        base.update({"valid": False, "format": ext.lstrip("."), "error": "empty_file"})
        return base
    try:
        if ext == ".glb":
            gltf, err_msg = _parse_glb_json(path)
            if gltf is None:
                base.update({"valid": False, "format": "glb", "error": err_msg})
                return base
            base.update(_extract_gltf_animations(gltf, "glb"))
            return base
        if ext == ".gltf":
            gltf = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(gltf, dict):
                base.update({"valid": False, "format": "gltf", "error": "gltf_root_not_object"})
                return base
            base.update(_extract_gltf_animations(gltf, "gltf"))
            return base
        if ext == ".bvh":
            base.update(_inspect_bvh(path))
            return base
        if ext == ".json":
            res = _inspect_json_anim(path, explicit=explicit)
            if res is None:
                return None
            base.update(res)
            return base
    except Exception as exc:
        base.update({"valid": False, "format": ext.lstrip("."), "error": f"corrupt_animation:{type(exc).__name__}"})
        return base
    return None


def _run_inventory(
    tool_name: str,
    pid: str,
    root: Path,
    args: dict[str, Any],
    allowed_exts: frozenset[str],
    inspector,
) -> dict[str, Any]:
    files, skipped_symlinks, scan_truncated, err = _collect_targets(root, args, allowed_exts)
    if err:
        return err
    explicit = bool(str(args.get("path") or "").strip())
    all_items: list[dict[str, Any]] = []
    for p in files:
        item = inspector(root, p, explicit=explicit)
        if item is not None:
            all_items.append(item)

    offset, limit = _clamp_paging(args)
    page = all_items[offset : offset + limit]
    total = len(all_items)
    next_offset = offset + len(page) if (offset + len(page)) < total else None
    valid_count = sum(1 for x in all_items if x.get("valid"))
    invalid_count = total - valid_count

    return _ok(
        f"{tool_name} 扫描完成（共 {total} 项，有效 {valid_count}，异常 {invalid_count}，本页 {len(page)}）。",
        {
            "projectId": pid,
            "total": total,
            "offset": offset,
            "limit": limit,
            "nextOffset": next_offset,
            "scanTruncated": scan_truncated,
            "validCount": valid_count,
            "invalidCount": invalid_count,
            "skippedOutOfScope": skipped_symlinks,
            "items": page,
            "mutated": False,
        },
    )


async def invoke(agent: Any, tool_name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Unified read-only media inspection entry point (zero side effects)."""
    args = dict(args or {})
    ctx = dict(ctx or {})
    root, pid, err = _resolve_root(ctx)
    if err or root is None:
        return err or _err("SCOPE_CHANGED", "Project scope required.")

    if tool_name == "media.inspect_2d":
        return _run_inventory(
            tool_name,
            pid,
            root,
            args,
            _DEFAULT_EXT_2D,
            lambda r, p, explicit=False: _inspect_one_2d(r, p),
        )
    if tool_name == "media.inspect_audio":
        return _run_inventory(
            tool_name,
            pid,
            root,
            args,
            _DEFAULT_EXT_AUDIO,
            lambda r, p, explicit=False: _inspect_one_audio(r, p),
        )
    if tool_name == "media.inspect_animation":
        return _run_inventory(
            tool_name,
            pid,
            root,
            args,
            _DEFAULT_EXT_ANIM,
            _inspect_one_animation,
        )
    return _err("TARGET_UNAVAILABLE", f"Unknown media tool: {tool_name}")
