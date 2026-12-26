"""Static JS/ESM lexer, import/export analyzer, TS/JSX detector, and portability blocker scanner.

Pure Python static analysis only: NEVER executes or imports user code in the host process.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

JS_EXTS: frozenset[str] = frozenset({".js", ".mjs", ".cjs"})
TS_EXTS: frozenset[str] = frozenset({".ts", ".tsx", ".mts", ".cts", ".jsx"})
SCAN_EXTS: frozenset[str] = JS_EXTS | TS_EXTS
ASSET_EXTS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".svg",
        ".bmp",
        ".json",
        ".mp3",
        ".wav",
        ".ogg",
        ".m4a",
        ".aac",
        ".wasm",
        ".bin",
        ".atlas",
        ".fnt",
        ".ttf",
        ".otf",
        ".woff",
        ".woff2",
        ".xml",
        ".plist",
        ".csv",
        ".glb",
        ".gltf",
    }
)
SKIP_DIRS: frozenset[str] = frozenset({"node_modules", "dist", "build", ".git", ".gamecraft", "exports"})

# Managed GameCraft platform adapter files that are swapped per target on export.
MANAGED_PLATFORM_PORT_FILES: frozenset[str] = frozenset(
    {
        "src/ports/browserPort.js",
        "src/ports/browserEntry.js",
        "src/ports/portablePort.d.ts",
        "src/ports/wxPort.js",
        "src/ports/ttPort.js",
    }
)

# Files never permitted in mini-game exports even if somehow referenced.
_FORBIDDEN_NAME_PARTS: tuple[str, ...] = (".env", "secret", "credential", "private_key", "id_rsa")
_FORBIDDEN_EXTS: frozenset[str] = frozenset(
    {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".log", ".sqlite", ".sqlite3", ".db", ".bak", ".tmp"}
)
_FORBIDDEN_DIRS: frozenset[str] = frozenset({".git", ".gamecraft", "exports", "node_modules"})

_REGEX_PREV_KEYWORDS: frozenset[str] = frozenset(
    {
        "return",
        "throw",
        "case",
        "delete",
        "void",
        "typeof",
        "yield",
        "await",
        "in",
        "instanceof",
        "new",
        "of",
        "else",
        "do",
    }
)
_REGEX_PREV_PUNCT: frozenset[str] = frozenset(
    {"(", "[", "{", ",", ";", ":", "?", "=", "==", "===", "!=", "!==", "+=", "-=", "*=", "/=", "%=", "&&", "||", "??", "!", "~", "+", "-", "*", "%", "<", ">", "<=", ">=", "&", "|", "^", "=>", "..."}
)
_VALUE_KEYWORDS: frozenset[str] = frozenset({"true", "false", "null", "undefined", "this", "super", "NaN", "Infinity"})


@dataclass(frozen=True)
class Token:
    kind: str  # "ident" | "string" | "template_full" | "template_head" | "template_mid" | "template_tail" | "number" | "regex" | "punct"
    value: str
    line: int
    start: int
    end: int
    raw: str = ""


def _decode_js_string(raw_inner: str) -> str:
    """Decode common JS escape sequences inside a string literal without eval."""
    out: list[str] = []
    i = 0
    n = len(raw_inner)
    while i < n:
        ch = raw_inner[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw_inner[i + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == "r":
                out.append("\r")
            elif nxt == "t":
                out.append("\t")
            elif nxt in ("\\", "'", '"', "`", "/"):
                out.append(nxt)
            elif nxt == "\n":
                pass
            elif nxt == "\r":
                if i + 2 < n and raw_inner[i + 2] == "\n":
                    i += 1
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _can_start_regex(prev: Token | None) -> bool:
    if prev is None:
        return True
    if prev.kind == "punct":
        return prev.value in _REGEX_PREV_PUNCT
    if prev.kind == "ident":
        return prev.value in _REGEX_PREV_KEYWORDS
    return False


_MULTI_PUNCT = ("===", "!==", ">>>", "...", "??=", "&&=", "||=", "==", "!=", "<=", ">=", "=>", "&&", "||", "??", "+=", "-=", "*=", "/=", "%=", "**", "++", "--", "<<", ">>", "?.")


def tokenize_js(source: str) -> list[Token]:
    """Tokenize JS/ESM source, discarding whitespace and comments while preserving line numbers."""
    tokens: list[Token] = []
    i = 0
    n = len(source)
    line = 1
    # Stack of brace depths for template literal `${ ... }` expressions
    template_brace_stack: list[int] = []

    def advance_lines(chunk: str) -> None:
        nonlocal line
        line += chunk.count("\n")

    def read_template_tail(start_pos: int, start_line: int, is_head: bool) -> int:
        nonlocal line
        j = start_pos
        while j < n:
            ch = source[j]
            if ch == "\\":
                if j + 1 < n:
                    if source[j + 1] == "\n":
                        line += 1
                    elif source[j + 1] == "\r" and j + 2 < n and source[j + 2] == "\n":
                        line += 1
                        j += 1
                    j += 2
                    continue
                j += 1
                continue
            if ch == "\n":
                line += 1
                j += 1
                continue
            if ch == "`":
                inner = source[start_pos:j]
                kind = "template_full" if is_head else "template_tail"
                tokens.append(Token(kind=kind, value=_decode_js_string(inner), line=start_line, start=start_pos, end=j + 1, raw=inner))
                return j + 1
            if ch == "$" and j + 1 < n and source[j + 1] == "{":
                inner = source[start_pos:j]
                kind = "template_head" if is_head else "template_mid"
                tokens.append(Token(kind=kind, value=_decode_js_string(inner), line=start_line, start=start_pos, end=j + 2, raw=inner))
                template_brace_stack.append(0)
                return j + 2
            j += 1
        # Unterminated template literal
        inner = source[start_pos:n]
        tokens.append(Token(kind="template_full" if is_head else "template_tail", value=inner, line=start_line, start=start_pos, end=n, raw=inner))
        return n

    while i < n:
        ch = source[i]

        # Whitespace
        if ch in " \t\r\n\f\v\ufeff":
            if ch == "\n":
                line += 1
            i += 1
            continue

        # Comments
        if ch == "/" and i + 1 < n:
            nxt = source[i + 1]
            if nxt == "/":
                end = source.find("\n", i + 2)
                if end == -1:
                    break
                i = end
                continue
            if nxt == "*":
                end = source.find("*/", i + 2)
                if end == -1:
                    advance_lines(source[i:])
                    break
                advance_lines(source[i : end + 2])
                i = end + 2
                continue

        # String literal
        if ch in ("'", '"'):
            quote = ch
            start_pos = i
            start_line = line
            j = i + 1
            while j < n:
                c = source[j]
                if c == "\\":
                    if j + 1 < n and source[j + 1] == "\n":
                        line += 1
                    j += 2
                    continue
                if c == "\n":
                    line += 1
                if c == quote:
                    inner = source[start_pos + 1 : j]
                    tokens.append(Token(kind="string", value=_decode_js_string(inner), line=start_line, start=start_pos, end=j + 1, raw=source[start_pos : j + 1]))
                    i = j + 1
                    break
                j += 1
            else:
                inner = source[start_pos + 1 : n]
                tokens.append(Token(kind="string", value=_decode_js_string(inner), line=start_line, start=start_pos, end=n, raw=source[start_pos:n]))
                i = n
            continue

        # Template literal start
        if ch == "`":
            i = read_template_tail(i + 1, line, is_head=True)
            continue

        # Template expression brace tracking
        if ch == "{" and template_brace_stack:
            template_brace_stack[-1] += 1
            tokens.append(Token(kind="punct", value="{", line=line, start=i, end=i + 1, raw="{"))
            i += 1
            continue
        if ch == "}" and template_brace_stack:
            if template_brace_stack[-1] == 0:
                template_brace_stack.pop()
                i = read_template_tail(i + 1, line, is_head=False)
                continue
            template_brace_stack[-1] -= 1
            tokens.append(Token(kind="punct", value="}", line=line, start=i, end=i + 1, raw="}"))
            i += 1
            continue

        # Regex literal vs division operator
        if ch == "/" and _can_start_regex(tokens[-1] if tokens else None):
            start_pos = i
            start_line = line
            j = i + 1
            in_class = False
            while j < n:
                c = source[j]
                if c == "\\":
                    j += 2
                    continue
                if c == "\n":
                    break
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    k = j + 1
                    while k < n and source[k].isalpha():
                        k += 1
                    tokens.append(Token(kind="regex", value=source[start_pos:k], line=start_line, start=start_pos, end=k, raw=source[start_pos:k]))
                    i = k
                    break
                j += 1
            else:
                tokens.append(Token(kind="punct", value="/", line=line, start=i, end=i + 1, raw="/"))
                i += 1
            continue

        # Identifier (including Unicode letters / $ / _)
        if ch.isalpha() or ch in ("_", "$"):
            start_pos = i
            j = i + 1
            while j < n and (source[j].isalnum() or source[j] in ("_", "$")):
                j += 1
            val = source[start_pos:j]
            tokens.append(Token(kind="ident", value=val, line=line, start=start_pos, end=j, raw=val))
            i = j
            continue

        # Number literal
        if ch.isdigit():
            start_pos = i
            j = i + 1
            while j < n and (source[j].isalnum() or source[j] in (".", "_")):
                j += 1
            val = source[start_pos:j]
            tokens.append(Token(kind="number", value=val, line=line, start=start_pos, end=j, raw=val))
            i = j
            continue

        # Multi-char punctuation
        matched_punct = ""
        for mp in _MULTI_PUNCT:
            if source.startswith(mp, i):
                matched_punct = mp
                break
        if matched_punct:
            tokens.append(Token(kind="punct", value=matched_punct, line=line, start=i, end=i + len(matched_punct), raw=matched_punct))
            i += len(matched_punct)
            continue

        tokens.append(Token(kind="punct", value=ch, line=line, start=i, end=i + 1, raw=ch))
        i += 1

    return tokens


@dataclass
class ImportEdge:
    spec: str
    line: int
    kind: str  # "static" | "reexport" | "dynamic" | "require"
    bindings: dict[str, str] = field(default_factory=dict)  # local_or_exported -> imported_name ("*" for namespace)


@dataclass
class ExportBinding:
    name: str
    kind: str  # "function" | "non_function" | "class" | "unknown" | "alias" | "reexport"
    line: int
    local_ref: str = ""
    from_spec: str = ""
    imported_name: str = ""
    reason: str = ""


@dataclass
class ModuleInfo:
    path: Path
    rel_path: str
    tokens: list[Token]
    lines: list[str]
    imports: list[ImportEdge] = field(default_factory=list)
    exports: dict[str, ExportBinding] = field(default_factory=dict)
    export_stars: list[tuple[str, int]] = field(default_factory=list)
    default_export: ExportBinding | None = None
    local_bindings: dict[str, tuple[str, str, int]] = field(default_factory=dict)  # name -> (kind, ref_or_reason, line)
    dynamic_imports: list[dict[str, Any]] = field(default_factory=list)
    asset_refs: list[dict[str, Any]] = field(default_factory=list)
    ts_issues: list[dict[str, Any]] = field(default_factory=list)


def _match_delim(tokens: list[Token], idx: int, open_ch: str, close_ch: str) -> int:
    """Return index of matching close_ch, or -1 if unmatched."""
    if idx >= len(tokens) or tokens[idx].kind != "punct" or tokens[idx].value != open_ch:
        return -1
    depth = 0
    for j in range(idx, len(tokens)):
        if tokens[j].kind == "punct":
            if tokens[j].value == open_ch:
                depth += 1
            elif tokens[j].value == close_ch:
                depth -= 1
                if depth == 0:
                    return j
    return -1


def _is_top_level_stmt_start(tokens: list[Token], idx: int) -> bool:
    if idx == 0:
        return True
    prev = tokens[idx - 1]
    return prev.kind == "punct" and prev.value in (";", "}", "{")


def _classify_expr(tokens: list[Token], start: int) -> tuple[str, str]:
    """Classify the JS initializer expression starting at `start`.

    Returns (kind, ref_or_reason) where kind is one of:
      "function", "class", "non_function", "alias", "unknown".
    """
    n = len(tokens)
    i = start
    if i >= n:
        return ("unknown", "empty_initializer")

    tok = tokens[i]

    # Leading async keyword
    if tok.kind == "ident" and tok.value == "async":
        if i + 1 < n:
            nxt = tokens[i + 1]
            if nxt.kind == "ident" and nxt.value == "function":
                return ("function", "async_function")
            if nxt.kind == "punct" and nxt.value == "(":
                close_p = _match_delim(tokens, i + 1, "(", ")")
                if close_p != -1 and close_p + 1 < n and tokens[close_p + 1].kind == "punct" and tokens[close_p + 1].value == "=>":
                    return ("function", "async_arrow")
            if nxt.kind == "ident" and i + 2 < n and tokens[i + 2].kind == "punct" and tokens[i + 2].value == "=>":
                return ("function", "async_arrow")

    # function expression
    if tok.kind == "ident" and tok.value == "function":
        return ("function", "function_expr")

    # class expression
    if tok.kind == "ident" and tok.value == "class":
        return ("class", "class_expr")

    # parenthesized arrow function or parenthesized expr
    if tok.kind == "punct" and tok.value == "(":
        close_p = _match_delim(tokens, i, "(", ")")
        if close_p != -1 and close_p + 1 < n and tokens[close_p + 1].kind == "punct" and tokens[close_p + 1].value == "=>":
            return ("function", "arrow_function")
        if close_p != -1 and close_p == i + 2:
            return _classify_expr(tokens, i + 1)
        return ("unknown", "paren_expr")

    # single-arg arrow function: x => ...
    if tok.kind == "ident" and i + 1 < n and tokens[i + 1].kind == "punct" and tokens[i + 1].value == "=>":
        return ("function", "arrow_function")

    # Definite non-function literals
    if tok.kind in ("number", "string", "regex", "template_full", "template_head"):
        return ("non_function", f"literal_{tok.kind}")
    if tok.kind == "ident" and tok.value in _VALUE_KEYWORDS:
        return ("non_function", f"literal_{tok.value}")
    if tok.kind == "punct" and tok.value in ("{", "["):
        return ("non_function", "object_or_array_literal")
    if tok.kind == "punct" and tok.value in ("+", "-", "!", "~"):
        return ("non_function", "unary_literal")
    if tok.kind == "ident" and tok.value == "new":
        return ("non_function", "new_instance")

    # Identifier reference: could be alias (if standalone) or call/member (unknown)
    if tok.kind == "ident":
        nxt = tokens[i + 1] if i + 1 < n else None
        if nxt is None or (nxt.kind == "punct" and nxt.value in (";", ",")):
            return ("alias", tok.value)
        if nxt.kind == "punct" and nxt.value == "(":
            return ("unknown", f"call_expr:{tok.value}")
        if nxt.kind == "punct" and nxt.value == ".":
            return ("unknown", f"member_expr:{tok.value}")
        if nxt.kind == "punct" and nxt.value in ("+", "-", "*", "/", "%", "&&", "||", "??", "?", "==", "===", "!=", "!=="):
            return ("non_function", "binary_or_conditional_expr")
        return ("unknown", f"expr:{tok.value}")

    return ("unknown", f"token:{tok.value}")


def _parse_export_clause(tokens: list[Token], open_brace: int) -> tuple[list[tuple[str, str, int]], int]:
    """Parse `{ a, b as c }` starting at `{`. Returns ([(local, exported, line)], close_brace_idx)."""
    close = _match_delim(tokens, open_brace, "{", "}")
    if close == -1:
        return ([], len(tokens) - 1)
    items: list[tuple[str, str, int]] = []
    i = open_brace + 1
    while i < close:
        if tokens[i].kind == "punct" and tokens[i].value == ",":
            i += 1
            continue
        if tokens[i].kind == "ident":
            # skip inline `type` modifier in `export { type Foo }`
            if tokens[i].value == "type" and i + 1 < close and tokens[i + 1].kind == "ident" and tokens[i + 1].value != "as":
                i += 1
                continue
            local_name = tokens[i].value
            line_no = tokens[i].line
            exported_name = local_name
            i += 1
            if i + 1 < close and tokens[i].kind == "ident" and tokens[i].value == "as" and tokens[i + 1].kind == "ident":
                exported_name = tokens[i + 1].value
                i += 2
            items.append((local_name, exported_name, line_no))
        else:
            i += 1
    return (items, close)


def _detect_ts_syntax(tokens: list[Token], rel_path: str) -> list[dict[str, Any]]:
    """Detect obvious uncompiled TypeScript syntax inside a .js/.mjs file."""
    issues: list[dict[str, Any]] = []
    n = len(tokens)
    brace_depth = 0

    for i, tok in enumerate(tokens):
        if tok.kind == "punct":
            if tok.value == "{":
                brace_depth += 1
            elif tok.value == "}":
                brace_depth = max(0, brace_depth - 1)
            continue

        if tok.kind != "ident":
            continue

        if brace_depth == 0 and _is_top_level_stmt_start(tokens, i):
            # interface Foo {
            if tok.value == "interface" and i + 2 < n and tokens[i + 1].kind == "ident":
                if tokens[i + 2].kind == "punct" and tokens[i + 2].value in ("{", "<"):
                    issues.append({"rule": "uncompiled_ts_syntax", "file": rel_path, "path": rel_path, "line": tok.line, "reason": "UNCOMPILED_TS", "message": "TypeScript `interface` declaration in JS module."})
            # type Foo = ...
            elif tok.value == "type" and i + 2 < n and tokens[i + 1].kind == "ident":
                if tokens[i + 2].kind == "punct" and tokens[i + 2].value in ("=", "<"):
                    issues.append({"rule": "uncompiled_ts_syntax", "file": rel_path, "path": rel_path, "line": tok.line, "reason": "UNCOMPILED_TS", "message": "TypeScript `type` alias in JS module."})
            # enum Foo {
            elif tok.value == "enum" and i + 2 < n and tokens[i + 1].kind == "ident" and tokens[i + 2].kind == "punct" and tokens[i + 2].value == "{":
                issues.append({"rule": "uncompiled_ts_syntax", "file": rel_path, "path": rel_path, "line": tok.line, "reason": "UNCOMPILED_TS", "message": "TypeScript `enum` declaration in JS module."})
            # import type ... / export type ...
            elif tok.value in ("import", "export") and i + 1 < n and tokens[i + 1].kind == "ident" and tokens[i + 1].value == "type":
                if i + 2 < n and (tokens[i + 2].kind == "ident" or (tokens[i + 2].kind == "punct" and tokens[i + 2].value == "{")):
                    issues.append({"rule": "uncompiled_ts_syntax", "file": rel_path, "path": rel_path, "line": tok.line, "reason": "UNCOMPILED_TS", "message": f"TypeScript `{tok.value} type` syntax in JS module."})

        # `export interface Foo {` / `export type Foo =` / `export enum Foo {`
        if tok.value == "export" and i + 3 < n and tokens[i + 1].kind == "ident" and tokens[i + 1].value in ("interface", "type", "enum"):
            kw = tokens[i + 1].value
            if tokens[i + 2].kind == "ident" and tokens[i + 3].kind == "punct":
                if (kw == "interface" and tokens[i + 3].value in ("{", "<")) or (kw == "type" and tokens[i + 3].value in ("=", "<")) or (kw == "enum" and tokens[i + 3].value == "{"):
                    issues.append({"rule": "uncompiled_ts_syntax", "file": rel_path, "path": rel_path, "line": tok.line, "reason": "UNCOMPILED_TS", "message": f"TypeScript `export {kw}` syntax in JS module."})

        # Function return type annotation: `function foo(...) : Type {`
        if tok.value == "function":
            j = i + 1
            if j < n and tokens[j].kind == "punct" and tokens[j].value == "*":
                j += 1
            if j < n and tokens[j].kind == "ident":
                j += 1
            if j < n and tokens[j].kind == "punct" and tokens[j].value == "(":
                close_p = _match_delim(tokens, j, "(", ")")
                if close_p != -1:
                    # Check parameter type annotations (ident followed by `:`, ignoring default ternary `? :`)
                    k = j + 1
                    param_depth = 0
                    ternary_depth = 0
                    while k < close_p:
                        if tokens[k].kind == "punct" and tokens[k].value in ("(", "[", "{"):
                            param_depth += 1
                        elif tokens[k].kind == "punct" and tokens[k].value in (")", "]", "}"):
                            param_depth = max(0, param_depth - 1)
                        elif param_depth == 0 and tokens[k].kind == "punct" and tokens[k].value == ",":
                            ternary_depth = 0
                        elif param_depth == 0 and tokens[k].kind == "punct" and tokens[k].value == "?":
                            ternary_depth += 1
                        elif param_depth == 0 and tokens[k].kind == "punct" and tokens[k].value == ":":
                            if ternary_depth > 0:
                                ternary_depth -= 1
                            elif k > j + 1 and tokens[k - 1].kind == "ident":
                                issues.append({"rule": "uncompiled_ts_syntax", "file": rel_path, "path": rel_path, "line": tokens[k].line, "reason": "UNCOMPILED_TS", "message": "TypeScript parameter type annotation in JS module."})
                                break
                        k += 1
                    if close_p + 1 < n and tokens[close_p + 1].kind == "punct" and tokens[close_p + 1].value == ":":
                        issues.append({"rule": "uncompiled_ts_syntax", "file": rel_path, "path": rel_path, "line": tokens[close_p + 1].line, "reason": "UNCOMPILED_TS", "message": "TypeScript return type annotation in JS module."})

        # `as const` / `satisfies Type`
        if tok.value == "as" and i + 1 < n and tokens[i + 1].kind == "ident" and tokens[i + 1].value == "const":
            issues.append({"rule": "uncompiled_ts_syntax", "file": rel_path, "path": rel_path, "line": tok.line, "reason": "UNCOMPILED_TS", "message": "TypeScript `as const` assertion in JS module."})

    return issues


def _looks_like_local_asset(spec: str) -> bool:
    clean = spec.split("?", 1)[0].split("#", 1)[0].strip()
    if not clean or clean.startswith(("http://", "https://", "data:", "blob:")):
        return False
    if not (clean.startswith("./") or clean.startswith("../")):
        return False
    ext = Path(clean).suffix.lower()
    return ext in ASSET_EXTS


def analyze_module(path: Path, rel_path: str) -> ModuleInfo:
    """Parse a single JS/ESM module into structured imports, exports, local bindings, dynamic imports, asset refs, and TS issues."""
    text = path.read_text(encoding="utf-8", errors="replace")
    tokens = tokenize_js(text)
    info = ModuleInfo(path=path, rel_path=rel_path, tokens=tokens, lines=text.splitlines())

    if path.suffix.lower() in TS_EXTS and not rel_path.endswith(".d.ts"):
        info.ts_issues.append(
            {
                "rule": "uncompiled_ts_file",
                "file": rel_path,
                "path": rel_path,
                "line": 1,
                "reason": "UNCOMPILED_TS",
                "message": f"Uncompiled TypeScript/JSX file `{rel_path}` cannot run directly in Mini-Game runtime.",
            }
        )
        return info

    info.ts_issues = _detect_ts_syntax(tokens, rel_path)

    n = len(tokens)
    brace_depth = 0
    i = 0

    while i < n:
        tok = tokens[i]
        if tok.kind == "punct":
            if tok.value == "{":
                brace_depth += 1
            elif tok.value == "}":
                brace_depth = max(0, brace_depth - 1)
            i += 1
            continue

        # Track dynamic import(...) and require(...) anywhere in code
        if tok.kind == "ident" and tok.value in ("import", "require"):
            prev = tokens[i - 1] if i > 0 else None
            is_member = prev is not None and prev.kind == "punct" and prev.value in (".", "?.")
            if not is_member and i + 1 < n and tokens[i + 1].kind == "punct" and tokens[i + 1].value == "(":
                close_p = _match_delim(tokens, i + 1, "(", ")")
                if close_p != -1:
                    arg_tokens = tokens[i + 2 : close_p]
                    if len(arg_tokens) == 1 and arg_tokens[0].kind in ("string", "template_full"):
                        spec = arg_tokens[0].value
                        info.imports.append(ImportEdge(spec=spec, line=tok.line, kind="dynamic" if tok.value == "import" else "require"))
                    elif arg_tokens:
                        expr_preview = " ".join(t.raw or t.value for t in arg_tokens)[:80]
                        info.dynamic_imports.append(
                            {
                                "rule": "dynamic_import" if tok.value == "import" else "dynamic_require",
                                "file": rel_path,
                                "path": rel_path,
                                "line": tok.line,
                                "reason": "DYNAMIC_IMPORT",
                                "expr": expr_preview,
                                "message": f"Non-static {tok.value}({expr_preview}) cannot be resolved statically for Mini-Game packaging.",
                            }
                        )
                    i = close_p + 1
                    continue

        # Track explicit local asset references:
        # 1) fetch("./assets/x.json") / loadImage("./...") / loadAudio("./...") / loadJson("./...") / new URL("./...", import.meta.url)
        if tok.kind == "ident" and tok.value in ("fetch", "loadImage", "loadAudio", "loadJson", "loadAsset", "URL"):
            prev = tokens[i - 1] if i > 0 else None
            is_member = prev is not None and prev.kind == "punct" and prev.value in (".", "?.")
            if (not is_member or tok.value == "fetch") and i + 1 < n and tokens[i + 1].kind == "punct" and tokens[i + 1].value == "(":
                close_p = _match_delim(tokens, i + 1, "(", ")")
                if close_p != -1 and i + 2 < close_p:
                    first_arg = tokens[i + 2]
                    if first_arg.kind in ("string", "template_full"):
                        spec = first_arg.value
                        if _looks_like_local_asset(spec) or (tok.value == "fetch" and spec.startswith(("./", "../"))):
                            info.asset_refs.append({"spec": spec, "line": first_arg.line, "via": tok.value})

        # 2) `.src = "./assets/foo.png"` / `.audioSrc = "./..."`
        if tok.kind == "ident" and tok.value == "src" and i > 0 and tokens[i - 1].kind == "punct" and tokens[i - 1].value == ".":
            if i + 2 < n and tokens[i + 1].kind == "punct" and tokens[i + 1].value == "=" and tokens[i + 2].kind in ("string", "template_full"):
                spec = tokens[i + 2].value
                if _looks_like_local_asset(spec):
                    info.asset_refs.append({"spec": spec, "line": tokens[i + 2].line, "via": "assign_src"})

        # Top-level declarations, imports, exports
        if brace_depth == 0 and _is_top_level_stmt_start(tokens, i):
            # Static import declaration
            if tok.kind == "ident" and tok.value == "import":
                # Skip `import.meta` and `import(...)` (handled above)
                if i + 1 < n and tokens[i + 1].kind == "punct" and tokens[i + 1].value in (".", "("):
                    i += 1
                    continue
                if i + 1 < n and tokens[i + 1].kind == "string":
                    info.imports.append(ImportEdge(spec=tokens[i + 1].value, line=tok.line, kind="static"))
                    i += 2
                    continue
                j = i + 1
                bindings: dict[str, str] = {}
                while j < n:
                    if tokens[j].kind == "ident" and tokens[j].value == "from":
                        break
                    if tokens[j].kind == "punct" and tokens[j].value == "{":
                        items, close = _parse_export_clause(tokens, j)
                        for imported_name, local_name, _ in items:
                            bindings[local_name] = imported_name
                            info.local_bindings[local_name] = ("import", imported_name, tok.line)
                        j = close + 1
                        continue
                    if tokens[j].kind == "punct" and tokens[j].value == "*" and j + 2 < n and tokens[j + 1].kind == "ident" and tokens[j + 1].value == "as" and tokens[j + 2].kind == "ident":
                        ns_name = tokens[j + 2].value
                        bindings[ns_name] = "*"
                        info.local_bindings[ns_name] = ("non_function", "namespace_import", tok.line)
                        j += 3
                        continue
                    if tokens[j].kind == "ident" and tokens[j].value not in ("type", "as"):
                        bindings[tokens[j].value] = "default"
                        info.local_bindings[tokens[j].value] = ("import", "default", tok.line)
                    j += 1
                if j + 1 < n and tokens[j].kind == "ident" and tokens[j].value == "from" and tokens[j + 1].kind == "string":
                    spec = tokens[j + 1].value
                    info.imports.append(ImportEdge(spec=spec, line=tok.line, kind="static", bindings=bindings))
                    i = j + 2
                    continue

            # Local top-level function declaration: [async] function [*] name(...)
            if tok.kind == "ident" and (
                tok.value == "function"
                or (tok.value == "async" and i + 1 < n and tokens[i + 1].kind == "ident" and tokens[i + 1].value == "function")
            ):
                j = i + (2 if tok.value == "async" else 1)
                if j < n and tokens[j].kind == "punct" and tokens[j].value == "*":
                    j += 1
                if j < n and tokens[j].kind == "ident":
                    info.local_bindings[tokens[j].value] = ("function", "function_decl", tok.line)
                i += 1
                continue

            # Local top-level class declaration
            if tok.kind == "ident" and tok.value == "class" and i + 1 < n and tokens[i + 1].kind == "ident":
                info.local_bindings[tokens[i + 1].value] = ("class", "class_decl", tok.line)
                i += 1
                continue

            # Local top-level const/let/var declaration
            if tok.kind == "ident" and tok.value in ("const", "let", "var") and i + 1 < n and tokens[i + 1].kind == "ident":
                var_name = tokens[i + 1].value
                if i + 2 < n and tokens[i + 2].kind == "punct" and tokens[i + 2].value == "=":
                    kind, ref_or_reason = _classify_expr(tokens, i + 3)
                    info.local_bindings[var_name] = (kind, ref_or_reason, tok.line)
                else:
                    info.local_bindings[var_name] = ("non_function", "uninitialized_var", tok.line)
                i += 1
                continue

            # Export statements
            if tok.kind == "ident" and tok.value == "export":
                j = i + 1
                if j >= n:
                    break
                nxt = tokens[j]

                # export default ...
                if nxt.kind == "ident" and nxt.value == "default":
                    k, ref_or_reason = _classify_expr(tokens, j + 1)
                    info.default_export = ExportBinding(
                        name="default",
                        kind=k,
                        line=tok.line,
                        local_ref=ref_or_reason if k == "alias" else "",
                        reason=ref_or_reason if k != "alias" else "",
                    )
                    i = j + 1
                    continue

                # export * from "./x.js"  /  export * as ns from "./x.js"
                if nxt.kind == "punct" and nxt.value == "*":
                    k = j + 1
                    ns_name = ""
                    if k + 1 < n and tokens[k].kind == "ident" and tokens[k].value == "as" and tokens[k + 1].kind == "ident":
                        ns_name = tokens[k + 1].value
                        k += 2
                    if k + 1 < n and tokens[k].kind == "ident" and tokens[k].value == "from" and tokens[k + 1].kind == "string":
                        spec = tokens[k + 1].value
                        info.imports.append(ImportEdge(spec=spec, line=tok.line, kind="reexport"))
                        if ns_name:
                            info.exports[ns_name] = ExportBinding(name=ns_name, kind="non_function", line=tok.line, from_spec=spec, reason="namespace_reexport")
                        else:
                            info.export_stars.append((spec, tok.line))
                        i = k + 2
                        continue

                # export { a, b as c } [from "./x.js"]
                if nxt.kind == "punct" and nxt.value == "{":
                    items, close = _parse_export_clause(tokens, j)
                    from_spec = ""
                    after = close + 1
                    if after + 1 < n and tokens[after].kind == "ident" and tokens[after].value == "from" and tokens[after + 1].kind == "string":
                        from_spec = tokens[after + 1].value
                        info.imports.append(ImportEdge(spec=from_spec, line=tok.line, kind="reexport"))
                        after += 2
                    for local_name, exported_name, line_no in items:
                        if from_spec:
                            info.exports[exported_name] = ExportBinding(
                                name=exported_name,
                                kind="reexport",
                                line=line_no,
                                from_spec=from_spec,
                                imported_name=local_name,
                            )
                        else:
                            info.exports[exported_name] = ExportBinding(
                                name=exported_name,
                                kind="alias",
                                line=line_no,
                                local_ref=local_name,
                            )
                    i = after
                    continue

                # export [async] function [*] name(...)
                if nxt.kind == "ident" and (
                    nxt.value == "function"
                    or (nxt.value == "async" and j + 1 < n and tokens[j + 1].kind == "ident" and tokens[j + 1].value == "function")
                ):
                    k = j + (2 if nxt.value == "async" else 1)
                    if k < n and tokens[k].kind == "punct" and tokens[k].value == "*":
                        k += 1
                    if k < n and tokens[k].kind == "ident":
                        fn_name = tokens[k].value
                        info.local_bindings[fn_name] = ("function", "export_function", tok.line)
                        info.exports[fn_name] = ExportBinding(name=fn_name, kind="function", line=tok.line, reason="export_function")
                    i = k + 1
                    continue

                # export class Name
                if nxt.kind == "ident" and nxt.value == "class" and j + 1 < n and tokens[j + 1].kind == "ident":
                    cls_name = tokens[j + 1].value
                    info.local_bindings[cls_name] = ("class", "export_class", tok.line)
                    info.exports[cls_name] = ExportBinding(name=cls_name, kind="class", line=tok.line, reason="export_class")
                    i = j + 2
                    continue

                # export const/let/var name = ...
                if nxt.kind == "ident" and nxt.value in ("const", "let", "var") and j + 1 < n and tokens[j + 1].kind == "ident":
                    var_name = tokens[j + 1].value
                    if j + 2 < n and tokens[j + 2].kind == "punct" and tokens[j + 2].value == "=":
                        kind, ref_or_reason = _classify_expr(tokens, j + 3)
                    else:
                        kind, ref_or_reason = ("non_function", "uninitialized_export")
                    info.local_bindings[var_name] = (kind, ref_or_reason, tok.line)
                    info.exports[var_name] = ExportBinding(
                        name=var_name,
                        kind=kind,
                        line=tok.line,
                        local_ref=ref_or_reason if kind == "alias" else "",
                        reason=ref_or_reason if kind != "alias" else "",
                    )
                    i = j + 2
                    continue

        i += 1

    return info


def resolve_local_specifier(from_file: Path, spec: str, root: Path) -> tuple[Path | None, str, bool]:
    """Resolve a relative module specifier against `root`.

    Returns (resolved_path_or_none, normalized_rel_or_spec, escaped_root).
    """
    clean = spec.split("?", 1)[0].split("#", 1)[0].strip()
    if not clean:
        return (None, spec, False)
    cand = (from_file.parent / clean).resolve()
    try:
        cand.relative_to(root)
    except ValueError:
        return (None, spec, True)

    if cand.is_file():
        return (cand, cand.relative_to(root).as_posix(), False)

    if cand.suffix == "":
        for ext in (".js", ".mjs", ".cjs", ".json", ".ts", ".tsx", ".jsx"):
            alt = cand.with_suffix(ext)
            if alt.is_file():
                try:
                    rel = alt.resolve().relative_to(root).as_posix()
                except ValueError:
                    return (None, spec, True)
                return (alt.resolve(), rel, False)
        for idx_name in ("index.js", "index.mjs", "index.cjs", "index.ts"):
            alt = cand / idx_name
            if alt.is_file():
                try:
                    rel = alt.resolve().relative_to(root).as_posix()
                except ValueError:
                    return (None, spec, True)
                return (alt.resolve(), rel, False)

    rel = cand.relative_to(root).as_posix()
    return (None, rel, False)


def resolve_export_kind(
    entry_mod: ModuleInfo,
    export_name: str,
    root: Path,
    modules_cache: dict[Path, ModuleInfo],
    *,
    _visited: set[tuple[Path, str]] | None = None,
) -> tuple[bool, str, str, int]:
    """Resolve whether `entry_mod` exports `export_name` as a callable function.

    Returns (found, kind, reason, line).
    """
    visited = _visited if _visited is not None else set()
    key = (entry_mod.path, export_name)
    if key in visited:
        return (False, "unknown", "cyclic_export_reference", 1)
    visited.add(key)

    def load(p: Path) -> ModuleInfo | None:
        if p in modules_cache:
            return modules_cache[p]
        if not p.is_file():
            return None
        try:
            rel = p.relative_to(root).as_posix()
        except ValueError:
            return None
        mod = analyze_module(p, rel)
        modules_cache[p] = mod
        return mod

    def resolve_local_binding(mod: ModuleInfo, local_name: str, depth: int = 0) -> tuple[str, str, int]:
        if depth > 12:
            return ("unknown", "alias_depth_exceeded", 1)
        b = mod.local_bindings.get(local_name)
        if not b:
            return ("unknown", f"unresolved_local:{local_name}", 1)
        b_kind, b_ref, b_line = b
        if b_kind == "alias":
            return resolve_local_binding(mod, b_ref, depth + 1)
        if b_kind == "import":
            for edge in mod.imports:
                if edge.kind == "static" and local_name in edge.bindings:
                    if not edge.spec.startswith(("./", "../")):
                        return ("unknown", f"external_import:{edge.spec}", b_line)
                    target_path, _, escaped = resolve_local_specifier(mod.path, edge.spec, root)
                    if escaped or target_path is None:
                        return ("unknown", f"missing_import:{edge.spec}", b_line)
                    target_mod = load(target_path)
                    if target_mod is None:
                        return ("unknown", f"unreadable_import:{edge.spec}", b_line)
                    imp_name = edge.bindings[local_name]
                    if imp_name == "default":
                        if target_mod.default_export is None:
                            return ("non_function", "missing_default_export", b_line)
                        dk = target_mod.default_export.kind
                        if dk == "alias":
                            return resolve_local_binding(target_mod, target_mod.default_export.local_ref, depth + 1)
                        return (dk, target_mod.default_export.reason or dk, target_mod.default_export.line)
                    if imp_name == "*":
                        return ("non_function", "namespace_import", b_line)
                    found, rk, rr, rl = resolve_export_kind(target_mod, imp_name, root, modules_cache, _visited=visited)
                    if not found:
                        return ("unknown", f"missing_reexported_symbol:{imp_name}", rl)
                    return (rk, rr, rl)
            return ("unknown", f"unresolved_import:{local_name}", b_line)
        return (b_kind, b_ref, b_line)

    exp = entry_mod.exports.get(export_name)
    if exp is not None:
        if exp.kind in ("function", "non_function", "class", "unknown"):
            return (True, exp.kind, exp.reason or exp.kind, exp.line)
        if exp.kind == "alias":
            rk, rr, rl = resolve_local_binding(entry_mod, exp.local_ref)
            return (True, rk, rr, rl or exp.line)
        if exp.kind == "reexport":
            if not exp.from_spec.startswith(("./", "../")):
                return (True, "unknown", f"external_reexport:{exp.from_spec}", exp.line)
            target_path, _, escaped = resolve_local_specifier(entry_mod.path, exp.from_spec, root)
            if escaped or target_path is None:
                return (True, "unknown", f"missing_reexport_target:{exp.from_spec}", exp.line)
            target_mod = load(target_path)
            if target_mod is None:
                return (True, "unknown", f"unreadable_reexport_target:{exp.from_spec}", exp.line)
            return resolve_export_kind(target_mod, exp.imported_name, root, modules_cache, _visited=visited)

    # Check `export * from "./dep.js"`
    for star_spec, star_line in entry_mod.export_stars:
        if not star_spec.startswith(("./", "../")):
            continue
        target_path, _, escaped = resolve_local_specifier(entry_mod.path, star_spec, root)
        if escaped or target_path is None:
            continue
        target_mod = load(target_path)
        if target_mod is None:
            continue
        found, rk, rr, rl = resolve_export_kind(target_mod, export_name, root, modules_cache, _visited=visited)
        if found:
            return (True, rk, rr, rl or star_line)

    return (False, "missing", "not_exported", 1)


def is_forbidden_export_path(rel_path: str) -> str | None:
    """Return a reason string if `rel_path` must never be copied into mini-game exports."""
    parts = [p.lower() for p in Path(rel_path).parts]
    for p in parts[:-1]:
        if p in _FORBIDDEN_DIRS:
            return f"forbidden_dir:{p}"
    name = parts[-1] if parts else rel_path.lower()
    if name == ".env" or name.startswith(".env."):
        return "secret_env_file"
    ext = Path(name).suffix.lower()
    if ext in _FORBIDDEN_EXTS:
        return f"forbidden_ext:{ext}"
    for marker in _FORBIDDEN_NAME_PARTS:
        if marker in name and ext not in JS_EXTS:
            return f"sensitive_filename:{marker}"
    return None


def _make_blocker(
    *,
    rule: str,
    file: str,
    line: int,
    reason: str,
    message: str,
    target: list[str] | str,
    suggestion: str,
    snippet: str = "",
) -> dict[str, Any]:
    targets = [target] if isinstance(target, str) else list(target)
    return {
        "rule": rule,
        "file": file,
        "path": file,
        "line": line,
        "reason": reason,
        "target": targets[0] if len(targets) == 1 else targets,
        "targets": targets,
        "snippet": snippet[:140],
        "message": message,
        "suggestion": suggestion,
    }


def scan_module_blockers(
    mod: ModuleInfo,
    *,
    target_platforms: tuple[str, ...] = ("mini_wx", "mini_tt"),
) -> list[dict[str, Any]]:
    """Scan tokenized module (never comments/strings unless CDN URL) for Mini-Game portability blockers."""
    blockers: list[dict[str, Any]] = []
    tokens = mod.tokens
    lines = mod.lines
    rel = mod.rel_path

    def line_snippet(lineno: int) -> str:
        if 1 <= lineno <= len(lines):
            return lines[lineno - 1].strip()[:140]
        return ""

    # 1. Dynamic imports / requires
    for dyn in mod.dynamic_imports:
        blockers.append(
            _make_blocker(
                rule=dyn["rule"],
                file=rel,
                line=dyn["line"],
                reason="DYNAMIC_IMPORT",
                message=dyn["message"],
                target=list(target_platforms),
                suggestion="Replace non-static import()/require() with explicit static ESM imports.",
                snippet=line_snippet(dyn["line"]),
            )
        )

    # 2. Bare/unknown SDK imports
    for edge in mod.imports:
        spec = edge.spec.strip()
        if not spec:
            continue
        if spec.startswith(("http://", "https://")):
            blockers.append(
                _make_blocker(
                    rule="external_cdn",
                    file=rel,
                    line=edge.line,
                    reason="EXTERNAL_CDN",
                    message=f"Remote module import `{spec}` is blocked in offline/Mini-Game packages.",
                    target=list(target_platforms),
                    suggestion="Bundle the dependency locally or adapt it behind PortablePort.",
                    snippet=line_snippet(edge.line),
                )
            )
        elif not spec.startswith(("./", "../")):
            blockers.append(
                _make_blocker(
                    rule="unknown_sdk",
                    file=rel,
                    line=edge.line,
                    reason="UNKNOWN_SDK",
                    message=f"Unresolved bare/SDK module `{spec}` is not guaranteed in Mini-Game runtime.",
                    target=list(target_platforms),
                    suggestion="Bundle a Mini-Game-compatible local module or isolate behind a managed port adapter.",
                    snippet=line_snippet(edge.line),
                )
            )

    # 3. Token-level API / global / CSP / CDN checks
    _dom_members = frozenset({"querySelector", "querySelectorAll", "getElementById", "createElement", "body", "documentElement", "addEventListener"})
    _win_members = frozenset({"location", "history", "alert", "confirm", "prompt", "innerWidth", "innerHeight", "outerWidth", "outerHeight", "devicePixelRatio", "addEventListener", "document", "localStorage", "sessionStorage", "indexedDB"})
    _storage_globals = frozenset({"localStorage", "sessionStorage", "indexedDB"})
    _node_globals = frozenset({"process", "Buffer"})
    _ext_globals = frozenset({"chrome", "ActiveXObject"})
    _cdn_re = re.compile(r"https?://(?:cdn\.|unpkg\.com|esm\.sh|cdnjs\.)", re.IGNORECASE)

    n = len(tokens)
    for i, tok in enumerate(tokens):
        prev = tokens[i - 1] if i > 0 else None
        is_member = prev is not None and prev.kind == "punct" and prev.value in (".", "?.")

        # External CDN inside string / template literal
        if tok.kind in ("string", "template_full", "template_head", "template_mid", "template_tail"):
            if _cdn_re.search(tok.value):
                blockers.append(
                    _make_blocker(
                        rule="external_cdn",
                        file=rel,
                        line=tok.line,
                        reason="EXTERNAL_CDN",
                        message="External CDN script/module URL is blocked in offline/Mini-Game packages.",
                        target=list(target_platforms),
                        suggestion="Host assets locally inside the project and reference via relative paths.",
                        snippet=line_snippet(tok.line),
                    )
                )
            continue

        if tok.kind != "ident" or is_member:
            continue

        nxt1 = tokens[i + 1] if i + 1 < n else None
        nxt2 = tokens[i + 2] if i + 2 < n else None
        member = nxt2.value if (nxt1 and nxt1.kind == "punct" and nxt1.value in (".", "?.") and nxt2 and nxt2.kind == "ident") else ""

        if tok.value == "document" and member in _dom_members:
            blockers.append(
                _make_blocker(
                    rule="dom_query",
                    file=rel,
                    line=tok.line,
                    reason="DOM_API",
                    message=f"Direct DOM API `document.{member}` breaks WeChat/Douyin Mini-Game runtime.",
                    target=list(target_platforms),
                    suggestion="Route canvas/input access through PortablePort instead of DOM APIs.",
                    snippet=line_snippet(tok.line),
                )
            )
        elif tok.value == "window" and member in _win_members:
            rule_id = "local_storage_direct" if member in _storage_globals else "window_dom"
            reason = "BROWSER_STORAGE" if member in _storage_globals else "WINDOW_API"
            blockers.append(
                _make_blocker(
                    rule=rule_id,
                    file=rel,
                    line=tok.line,
                    reason=reason,
                    message=f"Direct browser API `window.{member}` breaks Mini-Game sandbox; route through PortablePort.",
                    target=list(target_platforms),
                    suggestion="Use PortablePort (canvas, input, storage, frame timing) instead of window globals.",
                    snippet=line_snippet(tok.line),
                )
            )
        elif tok.value in _storage_globals:
            blockers.append(
                _make_blocker(
                    rule="local_storage_direct",
                    file=rel,
                    line=tok.line,
                    reason="BROWSER_STORAGE",
                    message=f"Direct `{tok.value}` breaks Mini-Game storage; use port.storage.",
                    target=list(target_platforms),
                    suggestion="Replace direct browser storage with port.storage getItem/setItem/removeItem.",
                    snippet=line_snippet(tok.line),
                )
            )
        elif tok.value == "eval" and nxt1 and nxt1.kind == "punct" and nxt1.value == "(":
            blockers.append(
                _make_blocker(
                    rule="eval_or_function",
                    file=rel,
                    line=tok.line,
                    reason="CSP_EVAL",
                    message="Dynamic eval() is forbidden in WeChat/Douyin Mini-Game CSP.",
                    target=list(target_platforms),
                    suggestion="Replace eval() with static logic or explicit lookup tables.",
                    snippet=line_snippet(tok.line),
                )
            )
        elif tok.value == "new" and nxt1 and nxt1.kind == "ident" and nxt1.value == "Function" and nxt2 and nxt2.kind == "punct" and nxt2.value == "(":
            blockers.append(
                _make_blocker(
                    rule="eval_or_function",
                    file=rel,
                    line=tok.line,
                    reason="CSP_EVAL",
                    message="Dynamic `new Function()` is forbidden in WeChat/Douyin Mini-Game CSP.",
                    target=list(target_platforms),
                    suggestion="Replace `new Function()` with static functions.",
                    snippet=line_snippet(tok.line),
                )
            )
        elif tok.value in _node_globals and member:
            blockers.append(
                _make_blocker(
                    rule="unknown_sdk",
                    file=rel,
                    line=tok.line,
                    reason="UNKNOWN_SDK",
                    message=f"Node.js global `{tok.value}.{member}` is unavailable in Mini-Game runtime.",
                    target=list(target_platforms),
                    suggestion="Remove Node-specific APIs from portable game logic.",
                    snippet=line_snippet(tok.line),
                )
            )
        elif tok.value in _ext_globals and member:
            blockers.append(
                _make_blocker(
                    rule="unknown_sdk",
                    file=rel,
                    line=tok.line,
                    reason="UNKNOWN_SDK",
                    message=f"Unsupported host SDK `{tok.value}.{member}` is unavailable in Mini-Game runtime.",
                    target=list(target_platforms),
                    suggestion="Remove browser-extension/ActiveX SDK calls from portable code.",
                    snippet=line_snippet(tok.line),
                )
            )
        elif tok.value == "wx" and member and "mini_tt" in target_platforms:
            blockers.append(
                _make_blocker(
                    rule="platform_sdk_mismatch",
                    file=rel,
                    line=tok.line,
                    reason="PLATFORM_SDK_MISMATCH",
                    message=f"WeChat-only SDK `wx.{member}` is not portable to Douyin Mini-Game (mini_tt).",
                    target="mini_tt",
                    suggestion="Move platform-specific calls behind a managed PortablePort adapter.",
                    snippet=line_snippet(tok.line),
                )
            )
        elif tok.value == "tt" and member and "mini_wx" in target_platforms:
            blockers.append(
                _make_blocker(
                    rule="platform_sdk_mismatch",
                    file=rel,
                    line=tok.line,
                    reason="PLATFORM_SDK_MISMATCH",
                    message=f"Douyin-only SDK `tt.{member}` is not portable to WeChat Mini-Game (mini_wx).",
                    target="mini_wx",
                    suggestion="Move platform-specific calls behind a managed PortablePort adapter.",
                    snippet=line_snippet(tok.line),
                )
            )

    return blockers
