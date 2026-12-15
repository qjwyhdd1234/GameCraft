import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  Archive,
  ArrowUp,
  AtSign,
  Box,
  Camera,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  FileCode2,
  FolderOpen,
  Gauge,
  GitBranch,
  History,
  ImagePlus,
  Loader2,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldCheck,
  Slash,
  SlidersHorizontal,
  Sparkles,
  Square,
  Terminal,
  ThumbsUp,
  Undo2,
  Users,
  Wand2,
  X,
  Zap,
} from "lucide-react";
import { api } from "../api";
import {
  POINTER_DRAG_CHAT_EVENT,
  POINTER_DROP_CHAT_EVENT,
  readNativeCanvasDrag,
  setActiveDragItem,
  type DreamcraftDragItem,
} from "../dragBridge";
import { ModelPicker } from "./ModelPicker";
import { PopoverMenu } from "./PopoverMenu";
import type {
  AgentMode,
  AttachedPickDraft,
  ChatMessage,
  EffortLevel,
  ModelCatalogGroup,
  SearchFileItem,
  Session,
  Snapshot,
  WorkflowSpeed,
  WorkflowStage,
} from "../types";

interface Props {
  projectId: string;
  widthPercent: number;
  activeSession: Session | null;
  messages: ChatMessage[];
  modelCatalog: ModelCatalogGroup[];
  loadingCatalog?: boolean;
  provider: string;
  model: string;
  effort: EffortLevel;
  mode: AgentMode;
  speed: WorkflowSpeed;
  attachedPicks: AttachedPickDraft[];
  mentionedFiles: string[];
  sending: boolean;
  liveStatus: string;
  liveText: string;
  liveTools: Array<{ tool: string; status: "running" | "ok" | "err" }>;
  liveStages?: WorkflowStage[];
  liveRoute?: { requested: string; resolved: string; autoRouted?: boolean; reason?: string } | null;
  liveGate?: { status: string; kind: string; detail: string } | null;
  liveCritic?: { score?: number; pass?: boolean; summary?: string } | null;
  liveSteers?: string[];
  queuedPrompts?: string[];
  onQueuePrompt?: (text: string) => void;
  onSteerLive?: (text: string) => void;
  onRemoveQueued?: (index: number) => void;
  onSelectModel: (provider: string, model: string) => void;
  onRefreshCatalog: () => void;
  onManageProviders: () => void;
  onChangeEffort: (e: EffortLevel) => void;
  onChangeMode: (m: AgentMode) => void;
  onChangeSpeed: (s: WorkflowSpeed) => void;
  onRemovePick: (pickId: string) => void;
  onAddMentionFile: (path: string) => void;
  onRemoveMentionFile: (path: string) => void;
  onDropCanvasItem?: (item: DreamcraftDragItem) => void;
  onUploadImage: (dataUrl: string, title?: string) => void;
  onOpenSnapshot: (snap: Snapshot) => void;
  onOpenMapWizard?: () => void;
  onQuickAction: (
    action: "capture" | "decompose" | "models" | "files" | "diff" | "workers" | "playtest" | "new" | "status" | "compact" | "checkpoint" | "journal" | "toggle_auto" | "builds" | "prompt",
    prompt?: string
  ) => void;
  onSend: (text: string) => void;
  onStop: () => void;
  onUndoCheckpoint?: (checkpointId: string) => Promise<void> | void;
  onToast: (msg: string) => void;
}

const SLASH_COMMANDS: Array<{
  cmd: string;
  label: string;
  desc: string;
  action: "capture" | "decompose" | "models" | "files" | "diff" | "workers" | "playtest" | "new" | "status" | "compact" | "checkpoint" | "journal" | "toggle_auto" | "builds";
  icon: React.ReactNode;
}> = [
  { cmd: "/build", label: "/build", desc: "打开功能构建面板（或输入 /build 需求 自动拆解并逐项构建验收）", action: "builds", icon: <Wand2 size={13} color="var(--accent)" /> },
  { cmd: "/auto", label: "/auto", desc: "循环切换运作模式：自动（智能判定）/ 快速 / 持续", action: "toggle_auto", icon: <Zap size={13} color="var(--amber)" /> },
  { cmd: "/compact", label: "/compact", desc: "立刻压缩早期长对话为持久化运行记忆（保留坐标与资产）", action: "compact", icon: <Sparkles size={13} color="var(--accent)" /> },
  { cmd: "/checkpoint", label: "/checkpoint", desc: "立即创建安全存档点（Git + 场景快照，随时可回滚）", action: "checkpoint", icon: <Archive size={13} color="var(--green)" /> },
  { cmd: "/journal", label: "/journal", desc: "打开运行记忆、安全存档点与门禁验收日志", action: "journal", icon: <History size={13} color="var(--cyan)" /> },
  { cmd: "/capture", label: "/capture", desc: "抓取当前 Roblox Studio 实机画面并投影热区", action: "capture", icon: <Camera size={13} color="var(--cyan)" /> },
  { cmd: "/playtest", label: "/playtest", desc: "启动真实 Playtest 验证玩法、抓动图并查控制台报错", action: "playtest", icon: <Play size={13} color="#38bdf8" /> },
  { cmd: "/diff", label: "/diff", desc: "打开代码 Diff 行级批注审阅面板", action: "diff", icon: <GitBranch size={13} color="#fbbf24" /> },
  { cmd: "/workers", label: "/workers", desc: "打开并行专家 Worker 团队与等你拍板收件箱", action: "workers", icon: <Users size={13} color="var(--green)" /> },
  { cmd: "/decompose", label: "/decompose", desc: "对当前实机截图运行 AI 语义拆解", action: "decompose", icon: <Sparkles size={13} color="var(--purple)" /> },
  { cmd: "/models", label: "/models", desc: "切换到 3D 模型点击拆件视口", action: "models", icon: <Box size={13} color="var(--accent)" /> },
  { cmd: "/files", label: "/files", desc: "切换到项目代码与文档浏览", action: "files", icon: <FolderOpen size={13} /> },
  { cmd: "/status", label: "/status", desc: "重新检测本机 Roblox Studio 连接状态", action: "status", icon: <RefreshCw size={13} color="var(--green)" /> },
  { cmd: "/new", label: "/new", desc: "新建一段干净的对话线程", action: "new", icon: <Plus size={13} /> },
];

const MODE_OPTIONS: Array<{ value: AgentMode; label: string; sub: string }> = [
  { value: "agent", label: "Agent", sub: "可执行 Studio / 建模 / 改代码工具" },
  { value: "plan", label: "Plan", sub: "只读规划，先出方案不直接修改" },
  { value: "ask", label: "Ask", sub: "纯只读分析问答，零副作用" },
];

const EFFORT_OPTIONS: Array<{ value: EffortLevel; label: string; sub: string }> = [
  { value: "low", label: "Low", sub: "极速响应，适合轻量微调" },
  { value: "medium", label: "Med", sub: "速度与推理深度平衡" },
  { value: "high", label: "High", sub: "深度思考，适合复杂地图与脚本" },
  { value: "xhigh", label: "XHigh", sub: "极限推理强度（部分模型支持）" },
];

function CodeCard({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="code-card">
      <div className="code-card-head">
        <span>{lang || "code"}</span>
        <button
          className="btn btn-ghost btn-sm"
          style={{ height: 20, padding: "0 6px", fontSize: 10.5 }}
          onClick={() => {
            navigator.clipboard?.writeText(code).catch(() => {});
            setCopied(true);
            setTimeout(() => setCopied(false), 1400);
          }}
        >
          {copied ? <Check size={11} color="var(--green)" /> : <Copy size={11} />}
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      <pre>{code}</pre>
    </div>
  );
}

function renderInline(line: string): React.ReactNode[] {
  const parts: React.ReactNode[] = [];
  const regex = /(`[^`]+`|\*\*[^*]+\*\*)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let k = 0;
  while ((m = regex.exec(line)) !== null) {
    if (m.index > last) parts.push(line.slice(last, m.index));
    const tok = m[0];
    if (tok.startsWith("`")) parts.push(<code key={k++}>{tok.slice(1, -1)}</code>);
    else if (tok.startsWith("**")) parts.push(<strong key={k++}>{tok.slice(2, -2)}</strong>);
    last = m.index + tok.length;
  }
  if (last < line.length) parts.push(line.slice(last));
  return parts;
}

const RichMessageBody = React.memo(function RichMessageBody({ text }: { text: string }) {
  const blocks = text.split(/(```[\s\S]*?```)/g);
  return (
    <div className="md-body">
      {blocks.map((blk, bi) => {
        if (blk.startsWith("```") && blk.endsWith("```")) {
          const body = blk.slice(3, -3);
          const firstNl = body.indexOf("\n");
          const lang = firstNl > -1 ? body.slice(0, firstNl).trim() : "";
          const code = firstNl > -1 ? body.slice(firstNl + 1) : body;
          return <CodeCard key={bi} lang={lang} code={code} />;
        }
        const lines = blk.split(/\r?\n/);
        const nodes: React.ReactNode[] = [];
        let listBuf: string[] = [];
        const flushList = (keyBase: number) => {
          if (!listBuf.length) return;
          nodes.push(
            <ul key={`ul_${bi}_${keyBase}`}>
              {listBuf.map((item, idx) => (
                <li key={idx}>{renderInline(item)}</li>
              ))}
            </ul>
          );
          listBuf = [];
        };
        lines.forEach((ln, li) => {
          const t = ln.trim();
          if (/^###\s+/.test(t)) {
            flushList(li);
            nodes.push(<h3 key={`h3_${bi}_${li}`}>{renderInline(t.replace(/^###\s+/, ""))}</h3>);
          } else if (/^##\s+/.test(t)) {
            flushList(li);
            nodes.push(<h2 key={`h2_${bi}_${li}`}>{renderInline(t.replace(/^##\s+/, ""))}</h2>);
          } else if (/^#\s+/.test(t)) {
            flushList(li);
            nodes.push(<h1 key={`h1_${bi}_${li}`}>{renderInline(t.replace(/^#\s+/, ""))}</h1>);
          } else if (/^[-*•]\s+/.test(t)) {
            listBuf.push(t.replace(/^[-*•]\s+/, ""));
          } else {
            flushList(li);
            if (t) nodes.push(<p key={`p_${bi}_${li}`}>{renderInline(ln)}</p>);
          }
        });
        flushList(lines.length);
        return <React.Fragment key={bi}>{nodes}</React.Fragment>;
      })}
    </div>
  );
});

function ToolTimeline({ events }: { events: Array<{ tool: string; ok: boolean; summary?: string }> }) {
  const [open, setOpen] = useState(false);
  const okCount = events.filter((e) => e.ok).length;
  const last = events[events.length - 1];
  return (
    <div className="tool-timeline">
      <button type="button" className="tool-timeline-head" onClick={() => setOpen((v) => !v)}>
        <span className={`tool-timeline-chevron ${open ? "open" : ""}`}>
          <ChevronRight size={12} />
        </span>
        <Terminal size={12} color="var(--ink-3)" />
        <span>
          已执行 {events.length} 步（成功 {okCount}）
          {last?.summary ? ` · ${last.summary}` : ""}
        </span>
      </button>
      <div className={`tool-timeline-collapse ${open ? "open" : ""}`}>
        <div>
          <div className="tool-timeline-list">
            {events.map((te, i) => (
              <div key={i} className="tool-step">
                <span style={{ color: te.ok ? "var(--green)" : "var(--pin)", fontWeight: 700 }}>
                  {te.ok ? "✓" : "✗"}
                </span>
                <span className="tool-step-name">{te.tool}</span>
                {te.summary && <span className="tool-step-summary">— {te.summary}</span>}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export const ChatPane: React.FC<Props> = ({
  projectId,
  widthPercent,
  activeSession,
  messages,
  modelCatalog,
  loadingCatalog,
  provider,
  model,
  effort,
  mode,
  speed,
  attachedPicks,
  mentionedFiles,
  sending,
  liveStatus,
  liveText,
  liveTools,
  liveStages = [],
  liveRoute = null,
  liveGate = null,
  liveCritic = null,
  liveSteers = [],
  queuedPrompts = [],
  onQueuePrompt,
  onSteerLive,
  onRemoveQueued,
  onSelectModel,
  onRefreshCatalog,
  onManageProviders,
  onChangeEffort,
  onChangeMode,
  onChangeSpeed,
  onRemovePick,
  onAddMentionFile,
  onRemoveMentionFile,
  onDropCanvasItem,
  onUploadImage,
  onOpenSnapshot,
  onOpenMapWizard,
  onQuickAction,
  onSend,
  onStop,
  onUndoCheckpoint,
  onToast,
}) => {
  const [input, setInput] = useState("");
  const [copiedMsgId, setCopiedMsgId] = useState("");
  const [showAdvancedBar, setShowAdvancedBar] = useState(false);
  const [dismissedDecisionIds, setDismissedDecisionIds] = useState<Record<string, boolean>>({});
  const [undoingCpId, setUndoingCpId] = useState("");
  const [popupKind, setPopupKind] = useState<"none" | "mention" | "slash">("none");
  const [popupQuery, setPopupQuery] = useState("");
  const [mentionItems, setMentionItems] = useState<SearchFileItem[]>([]);
  const [popupIdx, setPopupIdx] = useState(0);
  const [dragOver, setDragOver] = useState(false);
  const [pointerDropItem, setPointerDropItem] = useState<DreamcraftDragItem | null>(null);
  const [histCursor, setHistCursor] = useState<number>(-1);
  const draftBeforeHistRef = useRef<string>("");
  const dragDepthRef = useRef(0);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [showScrollBottom, setShowScrollBottom] = useState(false);
  const [speedGlider, setSpeedGlider] = useState<{ left: number; width: number }>({ left: 0, width: 0 });
  const speedBtnRefs = useRef<Record<WorkflowSpeed, HTMLButtonElement | null>>({
    auto: null,
    fast: null,
    continuous: null,
  });

  useEffect(() => {
    const btn = speedBtnRefs.current[speed];
    if (btn) {
      setSpeedGlider({ left: btn.offsetLeft - 2, width: btn.offsetWidth });
    }
  }, [speed, showAdvancedBar, mode]);

  useEffect(() => {
    if (!sending) {
      setElapsedSec(0);
      return;
    }
    const start = Date.now();
    const t = window.setInterval(() => {
      setElapsedSec(Math.floor((Date.now() - start) / 1000));
    }, 500);
    return () => window.clearInterval(t);
  }, [sending]);

  const feedRef = useRef<HTMLDivElement | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const handleFeedScroll = () => {
    const el = feedRef.current;
    if (!el) return;
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
    setShowScrollBottom(dist > 180);
  };

  // Auto-grow composer textarea smoothly up to 168px (like Cursor / Claude Code)
  useEffect(() => {
    const ta = textareaRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.max(44, Math.min(168, ta.scrollHeight))}px`;
  }, [input]);

  // Listen to cross-pane 2D canvas pointer drag/drop events
  const dropCanvasRef = useRef(onDropCanvasItem);
  dropCanvasRef.current = onDropCanvasItem;
  const addMentionRef = useRef(onAddMentionFile);
  addMentionRef.current = onAddMentionFile;
  const toastRef = useRef(onToast);
  toastRef.current = onToast;

  useEffect(() => {
    const onDragEv = (e: Event) => {
      const detail = (e as CustomEvent<DreamcraftDragItem | null>).detail || null;
      setPointerDropItem(detail);
    };
    const onDropEv = (e: Event) => {
      const item = (e as CustomEvent<DreamcraftDragItem>).detail;
      setPointerDropItem(null);
      if (!item) return;
      if (dropCanvasRef.current) {
        dropCanvasRef.current(item);
      } else if (item.path) {
        addMentionRef.current(item.path);
        toastRef.current(`已拖入对话：@${item.name}`);
      }
      textareaRef.current?.focus();
    };
    window.addEventListener(POINTER_DRAG_CHAT_EVENT, onDragEv);
    window.addEventListener(POINTER_DROP_CHAT_EVENT, onDropEv);
    return () => {
      window.removeEventListener(POINTER_DRAG_CHAT_EVENT, onDragEv);
      window.removeEventListener(POINTER_DROP_CHAT_EVENT, onDropEv);
    };
  }, []);

  const userHistory = useMemo(
    () => messages.filter((m) => m.role === "user" && m.content.trim()).map((m) => m.content),
    [messages]
  );
  const isMacPlatform = useMemo(() => /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent), []);
  const modKeyLabel = isMacPlatform ? "⌘" : "Ctrl+";

  useEffect(() => {
    const el = feedRef.current;
    if (!el) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 160;
    if (nearBottom) {
      el.scrollTop = el.scrollHeight;
      setShowScrollBottom(false);
    }
  }, [messages.length, liveStatus, liveTools.length, liveText.length]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(150, Math.max(44, el.scrollHeight))}px`;
  }, [input]);

  useEffect(() => {
    if (input.startsWith("/") && !input.includes(" ")) {
      setPopupKind("slash");
      setPopupQuery(input.slice(1).toLowerCase());
      setPopupIdx(0);
      return;
    }
    const atMatch = input.match(/(?:^|\s)@([^\s@]*)$/);
    if (atMatch) {
      setPopupKind("mention");
      setPopupQuery(atMatch[1] || "");
      setPopupIdx(0);
      return;
    }
    setPopupKind("none");
  }, [input]);

  useEffect(() => {
    if (popupKind !== "mention" || !projectId) return;
    const t = window.setTimeout(() => {
      api
        .searchFiles(popupQuery, projectId, 12)
        .then((res) => setMentionItems(res.items || []))
        .catch(() => setMentionItems([]));
    }, 60);
    return () => window.clearTimeout(t);
  }, [popupKind, popupQuery, projectId]);

  const filteredSlash = useMemo(() => {
    if (popupKind !== "slash") return [];
    return SLASH_COMMANDS.filter((c) => `${c.cmd} ${c.desc}`.toLowerCase().includes(popupQuery));
  }, [popupKind, popupQuery]);

  const activeGroup = useMemo(
    () => modelCatalog.find((g) => g.provider === provider),
    [modelCatalog, provider]
  );

  const readImageFile = (file: File) => {
    if (!file.type.startsWith("image/")) return;
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        onUploadImage(reader.result, file.name || "粘贴参考图");
      }
    };
    reader.readAsDataURL(file);
  };

  const handlePaste = (e: React.ClipboardEvent) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (let i = 0; i < items.length; i++) {
      if (items[i].type.startsWith("image/")) {
        const f = items[i].getAsFile();
        if (f) {
          e.preventDefault();
          readImageFile(f);
          return;
        }
      }
    }
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    dragDepthRef.current = 0;
    setDragOver(false);

    const canvasItem = readNativeCanvasDrag(e);
    setActiveDragItem(null);
    if (canvasItem) {
      if (onDropCanvasItem) {
        onDropCanvasItem(canvasItem);
      } else {
        onAddMentionFile(canvasItem.path);
        onToast(`已拖入对话：@${canvasItem.name}`);
      }
      textareaRef.current?.focus();
      return;
    }

    const files = e.dataTransfer?.files;
    if (!files || !files.length) return;
    for (let i = 0; i < files.length; i++) {
      if (files[i].type.startsWith("image/")) {
        readImageFile(files[i]);
      }
    }
  };

  const selectMention = (item: SearchFileItem) => {
    onAddMentionFile(item.path);
    setInput((prev) => prev.replace(/(?:^|\s)@[^\s@]*$/, (m) => (m.startsWith(" ") ? " " : "")));
    setPopupKind("none");
    textareaRef.current?.focus();
  };

  const selectSlash = (item: (typeof SLASH_COMMANDS)[number]) => {
    setInput("");
    setHistCursor(-1);
    setPopupKind("none");
    onQuickAction(item.action);
  };

  const submit = (forceQueue = false) => {
    const trimmed = input.trim();
    if (!trimmed) return;
    const buildArgMatch = trimmed.match(/^\/build\s+(.+)$/i);
    if (buildArgMatch) {
      setInput("");
      setPopupKind("none");
      onQuickAction("builds", buildArgMatch[1].trim());
      return;
    }
    const exactSlash = SLASH_COMMANDS.find((c) => c.cmd === trimmed);
    if (exactSlash) {
      selectSlash(exactSlash);
      return;
    }
    setInput("");
    setHistCursor(-1);
    setPopupKind("none");
    if (sending) {
      if (!forceQueue && onSteerLive) {
        onSteerLive(trimmed);
        return;
      }
      if (onQueuePrompt) {
        onQueuePrompt(trimmed);
        onToast("已加入待发送队列，当前轮完成后自动执行");
      }
      return;
    }
    onSend(trimmed);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.nativeEvent as any).isComposing) return;

    if (popupKind !== "none") {
      const listLen = popupKind === "slash" ? filteredSlash.length : mentionItems.length;
      if (e.key === "ArrowDown" && listLen > 0) {
        e.preventDefault();
        setPopupIdx((i) => (i + 1) % listLen);
        return;
      }
      if (e.key === "ArrowUp" && listLen > 0) {
        e.preventDefault();
        setPopupIdx((i) => (i - 1 + listLen) % listLen);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setPopupKind("none");
        return;
      }
      if ((e.key === "Enter" || e.key === "Tab") && listLen > 0) {
        e.preventDefault();
        if (popupKind === "slash") selectSlash(filteredSlash[popupIdx] || filteredSlash[0]);
        else selectMention(mentionItems[popupIdx] || mentionItems[0]);
        return;
      }
    }

    // Terminal / Claude Code style Up/Down prompt history recall when caret is on first/last line
    if (e.key === "ArrowUp" && !e.shiftKey && !e.ctrlKey && !e.metaKey && userHistory.length > 0) {
      const ta = e.currentTarget;
      const atStart = ta.selectionStart === 0 && ta.selectionEnd === 0;
      if (input.length === 0 || (histCursor >= 0 && atStart)) {
        e.preventDefault();
        if (histCursor < 0) draftBeforeHistRef.current = input;
        const nextIdx = histCursor < 0 ? userHistory.length - 1 : Math.max(0, histCursor - 1);
        setHistCursor(nextIdx);
        setInput(userHistory[nextIdx]);
        return;
      }
    }
    if (e.key === "ArrowDown" && !e.shiftKey && !e.ctrlKey && !e.metaKey && histCursor >= 0) {
      const ta = e.currentTarget;
      const atEnd = ta.selectionStart === input.length && ta.selectionEnd === input.length;
      if (atEnd) {
        e.preventDefault();
        if (histCursor + 1 >= userHistory.length) {
          setHistCursor(-1);
          setInput(draftBeforeHistRef.current);
        } else {
          const nextIdx = histCursor + 1;
          setHistCursor(nextIdx);
          setInput(userHistory[nextIdx]);
        }
        return;
      }
    }

    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  };

  const modeLabel = mode === "agent" ? "Agent" : mode === "plan" ? "Plan" : "Ask";
  const showChatDropOverlay = dragOver || Boolean(pointerDropItem);

  return (
    <section
      className={`chat-pane ${showChatDropOverlay ? "is-drop-target" : ""}`}
      style={{ width: `${widthPercent}%` }}
      onDragEnter={(e) => {
        e.preventDefault();
        dragDepthRef.current += 1;
        setDragOver(true);
      }}
      onDragOver={(e) => {
        e.preventDefault();
        if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
        if (!dragOver) setDragOver(true);
      }}
      onDragLeave={(e) => {
        e.preventDefault();
        dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
        if (dragDepthRef.current === 0) setDragOver(false);
      }}
      onDrop={handleDrop}
    >
      {showChatDropOverlay && (
        <div className="chat-drop-overlay" aria-hidden="true">
          <div className="chat-drop-pill">
            <ImagePlus size={16} color="var(--accent)" />
            <span>
              {pointerDropItem
                ? `松开即可将「${pointerDropItem.name}」加入对话`
                : "松开即可将画布文件或图片加入对话"}
            </span>
          </div>
        </div>
      )}
      <div className="chat-subbar">
        <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          <span className="chat-subbar-title">{activeSession?.title || "新对话"}</span>
          <span className={`mode-badge ${mode}`}>{modeLabel}</span>
        </div>
        <button className="btn btn-ghost btn-sm" onClick={() => onQuickAction("new")} title="新建对话 (Ctrl+N)">
          <Plus size={13} /> 新对话
        </button>
      </div>

      <div className="chat-feed" ref={feedRef} onScroll={handleFeedScroll}>
        {messages.length === 0 && (
          <div className="welcome-wrap minimal">
            <img src="/icon.png" alt="造梦工坊" style={{ width: 38, height: 38, borderRadius: 10, display: "block" }} />
            <div className="welcome-title">今天想先打磨哪部分？</div>
            <div className="welcome-sub">
              直接发指令，或从画布拖文件进来 · <code className="mono">{modKeyLabel}V</code> 贴图 · <code className="mono">@</code> 引代码 · <code className="mono">/</code> 快捷命令
            </div>
            <div className="welcome-pills">
              <button className="welcome-pill" onClick={() => onQuickAction("capture")}>
                <Camera size={12} /> 抓取实机画面
              </button>
              <button className="welcome-pill" onClick={() => onOpenMapWizard ? onOpenMapWizard() : onQuickAction("capture")}>
                <Sparkles size={12} /> 按效果图建图
              </button>
              <button className="welcome-pill" onClick={() => onQuickAction("playtest")}>
                <Play size={12} /> Playtest 玩法检验
              </button>
            </div>
          </div>
        )}

        {messages.map((m, idx) => (
          <div key={m.id} className={`msg-block ${m.role}`}>
            <div className="msg-head">
              <div className="msg-author">
                <span className="msg-author-dot" />
                <span>{m.role === "user" ? "你" : "造梦工坊 AI"}</span>
              </div>
              <div style={{ display: "flex", alignItems: "center" }}>
                <span className="msg-time">{m.created_at?.slice(11, 19)}</span>
                <div className="msg-hover-bar">
                  <button
                    className="btn btn-ghost btn-icon sm"
                    title="复制内容"
                    onClick={() => {
                      navigator.clipboard?.writeText(m.content).catch(() => {});
                      setCopiedMsgId(m.id);
                      setTimeout(() => setCopiedMsgId(""), 1300);
                    }}
                  >
                    {copiedMsgId === m.id ? <Check size={11} color="var(--green)" /> : <Copy size={11} />}
                  </button>
                  {m.role === "user" && (
                    <>
                      <button
                        className="btn btn-ghost btn-icon sm"
                        title="载回输入框编辑重发"
                        onClick={() => {
                          setInput(m.content);
                          textareaRef.current?.focus();
                          onToast("已载入输入框，可直接修改后重发");
                        }}
                      >
                        <Pencil size={11} />
                      </button>
                      <button
                        className="btn btn-ghost btn-icon sm"
                        title="重新发送该指令"
                        disabled={sending}
                        onClick={() => onSend(m.content)}
                      >
                        <RotateCcw size={11} />
                      </button>
                    </>
                  )}
                  {m.role === "assistant" && idx > 0 && messages[idx - 1]?.role === "user" && (
                    <button
                      className="btn btn-ghost btn-icon sm"
                      title="换当前选中模型重新生成本轮回复"
                      disabled={sending}
                      onClick={() => onSend(messages[idx - 1].content)}
                    >
                      <RotateCcw size={11} />
                    </button>
                  )}
                </div>
              </div>
            </div>

            {m.picks && m.picks.length > 0 && (
              <div className="chip-bar" style={{ marginBottom: 2 }}>
                {m.picks.map((p) => {
                  const lbl =
                    p.anchor?.primary?.ownerModel?.name ||
                    p.anchor?.primary?.hitInstance?.name ||
                    p.anchor?.hitMesh?.name ||
                    `(${p.u.toFixed(2)}, ${p.v.toFixed(2)})`;
                  const pos = p.anchor?.primary?.worldPosition || p.anchor?.hitMesh?.localPosition;
                  return (
                    <div key={p.id} className="ctx-chip pick">
                      {p.cropUrl && <img src={p.cropUrl} alt={lbl} />}
                      <span>
                        <strong>{lbl}</strong>
                        {pos ? ` (${pos[0]}, ${pos[1]}, ${pos[2]})` : ""}
                      </span>
                    </div>
                  );
                })}
              </div>
            )}

            {m.tool_events && m.tool_events.length > 0 && <ToolTimeline events={m.tool_events} />}

            <RichMessageBody text={m.content} />

            {m.role === "assistant" &&
              (m.id.startsWith("err_") || m.content.startsWith("执行出错")) &&
              !sending && (() => {
                const prevUser = [...messages.slice(0, idx)].reverse().find((x) => x.role === "user");
                return (
                  <div className="msg-error-bar">
                    {prevUser && (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        onClick={() => onSend(prevUser.content)}
                      >
                        <RotateCcw size={11} /> 一键重试
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={onManageProviders}
                    >
                      <SlidersHorizontal size={11} /> 检查代理 / 切换模型
                    </button>
                  </div>
                );
              })()}

            {m.snapshot && (
              <div className="msg-snap-card" onClick={() => onOpenSnapshot(m.snapshot!)}>
                <img src={m.snapshot.imageUrl} alt={m.snapshot.title} />
                <div className="msg-snap-foot">
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <Camera size={12} /> {m.snapshot.title}
                  </span>
                  <span style={{ color: "var(--accent)", fontWeight: 600 }}>点图直接指哪改哪 →</span>
                </div>
              </div>
            )}

            {m.role === "assistant" &&
              idx === messages.length - 1 &&
              !sending &&
              !dismissedDecisionIds[m.id] &&
              ((m.tool_events && m.tool_events.length > 0) || Boolean(m.snapshot)) && (() => {
                const cpEv = [...(m.tool_events || [])].reverse().find((e) => e.checkpoint_id);
                const cpId = cpEv?.checkpoint_id || "";
                return (
                  <div className="msg-decision-bar">
                    <button
                      type="button"
                      className="decision-btn ok"
                      onClick={() => {
                        setDismissedDecisionIds((prev) => ({ ...prev, [m.id]: true }));
                        onToast("已确认本次效果");
                      }}
                    >
                      <ThumbsUp size={11} /> 满意
                    </button>
                    <button
                      type="button"
                      className="decision-btn"
                      onClick={() => {
                        setInput("继续优化刚刚的修改：");
                        textareaRef.current?.focus();
                      }}
                    >
                      <Pencil size={11} /> 继续微调
                    </button>
                    {cpId && onUndoCheckpoint && (
                      <button
                        type="button"
                        className="decision-btn undo"
                        disabled={undoingCpId === cpId}
                        onClick={async () => {
                          setUndoingCpId(cpId);
                          try {
                            await onUndoCheckpoint(cpId);
                            setDismissedDecisionIds((prev) => ({ ...prev, [m.id]: true }));
                          } finally {
                            setUndoingCpId("");
                          }
                        }}
                        title="像 Ctrl+Z 一样一键撤回本轮代码修改"
                      >
                        {undoingCpId === cpId ? <Loader2 size={11} className="spin" /> : <Undo2 size={11} />}
                        一键撤回
                      </button>
                    )}
                  </div>
                );
              })()}
          </div>
        ))}

        {sending && (
          <div className="msg-block assistant">
            <div className="live-progress-card">
              <div className="msg-head">
                <div className="msg-author">
                  <Loader2 size={13} className="spin" color="var(--accent)" />
                  <span style={{ color: "var(--ink)" }}>{liveStatus || "正在实时流式执行…"}</span>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <span className="mono" style={{ fontSize: 11, color: "var(--cyan)" }}>
                    已耗时 {String(Math.floor(elapsedSec / 60)).padStart(2, "0")}:{String(elapsedSec % 60).padStart(2, "0")}
                  </span>
                  <button className="btn btn-danger-ghost btn-sm" onClick={onStop}>
                    <Square size={10} fill="currentColor" /> 中断
                  </button>
                </div>
              </div>
              {liveStages.length > 0 && (
                <div className="wf-stage-strip">
                  {liveStages.map((st) => (
                    <span
                      key={st.id}
                      className={`wf-stage-dot ${st.status}`}
                      title={`阶段 ${st.index}: ${st.title} (${st.status})`}
                    >
                      {st.status === "done" ? "✓" : st.status === "in_progress" ? "●" : st.status === "needs_you" ? "?" : st.index} {st.title}
                    </span>
                  ))}
                </div>
              )}
              {(liveRoute || liveGate || liveCritic || liveSteers.length > 0) && (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 4 }}>
                  {liveRoute && (
                    <span className={`wf-tag ${liveRoute.resolved === "continuous" ? "auto" : ""}`} title={liveRoute.reason || ""}>
                      {liveRoute.autoRouted
                        ? `自动 → ${liveRoute.resolved === "continuous" ? "持续" : "快速"}`
                        : liveRoute.resolved === "continuous"
                        ? "持续模式"
                        : "快速模式"}
                    </span>
                  )}
                  {liveGate && (
                    <span className={`wf-tag ${liveGate.status === "passed" ? "ok" : liveGate.status === "checking" ? "" : "warn"}`}>
                      <ShieldCheck size={10} /> {liveGate.detail}
                    </span>
                  )}
                  {liveCritic && liveCritic.score !== undefined && (
                    <span className={`wf-tag ${liveCritic.pass ? "ok" : "warn"}`}>
                      冷眼评审 {liveCritic.score}/10
                    </span>
                  )}
                  {liveSteers.map((st, si) => (
                    <span key={si} className="wf-tag steer">
                      ↳ 已插话：{st.slice(0, 28)}
                    </span>
                  ))}
                </div>
              )}
              {liveTools.length > 0 && (
                <div className="tool-timeline-list" style={{ borderTop: "1px solid var(--border)", padding: "6px 0 0" }}>
                  {liveTools.map((t, i) => (
                    <div key={i} className="tool-step">
                      {t.status === "running" ? (
                        <Loader2 size={11} className="spin" color="var(--cyan)" />
                      ) : (
                        <span style={{ color: t.status === "ok" ? "var(--green)" : "var(--pin)", fontWeight: 700 }}>
                          {t.status === "ok" ? "✓" : "✗"}
                        </span>
                      )}
                      <span className="tool-step-name">{t.tool}</span>
                      <span style={{ fontSize: 10.5, color: "var(--ink-3)" }}>
                        {t.status === "running" ? "执行中…" : t.status === "ok" ? "完成" : "失败"}
                      </span>
                    </div>
                  ))}
                </div>
              )}
              {liveText ? (
                <RichMessageBody text={liveText} />
              ) : liveTools.length === 0 ? (
                <div className="thinking-skeleton" aria-hidden="true">
                  <div className="shimmer-box" style={{ width: "88%" }} />
                  <div className="shimmer-box" style={{ width: "68%" }} />
                  <div className="shimmer-box" style={{ width: "46%" }} />
                </div>
              ) : null}
            </div>
          </div>
        )}
        <div ref={endRef} />
      </div>

      <button
        type="button"
        className={`scroll-bottom-pill ${showScrollBottom ? "visible" : ""}`}
        onClick={() => endRef.current?.scrollIntoView({ behavior: "smooth" })}
        title="平滑回到底部"
      >
        <ChevronDown size={13} />
        <span>{sending ? "跟随实时输出" : "回到底部"}</span>
      </button>

      {/* Composer with Genex Multi-Model Picker + Effort + Paste/Drop Image */}
      <div className="composer-area">
        {popupKind === "mention" && (
          <div className="auto-popup">
            <div className="auto-popup-head">
              <span>@ 引用项目文件或脚本</span>
              <span>↑↓ 选择 · Enter 挂载</span>
            </div>
            {mentionItems.length === 0 ? (
              <div style={{ padding: 10, fontSize: 11.5, color: "var(--ink-3)" }}>无匹配文件</div>
            ) : (
              mentionItems.map((f, idx) => (
                <button
                  key={f.path}
                  className={`auto-row ${idx === popupIdx ? "active" : ""}`}
                  onMouseEnter={() => setPopupIdx(idx)}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    selectMention(f);
                  }}
                >
                  <FileCode2 size={13} color="var(--accent)" style={{ flexShrink: 0 }} />
                  <span style={{ fontWeight: 500, flexShrink: 0 }}>{f.name}</span>
                  <span className="auto-row-path">{f.path}</span>
                </button>
              ))
            )}
          </div>
        )}

        {popupKind === "slash" && filteredSlash.length > 0 && (
          <div className="auto-popup">
            <div className="auto-popup-head">
              <span>/ 快捷指令</span>
              <span>Enter 立即执行</span>
            </div>
            {filteredSlash.map((c, idx) => (
              <button
                key={c.cmd}
                className={`auto-row ${idx === popupIdx ? "active" : ""}`}
                onMouseEnter={() => setPopupIdx(idx)}
                onMouseDown={(e) => {
                  e.preventDefault();
                  selectSlash(c);
                }}
              >
                {c.icon}
                <span className="mono" style={{ fontWeight: 600, color: "var(--ink)", width: 92, flexShrink: 0 }}>
                  {c.label}
                </span>
                <span style={{ fontSize: 11.5, color: "var(--ink-3)" }}>{c.desc}</span>
              </button>
            ))}
          </div>
        )}

        {queuedPrompts.length > 0 && (
          <div className="queue-bar">
            <span className="queue-label">待发队列 ({queuedPrompts.length})</span>
            <div style={{ display: "flex", flexDirection: "column", gap: 4, flex: 1, minWidth: 0 }}>
              {queuedPrompts.map((qp, idx) => (
                <div key={`${idx}_${qp.slice(0, 12)}`} className="queue-item">
                  <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {idx + 1}. {qp}
                  </span>
                  {onRemoveQueued && (
                    <button className="btn btn-ghost btn-icon sm" style={{ width: 18, height: 18 }} onClick={() => onRemoveQueued(idx)}>
                      <X size={10} />
                    </button>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        <div
          className={`composer-shell ${showChatDropOverlay ? "drag-over" : ""} ${sending ? "is-thinking" : ""}`}
        >
          {(attachedPicks.length > 0 || mentionedFiles.length > 0) && (
            <div className="chip-bar">
              {attachedPicks.map(({ pick, focusedPartPaths }) => {
                const name =
                  pick.anchor?.primary?.ownerModel?.name ||
                  pick.anchor?.primary?.hitInstance?.name ||
                  pick.anchor?.hitMesh?.name ||
                  "参考图/选区";
                const pos = pick.anchor?.primary?.worldPosition || pick.anchor?.hitMesh?.localPosition;
                return (
                  <div key={pick.id} className="ctx-chip pick">
                    {pick.cropUrl && <img src={pick.cropUrl} alt={name} />}
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 210 }}>
                      <strong>{name}</strong>
                      {pos ? ` (${pos[0]}, ${pos[1]}, ${pos[2]})` : ""}
                      {focusedPartPaths.length > 0 ? ` · ${focusedPartPaths.length}件` : ""}
                    </span>
                    <button onClick={() => onRemovePick(pick.id)} title="移除空间锚点/参考图">
                      <X size={11} />
                    </button>
                  </div>
                );
              })}

              {mentionedFiles.map((fp) => {
                const isImgFile = /\.(png|jpe?g|webp|gif)$/i.test(fp);
                return (
                  <div key={fp} className="ctx-chip file" title={fp}>
                    {isImgFile && projectId ? (
                      <img src={api.thumbUrl(fp, projectId, 80)} alt={fp} />
                    ) : (
                      <FileCode2 size={12} />
                    )}
                    <span style={{ maxWidth: 180, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      @{fp.split("/").slice(-1)[0]}
                    </span>
                    <button onClick={() => onRemoveMentionFile(fp)} title="移除引用文件">
                      <X size={11} />
                    </button>
                  </div>
                );
              })}
            </div>
          )}

          <textarea
            ref={textareaRef}
            className="composer-input"
            placeholder={
              sending
                ? "AI 执行中… 直接输入并按 Enter 实时插话纠偏（不中断任务）…"
                : attachedPicks.length > 0
                ? "描述对已锁定三维位置/参考图的修改要求…（Enter 发送）"
                : `输入指令，或直接从画布拖入文件 · ${modKeyLabel}V 贴图 · ↑ 回溯上条`
            }
            value={input}
            onChange={(e) => {
              setHistCursor(-1);
              setInput(e.target.value);
            }}
            onPaste={handlePaste}
            onKeyDown={handleKeyDown}
          />

          <input
            ref={fileInputRef}
            type="file"
            accept="image/*"
            style={{ display: "none" }}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) readImageFile(f);
              e.target.value = "";
            }}
          />

          <div className={`composer-adv-wrap ${showAdvancedBar ? "open" : ""}`}>
            <div>
              <div className="composer-adv-row">
                <PopoverMenu
                  value={mode}
                  options={MODE_OPTIONS}
                  onChange={onChangeMode}
                  direction="up"
                  bordered
                  title="切换 Agent / Plan / Ask 模式"
                />
                {mode === "agent" && (
                  <div
                    className="speed-pill"
                    title="自动：小改走快速省额度、大活自动切持续；快速：单轮极速+硬门禁；持续：分阶段推进+自动存档点+独立冷眼评审"
                  >
                    {speedGlider.width > 0 && (
                      <span
                        className="speed-pill-glider"
                        style={{
                          transform: `translateX(${speedGlider.left}px)`,
                          width: speedGlider.width,
                        }}
                      />
                    )}
                    <button
                      ref={(el) => { speedBtnRefs.current.auto = el; }}
                      type="button"
                      className={speed === "auto" ? "active" : ""}
                      onClick={() => onChangeSpeed("auto")}
                    >
                      自动
                    </button>
                    <button
                      ref={(el) => { speedBtnRefs.current.fast = el; }}
                      type="button"
                      className={speed === "fast" ? "active" : ""}
                      onClick={() => onChangeSpeed("fast")}
                    >
                      快速
                    </button>
                    <button
                      ref={(el) => { speedBtnRefs.current.continuous = el; }}
                      type="button"
                      className={speed === "continuous" ? "active" : ""}
                      onClick={() => onChangeSpeed("continuous")}
                    >
                      持续
                    </button>
                  </div>
                )}
                {activeGroup?.supportsEffort && (
                  <PopoverMenu
                    value={effort}
                    options={EFFORT_OPTIONS}
                    onChange={onChangeEffort}
                    direction="up"
                    prefixIcon={<Gauge size={11} color="var(--ink-3)" />}
                    title="调整推理思考强度"
                  />
                )}
                <button
                  type="button"
                  className="btn btn-ghost btn-icon sm"
                  title="插入 @ 引用项目文件"
                  onClick={() => {
                    setInput((prev) => `${prev}${prev && !prev.endsWith(" ") ? " " : ""}@`);
                    textareaRef.current?.focus();
                  }}
                >
                  <AtSign size={13} />
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-icon sm"
                  title="打开 / 快捷斜杠指令"
                  onClick={() => {
                    setInput("/");
                    textareaRef.current?.focus();
                  }}
                >
                  <Slash size={12} />
                </button>
              </div>
            </div>
          </div>

          <div className="composer-bar">
            <div className="composer-bar-left" style={{ flexWrap: "wrap" }}>
              <ModelPicker
                groups={modelCatalog}
                provider={provider}
                model={model}
                loading={loadingCatalog}
                onSelect={onSelectModel}
                onRefresh={onRefreshCatalog}
                onManageProviders={onManageProviders}
              />
              <button
                type="button"
                className="btn btn-ghost btn-icon sm"
                title="上传或 Ctrl+V 粘贴参考图"
                onClick={() => fileInputRef.current?.click()}
              >
                <ImagePlus size={13} />
              </button>
              <button
                type="button"
                className={`btn btn-ghost btn-sm ${showAdvancedBar ? "active-subtle" : ""}`}
                style={{ height: 24, padding: "0 7px", fontSize: 11, color: showAdvancedBar ? "var(--ink)" : "var(--ink-3)" }}
                title="展开/收起高级控制（模式 / 自动·快速·持续 / 推理强度 / @ /）"
                onClick={() => setShowAdvancedBar((v) => !v)}
              >
                <SlidersHorizontal size={11} />
                <span>高级</span>
                {!showAdvancedBar && (mode !== "agent" || speed !== "auto") && (
                  <span className="wf-tag auto" style={{ padding: "0 4px", fontSize: 9.5 }}>
                    {mode !== "agent" ? modeLabel : speed === "continuous" ? "持续" : "快速"}
                  </span>
                )}
              </button>
            </div>

            <div className="composer-bar-right">
              {activeSession?.cli_conversation_id && provider.startsWith("cli_") && (
                <span
                  className="model-badge-mini"
                  style={{ color: "var(--green)", borderColor: "rgba(34,197,94,0.35)" }}
                  title={`已绑定 CLI 原生会话续接：${activeSession.cli_conversation_id}`}
                >
                  续接中
                </span>
              )}
              {sending ? (
                <>
                  {input.trim() && onSteerLive && (
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={() => submit(false)}
                      title="实时插话纠偏：直接注入当前正在执行的 Agent"
                    >
                      <Send size={10} /> 插话
                    </button>
                  )}
                  {input.trim() && onQueuePrompt && (
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() => submit(true)}
                      title="加入待发送队列，等本轮结束后执行"
                    >
                      + 排队
                    </button>
                  )}
                  <button type="button" className="btn btn-danger-ghost btn-sm" onClick={onStop} title="立即终止模型与子进程">
                    <Square size={10} fill="currentColor" /> 停止
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  style={{ padding: "0 10px" }}
                  onClick={() => submit(false)}
                  disabled={!input.trim()}
                  title="Enter 发送（Shift+Enter 换行）"
                >
                  <ArrowUp size={13} /> 发送
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
};
