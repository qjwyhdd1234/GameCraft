"""Provider-neutral JSON Schema projection of GameCraft's runtime tool catalog (Batch R2)."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from . import tools as runtime_tools
from .provider_contracts import strip_sensitive_payload

_PARAM_SPLIT_RE = re.compile(r",\s*(?![^\[\]{}()]*[\]\}\)][^\[\]{}()]*$)")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    depth_brace = 0
    depth_bracket = 0
    depth_paren = 0
    quote: str | None = None
    escaped = False
    buf: list[str] = []
    for ch in text:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if quote is not None:
            buf.append(ch)
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == "{":
            depth_brace += 1
            buf.append(ch)
        elif ch == "}":
            depth_brace = max(0, depth_brace - 1)
            buf.append(ch)
        elif ch == "[":
            depth_bracket += 1
            buf.append(ch)
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
            buf.append(ch)
        elif ch == "(":
            depth_paren += 1
            buf.append(ch)
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
            buf.append(ch)
        elif ch == "," and depth_brace == 0 and depth_bracket == 0 and depth_paren == 0:
            item = "".join(buf).strip()
            if item:
                parts.append(item)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _infer_type_schema(type_hint: str) -> dict[str, Any]:
    hint = str(type_hint or "").strip()
    low = hint.lower()
    if not hint:
        return {}
    if "|" in hint and not any(ch in hint for ch in ("{", "[", "(")):
        opts = [o.strip().strip("'\"") for o in hint.split("|") if o.strip()]
        if opts and all(re.match(r"^[A-Za-z0-9_.:/\-]+$", o) for o in opts):
            if set(opts) <= {"true", "false"}:
                return {"type": "boolean"}
            return {"type": "string", "enum": opts}
    if "[]" in low:
        return {"type": "array", "items": _infer_type_schema(hint.split("[]", 1)[0])}
    if low in ("str", "string", "hex"):
        return {"type": "string"}
    if low in ("int", "integer"):
        return {"type": "integer"}
    if low in ("num", "number", "float"):
        return {"type": "number"}
    if low in ("bool", "boolean"):
        return {"type": "boolean"}
    if low in ("obj", "object") or hint.startswith("{"):
        return {"type": "object"}
    if low in ("arr", "array") or hint.startswith("["):
        return {"type": "array", "items": {}}
    return {}


def _compact_schema_to_json_schema(desc: str) -> dict[str, Any]:
    """Derive a lightweight JSON Schema strictly from the compact `{...}` signature block.

    Never expands `DETAILED_SCHEMAS` into the default catalog (models call `tools.describe`).
    """
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {},
    }
    text = " ".join(str(desc or "").split())
    end = runtime_tools._balanced_arg_block_end(text)
    if end <= 0:
        return schema
    inner = text[1:end].strip()
    if not inner:
        return schema

    required: list[str] = []
    props: dict[str, Any] = {}
    for entry in _safe_split_top_level(inner):
        if ":" in entry:
            raw_key, raw_hint = entry.split(":", 1)
        else:
            raw_key, raw_hint = entry, ""
        raw_key = raw_key.strip()
        is_optional = raw_key.endswith("?")
        key = raw_key[:-1].strip() if is_optional else raw_key
        if not _IDENT_RE.match(key):
            continue
        prop_schema = _infer_type_schema(raw_hint)
        props[key] = prop_schema
        if not is_optional:
            required.append(key)

    schema["properties"] = props
    if required:
        schema["required"] = required
    return schema


def _sanitize_tool_name(name: str) -> str:
    """Encode dotted runtime tool names safely for providers restricting tool names to [a-zA-Z0-9_-]."""
    return re.sub(r"[^A-Za-z0-9_\-]", "__", str(name or ""))


def build_catalog_tool_definitions(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Project ONLY currently available tools from `tools.catalog(ctx)` into neutral definitions."""
    defs: list[dict[str, Any]] = []
    for entry in runtime_tools.catalog(ctx, include_unavailable=False):
        name = str(entry.get("name") or "").strip()
        if not name or not entry.get("available"):
            continue
        desc = " ".join(str(entry.get("description") or "").split())
        end = runtime_tools._balanced_arg_block_end(desc)
        short_desc = desc
        if end >= 0 and len(desc) > 260:
            arg_block = desc[: end + 1]
            prose = desc[end + 1 :].strip()
            keep = max(0, 258 - len(arg_block))
            if keep > 1 and prose:
                short_desc = f"{arg_block} {prose[:keep].rstrip()}…"
            else:
                short_desc = arg_block
        elif len(desc) > 260:
            short_desc = desc[:259].rstrip() + "…"
        defs.append(
            {
                "name": name,
                "providerName": _sanitize_tool_name(name),
                "description": short_desc,
                "effect": str(entry.get("effect") or "read"),
                "group": str(entry.get("group") or "core"),
                "parameters": _compact_schema_to_json_schema(desc),
            }
        )
    return defs


def compute_tool_catalog_ref(defs: list[dict[str, Any]]) -> str:
    """Compute a stable SHA-256 reference digest over the projected tool catalog."""
    canonical = json.dumps(
        [
            {
                "name": d.get("name"),
                "description": d.get("description"),
                "effect": d.get("effect"),
                "parameters": d.get("parameters"),
            }
            for d in sorted(defs, key=lambda x: str(x.get("name") or ""))
        ],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_name_reverse_map(defs: list[dict[str, Any]]) -> dict[str, str]:
    """Map provider-safe tool names back to canonical dotted GameCraft tool names."""
    mapping: dict[str, str] = {}
    for d in defs:
        orig = str(d.get("name") or "")
        safe = str(d.get("providerName") or _sanitize_tool_name(orig))
        if orig:
            for key in (orig, safe):
                if key in mapping and mapping[key] != orig:
                    raise ValueError("Ambiguous native tool name")
                mapping[key] = orig
    return mapping


def native_context(projection: dict[str, Any]) -> str:
    """Rehydrate the bounded host view for stateless transports. Never send host handles."""
    parts = [str(projection.get("system") or "")]
    if projection.get("recentHistory"):
        parts.append(json.dumps({"recentHistory": strip_sensitive_payload(projection["recentHistory"][-6:])},
                                ensure_ascii=False, separators=(",", ":")))
    if projection.get("memorySummary"):
        parts.append(json.dumps({"memorySummary": strip_sensitive_payload(str(projection["memorySummary"])[:2000])},
                                ensure_ascii=False))
    return "\n".join(p for p in parts if p)


def to_openai_responses_tools(defs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "name": str(d.get("providerName") or _sanitize_tool_name(d["name"])),
            "description": str(d.get("description") or ""),
            "parameters": dict(d.get("parameters") or {"type": "object", "properties": {}}),
        }
        for d in defs
    ]


def to_openai_chat_tools(defs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": str(d.get("providerName") or _sanitize_tool_name(d["name"])),
                "description": str(d.get("description") or ""),
                "parameters": dict(d.get("parameters") or {"type": "object", "properties": {}}),
            },
        }
        for d in defs
    ]


def to_anthropic_tools(defs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "name": str(d.get("providerName") or _sanitize_tool_name(d["name"])),
            "description": str(d.get("description") or ""),
            "input_schema": dict(d.get("parameters") or {"type": "object", "properties": {}}),
        }
        for d in defs
    ]


def to_gemini_tools(defs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    declarations = [
        {
            "name": str(d.get("providerName") or _sanitize_tool_name(d["name"])),
            "description": str(d.get("description") or ""),
            "parameters": dict(d.get("parameters") or {"type": "object", "properties": {}}),
        }
        for d in defs
    ]
    return [{"functionDeclarations": declarations}] if declarations else []
