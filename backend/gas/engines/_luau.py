"""Luau literals and single-name lookups in generated Studio scripts."""

from typing import Any


def escape_luau_literal(val: Any) -> str:
    """Safely quote a Python string as a valid Luau double-quoted string literal."""
    s = "" if val is None else str(val)
    out: list[str] = ['"']
    for ch in s:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 32 or code == 127:
            out.append(f"\\{code:03d}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def validate_path_segment(name: str) -> str:
    """Require a single, nonempty Studio name before quoting it as data."""
    if (not isinstance(name, str) or not name.strip() or name.strip() in (".", "..")
            or any(ch in "/\\" or ord(ch) < 32 or ord(ch) == 127 for ch in name)):
        raise ValueError("Expected one Studio path segment")
    return name
