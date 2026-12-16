import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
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
  MessageSquare,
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
import { MarkdownRenderer } from "./MarkdownRenderer";
import { ModelPicker } from "./ModelPicker";
import { PopoverMenu } from "./PopoverMenu";
import type {
  AgentMode,
  AttachedPickDraft,
  ChatMessage,
  DecisionCardData,
  EffortLevel,
  LiveToolItem,
  ModelCatalogGroup,
  SearchFileItem,
  Session,
  Snapshot,
  SpatialPick,
  ToolEventItem,
  TurnMetrics,
  WorkflowDomainId,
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
  workflowDomain: WorkflowDomainId;
  lastDetectedDomain?: { id: WorkflowDomainId; label: string; shortLabel: string; icon: string } | null;
  attachedPicks: AttachedPickDraft[];
  mentionedFiles: string[];
  sending: boolean;
  liveStatus: string;
  liveText: string;
  liveThinking?: string;
  liveTools: LiveToolItem[];
  liveStages?: WorkflowStage[];
  liveRoute?: {
    requested: string;
    resolved: string;
    microFast?: boolean;
    lane?: string;
    autoRouted?: boolean;
    reason?: string;
    domain?: WorkflowDomainId;
    domainLabel?: string;
    domainShortLabel?: string;
    domainIcon?: string;
    domainLocked?: boolean;
  } | null;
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
  onChangeWorkflowDomain: (d: WorkflowDomainId) => void;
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
  onRetryMessage?: (userMsg: ChatMessage) => void;
  onRestoreToComposer?: (userMsg: ChatMessage) => void;
  onInspectPick?: (pick: SpatialPick, focusedPartPaths?: string[]) => void;
  onStop: () => void;
  onUndoCheckpoint?: (checkpointId: string) => Promise<void> | void;
  onSwitchToGeminiWeb?: () => void;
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

const WORKFLOW_DOMAIN_OPTIONS: Array<{ value: WorkflowDomainId; label: string; sub: string }> = [
  { value: "auto", label: "🧭 自动工种", sub: "按指令自动识别并切入专属工作流与规则" },
  { value: "character_outfit", label: "🎭 角色服饰", sub: "人物/怪物/盔甲/Cloth Sim：分部件母版锁定精雕" },
  { value: "scene_prop_foliage", label: "🏛️ 场景建模", sub: "建筑套件/道具/树木山石：Sculta 硬表面 vs Blender 植被" },
  { value: "map_level", label: "🗺️ 地图构建", sub: "光影氛围、地形起伏、批量贴地与悬空白模体检" },
  { value: "gameplay_system", label: "⚙️ 玩法系统", sub: "服务端权威、静态 0 错、防外挂压测与 Playtest" },
  { value: "ui_hud", label: "📱 UI 交互", sub: "纯 Scale 响应式与 PC/手机横竖/平板四屏越界体检" },
  { value: "animation_vfx", label: "🎞️ 动作特效", sub: "21-27 骨权重、步态连招、粒子与 8 帧 WebP 验收" },
  { value: "debug_qa_opt", label: "🩺 排查质检", sub: "抓证定位、最小侵入修复与专项回归门禁" },
  { value: "design_orchestration", label: "📐 总控规划", sub: "跨工种大需求先拍板拆解，再分流并行推进" },
];

function describeToolAction(rawTool: string): { label: string; icon: React.ReactNode } {
  const t = (rawTool || "").trim();
  const low = t.toLowerCase();
  if (low === "model_part_sculpt") return { label: "分部件精雕与母版锁定", icon: <Box size={11} /> };
  if (low === "studio_scene_graph") return { label: "读取场景空间图谱", icon: <Box size={11} /> };
  if (low === "studio_execute_luau") return { label: "执行 Studio 脚本", icon: <Terminal size={11} /> };
  if (low === "studio_apply_scene_patch") return { label: "批量修改场景", icon: <Wand2 size={11} /> };
  if (low === "studio_capture_snapshot") return { label: "抓取实机快照", icon: <Camera size={11} /> };
  if (low === "studio_isolate_render_model") return { label: "四视图隔离棚拍", icon: <Box size={11} /> };
  if (low === "studio_capture_motion_preview") return { label: "采集动态多帧预览", icon: <Play size={11} /> };
  if (low === "studio_verify_gameplay") return { label: "Playtest 实机验证", icon: <Play size={11} /> };
  if (low === "studio_evidence_packet") return { label: "几何与色差体检", icon: <ShieldCheck size={11} /> };
  if (low === "studio_audit_scene") return { label: "场景体检扫描", icon: <ShieldCheck size={11} /> };
  if (low === "studio_sync_script") return { label: "同步脚本至 Studio", icon: <FileCode2 size={11} /> };
  if (low === "studio_save_place" || low === "studio_stage_save" || low === "studio_auto_save") {
    return { label: "保存 Studio 场景", icon: <Archive size={11} /> };
  }
  if (low === "read_file") return { label: "读取文件", icon: <FileCode2 size={11} /> };
  if (low === "list_files") return { label: "浏览目录", icon: <FolderOpen size={11} /> };
  if (low === "write_file" || low === "edit_file") return { label: "编辑文件", icon: <Pencil size={11} /> };
  if (low === "read_image") return { label: "查看视觉图像", icon: <ImagePlus size={11} /> };
  if (low === "sculta_eval" || low === "forma_eval") return { label: "Sculta 3D 建模", icon: <Box size={11} /> };
  if (low === "blender_run") return { label: "Blender 建模渲染", icon: <Box size={11} /> };
  if (low === "inspect_glb") return { label: "检查 GLB 网格", icon: <Box size={11} /> };
  if (low.startsWith("qa_check_")) return { label: "QA 质检", icon: <ShieldCheck size={11} /> };
  if (low === "checkpoint") return { label: "安全存档点", icon: <Archive size={11} /> };
  if (low.startsWith("finish_gate:")) return { label: "硬验收门禁", icon: <ShieldCheck size={11} /> };
  if (low.startsWith("visual_critic:")) return { label: "冷眼视觉评审", icon: <Sparkles size={11} /> };
  if (low.startsWith("build_")) return { label: "同步构建进度", icon: <Wand2 size={11} /> };
  if (low.startsWith("studio_")) return { label: t.replace(/^studio_/, "Studio · "), icon: <Zap size={11} /> };
  return { label: t || "执行操作", icon: <Terminal size={11} /> };
}

function summarizeToolOutput(raw?: string): string {
  const s = (raw || "").trim();
  if (!s) return "";
  if (s.startsWith("{") && s.endsWith("}")) {
    try {
      const obj = JSON.parse(s);
      if (typeof obj?.error === "string" && obj.error.trim()) return obj.error.trim().slice(0, 140);
      if (typeof obj?.summary === "string" && obj.summary.trim()) return obj.summary.trim().slice(0, 140);
      if (typeof obj?.result === "string" && obj.result.trim()) return obj.result.trim().slice(0, 140);
      if (obj?.saved === true) return "已保存";
      if (obj?.visionAttached === true) {
        const cnt = typeof obj?.object_count === "number" ? ` · ${obj.object_count} 对象` : "";
        return `画面已回传视觉上下文${cnt}`;
      }
      if (obj?.mutated === true) return "已写入场景改动";
      if (obj?.mutated === false) return "只读查询完成";
      if (obj?.ok === true) return "执行完成";
    } catch {
      // fall through
    }
  }
  return s.length > 140 ? `${s.slice(0, 140)}…` : s;
}

function fmtTokens(n: number | undefined | null): string {
  const v = Number(n || 0);
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 10_000) return `${(v / 1_000).toFixed(1)}k`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(2)}k`;
  return String(Math.round(v));
}

function fmtDuration(sec: number | undefined | null): string {
  const v = Number(sec ?? 0);
  if (!Number.isFinite(v) || v < 0) return "0s";
  if (v < 60) return `${v.toFixed(v < 10 ? 1 : 0)}s`;
  const m = Math.floor(v / 60);
  const s = Math.round(v % 60);
  return `${m}m ${s}s`;
}

function fmtUsd(usd: number | null | undefined): string {
  if (usd === null || usd === undefined || !Number.isFinite(usd)) return "";
  if (usd === 0) return "$0.00";
  if (usd < 0.0001) return "<$0.0001";
  if (usd < 0.01) return `$${usd.toFixed(4)}`;
  if (usd < 1) return `$${usd.toFixed(3)}`;
  return `$${usd.toFixed(2)}`;
}

function providerShortLabel(provider: string): string {
  if (provider === "studio_direct") return "⚡ 直达";
  if (provider === "cli_agy") return "AGY";
  if (provider === "cli_codex") return "Codex";
  if (provider === "cli_claude") return "Claude";
  if (provider === "gemini_api") return "Gemini";
  if (provider === "openai_compat") return "OpenAI";
  if (provider.startsWith("ccswitch:")) return "CCSwitch";
  if (provider.startsWith("custom:")) return "Custom";
  return provider || "AI";
}

function DecisionCard({
  decision,
  answered,
  disabled,
  onChoose,
}: {
  decision: DecisionCardData;
  answered: boolean;
  disabled: boolean;
  onChoose: (label: string, description?: string) => void;
}) {
  const [customVal, setCustomVal] = useState("");
  const [showCustom, setShowCustom] = useState(false);

  return (
    <div className={`decision-card ${answered ? "answered" : ""}`}>
      <div className="decision-card-head">
        <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
          <Sparkles size={13} color="var(--accent)" />
          <span className="decision-card-title">{decision.stepLabel || "请你拍板"}</span>
        </div>
        {answered && <span className="decision-answered-pill">已回应</span>}
      </div>
      {decision.recap && <div className="decision-card-recap">{decision.recap}</div>}
      <div className="decision-card-q">{decision.question}</div>
      <div className="decision-options">
        {(decision.options || []).map((opt, idx) => (
          <button
            key={opt.id || idx}
            type="button"
            className={`decision-option ${opt.recommended ? "recommended" : ""}`}
            disabled={answered || disabled}
            onClick={() => onChoose(opt.label, opt.description)}
          >
            <div className="decision-opt-top">
              <span className="decision-opt-idx mono">{idx + 1}</span>
              <span className="decision-opt-label">{opt.label}</span>
              {opt.recommended && <span className="decision-rec-tag">推荐</span>}
            </div>
            {opt.description && <div className="decision-opt-desc">{opt.description}</div>}
          </button>
        ))}
      </div>
      {decision.allowCustom !== false && !answered && (
        <div className="decision-custom-row">
          {!showCustom ? (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              style={{ fontSize: 11, color: "var(--ink-3)", padding: "0 4px", height: 22 }}
              disabled={disabled}
              onClick={() => setShowCustom(true)}
            >
              <Pencil size={11} /> 或输入其他想法…
            </button>
          ) : (
            <div className="decision-custom-form">
              <input
                className="input"
                placeholder="输入你的自定义方案，Enter 发送"
                value={customVal}
                autoFocus
                disabled={disabled}
                onChange={(e) => setCustomVal(e.target.value)}
                onKeyDown={(e) => {
                  if ((e.nativeEvent as any).isComposing) return;
                  if (e.key === "Enter" && customVal.trim()) {
                    e.preventDefault();
                    onChoose(customVal.trim());
                    setCustomVal("");
                    setShowCustom(false);
                  }
                }}
              />
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={disabled || !customVal.trim()}
                onClick={() => {
                  if (!customVal.trim()) return;
                  onChoose(customVal.trim());
                  setCustomVal("");
                  setShowCustom(false);
                }}
              >
                <ArrowUp size={12} /> 发送
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function ThinkingBlock({ text, live = false }: { text: string; live?: boolean }) {
  const [open, setOpen] = useState(false);
  if (!text.trim()) return null;
  return (
    <div className={`ag-thought ${live ? "live" : ""}`}>
      <button type="button" className="ag-thought-toggle" onClick={() => setOpen((v) => !v)}>
        <Sparkles size={12} className="ag-thought-ico" />
        <span>{live ? "正在深度思考…" : `思考过程 · ${text.length} 字`}</span>
        <span className={`tool-timeline-chevron ${open ? "open" : ""}`}>
          <ChevronRight size={12} />
        </span>
      </button>
      {open && <div className="ag-thought-body">{text}</div>}
    </div>
  );
}

function ToolTimeline({ events }: { events: ToolEventItem[] }) {
  const [open, setOpen] = useState(false);
  const [expandedStep, setExpandedStep] = useState<number | null>(null);
  const okCount = events.filter((e) => e.ok).length;
  const errCount = events.length - okCount;
  const totalToolSec = events.reduce((acc, e) => acc + (typeof e.duration_sec === "number" ? e.duration_sec : 0), 0);
  const last = events[events.length - 1];
  const lastMeta = last ? describeToolAction(last.tool) : null;
  return (
    <div className={`ag-activity ${open ? "open" : ""}`}>
      <button type="button" className="ag-activity-head" onClick={() => setOpen((v) => !v)}>
        <span className={`tool-timeline-chevron ${open ? "open" : ""}`}>
          <ChevronRight size={12} />
        </span>
        <span className="ag-activity-title">
          已执行 {events.length} 步操作
          {errCount > 0 ? <span className="ag-activity-err">（{errCount} 项异常）</span> : null}
          {totalToolSec > 0 ? <span className="ag-activity-meta mono"> · {fmtDuration(totalToolSec)}</span> : null}
        </span>
        {!open && lastMeta && (
          <span className="ag-activity-preview">
            {lastMeta.label}
            {last.detail ? ` · ${last.detail}` : ""}
          </span>
        )}
      </button>
      <div className={`tool-timeline-collapse ${open ? "open" : ""}`}>
        <div>
          <div className="ag-step-rail">
            {events.map((te, i) => {
              const meta = describeToolAction(te.tool);
              const cleanSum = summarizeToolOutput(te.summary);
              const hasRaw = Boolean(te.summary && te.summary.trim());
              const isExp = expandedStep === i;
              return (
                <div key={i} className={`ag-step-row ${te.ok ? "ok" : "err"}`}>
                  <div
                    className="ag-step-main"
                    style={{ cursor: hasRaw ? "pointer" : "default" }}
                    onClick={() => hasRaw && setExpandedStep(isExp ? null : i)}
                  >
                    <span className={`ag-step-dot ${te.ok ? "ok" : "err"}`}>
                      {te.ok ? <Check size={9} strokeWidth={3} /> : <X size={9} strokeWidth={3} />}
                    </span>
                    <span className="ag-step-ico">{meta.icon}</span>
                    <span className="ag-step-label">{meta.label}</span>
                    {(te.detail || (!te.ok && cleanSum)) && (
                      <span className="ag-step-detail mono" title={te.detail || cleanSum}>
                        {te.detail || cleanSum}
                      </span>
                    )}
                    {typeof te.duration_sec === "number" && (
                      <span className="ag-step-dur mono">{fmtDuration(te.duration_sec)}</span>
                    )}
                  </div>
                  {isExp && hasRaw && (
                    <pre className="ag-step-raw" onClick={() => setExpandedStep(null)}>
                      {te.summary}
                    </pre>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}

function MessageTelemetryBar({ metrics, rulesApplied }: { metrics: TurnMetrics; rulesApplied?: string[] }) {
  const hasTokens = metrics.totalTokens > 0 || metrics.inputTokens > 0 || metrics.outputTokens > 0;
  const costStr = fmtUsd(metrics.costUsd);
  const savedStr = metrics.cacheSavedUsd && metrics.cacheSavedUsd > 0.00005 ? fmtUsd(metrics.cacheSavedUsd) : "";
  const cacheStrong = metrics.cacheHitPct >= 40;
  const laneLabel =
    metrics.lane === "micro_direct"
      ? "极速直达"
      : metrics.lane === "micro_fast"
      ? "极速微操"
      : metrics.lane === "continuous"
      ? "持续"
      : "";

  const rateTip = metrics.pricingRate
    ? `估算依据 ${metrics.pricingRate.model} 官方 API 标价：输入 $${metrics.pricingRate.input}/1M · 缓存 $${metrics.pricingRate.cache}/1M · 输出 $${metrics.pricingRate.output}/1M（订阅制按配额计费，此为折合额度参考）`
    : "按模型估算折合 API 额度（订阅制以实际配额为准）";

  return (
    <div className="ag-telemetry">
      <span className="ag-tel-item ag-tel-model" title={`通道：${metrics.provider}${metrics.effort ? ` · 推理强度：${metrics.effort}` : ""}`}>
        <span className="ag-tel-prov">{providerShortLabel(metrics.provider)}</span>
        <span className="mono">{metrics.model}</span>
      </span>

      {laneLabel && (
        <>
          <span className="ag-tel-sep">·</span>
          <span className={`ag-tel-item ${metrics.lane === "micro_direct" ? "amber" : "green"}`}>
            {laneLabel}
          </span>
        </>
      )}

      <span className="ag-tel-sep">·</span>
      <span
        className="ag-tel-item mono"
        title={metrics.ttftSec != null ? `总耗时 ${fmtDuration(metrics.durationSec)} · 首字延迟 ${fmtDuration(metrics.ttftSec)}` : `总耗时 ${fmtDuration(metrics.durationSec)}`}
      >
        {fmtDuration(metrics.durationSec)}
      </span>

      {hasTokens && (
        <>
          <span className="ag-tel-sep">·</span>
          <span
            className="ag-tel-item mono"
            title={`总计 ${metrics.totalTokens.toLocaleString()} tok（新输入 ${metrics.uncachedInputTokens.toLocaleString()} + 缓存读取 ${metrics.cacheReadTokens.toLocaleString()} + 输出 ${metrics.outputTokens.toLocaleString()}${metrics.thinkingTokens ? `，含思考 ${metrics.thinkingTokens.toLocaleString()}` : ""}）`}
          >
            ↑{fmtTokens(metrics.inputTokens)} ↓{fmtTokens(metrics.outputTokens)}
            {metrics.thinkingTokens > 0 ? ` 思${fmtTokens(metrics.thinkingTokens)}` : ""}
          </span>
        </>
      )}

      {hasTokens && (
        <>
          <span className="ag-tel-sep">·</span>
          <span
            className={`ag-tel-item mono ${cacheStrong ? "green" : ""}`}
            title={
              metrics.cacheReadTokens > 0
                ? `提示词缓存命中 ${metrics.cacheReadTokens.toLocaleString()} tok（命中率 ${metrics.cacheHitPct}%）${savedStr ? ` · 节省 ≈ ${savedStr}` : ""}`
                : "本轮未命中缓存（首次请求或缓存未复用）"
            }
          >
            缓存 {metrics.cacheHitPct}%
          </span>
        </>
      )}

      {costStr && (
        <>
          <span className="ag-tel-sep">·</span>
          <span className={`ag-tel-item mono ${metrics.costUsd === 0 ? "green" : "amber"}`} title={rateTip}>
            {metrics.costUsd === 0 ? "$0" : costStr}
          </span>
        </>
      )}

      {rulesApplied && rulesApplied.length > 0 && (
        <>
          <span className="ag-tel-sep">·</span>
          <span className="ag-tel-item purple" title={`已生效规矩：${rulesApplied.join(" / ")}`}>
            规矩×{rulesApplied.length}
          </span>
        </>
      )}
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
  workflowDomain,
  lastDetectedDomain,
  attachedPicks,
  mentionedFiles,
  sending,
  liveStatus,
  liveText,
  liveThinking = "",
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
  onChangeWorkflowDomain,
  onRemovePick,
  onAddMentionFile,
  onRemoveMentionFile,
  onDropCanvasItem,
  onUploadImage,
  onOpenSnapshot,
  onOpenMapWizard,
  onQuickAction,
  onSend,
  onRetryMessage,
  onRestoreToComposer,
  onInspectPick,
  onStop,
  onUndoCheckpoint,
  onSwitchToGeminiWeb,
  onToast,
}) => {
  const [input, setInput] = useState("");
  const [copiedMsgId, setCopiedMsgId] = useState("");
  const [copiedDiagId, setCopiedDiagId] = useState("");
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
  const [showAllLiveTools, setShowAllLiveTools] = useState(false);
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
      setShowAllLiveTools(false);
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
  const stickToBottomRef = useRef<boolean>(true);
  const lastSnappedSessionRef = useRef<string>("");

  const scrollRafRef = useRef<number | null>(null);
  const scrollFeedToBottom = React.useCallback(() => {
    const el = feedRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
    setShowScrollBottom(false);
  }, []);

  const scheduleScrollBottom = React.useCallback(() => {
    if (scrollRafRef.current !== null) return;
    scrollRafRef.current = requestAnimationFrame(() => {
      scrollRafRef.current = null;
      if (stickToBottomRef.current) scrollFeedToBottom();
    });
  }, [scrollFeedToBottom]);

  useEffect(() => () => {
    if (scrollRafRef.current !== null) cancelAnimationFrame(scrollRafRef.current);
  }, []);

  const handleFeedScroll = () => {
    const el = feedRef.current;
    if (!el) return;
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
    stickToBottomRef.current = dist < 90;
    setShowScrollBottom(dist > 160);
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

  // Reset bottom-lock whenever switching sessions
  useEffect(() => {
    stickToBottomRef.current = true;
    lastSnappedSessionRef.current = "";
  }, [activeSession?.id]);

  // Snap to latest message immediately when a session finishes loading or when sending starts
  useLayoutEffect(() => {
    const el = feedRef.current;
    if (!el) return;
    const sid = activeSession?.id || "__default__";
    const isInitialLoadForSession = messages.length > 0 && lastSnappedSessionRef.current !== sid;
    if (isInitialLoadForSession) {
      lastSnappedSessionRef.current = sid;
      stickToBottomRef.current = true;
      scrollFeedToBottom();
      const raf = window.requestAnimationFrame(() => {
        if (stickToBottomRef.current) scrollFeedToBottom();
      });
      const t = window.setTimeout(() => {
        if (stickToBottomRef.current) scrollFeedToBottom();
      }, 90);
      return () => {
        window.cancelAnimationFrame(raf);
        window.clearTimeout(t);
      };
    }
    if (stickToBottomRef.current) {
      scheduleScrollBottom();
    }
  }, [activeSession?.id, messages, liveStatus, liveTools.length, liveStages.length, liveThinking.length, liveText.length]);

  useEffect(() => {
    if (sending) {
      stickToBottomRef.current = true;
      scrollFeedToBottom();
    }
  }, [sending]);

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
    let cancelled = false;
    const t = window.setTimeout(() => {
      api
        .searchFiles(popupQuery, projectId, 12)
        .then((res) => {
          if (!cancelled) setMentionItems(res.items || []);
        })
        .catch(() => {
          if (!cancelled) setMentionItems([]);
        });
    }, 60);
    return () => {
      cancelled = true;
      window.clearTimeout(t);
    };
  }, [popupKind, popupQuery, projectId]);

  // Clear stuck drag overlay if an OS/native drag cancels outside the pane
  useEffect(() => {
    const clearDrag = () => {
      dragDepthRef.current = 0;
      setDragOver(false);
    };
    window.addEventListener("dragend", clearDrag);
    window.addEventListener("drop", clearDrag);
    return () => {
      window.removeEventListener("dragend", clearDrag);
      window.removeEventListener("drop", clearDrag);
    };
  }, []);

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

  const handleCopyDiagnostic = async (m: ChatMessage) => {
    try {
      const res = await api.getMessageDiagnostic(m.id);
      let md = res?.found && res.reportMarkdown ? res.reportMarkdown : "";
      if (!md) {
        const latest = await api.getLatestDiagnostics().catch(() => null);
        if (latest?.latest?.messageId === m.id && latest.reportMarkdown) {
          md = latest.reportMarkdown;
        }
      }
      if (!md) {
        const met = m.meta?.metrics;
        const tools = m.tool_events || [];
        const failed = tools.filter((t) => !t.ok);
        md = [
          `# 造梦工坊 · 历史轮次摘要 (${m.id})`,
          `- 模型：${met ? `${met.provider} / ${met.model}` : "未知"}`,
          met ? `- 耗时：${fmtDuration(met.durationSec)} · Token：${met.totalTokens} · 缓存：${met.cacheHitPct}% · 估算：${fmtUsd(met.costUsd) || "-"}` : "",
          `- 工具调用：${tools.length} 次（失败 ${failed.length} 次）`,
          ...failed.slice(0, 6).map((f) => `  - 失败 \`${f.tool}\`：${f.summary || f.detail || ""}`),
        ]
          .filter(Boolean)
          .join("\n");
      }
      await navigator.clipboard?.writeText(md);
      setCopiedDiagId(m.id);
      setTimeout(() => setCopiedDiagId(""), 1500);
      onToast("已复制本轮诊断报告，发给 Antigravity 即可直接复盘");
    } catch {
      onToast("复制诊断报告失败");
    }
  };

  const prevUserByIdx = useMemo(() => {
    const map: Array<ChatMessage | undefined> = new Array(messages.length);
    let lastUser: ChatMessage | undefined;
    for (let i = 0; i < messages.length; i++) {
      map[i] = lastUser;
      if (messages[i].role === "user") lastUser = messages[i];
    }
    return map;
  }, [messages]);

  const handleFileLinkClick = React.useCallback((filePath: string) => {
    navigator.clipboard?.writeText(filePath).catch(() => {});
    const base = filePath.split(/[\\/]/).pop() || filePath;
    toastRef.current(`已复制文件路径：${base}`);
  }, []);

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
          {onSwitchToGeminiWeb ? (
            <div className="left-mode-switch" role="tablist" aria-label="对话模式切换">
              <button type="button" className="lms-btn active" title="当前：造梦工坊统一对话（Agy / Gemini CLI / Codex / Claude）">
                <MessageSquare size={12} /> 统一对话
              </button>
              <button
                type="button"
                className="lms-btn"
                onClick={onSwitchToGeminiWeb}
                title="原地切到原版 Gemini 网页同窗模式（共享画布、MCP 与项目记忆）"
              >
                <Sparkles size={12} /> Gemini 网页
              </button>
            </div>
          ) : (
            <span className="chat-subbar-title">{activeSession?.title || "新对话"}</span>
          )}
          <span className={`mode-badge ${mode}`}>{modeLabel}</span>
        </div>
        <button className="btn btn-ghost btn-sm" onClick={() => onQuickAction("new")} title="新建对话 (Ctrl+N)">
          <Plus size={13} /> 新对话
        </button>
      </div>

      <div
        className="chat-feed"
        ref={feedRef}
        onScroll={handleFeedScroll}
        onWheel={(e) => {
          if (e.deltaY < 0) stickToBottomRef.current = false;
        }}
      >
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

        {messages.map((m, idx) =>
          m.role === "user" ? (
            <div key={m.id} className="msg-block user ag-user-msg">
              <div className="ag-user-actions">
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
                <button
                  className="btn btn-ghost btn-icon sm"
                  title={
                    m.picks && m.picks.length > 0
                      ? `载回输入框编辑重发（含 ${m.picks.length} 个原图与选区轮廓）`
                      : "载回输入框编辑重发"
                  }
                  onClick={() => {
                    setInput(m.content);
                    onRestoreToComposer?.(m);
                    textareaRef.current?.focus();
                    const pCnt = m.picks?.length || 0;
                    const fCnt = m.meta?.mentionedFiles?.length || 0;
                    const suffix =
                      pCnt > 0 && fCnt > 0
                        ? `（已还原 ${pCnt} 个原图选区轮廓 + ${fCnt} 个引用文件）`
                        : pCnt > 0
                        ? `（已还原 ${pCnt} 个原图与选区轮廓）`
                        : fCnt > 0
                        ? `（已还原 ${fCnt} 个引用文件）`
                        : "";
                    onToast(`已载入输入框${suffix}，可直接修改后重发`);
                  }}
                >
                  <Pencil size={11} />
                </button>
                <button
                  className="btn btn-ghost btn-icon sm"
                  title={
                    m.picks && m.picks.length > 0
                      ? `重新发送该指令（附带原图与 ${m.picks.length} 个选区轮廓）`
                      : "重新发送该指令"
                  }
                  disabled={sending}
                  onClick={() => (onRetryMessage ? onRetryMessage(m) : onSend(m.content))}
                >
                  <RotateCcw size={11} />
                </button>
              </div>

              {((m.picks && m.picks.length > 0) || (m.meta?.mentionedFiles && m.meta.mentionedFiles.length > 0)) && (
                <div className="chip-bar" style={{ marginBottom: 4 }}>
                  {(m.picks || []).map((p) => {
                    const lbl =
                      p.anchor?.primary?.ownerModel?.name ||
                      p.anchor?.primary?.hitInstance?.name ||
                      p.anchor?.hitMesh?.name ||
                      p.anchor?.silhouette?.label ||
                      `(${p.u.toFixed(2)}, ${p.v.toFixed(2)})`;
                    const pos = p.anchor?.primary?.worldPosition || p.anchor?.hitMesh?.localPosition;
                    const hasContour = Boolean(p.anchor?.silhouette?.polygons && p.anchor.silhouette.polygons.length > 0);
                    const subCnt = m.meta?.focusedPartPaths?.length || 0;
                    return (
                      <div
                        key={p.id}
                        className="ctx-chip pick"
                        style={{ cursor: onInspectPick ? "pointer" : undefined }}
                        title="点击在右侧实机视口定位此原图与选中轮廓"
                        onClick={() => onInspectPick?.(p, m.meta?.focusedPartPaths)}
                      >
                        {(p.cropUrl || p.annotatedUrl) && <img src={p.cropUrl || p.annotatedUrl} alt={lbl} />}
                        <span>
                          <strong>{lbl}</strong>
                          {hasContour ? " · 轮廓" : ""}
                          {subCnt > 0 ? ` · ${subCnt}件` : ""}
                          {pos ? ` (${pos[0]}, ${pos[1]}, ${pos[2]})` : ""}
                        </span>
                      </div>
                    );
                  })}
                  {(m.meta?.mentionedFiles || []).map((fp) => (
                    <div key={fp} className="ctx-chip file" title={fp}>
                      <span>@{fp.split("/").pop() || fp}</span>
                    </div>
                  ))}
                </div>
              )}

              <div className="ag-user-text">{m.content}</div>
            </div>
          ) : (
            <div key={m.id} className="msg-block assistant ag-assistant-msg">
              {m.meta?.thinking && <ThinkingBlock text={m.meta.thinking} />}

              {m.tool_events && m.tool_events.length > 0 && <ToolTimeline events={m.tool_events} />}

              <MarkdownRenderer text={m.content} onClickFileLink={handleFileLinkClick} />

              {m.meta?.decision && (
                <DecisionCard
                  decision={m.meta.decision}
                  answered={messages.slice(idx + 1).some((x) => x.role === "user")}
                  disabled={sending}
                  onChoose={(label, desc) => {
                    const text = desc
                      ? `我选择方案「${label}」（${desc}），请按此方案继续执行。`
                      : `我选择「${label}」，请按此方案继续执行。`;
                    onSend(text);
                  }}
                />
              )}

              {(m.id.startsWith("err_") || m.content.startsWith("执行出错")) &&
                !sending && (() => {
                  const prevUser = prevUserByIdx[idx];
                  return (
                    <div className="msg-error-bar">
                      {prevUser && (
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() => (onRetryMessage ? onRetryMessage(prevUser) : onSend(prevUser.content))}
                        >
                          <RotateCcw size={11} />{" "}
                          {prevUser.picks && prevUser.picks.length > 0 ? "一键重试（含原图轮廓）" : "一键重试"}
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
                  <img
                    src={m.snapshot.imageUrl}
                    alt={m.snapshot.title}
                    onLoad={() => {
                      if (stickToBottomRef.current) scrollFeedToBottom();
                    }}
                  />
                  <div className="msg-snap-foot">
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <Camera size={12} /> {m.snapshot.title}
                    </span>
                    <span style={{ color: "var(--accent)", fontWeight: 500 }}>点图指哪改哪 →</span>
                  </div>
                </div>
              )}

              <div className="ag-msg-footer">
                <div className="ag-msg-footer-left">
                  {m.meta?.metrics ? (
                    <MessageTelemetryBar metrics={m.meta.metrics} rulesApplied={m.meta.rulesApplied} />
                  ) : (
                    <span className="ag-tel-item mono">{m.created_at?.slice(11, 16)}</span>
                  )}
                </div>
                <div className="ag-msg-footer-actions">
                  <button
                    className="btn btn-ghost btn-icon sm"
                    title="复制本轮诊断报告（发给 Antigravity 查错优化）"
                    onClick={() => handleCopyDiagnostic(m)}
                  >
                    {copiedDiagId === m.id ? <Check size={12} color="var(--green)" /> : <Activity size={12} />}
                  </button>
                  <button
                    className="btn btn-ghost btn-icon sm"
                    title="复制回复"
                    onClick={() => {
                      navigator.clipboard?.writeText(m.content).catch(() => {});
                      setCopiedMsgId(m.id);
                      setTimeout(() => setCopiedMsgId(""), 1300);
                    }}
                  >
                    {copiedMsgId === m.id ? <Check size={12} color="var(--green)" /> : <Copy size={12} />}
                  </button>
                  {(() => {
                    const prevUser = prevUserByIdx[idx];
                    if (!prevUser) return null;
                    const hasPicks = Boolean(prevUser.picks && prevUser.picks.length > 0);
                    return (
                      <button
                        className="btn btn-ghost btn-icon sm"
                        title={
                          hasPicks
                            ? `换当前模型重新生成（自动附带原图与 ${prevUser.picks!.length} 个选区轮廓）`
                            : "换当前模型重新生成"
                        }
                        disabled={sending}
                        onClick={() => (onRetryMessage ? onRetryMessage(prevUser) : onSend(prevUser.content))}
                      >
                        <RotateCcw size={12} />
                      </button>
                    );
                  })()}
                </div>
              </div>

              {idx === messages.length - 1 &&
                !sending &&
                !m.meta?.decision &&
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
          )
        )}

        {sending && (() => {
          const hiddenLiveCount = showAllLiveTools ? 0 : Math.max(0, liveTools.length - 4);
          const visibleLiveTools = hiddenLiveCount > 0 ? liveTools.slice(-4) : liveTools;
          return (
            <div className="msg-block assistant ag-assistant-msg">
              <div className="ag-live-tray">
                <div className="ag-live-head">
                  <div className="ag-live-focus">
                    <Loader2 size={13} className="spin" color="var(--accent)" style={{ flexShrink: 0 }} />
                    <span>{liveStatus || "正在执行任务…"}</span>
                  </div>
                  <div className="ag-live-controls">
                    <span className="ag-live-timer mono">
                      {String(Math.floor(elapsedSec / 60)).padStart(2, "0")}:{String(elapsedSec % 60).padStart(2, "0")}
                    </span>
                    <button type="button" className="ag-stop-btn" onClick={onStop}>
                      <Square size={9} fill="currentColor" /> 停止
                    </button>
                  </div>
                </div>

                {liveStages.length > 0 && (
                  <div className="ag-stage-checklist">
                    {liveStages.map((st) => (
                      <div key={st.id} className={`ag-stage-item ${st.status}`}>
                        <span className={`ag-stage-mark ${st.status}`}>
                          {st.status === "done" ? (
                            <Check size={9} strokeWidth={3} />
                          ) : st.status === "in_progress" ? (
                            <Loader2 size={9} className="spin" />
                          ) : st.status === "warn" ? (
                            "!"
                          ) : (
                            st.index
                          )}
                        </span>
                        <span className="ag-stage-title">{st.title}</span>
                      </div>
                    ))}
                  </div>
                )}

                {(liveRoute || liveGate || liveCritic || liveSteers.length > 0) && (
                  <div className="ag-live-tags">
                    {liveRoute && liveRoute.domainShortLabel && (
                      <span
                        className="wf-tag auto"
                        title={liveRoute.domainLabel ? `当前专属工作流：${liveRoute.domainLabel}` : ""}
                      >
                        {liveRoute.domainIcon || "🧭"} {liveRoute.domainShortLabel}
                        {liveRoute.domainLocked ? " · 锁定" : ""}
                      </span>
                    )}
                    {liveRoute && (
                      <span className={`wf-tag ${liveRoute.resolved === "continuous" ? "auto" : liveRoute.microFast ? "ok" : ""}`} title={liveRoute.reason || ""}>
                        {liveRoute.lane === "micro_direct"
                          ? "⚡ 极速直达"
                          : liveRoute.microFast
                          ? "⚡ 极速微操"
                          : liveRoute.autoRouted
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

                {liveThinking && <ThinkingBlock text={liveThinking} live />}

                {liveTools.length > 0 && (
                  <div className="ag-live-steps">
                    {hiddenLiveCount > 0 && (
                      <button
                        type="button"
                        className="ag-live-more"
                        onClick={() => setShowAllLiveTools(true)}
                      >
                        展开更早的 {hiddenLiveCount} 步操作（共 {liveTools.length} 步）
                      </button>
                    )}
                    {showAllLiveTools && liveTools.length > 4 && (
                      <button
                        type="button"
                        className="ag-live-more"
                        onClick={() => setShowAllLiveTools(false)}
                      >
                        收起早期步骤，仅看最近 4 步
                      </button>
                    )}
                    <div className="ag-step-rail">
                      {visibleLiveTools.map((t, i) => {
                        const meta = describeToolAction(t.tool);
                        const sum = t.status !== "running" && t.status === "err" ? summarizeToolOutput(t.summary) : "";
                        return (
                          <div key={t.id || i} className={`ag-step-row ${t.status}`}>
                            <div className="ag-step-main">
                              <span className={`ag-step-dot ${t.status}`}>
                                {t.status === "running" ? (
                                  <Loader2 size={9} className="spin" />
                                ) : t.status === "ok" ? (
                                  <Check size={9} strokeWidth={3} />
                                ) : (
                                  <X size={9} strokeWidth={3} />
                                )}
                              </span>
                              <span className="ag-step-ico">{meta.icon}</span>
                              <span className="ag-step-label">{meta.label}</span>
                              {(t.detail || sum) && (
                                <span className="ag-step-detail mono" title={t.detail || sum}>
                                  {t.detail || sum}
                                </span>
                              )}
                              <span className="ag-step-dur mono">
                                {t.status === "running"
                                  ? "运行中"
                                  : typeof t.duration_sec === "number"
                                  ? fmtDuration(t.duration_sec)
                                  : ""}
                              </span>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>

              {liveText ? (
                <MarkdownRenderer text={liveText} onClickFileLink={handleFileLinkClick} />
              ) : liveTools.length === 0 ? (
                <div className="thinking-skeleton" aria-hidden="true">
                  <div className="shimmer-box" style={{ width: "82%" }} />
                  <div className="shimmer-box" style={{ width: "60%" }} />
                </div>
              ) : null}
            </div>
          );
        })()}
        <div ref={endRef} />
      </div>

      <button
        type="button"
        className={`scroll-bottom-pill ${showScrollBottom ? "visible" : ""}`}
        onClick={() => {
          stickToBottomRef.current = true;
          setShowScrollBottom(false);
          endRef.current?.scrollIntoView({ behavior: "smooth" });
        }}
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
              <PopoverMenu
                value={workflowDomain}
                options={
                  workflowDomain === "auto" && lastDetectedDomain
                    ? WORKFLOW_DOMAIN_OPTIONS.map((opt) =>
                        opt.value === "auto"
                          ? { ...opt, label: `🧭 自动·${lastDetectedDomain.shortLabel}` }
                          : opt
                      )
                    : WORKFLOW_DOMAIN_OPTIONS
                }
                onChange={onChangeWorkflowDomain}
                direction="up"
                bordered={workflowDomain !== "auto"}
                title={
                  workflowDomain === "auto"
                    ? lastDetectedDomain
                      ? `自动识别工种（最近：${lastDetectedDomain.icon} ${lastDetectedDomain.label}）· 点击可手动锁定专属工作流`
                      : "自动识别工种工作流 · 点击可手动锁定（角色服饰 / 场景建模 / 地图 / 玩法 / UI / 动作 / 排错）"
                    : "已手动锁定专属工种工作流 · 点击可切换或恢复自动"
                }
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
