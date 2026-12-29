import React, { useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  FileCode2,
  Hash,
  Info,
  Lightbulb,
  ShieldAlert,
} from "lucide-react";
import "./AgentMarkdown.css";

interface MarkdownRendererProps {
  text: string;
  onClickFileLink?: (path: string) => void;
  compact?: boolean;
}

type CalloutKind = "NOTE" | "TIP" | "IMPORTANT" | "WARNING" | "CAUTION";

const CALLOUT_META: Record<
  CalloutKind,
  { label: string; cls: string; icon: React.ReactNode }
> = {
  NOTE: { label: "说明", cls: "note", icon: <Info size={13} /> },
  TIP: { label: "提示", cls: "tip", icon: <Lightbulb size={13} /> },
  IMPORTANT: { label: "重点", cls: "important", icon: <AlertCircle size={13} /> },
  WARNING: { label: "注意", cls: "warning", icon: <AlertTriangle size={13} /> },
  CAUTION: { label: "风险", cls: "caution", icon: <ShieldAlert size={13} /> },
};

const LANG_KEYWORDS: Record<string, Set<string>> = {
  luau: new Set([
    "local", "function", "if", "then", "else", "elseif", "end", "for", "in",
    "do", "while", "repeat", "until", "return", "break", "continue", "true",
    "false", "nil", "and", "or", "not", "export", "type", "typeof", "game",
    "workspace", "script", "pairs", "ipairs", "pcall", "xpcall", "task",
  ]),
  gdscript: new Set([
    "extends", "class_name", "func", "var", "const", "signal", "enum", "export",
    "onready", "if", "elif", "else", "for", "in", "while", "match", "break",
    "continue", "pass", "return", "await", "yield", "and", "or", "not", "is",
    "as", "self", "super", "true", "false", "null", "preload", "load", "static",
    "tool", "void", "int", "float", "bool", "String", "Vector2", "Vector3",
    "Color", "Node", "Node2D", "Node3D", "CharacterBody2D", "CharacterBody3D",
    "RigidBody2D", "Area2D", "Sprite2D", "Control", "Resource",
  ]),
  python: new Set([
    "def", "class", "return", "import", "from", "as", "if", "elif", "else",
    "for", "while", "with", "try", "except", "finally", "raise", "async",
    "await", "yield", "lambda", "pass", "break", "continue", "True", "False",
    "None", "and", "or", "not", "in", "is", "self",
  ]),
  ts: new Set([
    "const", "let", "var", "function", "return", "if", "else", "for", "while",
    "switch", "case", "default", "break", "continue", "import", "export",
    "from", "async", "await", "class", "interface", "type", "extends",
    "implements", "new", "try", "catch", "finally", "throw", "true", "false",
    "null", "undefined", "typeof", "of", "in",
  ]),
  bash: new Set([
    "if", "then", "else", "fi", "for", "do", "done", "while", "in", "case",
    "esac", "function", "export", "local", "return", "exit", "echo", "cd",
    "set", "true", "false",
  ]),
};

function normalizeLang(raw: string): string {
  const l = raw.trim().toLowerCase();
  if (l === "lua" || l === "luau") return "luau";
  if (l === "gd" || l === "gdscript") return "gdscript";
  if (l === "py" || l === "python") return "python";
  if (["ts", "tsx", "mts", "cts", "js", "jsx", "mjs", "cjs", "typescript", "javascript"].includes(l)) {
    return "ts";
  }
  if (["sh", "bash", "zsh", "shell", "ps1", "powershell"].includes(l)) return "bash";
  if (l === "json" || l === "jsonc") return "json";
  if (l === "css" || l === "scss") return "css";
  if (l === "html" || l === "htm" || l === "xml" || l === "svg") return "html";
  if (l === "diff" || l === "patch") return "diff";
  return l;
}

const _LANG_REGEX_CACHE = new Map<string, RegExp>();

function _getLangRegex(lang: string): RegExp {
  const cached = _LANG_REGEX_CACHE.get(lang);
  if (cached) {
    cached.lastIndex = 0;
    return cached;
  }
  const tokenParts: string[] = [];
  if (lang === "luau") {
    tokenParts.push("--\\[\\[[\\s\\S]*?\\]\\]", "--[^\\n]*");
  } else if (lang === "python" || lang === "bash" || lang === "gdscript") {
    tokenParts.push("#[^\\n]*");
  } else if (lang === "ts" || lang === "json" || lang === "css") {
    tokenParts.push("\\/\\*[\\s\\S]*?\\*\\/", "\\/\\/[^\\n]*");
  } else if (lang === "html") {
    tokenParts.push("<!--[\\s\\S]*?-->");
  }

  if (lang === "gdscript" || lang === "python") {
    tokenParts.push("@[A-Za-z_][A-Za-z0-9_]*");
  } else if (lang === "css") {
    tokenParts.push("@[A-Za-z-]+", "#[0-9a-fA-F]{3,8}\\b");
  } else if (lang === "html") {
    tokenParts.push("<\\/?[A-Za-z][A-Za-z0-9:-]*");
  }

  tokenParts.push(
    '"(?:\\\\.|[^"\\\\\\n])*"',
    "'(?:\\\\.|[^'\\\\\\n])*'",
    "`(?:\\\\.|[^`\\\\])*`",
    "\\b0x[0-9a-fA-F]+\\b|\\b\\d+(?:\\.\\d+)?(?:px|em|rem|%|vh|vw|ms|s|deg)?\\b",
    lang === "css" ? "(?:--[A-Za-z][A-Za-z0-9-]*|\\b[A-Za-z][A-Za-z0-9-]*)" : "\\b[A-Za-z_][A-Za-z0-9_]*\\b"
  );
  const compiled = new RegExp(tokenParts.join("|"), "g");
  _LANG_REGEX_CACHE.set(lang, compiled);
  return compiled;
}

function highlightCode(code: string, rawLang: string): React.ReactNode {
  const lang = normalizeLang(rawLang);
  if (!lang || (!LANG_KEYWORDS[lang] && lang !== "json" && lang !== "css" && lang !== "html")) {
    return code;
  }

  const kwSet = LANG_KEYWORDS[lang];
  const re = _getLangRegex(lang);
  re.lastIndex = 0;
  const out: React.ReactNode[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  let key = 0;

  while ((m = re.exec(code)) !== null) {
    if (m.index > last) {
      out.push(code.slice(last, m.index));
    }
    const tok = m[0];
    let cls = "";
    if (
      tok.startsWith("--") && lang === "luau" ||
      tok.startsWith("#") && (lang === "python" || lang === "bash" || lang === "gdscript") ||
      (tok.startsWith("//") || tok.startsWith("/*")) && (lang === "ts" || lang === "json" || lang === "css") ||
      tok.startsWith("<!--") && lang === "html"
    ) {
      cls = "tok-cmt";
    } else if (tok.startsWith("@")) {
      cls = lang === "css" ? "tok-kw" : "tok-ann";
    } else if (lang === "html" && /^<\/?[A-Za-z]/.test(tok)) {
      cls = "tok-kw";
    } else if (lang === "css" && /^#[0-9a-fA-F]{3,8}$/.test(tok)) {
      cls = "tok-num";
    } else if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith("`")) {
      if (lang === "json" && /^\s*:/.test(code.slice(m.index + tok.length, m.index + tok.length + 12))) {
        cls = "tok-key";
      } else {
        cls = "tok-str";
      }
    } else if (/^(?:0x[0-9a-fA-F]+|\d)/.test(tok)) {
      cls = "tok-num";
    } else if (lang === "json" && (tok === "true" || tok === "false" || tok === "null")) {
      cls = "tok-kw";
    } else if (lang === "css" && /^\s*:/.test(code.slice(m.index + tok.length, m.index + tok.length + 8))) {
      cls = "tok-key";
    } else if (kwSet && kwSet.has(tok)) {
      cls = "tok-kw";
    }

    if (cls) {
      out.push(
        <span key={key++} className={cls}>
          {tok}
        </span>
      );
    } else {
      out.push(tok);
    }
    last = m.index + tok.length;
  }
  if (last < code.length) {
    out.push(code.slice(last));
  }
  return out;
}

type DiffLineKind = "meta" | "hunk" | "add" | "del" | "ctx";

function classifyDiffLine(line: string): DiffLineKind {
  if (
    line.startsWith("diff ") ||
    line.startsWith("index ") ||
    line.startsWith("+++") ||
    line.startsWith("---")
  ) {
    return "meta";
  }
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  return "ctx";
}

function countDiffLines(lines: string[]): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const ln of lines) {
    const k = classifyDiffLine(ln);
    if (k === "add") added += 1;
    else if (k === "del") removed += 1;
  }
  return { added, removed };
}

const CODE_COLLAPSE_THRESHOLD = 18;
const CODE_COLLAPSE_THRESHOLD_COMPACT = 12;

const CodeCard = React.memo(function CodeCard({
  lang,
  code,
  compact = false,
}: {
  lang: string;
  code: string;
  compact?: boolean;
}) {
  const [copied, setCopied] = useState(false);
  const [showLines, setShowLines] = useState(false);
  const cleanCode = code.replace(/\n$/, "");
  const normalized = normalizeLang(lang);
  const isDiff = normalized === "diff";
  const lines = React.useMemo(() => cleanCode.split("\n"), [cleanCode]);
  const diffStats = React.useMemo(() => (isDiff ? countDiffLines(lines) : null), [isDiff, lines]);
  const collapseThreshold = compact ? CODE_COLLAPSE_THRESHOLD_COMPACT : CODE_COLLAPSE_THRESHOLD;
  const isLong = lines.length > collapseThreshold;
  const [expandedOverride, setExpandedOverride] = useState<boolean | null>(null);
  const expanded = expandedOverride ?? !isLong;
  const timerRef = React.useRef<number | null>(null);
  const visibleLines = expanded || !isLong ? lines : lines.slice(0, collapseThreshold);
  const visibleCode = React.useMemo(() => visibleLines.join("\n"), [visibleLines]);
  const highlighted = React.useMemo(
    () => (isDiff ? null : highlightCode(visibleCode, lang)),
    [isDiff, visibleCode, lang]
  );

  React.useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    },
    []
  );

  return (
    <div
      className={`code-card${isDiff ? " is-diff" : ""}${isLong && !expanded ? " is-collapsed" : ""}`}
      data-lang={normalized || "text"}
    >
      <div className="code-card-head">
        <div className="code-card-meta">
          <span className="code-card-lang">{lang.trim() || "text"}</span>
          <span className="code-card-lines mono">{lines.length} 行</span>
          {diffStats && (diffStats.added > 0 || diffStats.removed > 0) && (
            <span className="code-diff-stat" aria-label={`新增 ${diffStats.added} 行，删除 ${diffStats.removed} 行`}>
              {diffStats.added > 0 && <span className="code-diff-stat-add">+{diffStats.added}</span>}
              {diffStats.removed > 0 && <span className="code-diff-stat-del">-{diffStats.removed}</span>}
            </span>
          )}
        </div>
        <div className="code-card-actions">
          <button
            type="button"
            className={`code-copy-btn ${showLines ? "active" : ""}`}
            title={showLines ? "隐藏行号" : "显示行号"}
            aria-label={showLines ? "隐藏行号" : "显示行号"}
            aria-pressed={showLines}
            onClick={() => setShowLines((v) => !v)}
          >
            <Hash size={10} />
          </button>
          {isLong && (
            <button
              type="button"
              className="code-copy-btn"
              aria-expanded={expanded}
              onClick={() => setExpandedOverride((v) => !(v ?? !isLong))}
            >
              {expanded ? <ChevronUp size={11} /> : <ChevronDown size={11} />}
              <span>{expanded ? "收起" : "展开"}</span>
            </button>
          )}
          <button
            type="button"
            className="code-copy-btn"
            aria-label={copied ? "已复制" : "复制代码"}
            onClick={() => {
              navigator.clipboard?.writeText(cleanCode).catch(() => {});
              setCopied(true);
              if (timerRef.current !== null) window.clearTimeout(timerRef.current);
              timerRef.current = window.setTimeout(() => setCopied(false), 1400);
            }}
          >
            {copied ? <Check size={11} color="var(--green)" /> : <Copy size={11} />}
            <span>{copied ? "已复制" : "复制"}</span>
          </button>
        </div>
      </div>
      <div className={`code-card-body ${showLines ? "with-ln" : ""}`}>
        {showLines && (
          <div className="code-ln-gutter mono" aria-hidden="true">
            {visibleLines.map((_, idx) => (
              <span key={idx}>{idx + 1}</span>
            ))}
          </div>
        )}
        <pre>
          <code>
            {isDiff
              ? visibleLines.map((ln, idx) => {
                  const kind = classifyDiffLine(ln);
                  return (
                    <span
                      key={idx}
                      className={`code-diff-line is-${kind}`}
                      data-diff-kind={kind}
                    >
                      {ln.length > 0 ? ln : " "}
                    </span>
                  );
                })
              : highlighted}
          </code>
        </pre>
      </div>
      {isLong && !expanded && (
        <button
          type="button"
          className="code-expand-veil"
          onClick={() => setExpandedOverride(true)}
        >
          <ChevronDown size={12} />
          <span>展开剩余 {lines.length - collapseThreshold} 行（共 {lines.length} 行）</span>
        </button>
      )}
    </div>
  );
});

const FILE_EXT_GROUP =
  "(?:luau|lua|gd|tscn|godot|tres|gdshader|cfg|tsx?|jsx?|mjs|cjs|mts|cts|py|css|scss|html|json|md|toml|ya?ml|rbxlx?|glb|gltf|png|jpe?g|webp|svg|wav|ogg|mp3|flac|m4a|sh|sql)";

const FILE_PATH_INLINE_RE = new RegExp(
  `^(?:res:\\/\\/|[A-Za-z]:[\\\\/]|[./]{0,2})(?:[\\w.-]+[\\\\/])+[\\w.-]+\\.${FILE_EXT_GROUP}(?:#L\\d+(?:-L?\\d+)?)?$`,
  "i"
);

const BARE_GAME_FILE_RE =
  /^[\w.-]+\.(?:gd|tscn|godot|tres|gdshader|wav|ogg|mp3|rbxlx?|glb|gltf)(?:#L\d+(?:-L?\d+)?)?$/i;

function isClickableFilePath(inner: string): boolean {
  return FILE_PATH_INLINE_RE.test(inner) || BARE_GAME_FILE_RE.test(inner);
}

function getFileBasename(path: string): string {
  return path.replace(/#L\d+(?:-L?\d+)?$/, "").split(/[\\/]/).pop() || path;
}

function renderInline(
  text: string,
  onClickFileLink?: (path: string) => void,
  depth = 0
): React.ReactNode[] {
  if (!text) return [];
  if (depth > 4) return [text];

  const out: React.ReactNode[] = [];
  // Match inline code, markdown links, bold+italic, bold, strikethrough, italic
  const re =
    /(`[^`\n]+`|\[[^\]]+\]\([^)\s]+\)|\*\*\*[^*\n]+\*\*\*|\*\*[^*\n]+(?:\*(?!\*)[^*\n]*)*\*\*|~~[^~\n]+~~|\*[^*\s\n](?:[^*\n]*[^*\s\n])?\*)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let k = 0;

  while ((m = re.exec(text)) !== null) {
    if (m.index > last) {
      out.push(text.slice(last, m.index));
    }
    const tok = m[0];
    if (tok.startsWith("`") && tok.endsWith("`")) {
      const inner = tok.slice(1, -1);
      if (onClickFileLink && isClickableFilePath(inner)) {
        const base = getFileBasename(inner);
        out.push(
          <button
            key={k++}
            type="button"
            className="md-file-chip"
            title={`点击打开/定位：${inner}`}
            onClick={() => onClickFileLink(inner)}
          >
            <FileCode2 size={11} aria-hidden="true" />
            <span>{base}</span>
          </button>
        );
      } else {
        out.push(
          <code key={k++} className="md-inline-code">
            {inner}
          </code>
        );
      }
    } else if (tok.startsWith("[")) {
      const lm = tok.match(/^\[([^\]]+)\]\(([^)\s]+)\)$/);
      if (lm) {
        const label = lm[1];
        const href = lm[2];
        if (href.startsWith("file:///") || href.startsWith("file://")) {
          let decoded = href.replace(/^file:\/\/\//i, "").replace(/^file:\/\//i, "");
          try {
            decoded = decodeURIComponent(decoded);
          } catch {
            // keep raw
          }
          out.push(
            <button
              key={k++}
              type="button"
              className="md-file-chip"
              title={decoded}
              onClick={() => {
                if (onClickFileLink) {
                  onClickFileLink(decoded);
                } else {
                  navigator.clipboard?.writeText(decoded).catch(() => {});
                }
              }}
            >
              <FileCode2 size={11} aria-hidden="true" />
              <span>{label}</span>
            </button>
          );
        } else if (/^https?:\/\//i.test(href)) {
          out.push(
            <a
              key={k++}
              className="md-link"
              href={href}
              target="_blank"
              rel="noopener noreferrer"
            >
              {label}
            </a>
          );
        } else {
          out.push(
            <code key={k++} className="md-inline-code">
              {label}
            </code>
          );
        }
      } else {
        out.push(tok);
      }
    } else if (tok.startsWith("***") && tok.endsWith("***")) {
      out.push(
        <strong key={k++}>
          <em>{renderInline(tok.slice(3, -3), onClickFileLink, depth + 1)}</em>
        </strong>
      );
    } else if (tok.startsWith("**") && tok.endsWith("**")) {
      out.push(
        <strong key={k++}>
          {renderInline(tok.slice(2, -2), onClickFileLink, depth + 1)}
        </strong>
      );
    } else if (tok.startsWith("~~") && tok.endsWith("~~")) {
      out.push(
        <del key={k++} className="md-del">
          {renderInline(tok.slice(2, -2), onClickFileLink, depth + 1)}
        </del>
      );
    } else if (tok.startsWith("*") && tok.endsWith("*")) {
      out.push(
        <em key={k++}>
          {renderInline(tok.slice(1, -1), onClickFileLink, depth + 1)}
        </em>
      );
    } else {
      out.push(tok);
    }
    last = m.index + tok.length;
  }

  if (last < text.length) {
    out.push(text.slice(last));
  }
  return out;
}

function splitTableRow(line: string): string[] {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);

  const cells: string[] = [];
  let buf = "";
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (ch === "\\" && i + 1 < s.length && s[i + 1] === "|") {
      buf += "|";
      i += 1;
      continue;
    }
    if (ch === "|") {
      cells.push(buf.trim());
      buf = "";
    } else {
      buf += ch;
    }
  }
  cells.push(buf.trim());
  return cells;
}

function isTableSeparator(line: string): boolean {
  const t = line.trim();
  if (!t.includes("-")) return false;
  const cells = splitTableRow(t);
  return cells.length >= 1 && cells.every((c) => /^:?-{2,}:?$/.test(c));
}

function parseTableAligns(line: string): Array<"left" | "center" | "right"> {
  return splitTableRow(line).map((c) => {
    if (c.startsWith(":") && c.endsWith(":")) return "center";
    if (c.endsWith(":")) return "right";
    return "left";
  });
}

function isHorizontalRule(trimmed: string): boolean {
  return /^(-{3,}|\*{3,}|_{3,})$/.test(trimmed.replace(/\s+/g, ""));
}

interface ListEntry {
  indent: number;
  ordered: boolean;
  checked: boolean | null;
  text: string;
}

function parseListLine(line: string): ListEntry | null {
  const mUnordered = line.match(/^(\s*)[-*•]\s+(.*)$/);
  if (mUnordered) {
    let body = mUnordered[2];
    let checked: boolean | null = null;
    const taskM = body.match(/^\[( |x|X)\]\s+(.*)$/);
    if (taskM) {
      checked = taskM[1].toLowerCase() === "x";
      body = taskM[2];
    }
    return {
      indent: mUnordered[1].replace(/\t/g, "  ").length,
      ordered: false,
      checked,
      text: body,
    };
  }
  const mOrdered = line.match(/^(\s*)\d+[.)]\s+(.*)$/);
  if (mOrdered) {
    return {
      indent: mOrdered[1].replace(/\t/g, "  ").length,
      ordered: true,
      checked: null,
      text: mOrdered[2],
    };
  }
  return null;
}

function renderListItems(
  entries: ListEntry[],
  keyPrefix: string,
  onClickFileLink?: (path: string) => void
): React.ReactNode {
  if (!entries.length) return null;
  const baseIndent = entries[0].indent;
  const isOrdered = entries[0].ordered;
  const grouped: Array<{ item: ListEntry; children: ListEntry[] }> = [];

  for (const entry of entries) {
    if (entry.indent > baseIndent && grouped.length > 0) {
      grouped[grouped.length - 1].children.push(entry);
    } else {
      grouped.push({ item: entry, children: [] });
    }
  }

  const Tag = isOrdered ? "ol" : "ul";
  const hasTasks = grouped.some((g) => g.item.checked !== null);
  return (
    <Tag key={keyPrefix} className={`md-list ${hasTasks ? "md-task-list" : ""}`}>
      {grouped.map((g, idx) => (
        <li
          key={`${keyPrefix}_${idx}`}
          className={g.item.checked !== null ? "md-task-item" : undefined}
        >
          {g.item.checked !== null && (
            <span
              className={`md-task-box ${g.item.checked ? "done" : ""}`}
              role="checkbox"
              aria-checked={g.item.checked}
              aria-label={g.item.checked ? "已完成" : "未完成"}
            >
              {g.item.checked ? <Check size={9} strokeWidth={3} aria-hidden="true" /> : null}
            </span>
          )}
          <span
            className={
              g.item.checked !== null
                ? `md-task-content${g.item.checked ? " md-task-done-text" : ""}`
                : undefined
            }
          >
            {renderInline(g.item.text, onClickFileLink)}
            {g.children.length > 0 &&
              renderListItems(g.children, `${keyPrefix}_${idx}_sub`, onClickFileLink)}
          </span>
        </li>
      ))}
    </Tag>
  );
}

function renderMarkdownBlocks(
  text: string,
  keyBase: string,
  onClickFileLink?: (path: string) => void
): React.ReactNode[] {
  const lines = text.split(/\r?\n/);
  const nodes: React.ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const raw = lines[i];
    const trimmed = raw.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Horizontal rule
    if (isHorizontalRule(trimmed)) {
      nodes.push(<hr key={`${keyBase}_hr_${i}`} className="md-hr" />);
      i += 1;
      continue;
    }

    // Headings H1..H6
    const hMatch = trimmed.match(/^(#{1,6})\s+(.+)$/);
    if (hMatch) {
      const level = hMatch[1].length;
      const content = renderInline(hMatch[2].replace(/\s+#+$/, ""), onClickFileLink);
      if (level === 1) nodes.push(<h1 key={`${keyBase}_h1_${i}`}>{content}</h1>);
      else if (level === 2) nodes.push(<h2 key={`${keyBase}_h2_${i}`}>{content}</h2>);
      else if (level === 3) nodes.push(<h3 key={`${keyBase}_h3_${i}`}>{content}</h3>);
      else if (level === 4) nodes.push(<h4 key={`${keyBase}_h4_${i}`}>{content}</h4>);
      else if (level === 5) nodes.push(<h5 key={`${keyBase}_h5_${i}`}>{content}</h5>);
      else nodes.push(<h6 key={`${keyBase}_h6_${i}`}>{content}</h6>);
      i += 1;
      continue;
    }

    // Legacy Chinese bracket section headers on their own line: 【一、总体技术架构】
    const bracketHeadingMatch = trimmed.match(/^【([^【】\n]{2,44})】$/);
    if (bracketHeadingMatch) {
      nodes.push(
        <h3 key={`${keyBase}_bh_${i}`} className="md-bracket-heading">
          {renderInline(bracketHeadingMatch[1].trim(), onClickFileLink)}
        </h3>
      );
      i += 1;
      continue;
    }

    // Short standalone lead-in label ending with colon immediately before a list: e.g. 改动内容：
    const leadHeadingMatch = trimmed.match(/^([^：:\s#*`>|-][^：:\n]{0,16})[：:]$/);
    if (leadHeadingMatch && i + 1 < lines.length && parseListLine(lines[i + 1]) !== null) {
      nodes.push(
        <h4 key={`${keyBase}_lh_${i}`} className="md-lead-heading">
          {renderInline(leadHeadingMatch[1].trim(), onClickFileLink)}
        </h4>
      );
      i += 1;
      continue;
    }

    // Blockquote / GitHub-Antigravity Callout (> [!NOTE], > [!WARNING], etc.)
    if (trimmed.startsWith(">")) {
      const qLines: string[] = [];
      const startI = i;
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      const firstQ = (qLines[0] || "").trim();
      const alertMatch = firstQ.match(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/i);
      if (alertMatch) {
        const kind = alertMatch[1].toUpperCase() as CalloutKind;
        const meta = CALLOUT_META[kind];
        const bodyLines = alertMatch[2] ? [alertMatch[2], ...qLines.slice(1)] : qLines.slice(1);
        nodes.push(
          <div key={`${keyBase}_co_${startI}`} className={`md-callout ${meta.cls}`}>
            <div className="md-callout-head">
              {meta.icon}
              <span>{meta.label}</span>
            </div>
            <div className="md-callout-body">
              {renderMarkdownBlocks(bodyLines.join("\n"), `${keyBase}_cob_${startI}`, onClickFileLink)}
            </div>
          </div>
        );
      } else {
        nodes.push(
          <blockquote key={`${keyBase}_bq_${startI}`} className="md-blockquote">
            {renderMarkdownBlocks(qLines.join("\n"), `${keyBase}_bqb_${startI}`, onClickFileLink)}
          </blockquote>
        );
      }
      continue;
    }

    // GFM Table
    if (
      trimmed.includes("|") &&
      i + 1 < lines.length &&
      isTableSeparator(lines[i + 1])
    ) {
      const startI = i;
      const headers = splitTableRow(raw);
      const aligns = parseTableAligns(lines[i + 1]);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().includes("|") && lines[i].trim() !== "") {
        rows.push(splitTableRow(lines[i]));
        i += 1;
      }
      nodes.push(
        <div key={`${keyBase}_tbl_${startI}`} className="md-table-wrap">
          <table className="md-table">
            <thead>
              <tr>
                {headers.map((h, ci) => (
                  <th key={ci} style={{ textAlign: aligns[ci] || "left" }}>
                    {renderInline(h, onClickFileLink)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, ri) => (
                <tr key={ri}>
                  {headers.map((_, ci) => (
                    <td key={ci} style={{ textAlign: aligns[ci] || "left" }}>
                      {renderInline(row[ci] ?? "", onClickFileLink)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Ordered / Unordered / Task List
    const listFirst = parseListLine(raw);
    if (listFirst) {
      const startI = i;
      const entries: ListEntry[] = [listFirst];
      i += 1;
      while (i < lines.length) {
        const nextRaw = lines[i];
        if (!nextRaw.trim()) {
          if (i + 1 < lines.length && parseListLine(lines[i + 1])) {
            i += 1;
            continue;
          }
          break;
        }
        const parsed = parseListLine(nextRaw);
        if (parsed) {
          if (parsed.indent === listFirst.indent && parsed.ordered !== listFirst.ordered) {
            break;
          }
          entries.push(parsed);
          i += 1;
        } else if (/^\s{2,}/.test(nextRaw) && entries.length > 0) {
          entries[entries.length - 1].text += " " + nextRaw.trim();
          i += 1;
        } else {
          break;
        }
      }
      nodes.push(renderListItems(entries, `${keyBase}_ls_${startI}`, onClickFileLink));
      continue;
    }

    // Paragraph (join contiguous plain lines until blank or block boundary)
    const startI = i;
    const paraLines: string[] = [raw];
    i += 1;
    while (i < lines.length) {
      const nxt = lines[i];
      const nt = nxt.trim();
      if (
        !nt ||
        isHorizontalRule(nt) ||
        /^#{1,6}\s+/.test(nt) ||
        nt.startsWith(">") ||
        parseListLine(nxt) !== null ||
        (nt.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
      ) {
        break;
      }
      paraLines.push(nxt);
      i += 1;
    }
    nodes.push(
      <p key={`${keyBase}_p_${startI}`}>
        {paraLines.map((pl, pi) => (
          <React.Fragment key={pi}>
            {pi > 0 && <br />}
            {renderInline(pl, onClickFileLink)}
          </React.Fragment>
        ))}
      </p>
    );
  }

  return nodes;
}

interface TextOrCodeSegment {
  type: "text" | "code";
  content: string;
  lang?: string;
}

function splitFencedSegments(text: string): TextOrCodeSegment[] {
  const segments: TextOrCodeSegment[] = [];
  const lines = text.split(/\r?\n/);
  let inFence = false;
  let fenceLang = "";
  let fenceBuf: string[] = [];
  let textBuf: string[] = [];

  const flushText = () => {
    if (textBuf.length) {
      segments.push({ type: "text", content: textBuf.join("\n") });
      textBuf = [];
    }
  };
  const flushCode = () => {
    segments.push({ type: "code", lang: fenceLang, content: fenceBuf.join("\n") });
    fenceBuf = [];
    fenceLang = "";
  };

  for (const ln of lines) {
    const trimmed = ln.trim();
    if (!inFence) {
      const openM = trimmed.match(/^`{3,}\s*([A-Za-z0-9_+#.-]*)\s*$/);
      if (openM) {
        flushText();
        inFence = true;
        fenceLang = openM[1] || "";
        continue;
      }
      textBuf.push(ln);
    } else {
      if (/^`{3,}\s*$/.test(trimmed)) {
        flushCode();
        inFence = false;
      } else {
        fenceBuf.push(ln);
      }
    }
  }

  // Handle streaming unclosed code fence gracefully
  if (inFence) {
    flushCode();
  } else {
    flushText();
  }
  return segments;
}

export const MarkdownRenderer = React.memo(function MarkdownRenderer({
  text,
  onClickFileLink,
  compact = false,
}: MarkdownRendererProps) {
  const segments = React.useMemo(() => splitFencedSegments(text || ""), [text]);
  return (
    <div className={`md-body md-editorial${compact ? " is-compact" : ""}`}>
      {segments.map((seg, idx) =>
        seg.type === "code" ? (
          <CodeCard
            key={`code_${idx}`}
            lang={seg.lang || ""}
            code={seg.content}
            compact={compact}
          />
        ) : (
          <React.Fragment key={`txt_${idx}`}>
            {renderMarkdownBlocks(seg.content, `b_${idx}`, onClickFileLink)}
          </React.Fragment>
        )
      )}
    </div>
  );
});
