"""Structured Godot 4 project.godot / .tscn / .gd reader, lossless patcher, and static linter.

Pure Python, zero external dependencies.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SKIP_DIRS: frozenset[str] = frozenset({".git", ".godot", ".gamecraft", "__pycache__", "node_modules"})
_MAX_ENUMERATED_FILES = 200
_MAX_FILE_BYTES = 8 * 1024 * 1024

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SECTION_HEADER_RE = re.compile(
    # Attributes such as groups=["actors", "players"] contain their own brackets.
    r"^\[(?P<kind>gd_scene|ext_resource|sub_resource|node|connection|editable)(?:\s+(?P<attrs>.*))?\]\s*$"
)
_SECTION_START_RE = re.compile(r"^\[(?:gd_scene|ext_resource|sub_resource|node|connection|editable)\b")
_INI_SECTION_RE = re.compile(r"^\[([^\]]+)\]\s*$")
_ATTR_RE = re.compile(
    r'(?P<key>[A-Za-z_][A-Za-z0-9_/-]*)\s*=\s*(?P<val>"(?:\\.|[^"\\])*"|[^\s]+)'
)
_PROP_START_RE = re.compile(r"^(?P<key>[A-Za-z_][A-Za-z0-9_/-]*)\s*=\s*(?P<val>.*)$")
_EXT_RES_REF_RE = re.compile(r'ExtResource\(\s*"([^"]+)"\s*\)')
_PACKED_STR_ARRAY_RE = re.compile(r"PackedStringArray\((.*)\)", re.DOTALL)
_QUOTED_STR_RE = re.compile(r'"((?:\\.|[^"\\])*)"')
_GD_RES_CALL_RE = re.compile(r"""\b(?:preload|load)\(\s*["'](res://[^"']+)["']\s*\)""")
_GD_EXTENDS_RE = re.compile(r"^\s*extends\s+[A-Za-z0-9_.\"/]")
_PROP_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_/-]*$")


def _unescape_godot_str(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        return (
            inner.replace(r'\"', '"')
            .replace(r"\n", "\n")
            .replace(r"\t", "\t")
            .replace(r"\\", "\\")
        )
    return s


def _escape_godot_attr(val: str) -> str:
    return (
        str(val)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "")
        .replace("\n", "")
    )


def _sha256_short(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _normalize_rel_posix(rel_path: str) -> str:
    raw = str(rel_path or "").strip()
    if not raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        raise ValueError("Invalid relative path.")
    if raw.startswith(("/", "\\")) or _WIN_DRIVE_RE.match(raw):
        raise ValueError("Absolute paths are not allowed.")
    posix = raw.replace("\\", "/")
    parts = [p for p in posix.split("/") if p not in ("", ".")]
    if not parts:
        raise ValueError("Relative path must not be empty.")
    if any(p == ".." for p in parts):
        raise ValueError("Path traversal ('..') is not allowed.")
    return "/".join(parts)


def _safe_godot_path(project_root: Path, rel_path: str) -> Path:
    """Strictly confine rel_path inside project_root, rejecting absolutes, '..', and escaping symlinks."""
    root_res = Path(project_root).resolve()
    norm = _normalize_rel_posix(rel_path)

    # Reject any intermediate or leaf symlink escaping project_root
    cur = root_res
    for part in norm.split("/"):
        cur = cur / part
        if cur.is_symlink():
            target = cur.resolve(strict=False)
            if not target.is_relative_to(root_res):
                raise ValueError(f"Symlink escapes project root: {norm}")

    resolved = (root_res / norm).resolve(strict=False)
    if not resolved.is_relative_to(root_res):
        raise ValueError(f"Path escapes project root: {norm}")
    return resolved


def _resolve_res_uri(project_root: Path, res_uri: str) -> tuple[str, Path]:
    """Convert a Godot res:// URI to (rel_posix, safe_abs_path)."""
    uri = str(res_uri or "").strip()
    if not uri.startswith("res://"):
        raise ValueError(f"Not a res:// URI: {uri}")
    rel = uri[len("res://"):]
    # Ignore optional subresource suffix like res://scene.tscn::1
    if "::" in rel:
        rel = rel.split("::", 1)[0]
    norm = _normalize_rel_posix(rel)
    return norm, _safe_godot_path(project_root, norm)


def _enumerate_godot_files(project_root: Path, suffix: str, limit: int = _MAX_ENUMERATED_FILES) -> list[str]:
    root_res = Path(project_root).resolve()
    if not root_res.is_dir():
        return []
    found: list[str] = []
    sfx = suffix.lower()
    for dirpath, dirnames, filenames in os.walk(root_res, followlinks=False):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _SKIP_DIRS and not (Path(dirpath) / d).is_symlink()
        )
        dp = Path(dirpath)
        for fname in sorted(filenames):
            if not fname.lower().endswith(sfx):
                continue
            fp = dp / fname
            if fp.is_symlink():
                try:
                    if not fp.resolve(strict=False).is_relative_to(root_res):
                        continue
                except OSError:
                    continue
            try:
                rel = fp.resolve(strict=False).relative_to(root_res).as_posix()
            except ValueError:
                continue
            found.append(rel)
    found.sort()
    return found[:limit]


def _parse_int_maybe(val: str) -> int | None:
    s = str(val or "").strip()
    try:
        return int(s)
    except ValueError:
        return None


def _parse_packed_string_array(raw: str) -> list[str]:
    m = _PACKED_STR_ARRAY_RE.search(raw)
    if not m:
        cleaned = _unescape_godot_str(raw)
        return [cleaned] if cleaned else []
    return [_unescape_godot_str(f'"{g}"') for g in _QUOTED_STR_RE.findall(m.group(1))]


def _brace_delta(line: str) -> int:
    """Count net { } delta outside quoted strings."""
    delta = 0
    in_str = False
    escaped = False
    for ch in line:
        if escaped:
            escaped = False
            continue
        if in_str:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            delta += 1
        elif ch == "}":
            delta -= 1
    return delta


def _parse_project_godot(text: str) -> dict[str, Any]:
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    section = ""
    name = ""
    main_scene = ""
    features: list[str] = []
    autoload: dict[str, str] = {}
    input_actions: list[str] = []
    viewport_width: int | None = None
    viewport_height: int | None = None
    input_brace_depth = 0

    for line in normalized.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if input_brace_depth > 0:
            input_brace_depth += _brace_delta(stripped)
            if input_brace_depth < 0:
                input_brace_depth = 0
            continue
        msec = _INI_SECTION_RE.match(stripped)
        if msec:
            section = msec.group(1).strip().lower()
            continue
        if "=" not in stripped:
            continue
        key, raw_val = stripped.split("=", 1)
        key = key.strip()
        val = raw_val.strip()

        if section == "application":
            if key == "config/name":
                name = _unescape_godot_str(val)
            elif key == "run/main_scene":
                main_scene = _unescape_godot_str(val)
            elif key == "config/features":
                features = _parse_packed_string_array(val)
        elif section == "autoload":
            autoload[key] = _unescape_godot_str(val)
        elif section == "input":
            if key and key not in input_actions:
                input_actions.append(key)
            delta = _brace_delta(val)
            if delta > 0:
                input_brace_depth = delta
        elif section == "display":
            if key in ("window/size/viewport_width", "window/size/width") and (
                viewport_width is None or key == "window/size/viewport_width"
            ):
                viewport_width = _parse_int_maybe(val)
            elif key in ("window/size/viewport_height", "window/size/height") and (
                viewport_height is None or key == "window/size/viewport_height"
            ):
                viewport_height = _parse_int_maybe(val)

    return {
        "exists": True,
        "name": name,
        "mainScene": main_scene,
        "features": features,
        "autoload": autoload,
        "inputActions": input_actions,
        "display": {
            "viewportWidth": viewport_width,
            "viewportHeight": viewport_height,
        },
    }


def inspect_godot_project(project_root: Path) -> dict[str, Any]:
    """Inspect a Godot 4 project directory: project.godot metadata plus .tscn/.gd enumeration."""
    root_res = Path(project_root).resolve()
    empty_proj = {
        "exists": False,
        "name": "",
        "mainScene": "",
        "features": [],
        "autoload": {},
        "inputActions": [],
        "display": {"viewportWidth": None, "viewportHeight": None},
    }
    if not root_res.is_dir():
        return {
            "ok": True,
            "isGodotProject": False,
            "project": empty_proj,
            "scenes": [],
            "scripts": [],
        }

    scenes = _enumerate_godot_files(root_res, ".tscn")
    scripts = _enumerate_godot_files(root_res, ".gd")

    try:
        proj_file = _safe_godot_path(root_res, "project.godot")
    except ValueError:
        return {
            "ok": True,
            "isGodotProject": False,
            "project": empty_proj,
            "scenes": scenes,
            "scripts": scripts,
        }

    if not proj_file.is_file():
        return {
            "ok": True,
            "isGodotProject": False,
            "project": empty_proj,
            "scenes": scenes,
            "scripts": scripts,
        }

    try:
        text = proj_file.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return {
            "ok": True,
            "isGodotProject": False,
            "project": empty_proj,
            "scenes": scenes,
            "scripts": scripts,
        }

    return {
        "ok": True,
        "isGodotProject": True,
        "project": _parse_project_godot(text),
        "scenes": scenes,
        "scripts": scripts,
    }


@dataclass
class _TscnSection:
    kind: str
    header_line: str
    attrs: dict[str, str]
    body_lines: list[str]
    trailing_blanks: int = 0


def _parse_section_attrs(attr_str: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    if not attr_str:
        return attrs
    for m in _ATTR_RE.finditer(attr_str):
        attrs[m.group("key")] = _unescape_godot_str(m.group("val"))
    return attrs


def _split_tscn_sections(text: str) -> tuple[list[str], list[_TscnSection]]:
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    # Drop final empty entry caused by trailing newline while recording it on serialize
    if lines and lines[-1] == "":
        lines = lines[:-1]

    preamble: list[str] = []
    sections: list[_TscnSection] = []
    current: _TscnSection | None = None

    for line in lines:
        m = _SECTION_HEADER_RE.match(line)
        if m:
            if current is not None:
                while current.body_lines and current.body_lines[-1] == "":
                    current.body_lines.pop()
                    current.trailing_blanks += 1
                sections.append(current)
            current = _TscnSection(
                kind=m.group("kind"),
                header_line=line,
                attrs=_parse_section_attrs(m.group("attrs") or ""),
                body_lines=[],
            )
        elif current is None:
            preamble.append(line)
        else:
            current.body_lines.append(line)

    if current is not None:
        while current.body_lines and current.body_lines[-1] == "":
            current.body_lines.pop()
            current.trailing_blanks += 1
        sections.append(current)

    return preamble, sections


def _scan_delimiters(text: str, pending: list[str]) -> bool:
    """Carry expected closing delimiters across lines, including quoted strings."""
    closers = {"(": ")", "[": "]", "{": "}"}
    escaped = False
    comment = False
    for ch in text:
        if comment:
            comment = ch != "\n"
            continue
        if escaped:
            escaped = False
            continue
        if pending and pending[-1] == '"':
            if ch == "\\":
                escaped = True
            elif ch == '"':
                pending.pop()
            continue
        if ch == '"':
            pending.append(ch)
        elif ch in ";#":
            comment = True
        elif ch in closers:
            pending.append(closers[ch])
        elif ch in ")]}":
            if not pending or pending.pop() != ch:
                return False
    return True


def _complete_value(text: str) -> bool:
    pending: list[str] = []
    return bool(text) and _scan_delimiters(text, pending) and not pending


def _parse_body_properties(body_lines: list[str]) -> tuple[dict[str, str], dict[str, tuple[int, int]]]:
    """Return (properties_dict, spans_dict mapping key -> (start_idx, end_idx_exclusive))."""
    props: dict[str, str] = {}
    spans: dict[str, tuple[int, int]] = {}
    i = 0
    n = len(body_lines)
    while i < n:
        line = body_lines[i]
        m = _PROP_START_RE.match(line)
        if not m:
            i += 1
            continue
        key = m.group("key")
        val_parts = [m.group("val")]
        pending: list[str] = []
        valid = _scan_delimiters(m.group("val"), pending)
        start = i
        i += 1
        while valid and pending and i < n:
            val_parts.append(body_lines[i])
            valid = _scan_delimiters(body_lines[i], pending)
            i += 1
        props[key] = "\n".join(val_parts).strip()
        spans[key] = (start, i)
    return props, spans


def _compute_node_full_path(name: str, parent: str | None) -> str:
    if parent is None:
        return "."
    if parent == ".":
        return name
    return f"{parent}/{name}"


def _build_parsed_scene(sections: list[_TscnSection]) -> dict[str, Any]:
    fmt: int | None = None
    uid: str | None = None
    load_steps: int | None = None
    header_attrs: dict[str, str] = {}
    ext_resources: list[dict[str, Any]] = []
    sub_resources: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []

    for sec in sections:
        if sec.kind == "gd_scene":
            header_attrs = dict(sec.attrs)
            if "format" in sec.attrs:
                fmt = _parse_int_maybe(sec.attrs["format"])
            if "load_steps" in sec.attrs:
                load_steps = _parse_int_maybe(sec.attrs["load_steps"])
            if "uid" in sec.attrs:
                uid = sec.attrs["uid"]
        elif sec.kind == "ext_resource":
            entry: dict[str, Any] = {
                "id": sec.attrs.get("id", ""),
                "type": sec.attrs.get("type", ""),
                "path": sec.attrs.get("path", ""),
            }
            if "uid" in sec.attrs:
                entry["uid"] = sec.attrs["uid"]
            ext_resources.append(entry)
        elif sec.kind == "sub_resource":
            props, _ = _parse_body_properties(sec.body_lines)
            sub_resources.append(
                {
                    "id": sec.attrs.get("id", ""),
                    "type": sec.attrs.get("type", ""),
                    "properties": props,
                }
            )
        elif sec.kind == "node":
            name = sec.attrs.get("name", "")
            node_type = sec.attrs.get("type")
            parent = sec.attrs.get("parent")
            props, _ = _parse_body_properties(sec.body_lines)
            node_info: dict[str, Any] = {
                "name": name,
                "type": node_type,
                "parent": parent,
                "fullPath": _compute_node_full_path(name, parent),
                "properties": props,
            }
            script_val = props.get("script")
            if script_val:
                m_ext = _EXT_RES_REF_RE.search(script_val)
                if m_ext:
                    node_info["scriptExtId"] = m_ext.group(1)
            if "instance" in sec.attrs:
                node_info["instance"] = sec.attrs["instance"]
            nodes.append(node_info)

    return {
        "format": fmt,
        "uid": uid,
        "loadSteps": load_steps,
        "headerAttrs": header_attrs,
        "extResources": ext_resources,
        "subResources": sub_resources,
        "nodes": nodes,
    }


def parse_tscn(text: str) -> dict[str, Any]:
    """Parse a Godot 4 .tscn text into structured header, extResources, subResources, and nodes."""
    _, sections = _split_tscn_sections(text)
    return _build_parsed_scene(sections)


def read_tscn_scene(project_root: Path, rel_path: str) -> dict[str, Any]:
    """Safely read and parse a .tscn scene inside project_root."""
    try:
        norm = _normalize_rel_posix(rel_path)
        target = _safe_godot_path(project_root, norm)
    except ValueError as exc:
        return {"ok": False, "code": "INVALID_PATH", "error": str(exc)}

    if not norm.lower().endswith(".tscn"):
        return {"ok": False, "code": "INVALID_SCENE", "error": "Only .tscn files are supported."}
    if not target.is_file():
        return {"ok": False, "code": "NOT_FOUND", "error": f"Scene not found: {norm}"}
    try:
        if target.stat().st_size > _MAX_FILE_BYTES:
            return {"ok": False, "code": "FILE_TOO_LARGE", "error": f"Scene exceeds size limit: {norm}"}
        text = target.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return {"ok": False, "code": "READ_ERROR", "error": str(exc)}
    except UnicodeDecodeError as exc:
        return {"ok": False, "code": "INVALID_SCENE", "error": f"Scene is not valid UTF-8: {exc}"}

    preamble, sections = _split_tscn_sections(text)
    parsed = _build_parsed_scene(sections)
    nodes = parsed["nodes"]
    if ("\x00" in text or not sections or sections[0].kind != "gd_scene"
            or any(sec.kind == "gd_scene" for sec in sections[1:])
            or any(_SECTION_START_RE.match(line) for sec in sections for line in sec.body_lines)
            or any(not _complete_value(sec.header_line) for sec in sections)
            or any(line.strip() and not line.lstrip().startswith((";", "#")) for line in preamble)
            or not nodes or nodes[0]["parent"] is not None or any(not n["name"] for n in nodes)
            or any(n["parent"] is None for n in nodes[1:])
            or ("format" in parsed["headerAttrs"] and parsed["format"] is None)):
        return {"ok": False, "code": "INVALID_SCENE", "error": f"Invalid scene header or node tree: {norm}"}
    for item in (*nodes, *parsed["subResources"]):
        if any(not _complete_value(value) for value in item["properties"].values()):
            return {"ok": False, "code": "INVALID_SCENE", "error": f"Incomplete scene property: {norm}"}
    return {
        "ok": True,
        "path": norm,
        "version": _sha256_short(text),
        "format": parsed["format"],
        "extResources": parsed["extResources"],
        "subResources": parsed["subResources"],
        "nodes": parsed["nodes"],
    }


def _format_prop_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError("Non-finite float value is not valid in .tscn.")
        return repr(val) if not val.is_integer() else f"{val:.1f}"
    if isinstance(val, str):
        if "\x00" in val:
            raise ValueError("Null byte is not allowed in property value.")
        return val
    raise ValueError(f"Unsupported .tscn property value type: {type(val).__name__}")


def _serialize_tscn(preamble: list[str], sections: list[_TscnSection]) -> str:
    out_lines: list[str] = list(preamble)
    last_idx = len(sections) - 1
    for idx, sec in enumerate(sections):
        out_lines.append(sec.header_line)
        out_lines.extend(sec.body_lines)
        if idx < last_idx:
            blanks = sec.trailing_blanks if sec.trailing_blanks > 0 else 1
            out_lines.extend([""] * blanks)
    return "\n".join(out_lines) + "\n"


def _atomic_write_text(path: Path, content: str) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _find_node_section_index(
    sections: list[_TscnSection],
    *,
    full_path: str | None = None,
    name: str | None = None,
) -> tuple[int | None, str | None]:
    matches: list[int] = []
    target_fp = str(full_path).strip() if full_path is not None and str(full_path).strip() else None
    target_name = str(name).strip() if name is not None and str(name).strip() else None
    if target_fp is None and target_name is None:
        return None, "MISSING_SELECTOR"

    for idx, sec in enumerate(sections):
        if sec.kind != "node":
            continue
        sec_name = sec.attrs.get("name", "")
        sec_parent = sec.attrs.get("parent")
        sec_fp = _compute_node_full_path(sec_name, sec_parent)
        if target_fp is not None:
            if sec_fp == target_fp or (sec_parent is None and target_fp == sec_name):
                matches.append(idx)
        elif sec_name == target_name:
            matches.append(idx)

    if not matches:
        return None, "NODE_NOT_FOUND"
    if len(matches) > 1:
        return None, "AMBIGUOUS_NODE"
    return matches[0], None


def patch_tscn_scene(
    project_root: Path,
    rel_path: str,
    *,
    expected_version: str | None = None,
    ops: list[dict[str, Any]],
) -> dict[str, Any]:
    """Atomically apply deterministic node ops (add_node, set_properties, remove_node) with CAS."""
    try:
        norm = _normalize_rel_posix(rel_path)
        target = _safe_godot_path(project_root, norm)
    except ValueError as exc:
        return {"ok": False, "code": "INVALID_PATH", "error": str(exc)}

    if not norm.lower().endswith(".tscn"):
        return {"ok": False, "code": "INVALID_SCENE", "error": "Only .tscn files are supported."}
    if not target.is_file():
        return {"ok": False, "code": "NOT_FOUND", "error": f"Scene not found: {norm}"}

    try:
        original_text = target.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return {"ok": False, "code": "READ_ERROR", "error": str(exc)}
    except UnicodeDecodeError as exc:
        return {"ok": False, "code": "INVALID_SCENE", "error": f"Scene is not valid UTF-8: {exc}"}

    current_version = _sha256_short(original_text)
    if expected_version is not None and str(expected_version).strip():
        if str(expected_version).strip() != current_version:
            return {
                "ok": False,
                "code": "VERSION_CONFLICT",
                "currentVersion": current_version,
                "error": f"Scene version mismatch: expected {expected_version}, got {current_version}.",
            }

    if not isinstance(ops, list) or not ops:
        return {"ok": False, "code": "INVALID_OP", "error": "ops must be a non-empty list."}

    preamble, sections = _split_tscn_sections(original_text)

    for op_idx, raw_op in enumerate(ops):
        if not isinstance(raw_op, dict):
            return {"ok": False, "code": "INVALID_OP", "error": f"Operation #{op_idx} must be an object."}
        kind = str(raw_op.get("op") or raw_op.get("action") or "").strip()

        if kind == "add_node":
            node_name = str(raw_op.get("name") or "").strip()
            node_type = str(raw_op.get("type") or "").strip()
            parent = str(raw_op.get("parent") if raw_op.get("parent") is not None else ".").strip() or "."
            raw_props = raw_op.get("properties") or {}
            if not node_name or "/" in node_name or '"' in node_name:
                return {"ok": False, "code": "INVALID_OP", "error": f"Invalid node name: {node_name!r}"}
            if not node_type or '"' in node_type:
                return {"ok": False, "code": "INVALID_OP", "error": f"Invalid node type: {node_type!r}"}
            if not isinstance(raw_props, dict):
                return {"ok": False, "code": "INVALID_OP", "error": "add_node properties must be an object."}

            # Duplicate check
            new_fp = _compute_node_full_path(node_name, parent)
            dup_idx, _ = _find_node_section_index(sections, full_path=new_fp)
            if dup_idx is not None:
                return {
                    "ok": False,
                    "code": "NODE_EXISTS",
                    "error": f"Node already exists at path: {new_fp}",
                }

            # Verify parent exists when parent != "."
            has_root = any(s.kind == "node" and s.attrs.get("parent") is None for s in sections)
            if has_root and parent != ".":
                p_idx, _ = _find_node_section_index(sections, full_path=parent)
                if p_idx is None:
                    return {
                        "ok": False,
                        "code": "PARENT_NOT_FOUND",
                        "error": f"Parent node not found: {parent}",
                    }

            body_lines: list[str] = []
            try:
                for pk, pv in raw_props.items():
                    ks = str(pk).strip()
                    if not _PROP_KEY_RE.match(ks):
                        return {"ok": False, "code": "INVALID_OP", "error": f"Invalid property key: {ks!r}"}
                    body_lines.append(f"{ks} = {_format_prop_value(pv)}")
            except ValueError as exc:
                return {"ok": False, "code": "INVALID_OP", "error": str(exc)}

            header_line = (
                f'[node name="{_escape_godot_attr(node_name)}" '
                f'type="{_escape_godot_attr(node_type)}" '
                f'parent="{_escape_godot_attr(parent)}"]'
            )
            new_sec = _TscnSection(
                kind="node",
                header_line=header_line,
                attrs={"name": node_name, "type": node_type, "parent": parent},
                body_lines=body_lines,
                trailing_blanks=1,
            )

            # Insert right after the last node section (before [connection] / [editable])
            insert_at = len(sections)
            for idx, sec in enumerate(sections):
                if sec.kind in ("connection", "editable"):
                    insert_at = idx
                    break
            sections.insert(insert_at, new_sec)

        elif kind == "set_properties":
            target_idx, err_code = _find_node_section_index(
                sections,
                full_path=raw_op.get("fullPath"),
                name=raw_op.get("name"),
            )
            if target_idx is None:
                return {
                    "ok": False,
                    "code": err_code or "NODE_NOT_FOUND",
                    "error": f"Target node could not be resolved ({err_code}).",
                }
            raw_props = raw_op.get("properties")
            if not isinstance(raw_props, dict) or not raw_props:
                return {"ok": False, "code": "INVALID_OP", "error": "set_properties requires non-empty properties."}

            sec = sections[target_idx]
            try:
                for pk, pv in raw_props.items():
                    ks = str(pk).strip()
                    if not _PROP_KEY_RE.match(ks):
                        return {"ok": False, "code": "INVALID_OP", "error": f"Invalid property key: {ks!r}"}
                    formatted_val = _format_prop_value(pv)
                    replacement_lines = [f"{ks} = {formatted_val}"]
                    _, spans = _parse_body_properties(sec.body_lines)
                    if ks in spans:
                        start, end = spans[ks]
                        sec.body_lines[start:end] = replacement_lines
                    else:
                        sec.body_lines.extend(replacement_lines)
            except ValueError as exc:
                return {"ok": False, "code": "INVALID_OP", "error": str(exc)}

        elif kind == "remove_node":
            target_idx, err_code = _find_node_section_index(
                sections,
                full_path=raw_op.get("fullPath"),
                name=raw_op.get("name"),
            )
            if target_idx is None:
                return {
                    "ok": False,
                    "code": err_code or "NODE_NOT_FOUND",
                    "error": f"Target node could not be resolved ({err_code}).",
                }
            target_sec = sections[target_idx]
            target_parent = target_sec.attrs.get("parent")
            if target_parent is None:
                return {"ok": False, "code": "CANNOT_REMOVE_ROOT", "error": "Cannot remove the scene root node."}
            target_fp = _compute_node_full_path(target_sec.attrs.get("name", ""), target_parent)
            prefix = f"{target_fp}/"

            kept: list[_TscnSection] = []
            for idx, sec in enumerate(sections):
                if idx == target_idx:
                    continue
                if sec.kind == "node":
                    sp = sec.attrs.get("parent") or ""
                    if sp == target_fp or sp.startswith(prefix):
                        continue
                kept.append(sec)
            sections = kept

        else:
            return {"ok": False, "code": "INVALID_OP", "error": f"Unsupported scene patch op: {kind!r}"}

    new_text = _serialize_tscn(preamble, sections)
    try:
        _atomic_write_text(target, new_text)
    except OSError as exc:
        return {"ok": False, "code": "WRITE_ERROR", "error": str(exc)}

    # Read back and verify
    readback = read_tscn_scene(project_root, norm)
    if not readback.get("ok"):
        return readback
    return {
        "ok": True,
        "path": norm,
        "previousVersion": current_version,
        "version": readback["version"],
        "appliedOps": len(ops),
        "format": readback["format"],
        "extResources": readback["extResources"],
        "subResources": readback["subResources"],
        "nodes": readback["nodes"],
    }


def _check_res_exists(project_root: Path, res_uri: str) -> tuple[bool, str]:
    try:
        _, abs_path = _resolve_res_uri(project_root, res_uri)
    except ValueError as exc:
        return False, str(exc)
    if abs_path.is_file() or abs_path.is_dir():
        return True, ""
    return False, "Referenced resource does not exist."


def _lint_gdscript(rel_path: str, text: str, project_root: Path) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    lines = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    non_empty_code_seen = False
    has_extends = False
    saw_tab_indent = False
    saw_space_indent = False
    mixed_on_single_line = False

    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        non_empty_code_seen = True

        if not has_extends and _GD_EXTENDS_RE.match(line):
            has_extends = True

        # Check indentation style on indented lines
        lead_len = len(line) - len(line.lstrip(" \t"))
        if lead_len > 0:
            lead = line[:lead_len]
            has_t = "\t" in lead
            has_s = " " in lead
            if has_t and has_s:
                mixed_on_single_line = True
            if has_t:
                saw_tab_indent = True
            if has_s:
                saw_space_indent = True

        # Check preload("res://...") and load("res://...")
        code_part = line.split("#", 1)[0]
        for m in _GD_RES_CALL_RE.finditer(code_part):
            res_uri = m.group(1)
            exists, reason = _check_res_exists(project_root, res_uri)
            if not exists:
                issues.append(
                    {
                        "severity": "error",
                        "code": "MISSING_RESOURCE",
                        "file": rel_path,
                        "line": lineno,
                        "resource": res_uri,
                        "message": f"Broken resource reference in script: {res_uri} ({reason})",
                    }
                )

    if non_empty_code_seen and not has_extends:
        issues.append(
            {
                "severity": "warning",
                "code": "MISSING_EXTENDS",
                "file": rel_path,
                "line": 1,
                "message": "GDScript is missing an 'extends' declaration.",
            }
        )

    if mixed_on_single_line or (saw_tab_indent and saw_space_indent):
        issues.append(
            {
                "severity": "warning",
                "code": "MIXED_INDENTATION",
                "file": rel_path,
                "line": 1,
                "message": "GDScript mixes tabs and spaces for indentation.",
            }
        )

    return issues


def lint_godot_project_static(project_root: Path) -> dict[str, Any]:
    """Run pure-Python static checks: main_scene, .tscn/.gd res:// links, and basic GDScript lint."""
    info = inspect_godot_project(project_root)
    issues: list[dict[str, Any]] = []
    root_res = Path(project_root).resolve()

    if not info["isGodotProject"]:
        issues.append(
            {
                "severity": "error",
                "code": "MISSING_PROJECT_GODOT",
                "file": "project.godot",
                "line": 1,
                "message": "project.godot was not found in the project root.",
            }
        )
    else:
        main_scene = str(info["project"].get("mainScene") or "").strip()
        if not main_scene:
            issues.append(
                {
                    "severity": "warning",
                    "code": "MISSING_MAIN_SCENE",
                    "file": "project.godot",
                    "line": 1,
                    "message": "run/main_scene is not configured in project.godot.",
                }
            )
        elif main_scene.startswith("res://"):
            exists, reason = _check_res_exists(root_res, main_scene)
            if not exists:
                issues.append(
                    {
                        "severity": "error",
                        "code": "MISSING_MAIN_SCENE",
                        "file": "project.godot",
                        "line": 1,
                        "resource": main_scene,
                        "message": f"Configured main_scene does not exist: {main_scene} ({reason})",
                    }
                )

    for rel_scene in info["scenes"]:
        parsed = read_tscn_scene(root_res, rel_scene)
        if not parsed["ok"]:
            issues.append({"severity": "error", "code": parsed["code"], "file": rel_scene,
                           "line": 1, "message": parsed["error"]})
            continue
        for ext in parsed["extResources"]:
            res_uri = str(ext.get("path") or "").strip()
            if res_uri.startswith("res://"):
                exists, reason = _check_res_exists(root_res, res_uri)
                if not exists:
                    issues.append(
                        {
                            "severity": "error",
                            "code": "MISSING_RESOURCE",
                            "file": rel_scene,
                            "line": 1,
                            "resource": res_uri,
                            "message": f"Broken ext_resource reference in scene: {res_uri} ({reason})",
                        }
                    )

    for rel_script in info["scripts"]:
        try:
            gp = _safe_godot_path(root_res, rel_script)
            if gp.stat().st_size > _MAX_FILE_BYTES:
                continue
            text = gp.read_text(encoding="utf-8-sig", errors="replace")
        except (ValueError, OSError):
            continue
        issues.extend(_lint_gdscript(rel_script, text, root_res))

    errors = [item for item in issues if item["severity"] == "error"]
    warnings = [item for item in issues if item["severity"] == "warning"]
    return {
        "ok": len(errors) == 0,
        "isGodotProject": info["isGodotProject"],
        "checkedScenes": len(info["scenes"]),
        "checkedScripts": len(info["scripts"]),
        "errorCount": len(errors),
        "warningCount": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "issues": issues,
    }
