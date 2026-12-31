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
from functools import lru_cache
import hashlib
import json
import math
import os
import re
from typing import Any

from ..runtime_policy import AgentRuntimePolicy
from .contracts import extract_single_json_decision

OPT_CONTEXT_BUDGET_ENV = "GAMECRAFT_OPT_CONTEXT_BUDGET"

# A single order for the budget estimator and the bytes sent to the provider.
# Pressure-dependent fields follow the append-only part of the result window.
# Trimming them must not invalidate the catalog, user input or earlier receipts.
PREFIX_FIELDS = (
    "tools", "toolDomains", "project", "engineKind", "mode", "readOnly", "origin",
    "previewOnly", "role", "feature", "preferences", "user", "capabilitySelection",
    "capabilitySelectionPrompt", "resumeContext", "priorAssetVersions", "priorVerifiedWrites",
)
_PAYLOAD_ORDER = PREFIX_FIELDS + (
    "results", "history", "files", "memory", "memoryFragment", "capabilityAdvice",
    "loadedDomains", "loadedTools", "loadedToolSchemas", "progressSummary",
    "editor", "studio", "studioMode", "selections", "selectionCount", "focused",
    "localHighlight", "highlightVersion", "task", "pendingPlan", "approvalContext",
    "steering", "userCorrections", "pendingUserCorrection", "staleResults", "ledger",
    "observationSummary", "webPreview", "preview", "unresolvedSummary", "budget",
)

SEGMENT_NAMES: tuple[str, ...] = (
    "system",
    "tools",
    "context",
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
    "tools": ("tools", "toolDomains", "loadedDomains", "loadedTools", "loadedToolSchemas",
              "availableToolDomains", "discoveryReceipt"),
    "context": ("project", "engineKind", "mode", "readOnly", "origin", "previewOnly", "role",
                "feature", "preferences", "user", "files", "capabilityAdvice", "capabilitySelection",
                "capabilitySelectionPrompt", "resumeContext", "priorAssetVersions", "priorVerifiedWrites",
                "task", "pendingPlan", "approvalContext", "progressSummary"),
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
        "webPreview",
        "localHighlight",
        "highlightVersion",
    ),
    "results": ("results",),
    "ledger": ("ledger", "unresolvedSummary", "observationSummary", "staleResults"),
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
    "stale", "supersededByMutation", "supersededByNewerRead", "modifiedExternally",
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
    for key in _PAYLOAD_ORDER:
        if key in payload:
            ordered[key] = payload[key]
    for key in sorted(k for k in payload if k not in ordered):
        ordered[key] = payload[key]
    tools = ordered.get("tools")
    if isinstance(tools, dict) and all(isinstance(k, str) for k in tools):
        ordered["tools"] = dict(sorted(tools.items()))
    if "budget" in ordered:
        ordered["budget"] = ordered.pop("budget")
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
    """Keep 100% of semantic contracts from prose while stripping pure English filler."""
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
    if not pieces and len(p) <= 44:
        return p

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


# ---------------------------------------------------------------------------
# Mode-Aware Semantic Prose Overrides & Independent Semantic Contract Verifier
# ---------------------------------------------------------------------------
# High-risk / multi-mode tools MUST preserve mode-scoped write vs read-only
# consequences, preconditions, confirmation requirements, scope boundaries,
# and rollback/readback limits. Simple keyword extraction drops qualifiers and
# can falsely tag a mutating mode (e.g. operation.recover mode='apply') as
# "no file mutation". Each override below is checked independently by
# `verify_tool_semantic_contracts()` (which shares ZERO regex rules with the
# compactor). Any failure automatically falls back to the full raw description.

_SEMANTIC_PROSE_OVERRIDES: dict[str, str] = {
    "operation.recover": (
        "3-way safe partial recovery (X/Y/Z) for single-file text project.patch after manual-edit undo conflict. "
        "mode='preview' (operationId): read-only, no file mutation, returns diffPreview + single-use recoveryPlanId. "
        "Obtain confirmation before mode='apply' (recoveryPlanId): writes an independent undoable compensation "
        "operation preserving manual edits byte-for-byte. Refuses overlap, ambiguity, encoding/newline mismatch, "
        "missing file, no-baseline legacy, multi-file, newer AI conflict, stale preview, cross-session/project."
    ),
    "operation.history": (
        "list recent operations and committedPaths. Alternatively {operationId,path} reads one unchanged "
        "project.commit_stage member's bounded before-to-current diff and current version for selective edit "
        "without undoing the whole batch. Current session and project only with public operationId/turnId "
        "(never exposes internal undo tokens)."
    ),
    "project.commit_stage": (
        "re-verify versions, deterministic lock, recovery log, atomic apply with reverse rollback on failure, idempotent"
    ),
    "model.reopen": (
        "open saved draft, or read-only historical version snapshot without rolling back current version "
        "or manual edits"
    ),
    "operation.undo": (
        "undo verified op (scope='operation':operationId), prior turn (scope='turn':turnId), "
        "one map object (scope='map_item':itemObjectId), or atmosphere preset (scope='atmosphere') "
        "via host safety & conflict checks. Clarify with user if ambiguous. "
        "On manual-edit conflict returns conflictDiagnostics."
    ),
    "project.stage": (
        "stage multi-file changes in isolation without modifying project files"
    ),
    "project.discard_stage": (
        "discard uncommitted stage without touching project files"
    ),
    "task.inspect": (
        "read active/specified task progress; session pages require taskId+expectedVersion+section, offset from 0; scope='project': read-only cross-session summary and "
        "short-lived continuationRef without exposing foreign session/task/operation handles"
    ),
    "task.resume": (
        "resume paused task in this session; scope='project' with continuationRef creates a new "
        "independent task in this session without moving the original task or inheriting old verified "
        "ops/approvals/undo handles; cancelled/completed tasks cannot be revived"
    ),
    "evidence.read": (
        "read screenshots, scoped public operation receipts, or paginated run events in current project "
        "and session (mode='summary' or rebind=true for cross-session; attachImage=true attaches "
        "screenshot; events default to true tail page with totalEvents and prevCursor/nextCursor)"
    ),
    "stage.refine": (
        "open one unlocked map preview placement in modeling, edit its parts, return to same map position "
        "(objects[].assetId -> geometry[assetId]); preserve all other placements; preview only"
    ),
    "web.input": (
        "send controlled structured input to active local preview only "
        "(hard-rejects script/URL, letterbox, stale frame, unfocused, scope change, or user takeover)"
    ),
    "web.verify": (
        "isolated browser causal check (instanceKind='isolated_verify') + screenshot evidence; "
        "rejects self-reported PASS/silent/stale frames"
    ),
    "script.sync": (
        "sync verified Luau source (or unique oldText->newText patch preserving full file tail, Unicode, CRLF) "
        "to Studio with Edit-mode, project-binding, identity, class-mismatch, source-conflict, diff-preview, "
        "readback, and undo protections"
    ),
    "script.undo": (
        "restore Studio script modified by script.sync with Studio binding, Edit-mode, identity, "
        "and post-sync conflict protections"
    ),
    "entity.apply": (
        "requires path and id or handle from entity.inspect. Apply numeric/boolean/string field edits to one uniquely identified Studio entity, respecting "
        "object and per-field locks, with live readback and undo; property edit only (behaviorVerified=false)"
    ),
    "entity.inspect": (
        "read live Studio entity fields, color, locks and identity by unique full path or path with id/handle, query for list, or {} for selection; property read only "
        "(does not verify gameplay behavior)"
    ),
    "vfx.attach": (
        "mount VFX nodes onto live Studio Attachment socket with readback and cleanup undo "
        "(studio write, not preview)"
    ),
    "vfx.trigger": (
        "trigger live mounted Studio VFX playback 'count' times with triggerCount readback "
        "(studio write, not preview)"
    ),
    "vfx.remove": (
        "remove only VFX nodes (and empty created Attachment) owned by this binding; "
        "strictly preserves shared presets, unrelated children, and the host object"
    ),
}

# Preserve full prose verbatim (only compacting `{...}` schema block) for multi-editor tools
# whose per-branch ranges and rules are already compact and must never lose branch binding.
_KEEP_RAW_PROSE_TOOLS: frozenset[str] = frozenset({
    "model.create", "model.patch", "scene.place_model", "stage.read",
    "stage.edit",
    "scene.create",
    "scene.patch",
    "scene.inspect",
})


def _check_operation_recover_contract(desc: str) -> list[str]:
    """Independent mode-scoped verifier for `operation.recover`."""
    issues: list[str] = []
    low = desc.lower()

    # Locate mode='preview' and mode='apply' clauses independently.
    prev_idx = low.find("mode='preview'")
    if prev_idx < 0:
        prev_idx = low.find('mode="preview"')
    apply_idx = low.find("mode='apply'")
    if apply_idx < 0:
        apply_idx = low.find('mode="apply"')

    if prev_idx < 0:
        issues.append("missing_preview_mode_semantics")
    if apply_idx < 0:
        issues.append("missing_apply_mode_semantics")

    # Anti-distortion: "no file mutation" MUST NOT appear unscoped across the whole tool
    # or inside the `apply` clause!
    nfm_idx = low.find("no file mutation")
    if nfm_idx >= 0:
        if prev_idx < 0:
            issues.append("unscoped_no_file_mutation")
        elif apply_idx >= 0 and prev_idx < apply_idx and nfm_idx > apply_idx:
            issues.append("no_file_mutation_leaked_into_apply_mode")
        elif apply_idx >= 0 and apply_idx < prev_idx and nfm_idx < prev_idx:
            issues.append("no_file_mutation_leaked_into_apply_mode")

    if prev_idx >= 0:
        prev_slice = low[prev_idx : apply_idx if (apply_idx > prev_idx) else len(low)]
        if "no file mutation" not in prev_slice and "read-only" not in prev_slice:
            issues.append("preview_mode_missing_readonly_guard")
        if "diffpreview" not in prev_slice and "diff" not in prev_slice:
            issues.append("preview_mode_missing_diff_output")
        if "recoveryplanid" not in prev_slice:
            issues.append("preview_mode_missing_plan_id")

    if apply_idx >= 0:
        apply_slice = low[apply_idx:]
        if "no file mutation" in apply_slice:
            issues.append("apply_mode_falsely_marked_no_mutation")
        if not any(tok in apply_slice for tok in ("writes", "write ", "mutates", "apply")):
            issues.append("apply_mode_missing_write_consequence")
        if "undoable" not in apply_slice or "compensation" not in apply_slice:
            issues.append("apply_mode_missing_undoable_compensation")
        if "manual edit" not in apply_slice:
            issues.append("apply_mode_missing_manual_edit_preservation")

    if "confirm" not in low:
        issues.append("missing_user_confirmation_requirement")
    if "single-file" not in low:
        issues.append("missing_single_file_scope")
    if "session" not in low or "project" not in low:
        issues.append("missing_session_project_scope")
    if "overlap" not in low:
        issues.append("missing_overlap_refusal_boundary")
    return issues


def _check_clause_groups(desc: str, groups: tuple[tuple[str, tuple[str, ...]], ...]) -> list[str]:
    """Verify every required semantic clause group has at least one exact literal marker present."""
    low = desc.lower()
    issues: list[str] = []
    for label, markers in groups:
        if not any(m in low for m in markers):
            issues.append(f"missing_contract:{label}")
    return issues


# Independent declarative semantic contract assertions for multi-mode / high-risk tools.
# Uses plain literal substring semantics (NO regex reuse with `_PERMISSION_PATTERNS`).
_INDEPENDENT_SEMANTIC_CONTRACTS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "operation.history": (
        ("list_recent_ops", ("list recent", "recent operations", "recent ops")),
        ("committed_paths", ("committedpaths",)),
        ("member_diff_mode_unchanged_member", ("unchanged",)),
        ("member_diff_stage_binding", ("project.commit_stage",)),
        ("member_diff_output", ("diff",)),
        ("member_current_version", ("current version", "version")),
        ("selective_edit_purpose", ("without undoing",)),
        ("session_project_scope", ("session",)),
        ("project_scope", ("project",)),
        ("no_internal_undo_token_leak", ("never exposes internal undo tokens", "no internal undo token")),
    ),
    "project.commit_stage": (
        ("reverify_versions", ("re-verify versions", "verify versions")),
        ("deterministic_locking", ("lock",)),
        ("recovery_log", ("recovery log",)),
        ("apply_staged_changes", ("apply staged changes", "apply")),
        ("rollback_on_failure", ("reverse rollback on failure", "rollback")),
    ),
    "model.create": (
        ("local_draft_semantics", ("local draft",)),
        ("part_count_bounds", ("1..256",)),
        ("batch_frame_semantics", ("batches for frames", "frame")),
        ("part_schema_definition", ("part={",)),
    ),
    "model.patch": (
        ("new_draft_semantics", ("new draft",)),
        ("linked_object_redirect", ("stage.edit",)),
        ("edit_schema_fields", ("changed part fields only",)),
        ("edit_schema_remove", ("remove:true",)),
        ("edit_schema_new", ("index:'new'",)),
    ),
    "model.reopen": (
        ("saved_draft_mode", ("saved draft",)),
        ("historical_readonly_mode", ("read-only historical", "historical version snapshot")),
        ("no_rollback_guard", ("without rolling back",)),
    ),
    "operation.undo": (
        ("scope_operation", ("scope='operation'", 'scope="operation"')),
        ("scope_turn", ("scope='turn'", 'scope="turn"')),
        ("scope_map_item", ("scope='map_item'", 'scope="map_item"')),
        ("scope_atmosphere", ("scope='atmosphere'", 'scope="atmosphere"')),
        ("clarify_ambiguous", ("clarify with user",)),
        ("conflict_diagnostics", ("conflictdiagnostics",)),
    ),
    "project.stage": (
        ("isolated_staging", ("without modifying project files", "in isolation")),
        ("bounds", ("1..8",)),
        ("size_cap", ("192 kib",)),
    ),
    "project.discard_stage": (
        ("no_project_mutation", ("without touching project files",)),
    ),
    "task.inspect": (
        ("project_scope_mode", ("scope='project'", 'scope="project"')),
        ("readonly_cross_session", ("read-only cross-session",)),
        ("continuation_ref", ("continuationref",)),
        ("no_foreign_handle_leak", ("without exposing foreign",)),
    ),
    "task.resume": (
        ("paused_in_session", ("paused task",)),
        ("continuation_new_independent", ("new independent task",)),
        ("no_inherit_old_handles", ("without moving the original", "inheriting old verified ops")),
        ("non_revivable", ("cannot be revived",)),
    ),
    "evidence.read": (
        ("cross_session_mode", ("mode='summary'", 'mode="summary"')),
        ("attach_image_semantics", ("attachimage=true",)),
        ("tail_pagination", ("totalevents",)),
        ("cursor_fields", ("prevcursor/nextcursor",)),
        ("session_project_scope", ("session",)),
    ),
    "stage.edit": (
        ("preview_only", ("preview only",)),
        ("workbench_branch", ("workbench:",)),
        ("map_branch", ("map:",)),
        ("vfx_branch", ("vfx:",)),
        ("entity_branch", ("entity:",)),
    ),
    "stage.refine": (
        ("unlocked_guard", ("unlocked",)),
        ("return_position", ("return to same map position", "return to same")),
        ("preserve_others", ("preserve all other placements",)),
        ("preview_only", ("preview only",)),
    ),
    "web.input": (
        ("active_preview_only", ("active local preview only",)),
        ("hard_rejects", ("hard-rejects",)),
        ("user_takeover_guard", ("user takeover",)),
        ("stale_frame_guard", ("stale frame",)),
    ),
    "web.verify": (
        ("isolated_verify", ("isolated_verify",)),
        ("screenshot_evidence", ("screenshot",)),
        ("reject_self_reported", ("rejects self-reported",)),
    ),
    "script.sync": (
        ("edit_mode_guard", ("edit-mode",)),
        ("patch_tail_preservation", ("tail",)),
        ("readback_protection", ("readback",)),
        ("undo_protection", ("undo",)),
        ("conflict_protection", ("conflict",)),
    ),
    "script.undo": (
        ("edit_mode_guard", ("edit-mode",)),
        ("binding_guard", ("binding",)),
        ("conflict_guard", ("conflict",)),
    ),
    "entity.apply": (
        ("lock_respect", ("lock",)),
        ("readback_and_undo", ("readback",)),
        ("undo_support", ("undo",)),
        ("property_only_scope", ("property edit only",)),
        ("behavior_not_verified", ("behaviorverified=false",)),
    ),
    "entity.inspect": (
        ("property_read_only", ("property read only",)),
        ("no_behavior_verify", ("does not verify gameplay behavior",)),
    ),
    "vfx.attach": (
        ("studio_write_not_preview", ("studio write, not preview",)),
        ("readback_guard", ("readback",)),
        ("undo_guard", ("undo",)),
    ),
    "vfx.trigger": (
        ("studio_write_not_preview", ("studio write, not preview",)),
        ("trigger_count_readback", ("triggercount readback",)),
    ),
    "vfx.remove": (
        ("owned_only_boundary", ("owned by this binding",)),
        ("preserves_shared", ("preserves shared presets",)),
        ("preserves_host", ("host object",)),
    ),
}


def verify_tool_semantic_contracts(
    raw_reg: dict[str, Any],
    compacted: dict[str, str],
) -> dict[str, Any]:
    """Independently verify semantic contracts for tools without reusing compactor regexes.

    Checks:
    1. Every tool in `raw_reg` exists in `compacted` with no missing/extra tools.
    2. For multi-mode / high-risk tools, validates mode-scoped read-only vs mutating
       consequences, confirmation requirements, scope boundaries, preconditions,
       rollback/readback semantics, and anti-distortion guards (e.g., preventing
       `no file mutation` from being smeared across `operation.recover` `apply` mode).
    3. Flags any unprovable or semantically degraded entry so callers fail closed to raw.
    """
    raw_map = _normalize_reg_map(raw_reg)
    comp_map = {str(k): " ".join(str(v or "").split()) for k, v in (compacted or {}).items()}
    raw_names = set(raw_map.keys())
    comp_names = set(comp_map.keys())
    missing_tools = sorted(raw_names - comp_names)
    extra_tools = sorted(comp_names - raw_names)
    violations: list[dict[str, Any]] = []
    checked_contracts: list[str] = []

    for name in sorted(raw_names & comp_names):
        c_desc = comp_map[name]
        issues: list[str] = []

        if name == "operation.recover":
            checked_contracts.append(name)
            issues.extend(_check_operation_recover_contract(c_desc))
        elif name in _INDEPENDENT_SEMANTIC_CONTRACTS:
            checked_contracts.append(name)
            issues.extend(_check_clause_groups(c_desc, _INDEPENDENT_SEMANTIC_CONTRACTS[name]))

        # Generic anti-distortion guard: if raw tool has balanced `{...}` schema and
        # mentions explicit mode write-vs-readonly wording, compacted must not strip prose
        # down to an empty schema-only stub when the raw tool described mutation/rollback/scope.
        r_desc = raw_map[name]
        cs, ce = _find_balanced_brace_span(c_desc)
        c_prose = c_desc[ce + 1 :].strip() if cs >= 0 else c_desc.strip()
        if not c_prose and name in _INDEPENDENT_SEMANTIC_CONTRACTS:
            issues.append("prose_stripped_on_contract_tool")
        if r_desc and not c_desc:
            issues.append("empty_compacted_description")

        if issues:
            violations.append({"tool": name, "issues": sorted(set(issues))})

    return {
        "ok": not missing_tools and not extra_tools and not violations,
        "toolCount": len(raw_names),
        "checkedContractTools": checked_contracts,
        "missingTools": missing_tools,
        "extraTools": extra_tools,
        "violations": violations,
    }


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


class _UnverifiedCatalog(Exception):
    pass


@lru_cache(maxsize=16)
def _verified_catalog(descriptions: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
    result = compact_tools_equivalent(dict(descriptions), enabled=True)
    if not result.get("equivalent"):
        # lru_cache never stores exceptions. Retry the verifier on the next request.
        raise _UnverifiedCatalog
    return tuple(result["tools"].items())


def render_public_catalog(registry: dict[str, Any]) -> dict[str, str]:
    """Only for enabled compaction, after recalculating the live tool set.

    Keys and values contain public descriptions only, never handlers or tool state.
    Return a fresh map even for identical contracts across independent runs.
    """
    raw = _normalize_reg_map(registry)
    try:
        return dict(_verified_catalog(tuple(raw.items())))
    except _UnverifiedCatalog:
        return raw


def compact_tools_equivalent(
    reg: dict[str, Any],
    *,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """Reversibly and equivalently compact tool catalog descriptions with fail-closed fallback.

    Tools whose compacted form fails either `verify_tool_catalog_equivalence()` OR
    the independent `verify_tool_semantic_contracts()` automatically fall back
    to their complete original description (whitespace-normalized).
    """
    eff_enabled = is_context_budget_enabled() if enabled is None else bool(enabled)
    raw_map = _normalize_reg_map(reg)
    raw_json = _json_compact(raw_map)

    if not eff_enabled:
        ver = verify_tool_catalog_equivalence(raw_map, raw_map)
        sem_ver = verify_tool_semantic_contracts(raw_map, raw_map)
        return {
            "tools": dict(raw_map),
            "rawChars": len(raw_json),
            "compactedChars": len(raw_json),
            "savedChars": 0,
            "savedRatio": 0.0,
            "toolCount": len(raw_map),
            "equivalent": ver["ok"] and sem_ver["ok"],
            "fallbackTools": [],
            "typeAliases": {},
            "enabled": False,
            "verification": ver,
            "semanticVerification": sem_ver,
        }

    compacted: dict[str, str] = {}
    for name in sorted(raw_map.keys()):
        r_desc = raw_map[name]
        s, e = _find_balanced_brace_span(r_desc)
        if s >= 0:
            r_arg = r_desc[s : e + 1]
            r_prose = r_desc[e + 1 :].strip()
            c_arg = _compact_arg_block_reversible(r_arg)
            if name in _KEEP_RAW_PROSE_TOOLS:
                c_prose = r_prose
            elif name in _SEMANTIC_PROSE_OVERRIDES:
                c_prose = _SEMANTIC_PROSE_OVERRIDES[name]
            else:
                c_prose = _compact_prose_lossless(r_prose, r_arg)
            cand = f"{c_arg} {c_prose}".strip() if c_prose else c_arg
            # Never inflate description above raw
            compacted[name] = cand if len(cand) <= len(r_desc) else r_desc
        else:
            compacted[name] = r_desc

    # Programmatic per-tool equivalence AND independent semantic contract verification
    # with automatic fail-closed fallback to full original description.
    ver = verify_tool_catalog_equivalence(raw_map, compacted)
    sem_ver = verify_tool_semantic_contracts(raw_map, compacted)
    fallback_reasons: dict[str, list[str]] = {}
    if not ver["ok"]:
        for mm in ver["mismatches"]:
            fallback_reasons.setdefault(mm["tool"], []).extend(mm["reasons"])
    if not sem_ver["ok"]:
        for viol in sem_ver["violations"]:
            fallback_reasons.setdefault(viol["tool"], []).extend(viol["issues"])

    fallback_tools: list[dict[str, Any]] = []
    if fallback_reasons:
        for tname in sorted(fallback_reasons.keys()):
            compacted[tname] = raw_map[tname]
            fallback_tools.append({"tool": tname, "reasons": sorted(set(fallback_reasons[tname]))})
        ver = verify_tool_catalog_equivalence(raw_map, compacted)
        sem_ver = verify_tool_semantic_contracts(raw_map, compacted)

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
        "equivalent": ver["ok"] and sem_ver["ok"],
        "fallbackTools": fallback_tools,
        "typeAliases": dict(TYPE_ALIAS_TO_LONG),
        "enabled": True,
        "verification": ver,
        "semanticVerification": sem_ver,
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


# Keep a replayable snapshot for CLI cold starts without treating the entire
# context window as a target. Avoid rewriting the prefix on every small read.
_REPLAY_READS = frozenset({
    "project.read", "project.read_range", "project.read_many", "project.search",
    "project.list", "operation.history", "session.history", "web.inspect", "web.status",
})


def bound_cli_replay(rows, latest_batch_size):
    """Only project old, successful observations. The live ledger retains all proofs."""
    end = len(rows) - max(3, latest_batch_size)
    if end <= 0:
        return None
    sizes = []
    for i in range(end):
        row = rows[i]
        if (not isinstance(row, dict) or row.get("tool") not in _REPLAY_READS
                or not row.get("ok") or row.get("mutated") or row.get("compacted")
                or row.get("stale") or row.get("requiresApproval")
                or row.get("status") in ("unknown", "partial", "conflict")):
            continue
        size = len(_json_compact(row))
        if size > 512:
            sizes.append((i, size))
    total = sum(size for _, size in sizes)
    if total <= 48_000:
        return None
    folded = saved = 0
    for i, size in sizes:
        if total - saved <= 24_000:
            break
        row = rows[i]
        short = _fold_result_entry(row, reason="older_result")
        if row.get("tool") == "project.search":
            short["query"] = str(row.get("query") or "")[:100]
            short["totalMatches"] = row.get("totalMatches")
        if row.get("tool") == "project.read_many" and isinstance(row.get("items"), list):
            short["itemsSummary"] = [
                {k: item[k] for k in ("path","ok","version","revision","startLine","endLine",
                                     "lineCount","eof","truncated","nextCursor","errorCode","stale",
                                     "supersededByMutation","modifiedExternally") if k in item}
                for item in row["items"] if isinstance(item, dict)
            ]
        diff = size - len(_json_compact(short))
        if diff > 0:
            rows[i] = short
            saved += diff
            folded += 1
    if folded:
        return {"tier": 3, "action": "bound_cli_replay", "count": folded, "savedChars": saved}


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


def preserve_history_turn_bounds(
    text: str,
    max_chars: int,
    *,
    head_ratio: float = 0.45,
    tail_ratio: float = 0.50,
    ref: str | None = None,
) -> str:
    """Bound a single history message structurally while keeping BOTH head and tail.

    Purely positional (ZERO keyword or negation scanning) so opening context AND
    closing constraints/exceptions from a prior turn survive bounding intact.
    When ``len(text) <= max_chars`` returns ``text`` verbatim.
    """
    raw = str(text or "")
    limit = int(max_chars)
    if limit <= 0:
        return ""
    if len(raw) <= limit:
        return raw

    ref_suffix = f"; ref={ref}" if ref else ""
    total_ratio = max(1e-6, float(head_ratio) + float(tail_ratio))
    head_share = max(0.05, min(0.95, float(head_ratio) / total_ratio))

    # Reserve room for marker `…[omitted N chars(; ref=...)]…` (worst-case digit width).
    sample_marker = f"…[omitted {len(raw)} chars{ref_suffix}]…"
    if limit <= len(sample_marker) + 2:
        # Ultra-tight fallback: keep head + ellipsis + tail within `limit`.
        if limit <= 1:
            return raw[:limit]
        avail = limit - 1
        h = max(1, int(round(avail * head_share))) if avail >= 2 else 1
        t = avail - h
        return (raw[:h] + "…" + (raw[-t:] if t > 0 else ""))[:limit]

    avail = limit - len(sample_marker)
    head_len = max(1, int(avail * head_share))
    tail_len = max(1, avail - head_len)
    omitted = max(0, len(raw) - head_len - tail_len)
    marker = f"…[omitted {omitted} chars{ref_suffix}]…"
    # Guarantee strict len <= max_chars even if omitted digit count changes.
    while head_len + len(marker) + tail_len > limit and (head_len > 1 or tail_len > 1):
        if tail_len >= head_len and tail_len > 1:
            tail_len -= 1
        elif head_len > 1:
            head_len -= 1
        omitted = max(0, len(raw) - head_len - tail_len)
        marker = f"…[omitted {omitted} chars{ref_suffix}]…"
    # Reclaim any unused marker slack when `omitted` uses fewer digits than `len(raw)`.
    while head_len + len(marker) + tail_len < limit and omitted > 0:
        if tail_len <= head_len:
            tail_len += 1
        else:
            head_len += 1
        omitted = max(0, len(raw) - head_len - tail_len)
        marker = f"…[omitted {omitted} chars{ref_suffix}]…"
        if head_len + len(marker) + tail_len > limit:
            if tail_len >= head_len and tail_len > 1:
                tail_len -= 1
            elif head_len > 1:
                head_len -= 1
            omitted = max(0, len(raw) - head_len - tail_len)
            marker = f"…[omitted {omitted} chars{ref_suffix}]…"
            break
    return f"{raw[:head_len]}{marker}{raw[-tail_len:]}"


def _history_text_key(msg: dict[str, Any]) -> str | None:
    if isinstance(msg.get("text"), str):
        return "text"
    if isinstance(msg.get("content"), str):
        return "content"
    return None


_MEMORY_ENTRY_FIELDS = frozenset({
    "id", "memoryId", "source", "scope", "version", "revision", "sourceRevision",
    "category", "title", "excerpt", "authority", "sourcePath", "state",
    "freshness", "canTreatAsFact", "invalidationReason",
})


def _compact_memory_fragment(fragment: dict[str, Any], excess: int) -> None:
    """Trim the private payload copy in projection priority order, never the stale refs."""
    entries = fragment["entries"]
    # Work in the small fragment rather than rescanning a potentially million-token
    # request per entry. Allow one token for rounding the two estimates separately.
    target = estimate_tokens_conservative(_json_compact(fragment)) - excess - 1
    kept = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        slim = {k: v for k, v in entry.items() if k in _MEMORY_ENTRY_FIELDS}
        for key, limit in (("title", 80), ("excerpt", 120)):
            if isinstance(slim.get(key), str):
                slim[key] = preserve_history_turn_bounds(slim[key], limit)
        kept.append(slim)

    fragment.update(entries=kept, trimmedForBudget=True, truncated=True)
    omitted = fragment.get("omitted")
    if not isinstance(omitted, int):
        omitted = 0
    while True:
        if len(kept) < len(entries):
            fragment["omitted"] = omitted + len(entries) - len(kept)
        if "encodedSize" in fragment or "estimatedTokens" in fragment:
            # The memory store's size fields include their own decimal digits.
            from ...memory.store import estimate_tokens

            for _ in range(3):
                encoded = _json_compact(fragment)
                if "encodedSize" in fragment:
                    fragment["encodedSize"] = len(encoded)
                if "estimatedTokens" in fragment:
                    fragment["estimatedTokens"] = estimate_tokens(encoded)
        if not kept or estimate_tokens_conservative(_json_compact(fragment)) <= target:
            break
        # Keep a usable reference to the highest-priority memory if only its
        # provenance fits. An abbreviated entry is not an omitted entry.
        if len(kept) == 1 and (kept[0].get("memoryId") or kept[0].get("id")):
            if "excerpt" in kept[0]:
                del kept[0]["excerpt"]
                continue
            if "title" in kept[0]:
                del kept[0]["title"]
                continue
        kept.pop()


def enforce_context_budget(
    payload: dict[str, Any],
    *,
    window_tokens: int | None = None,
    output_reserve: int | None = None,
    image_tokens: int = 0,
    safety_tokens: int | None = None,
    remaining_tokens: int | None = None,
    system_text: str = "",
    latest_batch_size: int = 0,
    model_name: str = "",
    provider: str = "",
    policy: Any = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """Enforce 3-tier priority context budget without ever silently dropping Tier-1 items.

    A resolved model window is available in full unless the caller supplies a
    smaller remaining limit. Only unbound estimates use the policy soft budget.

    Priority order:
    - Tier 1 (MUST_KEEP): user verbatim, steering/corrections, active task, pendingPlan,
      complete tools contract, explicit attachments, permission flags, latest batch of results.
    - Tier 2 (PRIORITY): recent confirmed changes, versions, failures, conflicts, observed summaries,
      remaining gaps (`ledger`, `unresolvedSummary`, `preview`, `editor`, `studio`, `selections`).
    - Tier 3 (COMPRESSIBLE): duplicate older reads, older non-latest results, oldest history turns
      (bounded structurally with head+tail preservation via `preserve_history_turn_bounds`),
      verbose memory fragments, redundant capabilityAdvice/files lists.
    """
    eff_enabled = is_context_budget_enabled() if enabled is None else bool(enabled)
    work = copy.deepcopy(payload) if isinstance(payload, dict) else {}
    before = measure_payload_segments(system_text, work)
    est_before = _compute_payload_est_tokens(system_text, work)

    pol = policy if policy is not None else AgentRuntimePolicy().clamp()
    eff_output_reserve = (
        int(output_reserve)
        if output_reserve is not None
        else int(getattr(pol, "output_reserve_tokens", 8_192))
    )
    eff_safety_tokens = (
        int(safety_tokens)
        if safety_tokens is not None
        else int(getattr(pol, "safety_margin_tokens", 2_048))
    )

    if window_tokens is not None:
        eff_window = max(0, int(window_tokens))
        window_source = "caller_explicit"
    elif (model_name or provider) and hasattr(pol, "resolve_model_window"):
        resolved_w, resolved_src = pol.resolve_model_window(model_name, provider)
        eff_window = max(0, int(resolved_w))
        window_source = "known_model_capability" if resolved_src == "known_model_capability" else "policy_default"
    else:
        eff_window = max(0, int(getattr(pol, "model_window_tokens", 64_000)))
        window_source = "policy_default"

    if remaining_tokens is not None:
        eff_remaining = max(0, int(remaining_tokens))
        remaining_source = "caller_explicit"
    elif window_tokens is not None or model_name or provider:
        eff_remaining = eff_window
        remaining_source = "model_window"
    else:
        eff_remaining = max(0, int(getattr(pol, "turn_soft_token_budget", eff_window)))
        remaining_source = "policy_default"

    w_cap = max(0, eff_window - eff_output_reserve - int(image_tokens) - eff_safety_tokens)
    r_cap = max(0, eff_remaining - eff_output_reserve - int(image_tokens) - eff_safety_tokens)
    allowance: int = min(w_cap, r_cap)

    actions: list[dict[str, Any]] = []
    results_list = work.get("results") if isinstance(work.get("results"), list) else []
    n_res = len(results_list)
    if latest_batch_size > 0:
        keep_latest = min(n_res, int(latest_batch_size))
    else:
        keep_latest = min(n_res, 1)
    keep_full_from = max(0, n_res - keep_latest)

    est = est_before
    if eff_enabled and est > allowance:
        # Step 1 (Tier 3): Deduplicate strictly identical older file reads (NEVER touches latest batch!).
        if n_res > keep_latest:
            seen_keys: set[tuple[Any, ...]] = set()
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
                if ent.get("ok") is False and len(_json_compact(ent)) <= 240:
                    continue
                results_list[idx] = _fold_result_entry(ent, reason="older_result")
                folded_count += 1
                est = _compute_payload_est_tokens(system_text, work)
            if folded_count:
                work["results"] = results_list
                actions.append({"tier": 3, "action": "fold_older_results", "count": folded_count, "estAfter": est})

        # Step 3 (Tier 3): Bound long history entries preserving BOTH head AND tail structurally
        # (never blindly slicing off trailing constraints!), supporting both `text` and `content`.
        if est > allowance and isinstance(work.get("history"), list) and work["history"]:
            hist = work["history"]
            dropped_hist = 0
            trimmed_hist = 0
            # 3a. Bound older history messages (before last 2) to 200 chars keeping head+tail.
            for idx in range(0, max(0, len(hist) - 2)):
                if est <= allowance:
                    break
                msg = hist[idx]
                if not isinstance(msg, dict):
                    continue
                tk = _history_text_key(msg)
                if tk is None:
                    continue
                orig_val = msg[tk]
                if len(orig_val) > 200:
                    raw_ref = f"message:{msg['id']}" if msg.get("id") else None
                    bounded = preserve_history_turn_bounds(orig_val, 200, ref=raw_ref)
                    msg[tk] = bounded
                    msg["trimmed"] = True
                    msg["originalChars"] = len(orig_val)
                    msg["omittedChars"] = max(0, len(orig_val) - len(bounded))
                    if raw_ref:
                        msg["rawRef"] = raw_ref
                    trimmed_hist += 1
                    est = _compute_payload_est_tokens(system_text, work)
            # 3b. If still over allowance, bound recent 1-2 history messages to 400 chars keeping head+tail.
            for idx in range(max(0, len(hist) - 2), len(hist)):
                if est <= allowance:
                    break
                msg = hist[idx]
                if not isinstance(msg, dict):
                    continue
                tk = _history_text_key(msg)
                if tk is None:
                    continue
                orig_val = msg[tk]
                if len(orig_val) > 400:
                    raw_ref = f"message:{msg['id']}" if msg.get("id") else None
                    bounded = preserve_history_turn_bounds(orig_val, 400, ref=raw_ref)
                    msg[tk] = bounded
                    msg["trimmed"] = True
                    msg["originalChars"] = len(orig_val)
                    msg["omittedChars"] = max(0, len(orig_val) - len(bounded))
                    if raw_ref:
                        msg["rawRef"] = raw_ref
                    trimmed_hist += 1
                    est = _compute_payload_est_tokens(system_text, work)
            # 3c. Next drop oldest history entries one by one (keeping newest turns last).
            while est > allowance and len(hist) > 1:
                hist.pop(0)
                dropped_hist += 1
                est = _compute_payload_est_tokens(system_text, work)
            if est > allowance and len(hist) == 1:
                work.pop("history", None)
                dropped_hist += 1
                est = _compute_payload_est_tokens(system_text, work)
            if trimmed_hist or dropped_hist:
                actions.append({
                    "tier": 3,
                    "action": "compact_history",
                    "trimmedCount": trimmed_hist,
                    "droppedCount": dropped_hist,
                    "preserveTurnBounds": True,
                    "estAfter": est,
                })

        # Step 4 (Tier 3): Compact the session summary.
        if est > allowance and "memory" in work and work["memory"]:
            mem = work["memory"]
            if isinstance(mem, str) and len(mem) > 240:
                work["memory"] = preserve_history_turn_bounds(mem, 240, ref="memory")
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

        # Step 5 (Tier 3): Trim optional advice and files before evicting project memories.
        if est > allowance and "capabilityAdvice" in work:
            work.pop("capabilityAdvice", None)
            est = _compute_payload_est_tokens(system_text, work)
            actions.append({"tier": 3, "action": "drop_capability_advice", "estAfter": est})

        if est > allowance and isinstance(work.get("files"), list) and len(work["files"]) > 8:
            orig_len = len(work["files"])
            work["files"] = work["files"][:8]
            est = _compute_payload_est_tokens(system_text, work)
            actions.append({"tier": 3, "action": "trim_files_list", "droppedCount": orig_len - 8, "estAfter": est})

        fragment = work.get("memoryFragment")
        entries = fragment.get("entries") if isinstance(fragment, dict) else None
        if est > allowance and isinstance(entries, list) and entries:
            _compact_memory_fragment(fragment, est - allowance)
            est = _compute_payload_est_tokens(system_text, work)
            actions.append({"tier": 3, "action": "compact_memory_fragment",
                            "droppedCount": len(entries) - len(fragment["entries"]), "estAfter": est})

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
    if est > allowance:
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
        "windowTokens": eff_window,
        "windowSource": window_source,
        "outputReserve": eff_output_reserve,
        "imageTokens": int(image_tokens),
        "safetyTokens": eff_safety_tokens,
        "remainingTokens": eff_remaining,
        "remainingSource": remaining_source,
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
    s = (text or "").strip()
    if not s:
        return False
    # A standalone JSON object whose string content happens to mention ``` is not an unclosed fence.
    if s.startswith("{") and s.endswith("}"):
        try:
            json.loads(s)
            return False
        except json.JSONDecodeError:
            pass
    fences = re.findall(r"(?m)^[ \t]*```", s)
    if fences:
        return len(fences) % 2 == 1
    if s.startswith("```"):
        return len(re.findall(r"```", s)) % 2 == 1
    return False


def _describe_json_syntax_error(exc: json.JSONDecodeError) -> tuple[str, str]:
    """Map Python's static JSONDecodeError reason to a privacy-safe actionable Chinese hint."""
    msg = str(getattr(exc, "msg", "") or "").strip()
    low = msg.lower()
    if "escape" in low:
        return (
            "invalid_escape",
            "非法转义符（字符串代码里的反斜杠如 \\d、\\s、\\w、\\' 须双写为 \\\\d、\\\\s、\\\\'）",
        )
    if "control character" in low:
        return (
            "unescaped_control_char",
            "字符串内含未转义的换行或控制字符（换行须写为 \\n）",
        )
    if "extra data" in low:
        return (
            "extra_data",
            "JSON 对象结束后有多余内容或第二个对象（每次只能输出唯一一个 JSON 对象）",
        )
    if "expecting ',' delimiter" in low:
        return (
            "missing_comma_or_unescaped_quote",
            "缺少逗号或字符串内存在未转义的双引号 \"（代码内双引号须写为 \\\"）",
        )
    if "expecting ':' delimiter" in low:
        return (
            "missing_colon",
            "键名后缺少冒号或字符串引号未正确闭合",
        )
    if "expecting property name" in low:
        return (
            "invalid_property_or_trailing_comma",
            "属性名须使用双引号，且末尾不能有多余逗号",
        )
    if "unterminated string" in low:
        return (
            "unterminated_string",
            "字符串未闭合或输出被截断",
        )
    return ("syntax_error", msg[:80] if msg else "语法结构不合法")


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
        syntax_reason: str = "",
        message: str = "",
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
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
        if syntax_reason:
            out["syntaxReason"] = syntax_reason
        return out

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
        candidate = extract_single_json_decision(stripped)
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
            reason_code, reason_hint = _describe_json_syntax_error(exc)
            return _result(
                ok=False,
                error_kind="json_syntax_error",
                error_code="JSON_SYNTAX_ERROR",
                syntax_reason=reason_code,
                message=(
                    f"模型输出 JSON 语法错误（第 {exc.lineno} 行第 {exc.colno} 列，"
                    f"原因：{reason_hint}），未执行任何操作。"
                ),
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
