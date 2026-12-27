"""B-Group Context Budget, Segment Measurement, Reversible Tool Compaction & Output Integrity.

Pure, side-effect-free helpers designed for incremental integration into `loop.py`
and controlled via `GAMECRAFT_OPT_CONTEXT_BUDGET=0` for instant rollback.

Safety invariants:
- Never hides any tool or drops parameter names, types, enums, required/optional markers,
  return hints (`->`), permission boundaries, numeric limits, or mutual-exclusion constraints.
- Never silently drops Tier-1 MUST_KEEP items (verbatim user text, corrections, constraints,
  active task, complete tool contract, explicit attachments, pending authorization, latest batch).
- Never treats character/byte estimates as billed provider tokens (`isEstimated=True` always).
- Never logs or persists raw prompts, source code, credentials, image bytes, or private handles.
- Never executes truncated or partially parsed tool calls.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
from typing import Any

OPT_CONTEXT_BUDGET_ENV = "GAMECRAFT_OPT_CONTEXT_BUDGET"

# Exact key order aligned with loop.serialize_model_payload for stable KV prefixes.
_STABLE_PREFIX_KEYS = (
    "tools",
    "mode",
    "readOnly",
    "origin",
    "previewOnly",
    "role",
    "feature",
    "preferences",
)
_CONTEXT_MIDDLE_KEYS = (
    "user",
    "task",
    "pendingPlan",
    "editor",
    "studio",
    "studioMode",
    "selections",
    "selectionCount",
    "focused",
    "files",
    "memory",
    "memoryFragment",
    "capabilityAdvice",
    "localHighlight",
    "highlightVersion",
)
_DYNAMIC_SUFFIX_KEYS = (
    "history",
    "steering",
    "userCorrections",
    "pendingUserCorrection",
    "ledger",
    "preview",
    "results",
    "unresolvedSummary",
    "budget",
)

SEGMENT_NAMES: tuple[str, ...] = (
    "system",
    "tools",
    "history",
    "memory",
    "scene",
    "results",
    "ledger",
    "steering",
    "attachments",
    "budget",
    "unattributed",
)

_SEGMENT_KEY_MAP: dict[str, tuple[str, ...]] = {
    "tools": ("tools",),
    "history": ("history",),
    "memory": ("memory", "memoryFragment", "projectMemory"),
    "scene": (
        "editor",
        "studio",
        "studioMode",
        "selections",
        "selectionCount",
        "focused",
        "preview",
        "localHighlight",
        "highlightVersion",
    ),
    "results": ("results",),
    "ledger": ("ledger", "unresolvedSummary"),
    "steering": ("steering", "userCorrections", "pendingUserCorrection"),
    "attachments": ("attachments", "images", "references", "visualAttachments", "imageSpecs"),
    "budget": ("budget",),
}

_KEY_TO_SEGMENT: dict[str, str] = {
    k: seg for seg, keys in _SEGMENT_KEY_MAP.items() for k in keys
}

# Bijective canonical type aliases (applied ONLY in type positions outside string literals).
TYPE_ALIAS_TO_SHORT: dict[str, str] = {
    "string": "str",
    "boolean": "bool",
    "number": "num",
    "integer": "int",
    "object": "obj",
    "array": "arr",
}
TYPE_ALIAS_TO_LONG: dict[str, str] = {v: k for k, v in TYPE_ALIAS_TO_SHORT.items()}

_TYPE_LONG_RE = re.compile(
    r"(?<=[:|])(\s*)(string|boolean|number|integer|object|array)\b(?=\s*(?:[,}\]|)]|$|\[\]|\s*\())"
)
_TYPE_SHORT_RE = re.compile(
    r"(?<=[:|])(\s*)(str|bool|num|int|obj|arr)\b(?=\s*(?:[,}\]|)]|$|\[\]|\s*\())"
)
_QUOTED_KEY_RE = re.compile(r'"([A-Za-z_][A-Za-z0-9_]*\??)"(\??)(?=\s*:)')

# Permission / scope / safety boundary markers checked by equivalence verifier.
_PERMISSION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("read-only", re.compile(r"\bread[\s-]*only\b", re.I)),
    ("preview-only", re.compile(r"\bpreview\s+only\b", re.I)),
    ("zero-writes", re.compile(r"\bzero\s+(?:studio\s+)?writes\b|\bno\s+file\s+mutation\b|\bno\s+script\s+mutation\b", re.I)),
    ("no-execution", re.compile(r"\bno\s+execution\b|\bnever\s+runs?\s+custom\s+scripts\b", re.I)),
    ("session-scope", re.compile(r"\bsession\b", re.I)),
    ("project-scope", re.compile(r"\bproject[\s-]*(?:scoped|isolated)\b|\bcurrent\s+project\b|\bactive\s+project\b", re.I)),
    ("isolated-verify", re.compile(r"\bisolated_verify\b", re.I)),
    ("user-preview", re.compile(r"\buser_preview\b", re.I)),
    ("unlocked-only", re.compile(r"\bunlocked\b", re.I)),
    ("confirm-required", re.compile(r"\bobtain\s+confirmation\b|\brequiresUserApproval\b|\bclarify\s+with\s+user\b", re.I)),
    ("no-token-leak", re.compile(r"\bnever\s+exposes?\s+(?:internal\s+undo\s+tokens|foreign\s+session)", re.I)),
    ("no-focus-steal", re.compile(r"\bnever\s+takes?\s+focus\b", re.I)),
    ("no-residue", re.compile(r"\bnever\s+leaves?\s+residue\b", re.I)),
    ("hard-rejects", re.compile(r"\bhard[\s-]*rejects?\b|\brejects?\s+duplicate\b|\brejects?\s+self-reported\b", re.I)),
    ("atomic", re.compile(r"\batomic(?:ally)?\b", re.I)),
    ("non-revivable", re.compile(r"\bcannot\s+be\s+revived\b", re.I)),
    ("no-inherit-auth", re.compile(r"\bwithout\s+.*inheriting\s+old\s+verified\s+ops", re.I)),
    ("studio-write", re.compile(r"\bstudio\s+write(?:,\s*not\s+preview)?\b", re.I)),
    ("no-code", re.compile(r"\bno\s+code\b", re.I)),
)

# Numeric / size / range limit patterns checked by equivalence verifier.
_LIMIT_RE = re.compile(
    r"(?:"
    r"<=\s*\d+(?:\.\d+)?\s*(?:KiB|MiB|GB|MB|KB|B)?|"
    r"\d+(?:\.\d+)?\s*\.\.\s*\d+(?:\.\d+)?|"
    r"\b\d+(?:\.\d+)?\s*(?:KiB|MiB|GB|MB|KB)\b|"
    r"\b(?:up\s+to|max)\s+\d+(?:\.\d+)?(?:\s*(?:KiB|MiB|GB|MB|KB|files?|parts?|items?|matches?|results?))?\b"
    r")",
    re.I,
)

# Mutual-exclusion / alternative-call markers.
_MUTEX_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("mutex-or", re.compile(r"\bOR\b")),
    ("cannot-both", re.compile(r"\bcannot\s+specify\s+both\b", re.I)),
    ("alt-signature", re.compile(r"\bAlternatively\s*\{", re.I)),
    ("only-one", re.compile(r"\b(?:only|either)\s+one\b", re.I)),
)

_ARG_PARSE_ERROR_KEY = "_arg_parse_error"

_MUST_KEEP_KEYS = frozenset({
    "user",
    "task",
    "pendingPlan",
    "mode",
    "readOnly",
    "previewOnly",
    "origin",
    "role",
    "feature",
    "preferences",
    "tools",
    "steering",
    "userCorrections",
    "pendingUserCorrection",
    "attachments",
    "images",
    "references",
    "visualAttachments",
    "imageSpecs",
})

_FOLDED_RESULT_KEEP_KEYS = (
    "tool",
    "ok",
    "status",
    "target",
    "path",
    "version",
    "baseVersion",
    "sourceRevision",
    "errorCode",
    "hint",
    "evidenceId",
    "artifactId",
    "artifactDigest",
    "startLine",
    "endLine",
    "totalLines",
    "lineCount",
    "totalChars",
    "charOffset",
    "nextStartLine",
    "nextCursor",
    "prevCursor",
    "hasMore",
    "hasOlder",
    "hasNewer",
    "eof",
    "truncated",
    "mutated",
    "verified",
    "undoable",
    "reusedObservation",
    "receiptSummary",
    "receiptState",
    "currentRunId",
    "totalEvents",
    "returnedCount",
    "pageStartSeq",
    "pageEndSeq",
    "conflictDiagnostics",
    "recoveryPlanId",
    "preservedManualEdits",
    "revertedLineRange",
    "candidateDigest",
    "requiresUserConfirmation",
)


def is_context_budget_enabled() -> bool:
    """Return False when `GAMECRAFT_OPT_CONTEXT_BUDGET` disables B-group optimizations."""
    raw = os.environ.get(OPT_CONTEXT_BUDGET_ENV)
    if raw is None:
        return True
    return raw.strip().lower() not in ("0", "false", "off", "no")


def _json_compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def serialize_payload_stable(payload: dict[str, Any]) -> str:
    """Serialize payload with stable prefix keys first (matches loop.serialize_model_payload)."""
    if not isinstance(payload, dict):
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)
    ordered: dict[str, Any] = {}
    for key in (*_STABLE_PREFIX_KEYS, *_CONTEXT_MIDDLE_KEYS, *_DYNAMIC_SUFFIX_KEYS):
        if key in payload:
            ordered[key] = payload[key]
    for key in sorted(k for k in payload if k not in ordered):
        ordered[key] = payload[key]
    return _json_compact(ordered)


def estimate_tokens_conservative(text: str) -> int:
    """Conservative heuristic token estimator (ALWAYS tagged `isEstimated=True`).

    Avoids naive `len/4` undercounting on Chinese/CJK text and dense JSON/code.
    Never represents actual billed provider tokens.
    """
    if not text:
        return 0
    ascii_plain = 0
    ascii_sym = 0
    non_ascii = 0
    for ch in text:
        cp = ord(ch)
        if cp >= 0x80:
            non_ascii += 1
        elif ch.isalnum() or ch.isspace():
            ascii_plain += 1
        else:
            ascii_sym += 1
    est = ascii_plain / 4.0 + ascii_sym / 2.5 + non_ascii * 1.25
    return max(1, int(math.ceil(est)))


def _common_prefix_len(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def measure_payload_segments(
    system_text: str,
    payload_dict: dict[str, Any],
    *,
    prev_serialized: str | None = None,
) -> dict[str, Any]:
    """Measure sanitized segment sizes at the exact model serialization boundary.

    Returns chars, UTF-8 bytes, and stable-prefix overlap for:
    system, tools, history, memory, scene, results, ledger, steering, attachments, budget, unattributed.
    NEVER includes raw prompt text, source code, credentials, image bytes, or private handles.
    """
    sys_s = str(system_text or "")
    payload = payload_dict if isinstance(payload_dict, dict) else {}
    serialized = serialize_payload_stable(payload)
    sys_bytes = len(sys_s.encode("utf-8"))
    ser_chars = len(serialized)
    ser_bytes = len(serialized.encode("utf-8"))

    buckets: dict[str, dict[str, Any]] = {name: {} for name in SEGMENT_NAMES if name != "system"}
    key_counts: dict[str, int] = {name: 0 for name in SEGMENT_NAMES}
    key_counts["system"] = 1 if sys_s else 0

    for k, v in payload.items():
        seg = _KEY_TO_SEGMENT.get(k, "unattributed")
        buckets[seg][k] = v
        key_counts[seg] += 1

    segments: dict[str, dict[str, int]] = {
        "system": {
            "chars": len(sys_s),
            "utf8Bytes": sys_bytes,
            "keyCount": key_counts["system"],
        }
    }
    attributed_payload_chars = 0
    attributed_payload_bytes = 0
    for seg_name in SEGMENT_NAMES:
        if seg_name in ("system", "unattributed"):
            continue
        seg_obj = buckets[seg_name]
        if not seg_obj:
            segments[seg_name] = {"chars": 0, "utf8Bytes": 0, "keyCount": 0}
            continue
        seg_json = _json_compact(seg_obj)
        # Subtract outer `{}` wrapper only when attributing pure field content
        c = max(0, len(seg_json) - 2)
        b = max(0, len(seg_json.encode("utf-8")) - 2)
        segments[seg_name] = {"chars": c, "utf8Bytes": b, "keyCount": key_counts[seg_name]}
        attributed_payload_chars += c
        attributed_payload_bytes += b

    # Unattributed absorbs remaining payload keys + JSON delimiter/wrapper overhead
    # so segment totals conserve exact serialized totals.
    unattr_chars = max(0, ser_chars - attributed_payload_chars)
    unattr_bytes = max(0, ser_bytes - attributed_payload_bytes)
    segments["unattributed"] = {
        "chars": unattr_chars,
        "utf8Bytes": unattr_bytes,
        "keyCount": key_counts["unattributed"],
    }

    prefix_chars = 0
    prefix_bytes = 0
    prefix_ratio = 0.0
    if isinstance(prev_serialized, str):
        prefix_chars = _common_prefix_len(prev_serialized, serialized)
        if prefix_chars > 0:
            prefix_bytes = len(serialized[:prefix_chars].encode("utf-8"))
        prefix_ratio = round(prefix_chars / ser_chars, 4) if ser_chars > 0 else 0.0

    return {
        "segments": segments,
        "serializedChars": ser_chars,
        "serializedUtf8Bytes": ser_bytes,
        "totalChars": len(sys_s) + ser_chars,
        "totalUtf8Bytes": sys_bytes + ser_bytes,
        "stablePrefixChars": prefix_chars,
        "stablePrefixUtf8Bytes": prefix_bytes,
        "stablePrefixRatio": prefix_ratio,
        "isEstimated": False,
        "sanitized": True,
    }


# ---------------------------------------------------------------------------
# B07: Reversible Equivalent Tool Catalog Compaction & Structural Verifier
# ---------------------------------------------------------------------------


def _find_balanced_brace_span(text: str, start_from: int = 0) -> tuple[int, int]:
    """Return (start, end) inclusive indices of the first balanced `{...}` from start_from, or (-1, -1)."""
    start = text.find("{", start_from)
    if start < 0:
        return -1, -1
    depth = 0
    in_str: str | None = None
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_str is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ("'", '"'):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return start, idx
    return -1, -1


def _compact_structural_ws(block: str) -> str:
    """Drop redundant whitespace around structural punctuation outside string literals."""
    out: list[str] = []
    in_str: str | None = None
    escaped = False
    i = 0
    n = len(block)
    while i < n:
        ch = block[i]
        if in_str is not None:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch.isspace():
            prev = out[-1] if out else ""
            j = i + 1
            while j < n and block[j].isspace():
                j += 1
            nxt = block[j] if j < n else ""
            if prev in ":,;{[|(" or nxt in ":,;{}[]|)":
                i = j
                continue
            if prev in "}]" and (nxt in ":,;{}[]|)" or not (nxt.isalnum() or nxt == "_")):
                i = j
                continue
            out.append(" ")
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _transform_outside_strings(text: str, fn) -> str:
    """Apply `fn` strictly to segments outside single- or double-quoted literals."""
    parts: list[str] = []
    buf: list[str] = []
    in_str: str | None = None
    escaped = False
    for ch in text:
        if in_str is not None:
            buf.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                parts.append("".join(buf))
                buf = []
                in_str = None
            continue
        if ch in ("'", '"'):
            if buf:
                parts.append(fn("".join(buf)))
                buf = []
            in_str = ch
            buf.append(ch)
            continue
        buf.append(ch)
    if buf:
        raw = "".join(buf)
        parts.append(raw if in_str is not None else fn(raw))
    return "".join(parts)


def _compact_arg_block_reversible(arg_block: str) -> str:
    """Reversibly compact a balanced `{...}` schema block without losing any contract info."""
    comp = _compact_structural_ws(arg_block)
    # Strip quotes around simple identifier property keys (never touches string values/enums).
    comp = _QUOTED_KEY_RE.sub(r"\1\2", comp)
    # Shorten canonical type names in type positions outside string literals.
    comp = _transform_outside_strings(
        comp,
        lambda seg: _TYPE_LONG_RE.sub(lambda m: m.group(1) + TYPE_ALIAS_TO_SHORT[m.group(2)], seg),
    )
    return comp


def expand_tool_description(compacted_desc: str) -> str:
    """Expand bijective short type aliases in a compacted description back to canonical long names."""
    text = str(compacted_desc or "")
    s, e = _find_balanced_brace_span(text)
    if s < 0:
        return text
    head = text[:s]
    arg_block = text[s : e + 1]
    tail = text[e + 1 :]
    expanded_arg = _transform_outside_strings(
        arg_block,
        lambda seg: _TYPE_SHORT_RE.sub(lambda m: m.group(1) + TYPE_ALIAS_TO_LONG[m.group(2)], seg),
    )
    return head + expanded_arg + tail


def _split_top_level_commas(inner: str) -> list[str]:
    """Split a `{...}` body by commas at nesting depth 0, respecting strings."""
    items: list[str] = []
    buf: list[str] = []
    depth_brace = 0
    depth_bracket = 0
    depth_paren = 0
    in_str: str | None = None
    escaped = False
    for ch in inner:
        if in_str is not None:
            buf.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ("'", '"'):
            in_str = ch
            buf.append(ch)
            continue
        if ch == "{":
            depth_brace += 1
        elif ch == "}":
            depth_brace = max(0, depth_brace - 1)
        elif ch == "[":
            depth_bracket += 1
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
        elif ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
        elif ch == "," and depth_brace == 0 and depth_bracket == 0 and depth_paren == 0:
            tok = "".join(buf).strip()
            if tok:
                items.append(tok)
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _canonicalize_type_expr(type_str: str) -> str:
    """Normalize a parameter type expression to canonical long form for structural equivalence."""
    t = _compact_structural_ws(type_str.strip())
    # Strip trailing parenthetical examples like `(e.g. 'Space'|'ArrowRight')` or `(default .)` for comparison only
    # (enum quotes are separately checked!).
    t = _transform_outside_strings(
        t,
        lambda seg: _TYPE_SHORT_RE.sub(lambda m: m.group(1) + TYPE_ALIAS_TO_LONG[m.group(2)], seg),
    )
    # Also handle leading short type name when the ':' separator was consumed before calling us.
    t = re.sub(
        r"^(str|bool|num|int|obj|arr)\b(?=\s*(?:[,}\]|)]|$|\[\]|\s*\())",
        lambda m: TYPE_ALIAS_TO_LONG[m.group(1)],
        t,
    )
    t = _QUOTED_KEY_RE.sub(r"\1\2", t)
    return t


def _extract_quoted_literals(text: str) -> set[str]:
    """Extract quoted literal VALUES (ignoring quoted object property keys followed by ':')."""
    lits: set[str] = set()
    for m in re.finditer(r"""'([^'\\]*(?:\\.[^'\\]*)*)'|"([^"\\]*(?:\\.[^"\\]*)*)" """, text, re.X):
        # Skip quoted property keys (immediately followed by optional '?' and ':')
        tail = text[m.end() :]
        if re.match(r"^\s*\??\s*:", tail):
            continue
        val = m.group(1) if m.group(1) is not None else m.group(2)
        if val is not None:
            lits.add(val)
    return lits


def _parse_schema_params(arg_block: str) -> dict[str, dict[str, Any]]:
    """Parse top-level parameters inside `{...}` into `{name: {optional, type, enums}}`."""
    if not arg_block or len(arg_block) < 2 or not arg_block.startswith("{") or not arg_block.endswith("}"):
        return {}
    inner = arg_block[1:-1].strip()
    if not inner:
        return {}
    params: dict[str, dict[str, Any]] = {}
    for entry in _split_top_level_commas(inner):
        if ":" in entry:
            # Split at first top-level colon outside quotes
            colon_idx = -1
            in_str: str | None = None
            escaped = False
            for idx, ch in enumerate(entry):
                if in_str is not None:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == in_str:
                        in_str = None
                    continue
                if ch in ("'", '"'):
                    in_str = ch
                elif ch == ":":
                    colon_idx = idx
                    break
            if colon_idx >= 0:
                raw_name = entry[:colon_idx].strip()
                raw_type = entry[colon_idx + 1 :].strip()
            else:
                raw_name = entry.strip()
                raw_type = ""
        else:
            raw_name = entry.strip()
            raw_type = ""
        # Detect trailing '?' before unquoting so `"id"?` is parsed as optional `id`.
        optional = raw_name.endswith("?")
        if optional:
            raw_name = raw_name[:-1].strip()
        if len(raw_name) >= 2 and raw_name[0] in ("'", '"') and raw_name[-1] == raw_name[0]:
            raw_name = raw_name[1:-1].strip()
        if not optional and raw_name.endswith("?"):
            optional = True
            raw_name = raw_name[:-1].strip()
        name = raw_name.strip()
        if not name:
            continue
        # Handle inline bare enum tokens like `editor:workbench|map|vfx|entity`
        bare_enums: set[str] = set()
        if "|" in raw_type and "{" not in raw_type:
            for part in raw_type.split("|"):
                p = part.strip().strip("'\"")
                base_p = p[:-2] if p.endswith("[]") else p
                if p and base_p not in TYPE_ALIAS_TO_LONG and base_p not in TYPE_ALIAS_TO_SHORT:
                    bare_enums.add(p)
        quoted_enums = _extract_quoted_literals(raw_type)
        # If raw_type itself is a single quoted literal placeholder (e.g. "ev_..."), keep as string type hint.
        is_placeholder_type = bool(re.fullmatch(r"""["'][^"'|]*["']""", raw_type))
        canon_type = _canonicalize_type_expr(raw_type)
        params[name] = {
            "optional": optional,
            "type": canon_type,
            "enums": sorted(quoted_enums | bare_enums),
            "placeholder": is_placeholder_type,
        }
    return params


def _extract_embedded_blocks(prose: str) -> list[tuple[str, str]]:
    """Extract named/alternative `{...}` sub-schema blocks embedded in prose (e.g. `Part={...}`, `Alternatively {...}`)."""
    blocks: list[tuple[str, str]] = []
    pos = 0
    n = len(prose)
    while pos < n:
        brace = prose.find("{", pos)
        if brace < 0:
            break
        s, e = _find_balanced_brace_span(prose, brace)
        if s < 0:
            break
        # Capture short label prefix immediately preceding '{' (e.g. 'Part=', 'Edit=', 'Goal=', 'Alternatively ')
        prefix_start = max(pos, s - 28)
        prefix = prose[prefix_start:s]
        m = re.search(r"([A-Za-z_][A-Za-z0-9_]*\s*=|Alternatively\s*|OR\s*)\s*$", prefix, re.I)
        label = m.group(1).strip() if m else ""
        # Skip tiny non-schema templates like `{path}` unless labeled
        block_text = prose[s : e + 1]
        if label or (":" in block_text or "," in block_text):
            blocks.append((label, block_text))
        pos = e + 1
    return blocks


def _extract_permission_tags(text: str) -> list[str]:
    return [tag for tag, pat in _PERMISSION_PATTERNS if pat.search(text)]


def _normalize_limit_token(tok: str) -> str:
    s = re.sub(r"\s+", " ", tok.strip()).lower()
    s = re.sub(r"\s*\.\.\s*", "..", s)
    s = re.sub(r"<=\s*", "<=", s)
    return s


def _extract_limit_tokens(text: str) -> list[str]:
    return sorted({_normalize_limit_token(m.group(0)) for m in _LIMIT_RE.finditer(text)})


def _extract_mutex_tags(text: str) -> list[str]:
    return [tag for tag, pat in _MUTEX_PATTERNS if pat.search(text)]


def _compact_arrow_hint(arrow_text: str) -> str:
    """Compact whitespace and pure filler prose in a `-> ...` return hint without truncating fields or limits."""
    s = " ".join(str(arrow_text or "").split()).strip()
    # Keep first sentence (return fields + inline limits), drop verbose trailing prose sentences
    # only when they contain no permission/limit/mutex contracts.
    dot_idx = s.find(". ")
    if dot_idx > 0:
        head = s[:dot_idx].strip()
        tail = s[dot_idx + 2 :].strip()
        if (
            tail
            and not _extract_permission_tags(tail)
            and not _extract_limit_tokens(tail)
            and not _extract_mutex_tags(tail)
        ):
            s = head
    # Tighten whitespace around punctuation outside strings
    return _compact_structural_ws(s)


def _compact_prose_lossless(prose: str, raw_arg_block: str) -> str:
    """Keep 100% of semantic contracts from prose while stripping pure English filler.

    Always preserves:
    - Full `-> ...` return hints (never truncates mid-word!)
    - Embedded sub-schema definitions (`Part={...}`, `Edit={...}`, `Goal={...}`, `Alternatively {...}`)
    - All permission/scope/safety boundary clauses
    - All numeric/size/range limits
    - All mutual-exclusion / alternative constraints (`OR`, `cannot specify both`, etc.)
    """
    p = " ".join(str(prose or "").split()).strip()
    if not p:
        return ""
    if p.startswith("->"):
        return _compact_arrow_hint(p)

    # Collect required semantic pieces in deterministic order.
    pieces: list[str] = []

    # 1. Preserve embedded sub-schema definitions verbatim (compacted structurally).
    embedded = _extract_embedded_blocks(p)
    embedded_spans: list[tuple[int, int]] = []
    pos = 0
    for label, blk in embedded:
        idx = p.find(blk, pos)
        if idx >= 0:
            embedded_spans.append((idx, idx + len(blk)))
            pos = idx + len(blk)
        comp_blk = _compact_arg_block_reversible(blk)
        prefix = f"{label}" if (label and label.endswith("=")) else (f"{label} " if label else "")
        pieces.append(f"{prefix}{comp_blk}")

    # Remove embedded block bodies when scanning residual prose for limits/permissions.
    residual_parts: list[str] = []
    cur = 0
    for es, ee in embedded_spans:
        residual_parts.append(p[cur:es])
        cur = ee
    residual_parts.append(p[cur:])
    residual = " ".join(residual_parts)

    # 2. Keep any embedded `->` return hint in prose.
    arrow_idx = residual.find("->")
    if arrow_idx >= 0:
        pieces.append(_compact_arrow_hint(residual[arrow_idx:].strip()))
        residual = residual[:arrow_idx].strip()

    # 3. Preserve permission/scope/safety markers not already stated in the arg block.
    arg_perms = set(_extract_permission_tags(raw_arg_block))
    kept_perms: list[str] = []
    for tag, pat in _PERMISSION_PATTERNS:
        if tag in arg_perms:
            continue
        m = pat.search(residual)
        if m:
            kept_perms.append(m.group(0).strip())
    if kept_perms:
        pieces.append("; ".join(dict.fromkeys(kept_perms)))

    # 4. Preserve numeric/size/range limits not already present in arg_block or kept pieces.
    already = raw_arg_block + " " + " ".join(pieces)
    already_limits = set(_extract_limit_tokens(already))
    kept_limits: list[str] = []
    for m in _LIMIT_RE.finditer(residual):
        norm = _normalize_limit_token(m.group(0))
        if norm not in already_limits:
            already_limits.add(norm)
            kept_limits.append(m.group(0).strip())
    if kept_limits:
        pieces.append(", ".join(kept_limits))

    # 5. Preserve mutual-exclusion markers not already captured.
    already_mutex = set(_extract_mutex_tags(raw_arg_block + " " + " ".join(pieces)))
    for tag, pat in _MUTEX_PATTERNS:
        if tag in already_mutex:
            continue
        if pat.search(residual):
            if tag == "cannot-both":
                pieces.append("cannot specify both")
            elif tag == "mutex-or":
                pieces.append("OR")
            elif tag == "only-one":
                m = pat.search(residual)
                if m:
                    pieces.append(m.group(0).strip())

    # 6. Keep short non-filler prose that fits concisely; never leave broken `…` cuts.
    # For very concise descriptions (<= 40 chars total prose) with no extracted items, keep directly.
    if not pieces and len(p) <= 44:
        return p

    # Preserve important qualifier sentences only if very short & unambiguous, otherwise concise tags win.
    # Deduplicate adjacent identical phrases.
    deduped: list[str] = []
    seen_low: set[str] = set()
    for piece in pieces:
        norm = " ".join(piece.split()).strip(" ;,.")
        if not norm:
            continue
        low = norm.lower()
        if low in seen_low:
            continue
        seen_low.add(low)
        deduped.append(norm)
    return "; ".join(deduped)


def _normalize_reg_map(reg: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in sorted(reg.keys()):
        val = reg[name]
        if isinstance(val, tuple):
            desc = val[0] if val else ""
        else:
            desc = val
        out[str(name)] = " ".join(str(desc or "").split())
    return out


def verify_tool_catalog_equivalence(
    raw_reg: dict[str, Any],
    compacted: dict[str, str],
) -> dict[str, Any]:
    """Programmatically verify tool-by-tool equivalence between raw registry and compacted catalog.

    Checks per tool:
    1. Exact tool name presence (no hidden/extra tools)
    2. Balanced `{...}` arg block intact
    3. Exact parameter names & required/optional (`?`) markers
    4. Normalized parameter types (bijective short/long aliases)
    5. Exact enum literal / bare-union value set
    6. Numeric/size/range limits preserved
    7. Permission/scope/safety boundary markers preserved
    8. Mutual-exclusion / alternative-call markers preserved
    9. `->` return hint preserved whenever present in raw
    10. Embedded sub-schema (`TypeName={...}`, `Alternatively {...}`) parameter keys preserved
    """
    raw_map = _normalize_reg_map(raw_reg)
    comp_map = {str(k): " ".join(str(v or "").split()) for k, v in (compacted or {}).items()}

    raw_names = set(raw_map.keys())
    comp_names = set(comp_map.keys())
    missing_tools = sorted(raw_names - comp_names)
    extra_tools = sorted(comp_names - raw_names)
    mismatches: list[dict[str, Any]] = []
    per_tool: dict[str, dict[str, Any]] = {}

    for name in sorted(raw_names & comp_names):
        r_desc = raw_map[name]
        c_desc = comp_map[name]
        reasons: list[str] = []
        details: dict[str, Any] = {}

        rs, re_idx = _find_balanced_brace_span(r_desc)
        cs, ce_idx = _find_balanced_brace_span(c_desc)
        r_arg = r_desc[rs : re_idx + 1] if rs >= 0 else ""
        c_arg = c_desc[cs : ce_idx + 1] if cs >= 0 else ""
        r_prose = r_desc[re_idx + 1 :].strip() if rs >= 0 else r_desc
        c_prose = c_desc[ce_idx + 1 :].strip() if cs >= 0 else c_desc

        if rs >= 0 and cs < 0:
            reasons.append("missing_arg_block")
        elif rs >= 0 and cs >= 0:
            r_params = _parse_schema_params(r_arg)
            c_params = _parse_schema_params(c_arg)
            r_pnames = set(r_params.keys())
            c_pnames = set(c_params.keys())
            if r_pnames != c_pnames:
                reasons.append("param_set_mismatch")
                details["missingParams"] = sorted(r_pnames - c_pnames)
                details["extraParams"] = sorted(c_pnames - r_pnames)
            opt_mismatch: list[str] = []
            type_mismatch: list[dict[str, str]] = []
            enum_mismatch: list[dict[str, Any]] = []
            for pn in sorted(r_pnames & c_pnames):
                rp, cp = r_params[pn], c_params[pn]
                if rp["optional"] != cp["optional"]:
                    opt_mismatch.append(pn)
                if rp["type"] != cp["type"]:
                    type_mismatch.append({"param": pn, "raw": rp["type"], "compacted": cp["type"]})
                if rp["enums"] != cp["enums"]:
                    enum_mismatch.append({
                        "param": pn,
                        "missing": sorted(set(rp["enums"]) - set(cp["enums"])),
                        "extra": sorted(set(cp["enums"]) - set(rp["enums"])),
                    })
            if opt_mismatch:
                reasons.append("optionality_mismatch")
                details["optionalityMismatch"] = opt_mismatch
            if type_mismatch:
                reasons.append("type_mismatch")
                details["typeMismatch"] = type_mismatch
            if enum_mismatch:
                reasons.append("enum_mismatch")
                details["enumMismatch"] = enum_mismatch

            # Embedded sub-schemas (e.g. Part={...}, Edit={...}, Goal={...}, Alternatively {...})
            r_emb = _extract_embedded_blocks(r_prose)
            c_emb = _extract_embedded_blocks(c_prose)
            if len(r_emb) > len(c_emb):
                reasons.append("missing_embedded_schema")
                details["rawEmbeddedCount"] = len(r_emb)
                details["compactedEmbeddedCount"] = len(c_emb)
            else:
                for idx, (_rl, r_blk) in enumerate(r_emb):
                    _cl, c_blk = c_emb[idx]
                    rp_emb = _parse_schema_params(r_blk)
                    cp_emb = _parse_schema_params(c_blk)
                    if set(rp_emb.keys()) != set(cp_emb.keys()):
                        reasons.append("embedded_param_mismatch")
                        details["embeddedMissingParams"] = sorted(set(rp_emb) - set(cp_emb))
                    elif any(rp_emb[k]["optional"] != cp_emb[k]["optional"] for k in rp_emb):
                        reasons.append("embedded_optionality_mismatch")
                    elif any(rp_emb[k]["type"] != cp_emb[k]["type"] for k in rp_emb):
                        reasons.append("embedded_type_mismatch")

        # Permission/scope boundary checks
        r_perms = set(_extract_permission_tags(r_desc))
        c_perms = set(_extract_permission_tags(c_desc))
        missing_perms = sorted(r_perms - c_perms)
        if missing_perms:
            reasons.append("permission_boundary_lost")
            details["missingPermissions"] = missing_perms

        # Numeric / byte / range limit checks
        r_limits = set(_extract_limit_tokens(r_desc))
        c_limits = set(_extract_limit_tokens(c_desc))
        missing_limits = sorted(r_limits - c_limits)
        if missing_limits:
            reasons.append("limit_lost")
            details["missingLimits"] = missing_limits

        # Mutual-exclusion / alternative-call checks
        r_mutex = set(_extract_mutex_tags(r_desc))
        c_mutex = set(_extract_mutex_tags(c_desc))
        missing_mutex = sorted(r_mutex - c_mutex)
        if missing_mutex:
            reasons.append("mutex_constraint_lost")
            details["missingMutex"] = missing_mutex

        # Return hint (`->`) check
        if "->" in r_prose and "->" not in c_prose:
            reasons.append("return_hint_lost")

        # Verify no accidental truncation marker introduced where raw didn't have one
        if "…" in c_desc and "…" not in r_desc:
            reasons.append("unexpected_truncation")

        tool_ok = not reasons
        per_tool[name] = {
            "ok": tool_ok,
            "rawChars": len(r_desc),
            "compactedChars": len(c_desc),
            "paramCount": len(_parse_schema_params(r_arg)) if r_arg else 0,
            "permissions": sorted(c_perms),
            "limits": sorted(c_limits),
            "reasons": reasons,
        }
        if not tool_ok:
            mismatches.append({"tool": name, "reasons": reasons, "details": details})

    ok = not missing_tools and not extra_tools and not mismatches
    return {
        "ok": ok,
        "toolCount": len(raw_names),
        "missingTools": missing_tools,
        "extraTools": extra_tools,
        "mismatches": mismatches,
        "perTool": per_tool,
    }


def compact_tools_equivalent(
    reg: dict[str, Any],
    *,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """Reversibly and equivalently compact tool catalog descriptions with fail-closed fallback.

    Tools whose compacted form fails `verify_tool_catalog_equivalence()` automatically fall back
    to their original description (whitespace-normalized).
    """
    eff_enabled = is_context_budget_enabled() if enabled is None else bool(enabled)
    raw_map = _normalize_reg_map(reg)
    raw_json = _json_compact(raw_map)

    if not eff_enabled:
        ver = verify_tool_catalog_equivalence(raw_map, raw_map)
        return {
            "tools": dict(raw_map),
            "rawChars": len(raw_json),
            "compactedChars": len(raw_json),
            "savedChars": 0,
            "savedRatio": 0.0,
            "toolCount": len(raw_map),
            "equivalent": ver["ok"],
            "fallbackTools": [],
            "typeAliases": {},
            "enabled": False,
            "verification": ver,
        }

    compacted: dict[str, str] = {}
    for name in sorted(raw_map.keys()):
        r_desc = raw_map[name]
        s, e = _find_balanced_brace_span(r_desc)
        if s >= 0:
            r_arg = r_desc[s : e + 1]
            r_prose = r_desc[e + 1 :].strip()
            c_arg = _compact_arg_block_reversible(r_arg)
            c_prose = _compact_prose_lossless(r_prose, r_arg)
            # Strip trailing space before '->' stays single space for clarity
            cand = f"{c_arg} {c_prose}".strip() if c_prose else c_arg
            # Never inflate description above raw
            compacted[name] = cand if len(cand) <= len(r_desc) else r_desc
        else:
            compacted[name] = r_desc

    # Programmatic per-tool equivalence verification with automatic fail-closed fallback.
    ver = verify_tool_catalog_equivalence(raw_map, compacted)
    fallback_tools: list[dict[str, Any]] = []
    if not ver["ok"]:
        for mm in ver["mismatches"]:
            tname = mm["tool"]
            compacted[tname] = raw_map[tname]
            fallback_tools.append({"tool": tname, "reasons": mm["reasons"]})
        ver = verify_tool_catalog_equivalence(raw_map, compacted)

    comp_json = _json_compact(compacted)
    saved = len(raw_json) - len(comp_json)
    ratio = round(saved / len(raw_json), 4) if len(raw_json) > 0 else 0.0
    return {
        "tools": compacted,
        "rawChars": len(raw_json),
        "compactedChars": len(comp_json),
        "savedChars": saved,
        "savedRatio": ratio,
        "toolCount": len(raw_map),
        "equivalent": ver["ok"],
        "fallbackTools": fallback_tools,
        "typeAliases": dict(TYPE_ALIAS_TO_LONG),
        "enabled": True,
        "verification": ver,
    }


# ---------------------------------------------------------------------------
# B10: 3-Tier Priority Context Budget Enforcement
# ---------------------------------------------------------------------------


def _read_dedup_key(entry: dict[str, Any]) -> tuple[Any, ...] | None:
    """Strict dedup key that NEVER swallows long single-line reads with new chars."""
    tname = str(entry.get("tool") or "")
    if tname not in ("project.read", "project.read_range"):
        return None
    content = entry.get("content")
    version = entry.get("version")
    path = str(entry.get("path") or entry.get("target") or "").strip()
    if not (entry.get("ok") is True and isinstance(content, str) and version and path):
        return None
    c_hash = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:24]
    return (
        tname,
        path,
        str(version),
        entry.get("startLine"),
        entry.get("endLine"),
        entry.get("charOffset") or 0,
        len(content),
        c_hash,
        str(entry.get("nextCursor") or ""),
        bool(entry.get("eof")),
    )


def _fold_result_entry(entry: dict[str, Any], *, reason: str = "budget") -> dict[str, Any]:
    if not isinstance(entry, dict):
        return entry
    out: dict[str, Any] = {}
    for k in _FOLDED_RESULT_KEEP_KEYS:
        if k in entry and entry[k] is not None:
            out[k] = entry[k]
    if "summary" in entry and entry["summary"] is not None:
        out["summary"] = str(entry["summary"])[:200]
    if (
        entry.get("tool") in ("project.read", "project.read_range")
        and "lineCount" not in out
        and "totalLines" not in out
        and isinstance(entry.get("content"), str)
    ):
        rc = entry["content"]
        out["lineCount"] = rc.count("\n") + (1 if rc else 0)
        out["totalChars"] = out.get("totalChars", len(rc))
    if entry.get("tool") == "project.read_many" and isinstance(entry.get("items"), list):
        out["itemsSummary"] = [
            {
                k: it[k]
                for k in ("path", "ok", "version", "revision", "startLine", "endLine", "lineCount", "eof", "truncated", "nextCursor", "errorCode")
                if k in it and it[k] is not None
            }
            for it in entry["items"][:4]
            if isinstance(it, dict)
        ]
    out["compacted"] = True
    out["compactedReason"] = reason
    return out


def _compute_payload_est_tokens(system_text: str, payload: dict[str, Any]) -> int:
    return estimate_tokens_conservative(system_text) + estimate_tokens_conservative(serialize_payload_stable(payload))


def _estimate_must_keep_breakdown(system_text: str, payload: dict[str, Any], keep_full_from: int) -> dict[str, int]:
    out: dict[str, int] = {}
    if system_text:
        out["system"] = estimate_tokens_conservative(system_text)
    for k in sorted(_MUST_KEEP_KEYS):
        if k in payload and payload[k] not in (None, "", [], {}):
            out[k] = estimate_tokens_conservative(_json_compact(payload[k]))
    results = payload.get("results")
    if isinstance(results, list) and results[keep_full_from:]:
        out["latestResultsBatch"] = estimate_tokens_conservative(_json_compact(results[keep_full_from:]))
    return out


def enforce_context_budget(
    payload: dict[str, Any],
    *,
    window_tokens: int | None = None,
    output_reserve: int = 8192,
    image_tokens: int = 0,
    safety_tokens: int = 2048,
    remaining_tokens: int | None = None,
    system_text: str = "",
    latest_batch_size: int = 0,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """Enforce 3-tier priority context budget without ever silently dropping Tier-1 items.

    Priority order:
    - Tier 1 (MUST_KEEP): user verbatim, steering/corrections, active task, pendingPlan,
      complete tools contract, explicit attachments, permission flags, latest batch of results.
    - Tier 2 (PRIORITY): recent confirmed changes, versions, failures, conflicts, observed summaries,
      remaining gaps (`ledger`, `unresolvedSummary`, `preview`, `editor`, `studio`, `selections`).
    - Tier 3 (COMPRESSIBLE): duplicate older reads, older non-latest results, oldest history turns,
      verbose memory fragments, redundant capabilityAdvice/files lists.
    """
    eff_enabled = is_context_budget_enabled() if enabled is None else bool(enabled)
    work = copy.deepcopy(payload) if isinstance(payload, dict) else {}
    before = measure_payload_segments(system_text, work)
    est_before = _compute_payload_est_tokens(system_text, work)

    allowance: int | None = None
    if window_tokens is not None:
        w_cap = max(0, int(window_tokens) - int(output_reserve) - int(image_tokens) - int(safety_tokens))
        r_cap = (
            w_cap
            if remaining_tokens is None
            else max(0, int(remaining_tokens) - int(output_reserve) - int(image_tokens) - int(safety_tokens))
        )
        allowance = min(w_cap, r_cap)

    actions: list[dict[str, Any]] = []
    results_list = work.get("results") if isinstance(work.get("results"), list) else []
    n_res = len(results_list)
    if latest_batch_size > 0:
        keep_latest = min(n_res, int(latest_batch_size))
    else:
        keep_latest = min(n_res, 1)
    keep_full_from = max(0, n_res - keep_latest)

    est = est_before
    if eff_enabled and allowance is not None and est > allowance:
        # Step 1 (Tier 3): Deduplicate strictly identical older file reads (NEVER touches latest batch!).
        if n_res > keep_latest:
            seen_keys: set[tuple[Any, ...]] = set()
            # Seed with latest batch identical signatures so older exact duplicates can be folded.
            for idx in range(n_res - 1, keep_full_from - 1, -1):
                ent = results_list[idx]
                if isinstance(ent, dict):
                    rk = _read_dedup_key(ent)
                    if rk is not None:
                        seen_keys.add(rk)
            dedup_count = 0
            for idx in range(keep_full_from - 1, -1, -1):
                ent = results_list[idx]
                if not isinstance(ent, dict):
                    continue
                rk = _read_dedup_key(ent)
                if rk is not None:
                    if rk in seen_keys:
                        results_list[idx] = _fold_result_entry(ent, reason="duplicate_read")
                        dedup_count += 1
                    else:
                        seen_keys.add(rk)
            if dedup_count:
                work["results"] = results_list
                est = _compute_payload_est_tokens(system_text, work)
                actions.append({"tier": 3, "action": "dedup_older_reads", "count": dedup_count, "estAfter": est})

        # Step 2 (Tier 3): Fold older non-latest results oldest-first.
        if est > allowance and keep_full_from > 0:
            folded_count = 0
            for idx in range(0, keep_full_from):
                if est <= allowance:
                    break
                ent = results_list[idx]
                if not isinstance(ent, dict) or ent.get("compacted"):
                    continue
                # Preserve short failure summaries intact unless very large.
                if ent.get("ok") is False and len(_json_compact(ent)) <= 240:
                    continue
                results_list[idx] = _fold_result_entry(ent, reason="older_result")
                folded_count += 1
                est = _compute_payload_est_tokens(system_text, work)
            if folded_count:
                work["results"] = results_list
                actions.append({"tier": 3, "action": "fold_older_results", "count": folded_count, "estAfter": est})

        # Step 3 (Tier 3): Trim/drop oldest history turns while preserving newest turns and references.
        if est > allowance and isinstance(work.get("history"), list) and work["history"]:
            hist = work["history"]
            dropped_hist = 0
            trimmed_hist = 0
            # First shorten verbose older history text entries.
            for idx in range(0, max(0, len(hist) - 2)):
                if est <= allowance:
                    break
                msg = hist[idx]
                if isinstance(msg, dict) and isinstance(msg.get("text"), str) and len(msg["text"]) > 200:
                    msg["text"] = msg["text"][:197] + "…"
                    msg["trimmed"] = True
                    trimmed_hist += 1
                    est = _compute_payload_est_tokens(system_text, work)
            # Next drop oldest history entries one by one (keep at least latest 1 if possible).
            while est > allowance and len(hist) > 1:
                hist.pop(0)
                dropped_hist += 1
                est = _compute_payload_est_tokens(system_text, work)
            if est > allowance and len(hist) == 1:
                hist.pop(0)
                dropped_hist += 1
                est = _compute_payload_est_tokens(system_text, work)
            if hist:
                work["history"] = hist
            else:
                work.pop("history", None)
            if trimmed_hist or dropped_hist:
                actions.append({
                    "tier": 3,
                    "action": "compact_history",
                    "trimmedCount": trimmed_hist,
                    "droppedCount": dropped_hist,
                    "estAfter": est,
                })

        # Step 4 (Tier 3): Compact memory / memoryFragment (preserve source/freshness/version markers).
        if est > allowance and "memory" in work and work["memory"]:
            mem = work["memory"]
            if isinstance(mem, str) and len(mem) > 240:
                work["memory"] = mem[:220] + "…[trimmed_for_budget]"
                est = _compute_payload_est_tokens(system_text, work)
                actions.append({"tier": 3, "action": "compact_memory_text", "estAfter": est})
            elif isinstance(mem, list) and len(mem) > 1:
                removed = 0
                while est > allowance and len(mem) > 1:
                    mem.pop()
                    removed += 1
                    est = _compute_payload_est_tokens(system_text, work)
                work["memory"] = mem
                if removed:
                    actions.append({"tier": 3, "action": "compact_memory_list", "droppedCount": removed, "estAfter": est})

        if est > allowance and isinstance(work.get("memoryFragment"), dict) and work["memoryFragment"]:
            frag = work["memoryFragment"]
            slim_frag = {
                k: frag[k]
                for k in ("source", "scope", "version", "sourceRevision", "freshness", "canTreatAsFact", "invalidationReason")
                if k in frag
            }
            if slim_frag != frag:
                work["memoryFragment"] = {**slim_frag, "trimmedForBudget": True}
                est = _compute_payload_est_tokens(system_text, work)
                actions.append({"tier": 3, "action": "compact_memory_fragment", "estAfter": est})

        # Step 5 (Tier 3): Trim optional capabilityAdvice / verbose files list.
        if est > allowance and "capabilityAdvice" in work:
            work.pop("capabilityAdvice", None)
            est = _compute_payload_est_tokens(system_text, work)
            actions.append({"tier": 3, "action": "drop_capability_advice", "estAfter": est})

        if est > allowance and isinstance(work.get("files"), list) and len(work["files"]) > 8:
            orig_len = len(work["files"])
            work["files"] = work["files"][:8]
            est = _compute_payload_est_tokens(system_text, work)
            actions.append({"tier": 3, "action": "trim_files_list", "droppedCount": orig_len - 8, "estAfter": est})

        # Step 6 (Tier 2): Compact verbose non-critical fields in ledger / preview while keeping versions/failures/conflicts.
        if est > allowance and isinstance(work.get("ledger"), dict):
            ledger = work["ledger"]
            trimmed_ledger = False
            for lk in ("recentReads", "checkedPaths", "observations"):
                val = ledger.get(lk)
                if isinstance(val, list) and len(val) > 4:
                    ledger[lk] = val[-4:]
                    trimmed_ledger = True
            if trimmed_ledger:
                est = _compute_payload_est_tokens(system_text, work)
                actions.append({"tier": 2, "action": "trim_ledger_lists", "estAfter": est})

    after = measure_payload_segments(system_text, work)
    budget_deficit: dict[str, Any] | None = None
    if allowance is not None and est > allowance:
        deficit = est - allowance
        budget_deficit = {
            "overBudget": True,
            "estimatedInputTokens": est,
            "allowanceTokens": allowance,
            "deficitTokens": deficit,
            "reason": "must_keep_exceeds_window" if eff_enabled else "budget_optimization_disabled",
            "isEstimated": True,
            "mustKeepSegments": _estimate_must_keep_breakdown(system_text, work, keep_full_from),
            "message": (
                f"必保上下文估算约 {est} Token，超出可用预算 {allowance} Token"
                f"（缺口约 {deficit} Token）；未静默丢弃用户原文、工具契约或显式附件。"
            ),
            "suggestedActions": [
                "narrow_attachments",
                "split_task",
                "choose_larger_window_model",
            ],
        }

    report = {
        "isEstimated": True,
        "estimator": "conservative_char_utf8_v1",
        "estimatedInputTokens": est,
        "estimatedBeforeTokens": est_before,
        "allowanceTokens": allowance,
        "windowTokens": int(window_tokens) if window_tokens is not None else None,
        "outputReserve": int(output_reserve),
        "imageTokens": int(image_tokens),
        "safetyTokens": int(safety_tokens),
        "remainingTokens": int(remaining_tokens) if remaining_tokens is not None else None,
        "before": before,
        "after": after,
        "compactionActions": actions,
        "budgetDeficit": budget_deficit,
    }
    return {
        "payload": work,
        "budget": report,
        "enabled": eff_enabled,
    }


# ---------------------------------------------------------------------------
# B08: Model Output Truncation & Partial Tool-Block Protection
# ---------------------------------------------------------------------------


def _scan_complete_json_array_items(raw: str, key: str = "batches") -> tuple[list[Any], int | None]:
    """Extract only independently valid complete JSON elements inside `"batches":[...]`."""
    m = re.search(rf'"{re.escape(key)}"\s*:\s*\[', raw)
    if not m:
        return [], None
    pos = m.end()
    n = len(raw)
    decoder = json.JSONDecoder()
    complete: list[Any] = []
    idx = 0
    while pos < n:
        while pos < n and raw[pos] in " \t\r\n,":
            pos += 1
        if pos >= n:
            return complete, idx
        if raw[pos] == "]":
            return complete, None
        try:
            obj, end_pos = decoder.raw_decode(raw, pos)
        except json.JSONDecodeError:
            return complete, idx
        complete.append(obj)
        pos = end_pos
        idx += 1
    return complete, idx


def _has_unclosed_code_fence(text: str) -> bool:
    fences = re.findall(r"```", text)
    return len(fences) % 2 == 1


def _looks_truncated_json(text: str) -> bool:
    s = text.strip()
    if not s:
        return False
    # Strip leading fenced opener if present
    if s.startswith("```"):
        nl = s.find("\n")
        s = s[nl + 1 :].strip() if nl >= 0 else ""
    if not s.startswith(("{", "[")):
        return False
    depth_brace = 0
    depth_bracket = 0
    in_str: str | None = None
    escaped = False
    for ch in s:
        if in_str is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch == '"':
            in_str = ch
        elif ch == "{":
            depth_brace += 1
        elif ch == "}":
            depth_brace -= 1
        elif ch == "[":
            depth_bracket += 1
        elif ch == "]":
            depth_bracket -= 1
    return in_str is not None or escaped or depth_brace > 0 or depth_bracket > 0


def validate_model_output_integrity(
    raw_text: str,
    parsed_decision: Any = None,
    *,
    expected_version: str | None = None,
    base_version: str | None = None,
) -> dict[str, Any]:
    """Validate raw model output & parsed decision to block truncated or partial tool execution.

    Distinguishes:
    - `empty_output`
    - `missing_closing_block` (unclosed markdown code fence)
    - `truncated_json` (unbalanced braces/brackets or unterminated string literal)
    - `json_syntax_error` (malformed but balanced JSON)
    - `partial_tool_args` (half-written or `_arg_parse_error` tool args)
    - `version_drift` (expected_version != base_version)
    - `invalid_decision_schema`

    Never executes or mutates state and never echoes raw prompt/output text in `message`.
    """
    raw = str(raw_text or "")
    stripped = raw.strip()

    def _result(
        *,
        ok: bool,
        error_kind: str | None,
        error_code: str,
        truncated: bool = False,
        partial_args: bool = False,
        version_drift: bool = False,
        continuation: dict[str, Any] | None = None,
        message: str = "",
    ) -> dict[str, Any]:
        return {
            "ok": ok,
            "executable": ok,
            "errorKind": error_kind,
            "errorCode": error_code,
            "truncated": truncated,
            "partialArgsDetected": partial_args,
            "versionDrift": version_drift,
            "continuation": continuation,
            "message": message,
        }

    # 1. Version drift guard (checked before approving any write decision).
    if expected_version and base_version and str(expected_version) != str(base_version):
        return _result(
            ok=False,
            error_kind="version_drift",
            error_code="VERSION_DRIFT",
            version_drift=True,
            message="决策基准版本与当前目标版本不一致，已拒绝执行，请重新读取最新版本后再提交。",
        )

    if not stripped:
        return _result(
            ok=False,
            error_kind="empty_output",
            error_code="EMPTY_OUTPUT",
            message="模型未返回任何内容，未执行任何操作。",
        )

    # 2. Unclosed markdown code fence detection.
    if _has_unclosed_code_fence(stripped):
        complete_blocks, trunc_idx = _scan_complete_json_array_items(stripped, "batches")
        cont = (
            {
                "validatedCompleteBlocks": complete_blocks,
                "validatedCount": len(complete_blocks),
                "truncatedAtIndex": trunc_idx,
                "expectedVersion": expected_version or base_version,
                "safeToContinue": bool(complete_blocks),
            }
            if complete_blocks
            else None
        )
        return _result(
            ok=False,
            error_kind="missing_closing_block",
            error_code="MISSING_CLOSING_BLOCK",
            truncated=True,
            continuation=cont,
            message="模型输出缺少闭合代码块，已拒绝执行。",
        )

    # 3. Parse raw JSON when caller didn't supply a pre-parsed decision.
    decision = parsed_decision
    if decision is None:
        candidate = stripped
        if candidate.startswith("```") and candidate.endswith("```"):
            nl = candidate.find("\n")
            if nl >= 0:
                candidate = candidate[nl + 1 : -3].strip()
        if _looks_truncated_json(candidate):
            complete_blocks, trunc_idx = _scan_complete_json_array_items(candidate, "batches")
            cont = (
                {
                    "validatedCompleteBlocks": complete_blocks,
                    "validatedCount": len(complete_blocks),
                    "truncatedAtIndex": trunc_idx,
                    "expectedVersion": expected_version or base_version,
                    "safeToContinue": bool(complete_blocks),
                }
                if complete_blocks
                else None
            )
            return _result(
                ok=False,
                error_kind="truncated_json",
                error_code="TRUNCATED_JSON",
                truncated=True,
                partial_args=('"args"' in candidate or '"batches"' in candidate),
                continuation=cont,
                message=(
                    f"模型输出 JSON 被截断（已识别 {len(complete_blocks)} 个完整块），已拒绝执行半份操作。"
                    if complete_blocks
                    else "模型输出 JSON 被截断，已拒绝执行半份操作。"
                ),
            )
        try:
            decision = json.loads(candidate)
        except json.JSONDecodeError as exc:
            return _result(
                ok=False,
                error_kind="json_syntax_error",
                error_code="JSON_SYNTAX_ERROR",
                message=f"模型输出 JSON 语法错误（第 {exc.lineno} 行第 {exc.colno} 列），未执行任何操作。",
            )
    else:
        # Even if a caller supplied a parsed_decision, double-check raw text for truncation markers.
        if _looks_truncated_json(stripped):
            complete_blocks, trunc_idx = _scan_complete_json_array_items(stripped, "batches")
            cont = (
                {
                    "validatedCompleteBlocks": complete_blocks,
                    "validatedCount": len(complete_blocks),
                    "truncatedAtIndex": trunc_idx,
                    "expectedVersion": expected_version or base_version,
                    "safeToContinue": bool(complete_blocks),
                }
                if complete_blocks
                else None
            )
            return _result(
                ok=False,
                error_kind="truncated_json",
                error_code="TRUNCATED_JSON",
                truncated=True,
                partial_args=True,
                continuation=cont,
                message="原始模型输出存在未闭合 JSON 结构，已拒绝执行。",
            )

    if not isinstance(decision, dict):
        return _result(
            ok=False,
            error_kind="invalid_decision_schema",
            error_code="INVALID_DECISION_SCHEMA",
            message="决策对象必须是 JSON 对象，未执行任何操作。",
        )

    kind = decision.get("kind")
    if kind not in ("observe", "call", "clarify", "propose", "finish"):
        return _result(
            ok=False,
            error_kind="invalid_decision_schema",
            error_code="INVALID_DECISION_SCHEMA",
            message="决策缺少合法的 kind 字段，未执行任何操作。",
        )

    # 4. Partial / malformed tool arguments protection.
    def _check_args(args_val: Any) -> str | None:
        if args_val is None:
            return "missing_args"
        if isinstance(args_val, str):
            return "string_args_not_object"
        if not isinstance(args_val, dict):
            return "non_object_args"
        if _ARG_PARSE_ERROR_KEY in args_val:
            return "arg_parse_error"
        return None

    if kind == "call":
        if not isinstance(decision.get("tool"), str) or not decision["tool"].strip():
            return _result(
                ok=False,
                error_kind="partial_tool_args",
                error_code="PARTIAL_TOOL_ARGS",
                partial_args=True,
                message="工具调用缺少有效的 tool 名称，已拒绝执行。",
            )
        arg_issue = _check_args(decision.get("args"))
        if arg_issue:
            return _result(
                ok=False,
                error_kind="partial_tool_args",
                error_code="PARTIAL_TOOL_ARGS",
                partial_args=True,
                message="工具调用参数不完整或解析失败，已拒绝执行。",
            )
        # Check nested baseVersion drift inside call args if expected_version provided.
        arg_bv = decision["args"].get("baseVersion")
        if expected_version and arg_bv and str(expected_version) != str(arg_bv):
            return _result(
                ok=False,
                error_kind="version_drift",
                error_code="VERSION_DRIFT",
                version_drift=True,
                message="工具参数 baseVersion 与当前目标版本不一致，已拒绝执行。",
            )
    elif kind == "observe":
        if "calls" in decision:
            calls = decision.get("calls")
            if not isinstance(calls, list) or not calls:
                return _result(
                    ok=False,
                    error_kind="partial_tool_args",
                    error_code="PARTIAL_TOOL_ARGS",
                    partial_args=True,
                    message="并行观察 calls 列表为空或格式无效，已拒绝执行。",
                )
            for item in calls:
                if not isinstance(item, dict) or not isinstance(item.get("tool"), str) or not item["tool"].strip():
                    return _result(
                        ok=False,
                        error_kind="partial_tool_args",
                        error_code="PARTIAL_TOOL_ARGS",
                        partial_args=True,
                        message="并行观察子项缺少有效 tool 名称，已拒绝执行。",
                    )
                if _check_args(item.get("args")):
                    return _result(
                        ok=False,
                        error_kind="partial_tool_args",
                        error_code="PARTIAL_TOOL_ARGS",
                        partial_args=True,
                        message="并行观察子项参数不完整或解析失败，已拒绝执行。",
                    )
        else:
            if not isinstance(decision.get("tool"), str) or not decision["tool"].strip():
                return _result(
                    ok=False,
                    error_kind="partial_tool_args",
                    error_code="PARTIAL_TOOL_ARGS",
                    partial_args=True,
                    message="观察调用缺少有效的 tool 名称，已拒绝执行。",
                )
            if _check_args(decision.get("args")):
                return _result(
                    ok=False,
                    error_kind="partial_tool_args",
                    error_code="PARTIAL_TOOL_ARGS",
                    partial_args=True,
                    message="观察调用参数不完整或解析失败，已拒绝执行。",
                )

    return _result(ok=True, error_kind=None, error_code="OK", message="")
