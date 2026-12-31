import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { markVisibleStreamText } from "../perfTrace";
import {
  Activity,
  AlertTriangle,
  Archive,
  ArrowUp,
  AtSign,
  Box,
  Camera,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  FileArchive,
  FileCode2,
  FolderOpen,
  GitBranch,
  History,
  ImagePlus,
  Loader2,
  Maximize2,
  Paperclip,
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
  Undo2,
  Users,
  Wand2,
  X,
  Zap,
} from "lucide-react";
import { api } from "../api";
import {
  GAMECRAFT_DRAG_MIME,
  POINTER_DRAG_CHAT_EVENT,
  POINTER_DROP_CHAT_EVENT,
  getActiveDragItem,
  readNativeCanvasDrag,
  setActiveDragItem,
  type GameCraftDragItem,
} from "../dragBridge";
import { MarkdownRenderer } from "./MarkdownRenderer";
import { CodexModelReasoningPicker } from "./CodexModelReasoningPicker";
import { PopoverMenu } from "./PopoverMenu";
import { resolveModelEffortSpec } from "./VendorIcon";
import type {
  AgentMode,
  AttachedPickDraft,
  ChatMessage,
  DecisionCardData,
  EffortLevel,
  IntentResolution,
  LiveSteerEntry,
  OperationReceipt,
  ConflictDiagnostics,
  LiveToolItem,
  ModelCatalogGroup,
  ModelTurnLiveState,
  QuestionCard,
  QuestionCardOption,
  SearchFileItem,
  Session,
  Snapshot,
  SpatialPick,
  TurnDeliverable,
  TurnPhase,
  ToolEventItem,
  TurnMetrics,
  WorkflowDomainId,
  WorkflowSpeed,
  WorkflowStage,
} from "../types";
import {
  canUndoReceipt,
  createInitialModelTurnLiveState,
  executionStatusLabel,
  goalCoverageDisplayLabel,
  mutationStatusLabel,
  receiptTierInfo,
  reduceModelRuntimeEvent,
  requestTurnCancel,
  sanitizeModelStreamDelta,
} from "../runtimeChat";
import { IntentResolutionBanner } from "./IntentResolutionBanner";
import { ChatQuestionCard, QuestionCardHistoryTag } from "./ChatQuestionCard";
import { pickNextCreativeIdea } from "./creativeIdeas";
import {
  AgentModelUpdates,
  AgentTurnActivity,
  AgentTurnHistory,
  summarizeToolDiffStats,
} from "./AgentTimeline";

interface Props {
  projectId: string;
  projectRoot?: string;
  engineKind?: string;
  platformLabel?: string;
  onManageProjects?: () => void;
  onChooseEngine?: (text?: string) => void;
  assetCount?: number;
  onOpenAssets?: () => void;
  canCaptureStudio?: boolean;
  transferDraft?: { projectId: string; sessionId: string; text: string } | null;
  onDraftConsumed?: () => void;
  widthPercent: number;
  pinnedWidthPx?: number | null;
  rightCollapsed?: boolean;
  onExpandRight?: () => void;
  activeSession: Session | null;
  messages: ChatMessage[];
  modelCatalog: ModelCatalogGroup[];
  loadingCatalog?: boolean;
  provider: string;
  model: string;
  effort: EffortLevel;
  mode: AgentMode;
  speed: WorkflowSpeed;
  /** Legacy test/client field. It is ignored by the live composer. */
  workflowDomain?: WorkflowDomainId;
  attachedPicks: AttachedPickDraft[];
  mentionedFiles: string[];
  sending: boolean;
  liveStatus?: string;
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
  liveCritic?: { skipped?: boolean; score?: number; pass?: boolean; summary?: string } | null;
  liveSteers?: Array<string | LiveSteerEntry>;
  turnPhase?: TurnPhase;
  runtimeProgress?: string;
  turnMeta?: { lastTool?: string; lastOutcome?: string; stopping?: boolean } | null;
  modelRuntimeState?: ModelTurnLiveState | null;
  streamRequestId?: string;
  modelRuntimeEvents?: Array<Record<string, unknown>>;
  onCancelStateChange?: (next: ModelTurnLiveState) => void;
  queuedPrompts?: string[];
  onQueuePrompt?: (text: string) => void | Promise<boolean | void>;
  onSteerLive?: (text: string) => void;
  onRemoveQueued?: (index: number) => void;
  onSelectModel: (provider: string, model: string) => void;
  onRefreshCatalog: () => void;
  onManageProviders: () => void;
  onChangeEffort: (e: EffortLevel) => void;
  onChangeMode: (m: AgentMode) => void;
  onChangeSpeed: (s: WorkflowSpeed) => void;
  /** Legacy test/client callback. The live composer does not invoke it. */
  onChangeWorkflowDomain?: (d: WorkflowDomainId) => void;
  onRemovePick: (pickId: string) => void;
  onAddMentionFile: (path: string) => void;
  onRemoveMentionFile: (path: string) => void;
  onDropCanvasItem?: (item: GameCraftDragItem) => void;
  onUploadImage: (dataUrl: string, title?: string) => void;
  onUploadAttachment?: (file: File) => Promise<string | null> | void;
  onImportAttachmentPath?: (sourcePath: string) => Promise<string | null> | void;
  onOpenSnapshot: (snap: Snapshot) => void;
  activeSnapshot?: Snapshot | null;
  onAttachSnapshot?: (snap: Snapshot) => void;
  onQuickAction: (
    action: "capture" | "decompose" | "models" | "files" | "diff" | "workers" | "playtest" | "new" | "status" | "compact" | "checkpoint" | "journal" | "toggle_auto" | "builds" | "prompt",
    prompt?: string
  ) => void;
  onSend: (text: string) => void | Promise<boolean | void>;
  onSendSilentChoice?: (text: string) => void | Promise<boolean | void>;
  onResumeTask?: () => void | Promise<boolean | void>;
  onRetryMessage?: (userMsg: ChatMessage) => void;
  onRestoreToComposer?: (userMsg: ChatMessage) => void;
  onInspectPick?: (pick: SpatialPick, focusedPartPaths?: string[]) => void;
  onStop: () => void;
  onUndoCheckpoint?: (checkpointId: string) => Promise<void> | void;
  liveIntentResolution?: Partial<IntentResolution> | null;
  onDismissIntentResolution?: () => void;
  onUndoLatestIntent?: (receipt?: OperationReceipt, opts?: { scope?: "turn" | "operation"; operationId?: string }) => void;
  onRecoverConflict?: (receipt: OperationReceipt, mode: "preview" | "apply" | "keep") => Promise<void> | void;
  onConfirmPendingIntent?: (
    pendingOperationId: string,
    decision: "confirm" | "preserve" | "cancel",
    targets: string[]
  ) => void;
  onSwitchToGeminiWeb?: () => void;
  onOpenDiff?: () => void;
  onOpenFilePath?: (filePath: string) => void;
  onInspectDeliverable3D?: (d: TurnDeliverable) => void;
  onOpenDeliverableWorkbench?: (d: TurnDeliverable) => void;
  onPlaceDeliverableInStudio?: (d: TurnDeliverable) => void;
  onRefineDeliverable?: (d: TurnDeliverable) => void;
  onExportDeliverable?: (d: TurnDeliverable) => void;
  onOpenSavedDraft?: (d: TurnDeliverable) => void;
  onRetryDeliverableDisplay?: (d: TurnDeliverable) => void;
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
  { cmd: "/auto", label: "/auto", desc: "切换运作模式：自动（智能判定）/ 快速", action: "toggle_auto", icon: <Zap size={13} color="var(--amber)" /> },
  { cmd: "/compact", label: "/compact", desc: "整理早期对话供后续参考，保留原始消息", action: "compact", icon: <Sparkles size={13} color="var(--accent)" /> },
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
  { value: "agent", label: "允许编辑", sub: "可修改工程，重要操作仍按权限确认" },
  { value: "plan", label: "只看方案", sub: "预览方案，不写入工程" },
  { value: "ask", label: "仅讨论", sub: "只读分析问答，不写入工程" },
];

// Presentation only. The Agent receives the original tool name, parameters and receipt.
const webActions: Record<string, string> = {
  inspect: "检查游戏工程", initialize: "准备游戏工程", build: "构建游戏", preview: "更新试玩画面",
  status: "检查试玩状态", logs: "读取运行日志", observe_frame: "查看游戏画面",
  input: "测试游戏操作", verify: "验证游戏操作", export: "导出游戏包",
};

function describeToolAction(rawTool: string): { label: string; icon: React.ReactNode } {
  const t = (rawTool || "").trim();
  const low = t.toLowerCase().replace(/^dreamcraft_/, "gamecraft_");
  const labels: Record<string, string> = {
    "project.read": "读取项目文件", "project.read_range": "读取文件片段", "project.read_many": "读取项目文件",
    "project.create": "创建文件", "project.patch": "编辑文件", "project.replace_file": "更新文件",
    "project.list": "查看项目目录", "project.search": "搜索项目文件",
    "effect.create": "制作特效", "effect.patch_layer": "调整特效图层", "effect.preview": "预览特效",
    "model.create": "制作模型", "model.patch": "调整模型", "scene.overview": "查看场景",
  };
  if (Object.prototype.hasOwnProperty.call(labels, low)) return {label: labels[low], icon:<Box size={11} />};
  if (low.startsWith("web.") || low.startsWith("web_")) {
    const action = low.slice(4);
    return { label: Object.prototype.hasOwnProperty.call(webActions, action) ? webActions[action] : "处理游戏工程", icon: <Box size={11} /> };
  }
  if (low === "gamecraft_get_session_brief") return { label: "读取项目与记忆", icon: <FolderOpen size={11} /> };
  if (low === "gamecraft_list_files") return { label: "浏览项目目录", icon: <FolderOpen size={11} /> };
  if (low === "gamecraft_read_file") return { label: "读取文件", icon: <FileCode2 size={11} /> };
  if (low === "gamecraft_search_files") return { label: "搜索代码", icon: <FileCode2 size={11} /> };
  if (low === "gamecraft_write_file") return { label: "写入文件", icon: <Pencil size={11} /> };
  if (low === "gamecraft_edit_file") return { label: "编辑文件", icon: <Pencil size={11} /> };
  if (low === "gamecraft_run_command") return { label: "执行终端命令", icon: <Terminal size={11} /> };
  if (low === "gamecraft_studio_status") return { label: "检查 Studio 状态", icon: <Activity size={11} /> };
  if (low === "gamecraft_studio_capture") return { label: "抓取实机快照", icon: <Camera size={11} /> };
  if (low === "gamecraft_studio_capture_multi_angle") return { label: "四视角实机环拍", icon: <Camera size={11} /> };
  if (low === "gamecraft_studio_isolate_inspect") return { label: "单模型四视图检视", icon: <Box size={11} /> };
  if (low === "gamecraft_execute_luau") return { label: "执行 Studio Luau", icon: <Terminal size={11} /> };
  if (low === "gamecraft_playtest_verify") return { label: "Playtest 实机验证", icon: <Play size={11} /> };
  if (low === "gamecraft_studio_save") return { label: "保存 Studio 场景", icon: <Archive size={11} /> };
  if (low === "gamecraft_blender_run") return { label: "Blender 建模渲染", icon: <Box size={11} /> };
  if (low === "gamecraft_forma_run") return { label: "Forma 3D 建模", icon: <Box size={11} /> };
  if (low === "gamecraft_mesh_qa") return { label: "3D 模型质检", icon: <ShieldCheck size={11} /> };
  if (low === "gamecraft_live_tune_scan") return { label: "扫描可调参数", icon: <SlidersHorizontal size={11} /> };
  if (low === "gamecraft_live_tune_patch") return { label: "微调玩法参数", icon: <SlidersHorizontal size={11} /> };
  if (low === "gamecraft_checkpoint_create") return { label: "创建安全存档点", icon: <Archive size={11} /> };
  if (low === "gamecraft_sync_progress") return { label: "同步里程碑进度", icon: <Sparkles size={11} /> };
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
  if (low.startsWith("studio_")) return { label: "操作 Studio", icon: <Zap size={11} /> };
  return { label: /^[a-z0-9]+[._]/i.test(t) ? "执行操作" : t || "执行操作", icon: <Terminal size={11} /> };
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
  const m = Math.floor(Math.round(v) / 60);
  const s = Math.round(v) % 60;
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

function conflictReasonLabel(reason?: string | null): string {
  const labels: Record<string, string> = {
    overlapping_manual_edit: "人工修改与原改动重叠",
    ambiguous_patch_location: "无法唯一定位原改动",
    subsequent_ai_write_conflict: "后续 AI 写入尚未解决",
    encoding_mismatch: "文件编码或换行格式发生变化",
    recovery_base_version_changed: "预览后文件再次发生变化",
    recovery_plan_expired: "恢复预览已过期",
    no_effective_change: "当前文件已经没有可安全恢复的差异",
    file_changed: "检测到你在 AI 修改后又手动编辑了该文件，为保护你的改动已拒绝直接撤回",
  };
  return labels[String(reason || "").trim()] || "检测到你在 AI 修改后又手动编辑了该文件，为保护你的改动已拒绝直接撤回";
}

export const ConflictRecoveryCard: React.FC<{
  receipt: OperationReceipt;
  diagnostics?: ConflictDiagnostics | null;
  onRecover?: Props["onRecoverConflict"];
  readOnly?: boolean;
}> = ({ receipt, diagnostics: d, onRecover, readOnly }) => {
  const [busy, setBusy] = useState(false);
  if (!d) return null;
  const closed = d.userDecision === "applied" || d.userDecision === "keep_current";
  if (closed) return <div className="gc-recovery-closed" role="status">
    {d.userDecision === "applied" ? "已局部恢复" : "已保留当前版本"} · {d.target}
  </div>;
  const eligible = d.partialRecoveryEligible === true && !!d.operationId && !d.overlapDetected;
  const ready = eligible && d.userDecision === "preview_requested" && !!d.recoveryPlanId && !!d.proposedDiffPreview?.trim();
  const act = async (action: "preview" | "apply" | "keep") => {
    if (busy || !onRecover) return;
    setBusy(true);
    try { await onRecover({ ...receipt, conflictDiagnostics: d }, action); }
    finally { setBusy(false); }
  };
  return (
    <section className="gc-recovery" data-testid="conflict-recovery-card" aria-label="撤回冲突" aria-busy={busy}>
      <strong><AlertTriangle size={15} aria-hidden />撤回遇到冲突，已保护当前文件</strong>
      {d.target && <code>{d.target}</code>}
      <div>{eligible ? "检测到你在 AI 修改后又手动编辑了该文件（不同位置），可点击「查看恢复差异」只恢复 AI 改动并保留人工编辑。"
        : conflictReasonLabel(d.cannotRecoverReason || d.reason) + "。无法自动恢复，请核对文件。"}</div>
      {ready && <>
        <div>将应用以下差异，未列出的内容保持不变。</div>
        <pre data-testid="conflict-diff">{d.proposedDiffPreview}</pre>
        {d.preservedManualEdits?.map((e, idx) => (
          <div key={idx}>保留第 {String(e.lineStart)}–{String(e.lineEnd)} 行的修改
            {Array.isArray(e.preview) && e.preview.length > 0 && <code>{e.preview.join("\n")}</code>}
          </div>
        ))}
      </>}
      {d.notice && <div role="alert">{d.notice}</div>}
      {readOnly && eligible && <div>请在任务结束后进入 Agent 模式处理冲突。</div>}
      {onRecover && <div className="gc-recovery-actions">
        {eligible && <button type="button" className="btn btn-primary btn-sm"
          data-testid={ready ? "conflict-btn-apply" : "conflict-btn-preview"} disabled={busy || readOnly}
          onClick={() => void act(ready ? "apply" : "preview")}>
          {ready ? "确认局部恢复" : "查看恢复差异"}
        </button>}
        <button type="button" data-testid="conflict-btn-keep" disabled={busy} className="btn btn-ghost btn-sm"
          onClick={() => void act("keep")}>保留当前版本</button>
      </div>}
    </section>
  );
};

function providerShortLabel(provider: string): string {
  if (provider === "studio_direct") return "直达";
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

function extractChangedFiles(events?: ToolEventItem[]): string[] {
  if (!events || events.length === 0) return [];
  const WRITE_TOOLS = new Set([
    "write_file",
    "edit_file",
    "create_file",
    "delete_file",
    "patch_file",
    "multi_edit",
    "replace_file_content",
    "gamecraft_write_file",
    "gamecraft_edit_file",
    "gamecraft_live_tune_patch",
    "studio_sync_script",
    "project.create",
    "project.patch",
    "project.replace_file",
    "project.commit_stage",
    "godot.patch_scene",
    "sprite.render_spec",
    "sprite.process_sheet",
    "sprite.process_external",
    "sprite.build_map_assets",
    "sfx.generate",
  ]);
  const seen = new Set<string>();
  const out: string[] = [];
  for (const te of events) {
    const low = (te.tool || "").trim().toLowerCase().replace(/^dreamcraft_/, "gamecraft_");
    if (!te.ok || !WRITE_TOOLS.has(low)) continue;
    const raw = (te.detail || "").trim();
    if (!raw) continue;
    // Strip leading Chinese/English verb prefixes if present
    const cleaned = raw
      .replace(/^(写入文件|编辑文件|写入|编辑|修改|创建|删除|同步脚本)\s*[:：·-]?\s*/i, "")
      .split(/\s+(?:->|=>|·|\||[(（])/)[0]
      .trim()
      .replace(/^["'`]|["'`]$/g, "");
    if (!cleaned || cleaned.length > 260) continue;
    if (!seen.has(cleaned)) {
      seen.add(cleaned);
      out.push(cleaned);
    }
  }
  return out;
}

function modelSummary(metrics: TurnMetrics) {
  const requested = metrics.requestedModel || metrics.model;
  const reported = metrics.reportedModel?.trim();
  const effort = metrics.effectiveEffort || metrics.effort;
  return [
    metrics.provider ? providerShortLabel(metrics.provider) : "通道未知",
    requested && "请求模型 " + requested,
    reported && reported !== "unknown" ? "服务端报告 " + reported : "服务端未报告模型",
    effort && "推理强度 " + effort,
    metrics.requestedEffort && metrics.requestedEffort !== effort && "请求强度 " + metrics.requestedEffort,
  ].filter(Boolean).join(" · ");
}

function shortModelBadge(metrics: TurnMetrics): string {
  const raw = (metrics.reportedModel && metrics.reportedModel !== "unknown" ? metrics.reportedModel : "") ||
    metrics.requestedModel ||
    metrics.model ||
    (metrics.provider ? providerShortLabel(metrics.provider) : "模型");
  return raw.replace(/^models\//i, "").trim();
}

function resolveFirstVisibleSec(metrics: TurnMetrics): number | null {
  const raw = metrics as Record<string, any>;
  if (typeof raw.firstUserVisibleSec === "number" && Number.isFinite(raw.firstUserVisibleSec)) {
    return raw.firstUserVisibleSec;
  }
  if (typeof raw.turnTelemetry?.firstUserVisibleMs === "number" && Number.isFinite(raw.turnTelemetry.firstUserVisibleMs)) {
    return raw.turnTelemetry.firstUserVisibleMs / 1000;
  }
  if (typeof metrics.ttftSec === "number" && Number.isFinite(metrics.ttftSec)) {
    return metrics.ttftSec;
  }
  return null;
}

function resolveTurnTps(metrics: TurnMetrics): number | null {
  const outTok = typeof metrics.outputTokens === "number" && Number.isFinite(metrics.outputTokens) ? metrics.outputTokens : 0;
  const dur = typeof metrics.durationSec === "number" && Number.isFinite(metrics.durationSec) ? metrics.durationSec : 0;
  if (outTok <= 0 || dur <= 0.1) return null;
  const fuv = resolveFirstVisibleSec(metrics);
  const streamDur = fuv != null && dur - fuv > 0.2 ? dur - fuv : dur;
  return Number((outTok / streamDur).toFixed(1));
}

function MessageTelemetrySummary({ metrics }: { metrics: TurnMetrics }) {
  const shortModel = shortModelBadge(metrics);
  const costStr = fmtUsd(metrics.costUsd);
  const tps = resolveTurnTps(metrics);
  const cachePct =
    metrics.cacheHitPct != null && metrics.cacheReadStatus !== "partial"
      ? Number(metrics.cacheHitPct)
      : null;

  return (
    <span className="pt-usage-summary" data-testid="pt-usage-summary">
      <span className="pt-usage-model">{shortModel}</span>
      {metrics.totalTokens != null && (
        <span className="pt-usage-metric mono">{fmtTokens(metrics.totalTokens)}</span>
      )}
      {cachePct != null && (
        <span className="pt-usage-metric pt-usage-cache mono">
          缓存 {cachePct}%
        </span>
      )}
      {tps != null && (
        <span className="pt-usage-metric pt-usage-speed mono">
          {tps} tok/s
        </span>
      )}
      {metrics.durationSec != null && (
        <span className="pt-usage-metric mono">
          {fmtDuration(metrics.durationSec)}
        </span>
      )}
      {costStr && (
        <span className="pt-usage-metric mono">{metrics.costUsd === 0 ? "$0" : costStr}</span>
      )}
    </span>
  );
}

const TELEMETRY_HOVER_OPEN_MS = 260;
const TELEMETRY_HOVER_CLOSE_MS = 180;

function MessageTelemetryHover({ metrics, rulesApplied }: { metrics: TurnMetrics; rulesApplied?: string[] }) {
  const [open, setOpen] = useState(false);
  const [placement, setPlacement] = useState<"top" | "bottom">("top");
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const openTimerRef = useRef<number | null>(null);
  const closeTimerRef = useRef<number | null>(null);

  const clearTimers = () => {
    if (openTimerRef.current !== null) {
      window.clearTimeout(openTimerRef.current);
      openTimerRef.current = null;
    }
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  };

  useEffect(() => clearTimers, []);

  const syncPlacement = () => {
    const rect = wrapRef.current?.getBoundingClientRect();
    if (rect && rect.top > 0 && rect.top < 270) {
      setPlacement("bottom");
    } else {
      setPlacement("top");
    }
  };

  const handleMouseEnter = () => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    if (open || openTimerRef.current !== null) return;
    openTimerRef.current = window.setTimeout(() => {
      openTimerRef.current = null;
      syncPlacement();
      setOpen(true);
    }, TELEMETRY_HOVER_OPEN_MS);
  };

  const handleMouseLeave = () => {
    if (openTimerRef.current !== null) {
      window.clearTimeout(openTimerRef.current);
      openTimerRef.current = null;
    }
    if (!open || closeTimerRef.current !== null) return;
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      setOpen(false);
    }, TELEMETRY_HOVER_CLOSE_MS);
  };

  return (
    <div
      ref={wrapRef}
      className={`gc-usage pt-usage-hover-wrap ${open ? "is-open" : ""}`}
      data-testid="pt-usage-hover"
      data-open={open ? "true" : "false"}
      data-placement={placement}
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
      onFocus={() => {
        clearTimers();
        syncPlacement();
        setOpen(true);
      }}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
          clearTimers();
          setOpen(false);
        }
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape" && open) {
          clearTimers();
          setOpen(false);
        }
      }}
    >
      <div className="pt-usage-trigger" tabIndex={0}>
        <MessageTelemetrySummary metrics={metrics} />
      </div>
      <div
        className={`pt-usage-popover ${open ? "is-open" : ""}`}
        data-testid="pt-usage-popover"
        data-open={open ? "true" : "false"}
        aria-hidden={!open}
      >
        <MessageTelemetryBar metrics={metrics} rulesApplied={rulesApplied} />
      </div>
    </div>
  );
}

function MessageTelemetryBar({ metrics, rulesApplied }: { metrics: TurnMetrics; rulesApplied?: string[] }) {
  const attempts = Array.isArray(metrics.attempts) ? metrics.attempts.length : metrics.attempts;
  const rawMetrics = metrics as Record<string, any>;
  const isAgy = metrics.provider === "cli_agy";
  const primaryUsage = metrics.usageByPurpose?.primary;
  const summaryUsage = metrics.usageByPurpose?.compaction;
  const summaryLabel = metrics.compaction?.background ? "后台摘要" : "摘要";
  const costStr = fmtUsd(metrics.costUsd);
  const savedStr = metrics.cacheSavedUsd && metrics.cacheSavedUsd > 0.00005 ? fmtUsd(metrics.cacheSavedUsd) : "";
  const fuvSec = resolveFirstVisibleSec(metrics);
  const tps = resolveTurnTps(metrics);

  const cacheRead = typeof metrics.cacheReadTokens === "number" && metrics.cacheReadTokens > 0 ? metrics.cacheReadTokens : 0;
  const freshIn =
    typeof metrics.uncachedInputTokens === "number" && metrics.uncachedInputTokens >= 0
      ? metrics.uncachedInputTokens
      : typeof metrics.inputTokens === "number" && metrics.inputTokens >= 0
      ? Math.max(0, metrics.inputTokens - (isAgy ? 0 : cacheRead))
      : 0;
  const stepTotalIn = cacheRead + freshIn;
  const cachePctNum =
    metrics.cacheReadStatus === "partial"
      ? null
      : metrics.cacheHitPct != null
      ? Math.min(100, Math.max(0, Number(metrics.cacheHitPct)))
      : stepTotalIn > 0
      ? Math.min(100, Math.max(0, Number(((cacheRead / stepTotalIn) * 100).toFixed(1))))
      : null;
  const freshPctNum = cachePctNum != null ? Math.max(0, Number((100 - cachePctNum).toFixed(1))) : null;
  const hasDualTotals =
    metrics.processedTokens != null &&
    metrics.reportedTotalTokens != null &&
    metrics.processedTokens !== metrics.reportedTotalTokens;

  const rateTip = metrics.pricingRate
    ? `估算依据 ${metrics.pricingRate.model} 本地参考费率：输入 $${metrics.pricingRate.input}/1M · 缓存 $${metrics.pricingRate.cache}/1M · 输出 $${metrics.pricingRate.output}/1M（仅供估算，实际扣费以服务商账单为准）`
    : "按模型估算折合 API 额度（订阅制以实际配额为准）";

  const reqCount =
    typeof rawMetrics.modelRequests === "number" && rawMetrics.modelRequests > 0
      ? rawMetrics.modelRequests
      : attempts;

  return (
    <div className="ag-telemetry pt-stats-card" data-testid="pt-stats-card">
      <div className="pt-stats-head">
        <span className="pt-stats-model" title={modelSummary(metrics)}>
          {shortModelBadge(metrics)}
        </span>
        <span className="pt-stats-provider">
          {metrics.provider ? providerShortLabel(metrics.provider) : "默认通道"}
          {metrics.effectiveEffort || metrics.effort ? ` · ${metrics.effectiveEffort || metrics.effort}` : ""}
        </span>
      </div>

      {stepTotalIn > 0 && cachePctNum != null && (
        <div className="pt-cache-section">
          <div
            className="pt-step-cache-bar"
            role="img"
            aria-label={`输入缓存复用 ${cachePctNum}%，新增 ${freshPctNum}%`}
          >
            {cachePctNum > 0 && (
              <span
                className="pt-step-cache-seg is-cached"
                style={{ width: `${cachePctNum}%` }}
              />
            )}
            {freshPctNum != null && freshPctNum > 0 && (
              <span
                className="pt-step-cache-seg is-fresh"
                style={{ width: `${freshPctNum}%` }}
              />
            )}
          </div>
          <div className="pt-stats-row">
            <span className="pt-stats-k"><i className="pt-dot is-cached" />缓存复用上下文 · 缓存读取 </span>
            <span className="pt-stats-v mono">
              {fmtTokens(cacheRead)}
              <small>{cachePctNum}%</small>
            </span>
          </div>
          <div className="pt-stats-row">
            <span className="pt-stats-k"><i className="pt-dot is-fresh" />本轮新增 · 未缓存输入 </span>
            <span className="pt-stats-v mono">
              {fmtTokens(freshIn)}
              {freshPctNum != null && <small>{freshPctNum}%</small>}
            </span>
          </div>
        </div>
      )}

      <div className="pt-stats-grid">
        {metrics.cacheReadStatus === "partial" && (
          <div className="pt-stats-row">
            <span className="pt-stats-k">缓存状态</span>
            <span className="pt-stats-v">缓存数据不全</span>
          </div>
        )}
        {hasDualTotals ? (
          <>
            <div className="pt-stats-row">
              <span className="pt-stats-k">累计处理 </span>
              <span className="pt-stats-v mono">{fmtTokens(metrics.processedTokens)}</span>
            </div>
            <div className="pt-stats-row">
              <span className="pt-stats-k">通道报告 </span>
              <span className="pt-stats-v mono">{fmtTokens(metrics.reportedTotalTokens)}</span>
            </div>
          </>
        ) : (
          metrics.totalTokens != null && (
            <div className="pt-stats-row">
              <span className="pt-stats-k">累计 Token </span>
              <span className="pt-stats-v mono">{fmtTokens(metrics.totalTokens)}</span>
            </div>
          )
        )}
        {metrics.outputTokens != null && (
          <div className="pt-stats-row">
            <span className="pt-stats-k">输出 Token</span>
            <span className="pt-stats-v mono">
              {fmtTokens(metrics.outputTokens)}
              {(metrics.thinkingTokens ?? 0) > 0 && (
                <small>含推理 {fmtTokens(metrics.thinkingTokens)}</small>
              )}
            </span>
          </div>
        )}
        {tps != null && (
          <div className="pt-stats-row">
            <span className="pt-stats-k">平均速度</span>
            <span className="pt-stats-v is-speed mono">{tps} tok/s</span>
          </div>
        )}
        {fuvSec != null && (
          <div className="pt-stats-row">
            <span className="pt-stats-k">首字延迟</span>
            <span className="pt-stats-v mono">{fmtDuration(fuvSec)}</span>
          </div>
        )}
        {metrics.durationSec != null && (
          <div className="pt-stats-row">
            <span className="pt-stats-k">本轮耗时</span>
            <span className="pt-stats-v mono">
              {fmtDuration(metrics.durationSec)}
              {reqCount != null && <small>{reqCount} 次请求</small>}
            </span>
          </div>
        )}
        {costStr && (
          <div className="pt-stats-row" title={rateTip}>
            <span className="pt-stats-k">API 参考费用</span>
            <span className="pt-stats-v mono">
              {metrics.costUsd === 0 ? "$0" : costStr}
              {savedStr && <small className="is-saved">省 ≈ {savedStr}</small>}
            </span>
          </div>
        )}
        {!costStr && metrics.costStatus === "rate_unknown" && (
          <div className="pt-stats-row">
            <span className="pt-stats-k">API 参考费用</span>
            <span className="pt-stats-v">未配置费率</span>
          </div>
        )}
      </div>

      {(metrics.transportStats || summaryUsage || (rulesApplied && rulesApplied.length > 0)) && (
        <div className="pt-stats-foot">
          {metrics.transportStats && (
            <span>
              正文 {metrics.transportStats.sentChars.toLocaleString()} 字
              {metrics.transportStats.reusedChars > 0 ? ` · 少发 ${metrics.transportStats.reusedChars.toLocaleString()} 字` : ""}
              {metrics.transportStats.processReuses > 0 ? ` · 复用进程×${metrics.transportStats.processReuses}` : ""}
              {metrics.transportStats.httpClientReuses > 0 ? ` · HTTP复用×${metrics.transportStats.httpClientReuses}` : ""}
            </span>
          )}
          {summaryUsage && (
            <span>
              {primaryUsage?.totalTokens != null ? `主请求 ${fmtTokens(primaryUsage.totalTokens)}` : "主请求"} ·{" "}
              {summaryUsage.totalTokens != null
                ? `${summaryLabel} ${fmtTokens(summaryUsage.totalTokens)}`
                : `${summaryLabel}用量未知`}
            </span>
          )}
          {rulesApplied && rulesApplied.length > 0 && (
            <span title={`已生效规矩：${rulesApplied.join(" / ")}`}>规矩×{rulesApplied.length}</span>
          )}
        </div>
      )}
    </div>
  );
}

export const ChatPane: React.FC<Props> = ({
  projectId,
  projectRoot = "",
  engineKind = "roblox",
  platformLabel,
  onManageProjects,
  onChooseEngine,
  assetCount = 0,
  onOpenAssets,
  canCaptureStudio = true,
  transferDraft,
  onDraftConsumed,
  widthPercent,
  pinnedWidthPx = null,
  rightCollapsed = false,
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
  liveText,
  liveTools,
  liveSteers = [],
  turnPhase = "idle",
  runtimeProgress = "",
  turnMeta = null,
  modelRuntimeState = null,
  streamRequestId,
  modelRuntimeEvents,
  onCancelStateChange,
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
  onUploadAttachment,
  onImportAttachmentPath,
  onOpenSnapshot,
  activeSnapshot = null,
  onAttachSnapshot,
  onQuickAction,
  onSend,
  onSendSilentChoice,
  onResumeTask,
  onRetryMessage,
  onRestoreToComposer,
  onInspectPick,
  onStop,
  onUndoCheckpoint,
  liveIntentResolution = null,
  onDismissIntentResolution,
  onUndoLatestIntent,
  onRecoverConflict,
  onConfirmPendingIntent,
  onSwitchToGeminiWeb,
  onOpenDiff,
  onOpenFilePath,
  onInspectDeliverable3D,
  onOpenDeliverableWorkbench,
  onPlaceDeliverableInStudio,
  onRefineDeliverable,
  onExportDeliverable,
  onOpenSavedDraft,
  onRetryDeliverableDisplay,
  onToast,
}) => {
  const [input, setInput] = useState("");
  // Multiple activations can reach the same handler before React commits the clear.
  const draftConsumed = useRef(false);
  useLayoutEffect(() => {
    draftConsumed.current = false;
  }, [input]);
  const [copiedMsgId, setCopiedMsgId] = useState("");
  const [copiedDiagId, setCopiedDiagId] = useState("");
  const [activeAnchorKey, setActiveAnchorKey] = useState("");
  const [hoveredAnchorKey, setHoveredAnchorKey] = useState("");
  const [flashedAnchorKey, setFlashedAnchorKey] = useState("");
  const [scrubbingDots, setScrubbingDots] = useState(false);
  const [expandedFileCards, setExpandedFileCards] = useState<Record<string, boolean>>({});
  const [lightboxSnap, setLightboxSnap] = useState<Snapshot | null>(null);
  const [lightboxClosing, setLightboxClosing] = useState(false);
  const lightboxCloseTimerRef = useRef<number | null>(null);
  const closeLightbox = () => {
    if (lightboxCloseTimerRef.current !== null) return;
    setLightboxClosing(true);
    lightboxCloseTimerRef.current = window.setTimeout(() => {
      lightboxCloseTimerRef.current = null;
      setLightboxClosing(false);
      setLightboxSnap(null);
    }, 255);
  };
  const [showAdvancedBar, setShowAdvancedBar] = useState(false);
  const [expandedUserMsgs, setExpandedUserMsgs] = useState<Record<string, boolean>>({});
  const [asideByCardId, setAsideByCardId] = useState<Record<string, boolean>>({});
  const [submittingCardOptId, setSubmittingCardOptId] = useState<string | null>(null);
  const submittingCardRef = useRef(false);
  const lastSuggestedIdeaRef = useRef("");
  const [undoingCpId, setUndoingCpId] = useState("");
  const [popupKind, setPopupKind] = useState<"none" | "mention" | "slash">("none");
  const [popupQuery, setPopupQuery] = useState("");
  const [mentionItems, setMentionItems] = useState<SearchFileItem[]>([]);
  const [popupIdx, setPopupIdx] = useState(0);
  const [dragOver, setDragOver] = useState(false);
  const [pointerDropItem, setPointerDropItem] = useState<GameCraftDragItem | null>(null);
  const [histCursor, setHistCursor] = useState<number>(-1);
  const draftBeforeHistRef = useRef<string>("");
  const dragDepthRef = useRef(0);
  const prevScrollTopRef = useRef(0);
  const lastDraftSessionRef = useRef<string>("");
  const [localModelState, setLocalModelState] = useState<ModelTurnLiveState>(() =>
    createInitialModelTurnLiveState()
  );
  const processedModelEventsLenRef = useRef<number>(0);

  useEffect(() => {
    if (!modelRuntimeEvents || modelRuntimeEvents.length === 0) {
      processedModelEventsLenRef.current = 0;
      if (!sending) {
        setLocalModelState(createInitialModelTurnLiveState());
      }
      return;
    }
    const startIdx =
      modelRuntimeEvents.length < processedModelEventsLenRef.current
        ? 0
        : processedModelEventsLenRef.current;
    if (startIdx === modelRuntimeEvents.length) return;
    setLocalModelState((prev) => {
      let next = startIdx === 0 ? createInitialModelTurnLiveState() : prev;
      for (let i = startIdx; i < modelRuntimeEvents.length; i++) {
        const ev = modelRuntimeEvents[i];
        if (ev && typeof ev === "object") {
          next = reduceModelRuntimeEvent(next, ev);
        }
      }
      return next;
    });
    processedModelEventsLenRef.current = modelRuntimeEvents.length;
  }, [modelRuntimeEvents, sending]);

  const effectiveModelState: ModelTurnLiveState | null = modelRuntimeState
    ? modelRuntimeState
    : modelRuntimeEvents && modelRuntimeEvents.length > 0
      ? localModelState
      : localModelState.cancelState !== "idle"
        ? localModelState
        : null;

  const stopping = Boolean(turnMeta?.stopping || turnPhase === "stopping" ||
    [effectiveModelState?.cancelState, localModelState.cancelState].some(c => c === "requested" || c === "stopping"));
  const hasNarration = Boolean(effectiveModelState?.modelCommentary?.length);
  const runningTool = liveTools.find(item => item.status === "running");
  const executing = !!runningTool || !!effectiveModelState?.activeModelTools?.length ||
    turnPhase === "tool_running" || turnPhase === "rendering" ||
    effectiveModelState?.modelState === "tool_running" || effectiveModelState?.modelState === "verifying";
  const finished = ["error", "completed", "cancelled"].includes(effectiveModelState?.modelState ?? "") ||
    effectiveModelState?.cancelState === "stopped";
  const awaitingUser = turnPhase === "waiting_user" || !!liveIntentResolution?.pendingOperationId ||
    !!liveIntentResolution?.operationReceipt?.pendingApproval;
  // Public text takes visual precedence while it is arriving. A pause can restore
  // the transient status, but never creates an assistant message or a tool call.
  const lastNote = effectiveModelState?.modelCommentary?.at(-1);
  const incomingText = liveText || effectiveModelState?.streamedText || effectiveModelState?.answerDraft ||
    (lastNote && (lastNote.afterTools ?? 0) === liveTools.length ? lastNote.text : "");
  const [pausedText, setPausedText] = useState("");
  const active = sending && !finished && !awaitingUser;
  useEffect(() => {
    if (!active || !incomingText || executing || stopping) {
      setPausedText("");
      return;
    }
    const timer = window.setTimeout(() => setPausedText(incomingText), 1100);
    return () => window.clearTimeout(timer);
  }, [active, incomingText, executing, stopping, streamRequestId]);
  const activity = !active ? "" : stopping ? "正在停止" : executing ? "正在执行" :
    incomingText && pausedText !== incomingText ? "" : runtimeProgress || "正在思考";

  const streamNode = useRef<HTMLDivElement>(null);
  const hasStreamText = !!(liveText || effectiveModelState?.streamedText || effectiveModelState?.answerDraft);
  useEffect(() => {
    const node = streamNode.current;
    if (!streamRequestId || !sending || !hasStreamText || !node || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(entries => {
      if (document.visibilityState !== "visible" || !node.isConnected || !node.textContent?.trim()) return;
      if (entries.some(entry => entry.isIntersecting && entry.intersectionRatio > 0)) {
        markVisibleStreamText(streamRequestId);
        observer.disconnect();
      }
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [sending, hasStreamText, streamRequestId]);

  const handleStopWithCancelState = () => {
    setLocalModelState((prev) => {
      const next = requestTurnCancel(prev);
      onCancelStateChange?.(next);
      return next;
    });
    onStop();
  };
  const [showScrollBottom, setShowScrollBottom] = useState(false);
  const [speedGlider, setSpeedGlider] = useState<{ left: number; width: number }>({ left: 0, width: 0 });
  const speedBtnRefs = useRef<Record<WorkflowSpeed, HTMLButtonElement | null>>({
    auto: null,
    fast: null,
    continuous: null,
  });

  const effectiveSpeed: "auto" | "fast" = speed === "fast" ? "fast" : "auto";
  useEffect(() => {
    const btn = speedBtnRefs.current[effectiveSpeed];
    if (btn) {
      setSpeedGlider({ left: btn.offsetLeft - 2, width: btn.offsetWidth });
    }
  }, [effectiveSpeed, showAdvancedBar, mode]);


  const feedRef = useRef<HTMLDivElement | null>(null);
  const msgNodeMapRef = useRef<Record<string, HTMLDivElement | null>>({});
  const dotBtnMapRef = useRef<Record<string, HTMLButtonElement | null>>({});
  const flashTimerRef = useRef<number | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const stickToBottomRef = useRef<boolean>(true);
  const lastSnappedSessionRef = useRef<string>("");
  const prevSessionIdRef = useRef<string>(activeSession?.id || "");
  const isSelectingFeedRef = useRef<boolean>(false);

  const hasActiveFeedSelection = React.useCallback(() => {
    if (isSelectingFeedRef.current) return true;
    const el = feedRef.current;
    if (!el || typeof window === "undefined" || typeof window.getSelection !== "function") {
      return false;
    }
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) return false;
    const anchor = sel.anchorNode;
    const focus = sel.focusNode;
    if ((anchor && el.contains(anchor)) || (focus && el.contains(focus))) {
      return true;
    }
    try {
      return sel.getRangeAt(0).intersectsNode(el);
    } catch {
      return false;
    }
  }, []);

  useEffect(() => {
    const clearSelecting = () => {
      isSelectingFeedRef.current = false;
    };
    window.addEventListener("pointerup", clearSelecting);
    window.addEventListener("pointercancel", clearSelecting);
    window.addEventListener("mouseup", clearSelecting);
    window.addEventListener("blur", clearSelecting);
    return () => {
      window.removeEventListener("pointerup", clearSelecting);
      window.removeEventListener("pointercancel", clearSelecting);
      window.removeEventListener("mouseup", clearSelecting);
      window.removeEventListener("blur", clearSelecting);
    };
  }, []);

  const scrollRafRef = useRef<number | null>(null);
  const initialSnapTimersRef = useRef<{ raf: number | null; timers: number[] }>({ raf: null, timers: [] });
  const clearInitialSnapTimers = React.useCallback(() => {
    const bag = initialSnapTimersRef.current;
    if (bag.raf !== null) {
      window.cancelAnimationFrame(bag.raf);
      bag.raf = null;
    }
    while (bag.timers.length) {
      const id = bag.timers.pop();
      if (id !== undefined) window.clearTimeout(id);
    }
  }, []);

  const scrollFeedToBottom = React.useCallback((force = false) => {
    const el = feedRef.current;
    if (!el) return;
    if (!force && hasActiveFeedSelection()) return;
    el.scrollTop = el.scrollHeight;
    prevScrollTopRef.current = el.scrollTop;
    setShowScrollBottom(false);
  }, [hasActiveFeedSelection]);

  const scheduleScrollBottom = React.useCallback(() => {
    if (scrollRafRef.current !== null) return;
    scrollRafRef.current = requestAnimationFrame(() => {
      scrollRafRef.current = null;
      if (stickToBottomRef.current && !hasActiveFeedSelection()) scrollFeedToBottom();
    });
  }, [hasActiveFeedSelection, scrollFeedToBottom]);

  const composerColRef = useRef<HTMLDivElement | null>(null);
  const feedInnerRef = useRef<HTMLDivElement | null>(null);
  const lastColCenterRef = useRef<number | null>(null);
  const flipCleanupTimerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (scrollRafRef.current !== null) cancelAnimationFrame(scrollRafRef.current);
    clearInitialSnapTimers();
    if (flipCleanupTimerRef.current !== null) window.clearTimeout(flipCleanupTimerRef.current);
    if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
  }, [clearInitialSnapTimers]);

  // Track idle column center X so expanding/collapsing right pane does a silky 60fps GPU FLIP glide!
  useEffect(() => {
    const col = composerColRef.current;
    if (!col) return;
    const sample = () => {
      const r = col.getBoundingClientRect();
      if (r.width > 0) lastColCenterRef.current = r.left + r.width / 2;
    };
    sample();
    window.addEventListener("resize", sample);
    return () => window.removeEventListener("resize", sample);
  }, [widthPercent, rightCollapsed]);

  // 60fps GPU-only FLIP glide for chat messages & composer when right pane collapses/expands inside a fixed window
  useLayoutEffect(() => {
    if (pinnedWidthPx != null) return;
    const col = composerColRef.current;
    const feed = feedRef.current;
    const feedInner = feedInnerRef.current;
    if (!col || !feed) return;
    const newRect = col.getBoundingClientRect();
    const newCenter = newRect.left + newRect.width / 2;
    const prevCenter = lastColCenterRef.current;
    lastColCenterRef.current = newCenter;

    if (stickToBottomRef.current && !hasActiveFeedSelection()) {
      feed.scrollTop = feed.scrollHeight;
      prevScrollTopRef.current = feed.scrollTop;
    }

    if (prevCenter === null) return;
    const dx = Math.round(prevCenter - newCenter);
    if (Math.abs(dx) < 6) return;

    if (flipCleanupTimerRef.current !== null) {
      window.clearTimeout(flipCleanupTimerRef.current);
      flipCleanupTimerRef.current = null;
    }
    const targets = feedInner ? [feedInner, col] : [col];
    for (const t of targets) {
      t.style.transition = "none";
      t.style.transform = `translate3d(${dx}px, 0, 0)`;
    }
    // Commit starting transform once, then glide purely on GPU compositor thread in exact lockstep with right panel
    void col.offsetWidth;
    for (const t of targets) {
      t.style.transition = "transform 220ms cubic-bezier(0.22, 1, 0.36, 1)";
      t.style.transform = "translate3d(0, 0, 0)";
    }
    flipCleanupTimerRef.current = window.setTimeout(() => {
      flipCleanupTimerRef.current = null;
      for (const t of targets) {
        t.style.transition = "";
        t.style.transform = "";
      }
    }, 240);
  }, [rightCollapsed]);

  // Keep latest message anchored cleanly during divider drag AND async inner content expansion (images/markdown/cards)
  useEffect(() => {
    const el = feedRef.current;
    const inner = feedInnerRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let rafId: number | null = null;
    const ro = new ResizeObserver(() => {
      if (!stickToBottomRef.current || rafId !== null) return;
      rafId = window.requestAnimationFrame(() => {
        rafId = null;
        if (stickToBottomRef.current && !hasActiveFeedSelection() && feedRef.current) {
          feedRef.current.scrollTop = feedRef.current.scrollHeight;
          prevScrollTopRef.current = feedRef.current.scrollTop;
          setShowScrollBottom(false);
        }
      });
    });
    ro.observe(el);
    if (inner) ro.observe(inner);
    return () => {
      if (rafId !== null) window.cancelAnimationFrame(rafId);
      ro.disconnect();
    };
  }, [hasActiveFeedSelection]);

  const handleFeedScroll = () => {
    const el = feedRef.current;
    if (!el) return;
    const prevTop = prevScrollTopRef.current;
    prevScrollTopRef.current = el.scrollTop;
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
    // Any explicit upward scroll immediately releases auto-follow; returning near bottom re-locks
    if (el.scrollTop < prevTop - 4 && dist > 64) {
      stickToBottomRef.current = false;
    } else if (dist < 64) {
      stickToBottomRef.current = true;
    }
    setShowScrollBottom(dist > 140);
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
      const detail = (e as CustomEvent<GameCraftDragItem | null>).detail || null;
      setPointerDropItem(detail);
    };
    const onDropEv = (e: Event) => {
      const item = (e as CustomEvent<GameCraftDragItem>).detail;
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

  // Per-session draft persistence + bottom-lock reset only when actually switching sessions
  useEffect(() => {
    const sid = activeSession?.id || "";
    if (prevSessionIdRef.current !== sid) {
      prevSessionIdRef.current = sid;
      clearInitialSnapTimers();
      stickToBottomRef.current = true;
      lastSnappedSessionRef.current = "";
      prevScrollTopRef.current = 0;
      setAsideByCardId({});
      submittingCardRef.current = false;
      setSubmittingCardOptId(null);
      lastSuggestedIdeaRef.current = "";
    }
    if (sid && sid !== lastDraftSessionRef.current) {
      lastDraftSessionRef.current = sid;
      try {
        const saved = window.localStorage.getItem(`gamecraft.draft.v1.${sid}`) || "";
        setInput(saved);
        setHistCursor(-1);
      } catch {}
    }
  }, [activeSession?.id]);

  useEffect(() => {
    setAsideByCardId({});
    submittingCardRef.current = false;
    setSubmittingCardOptId(null);
    lastSuggestedIdeaRef.current = "";
  }, [projectId]);

  const isMac = useMemo(
    () =>
      typeof navigator !== "undefined" &&
      /mac/i.test(navigator.platform || navigator.userAgent || ""),
    []
  );

  // Strictly derive the active question card from the latest assistant message of the active session.
  const activeQuestionInfo = useMemo<{ messageId: string; card: QuestionCard } | null>(() => {
    if (sending || !activeSession || messages.length === 0) return null;
    const tail = messages[messages.length - 1];
    if (!tail || tail.role !== "assistant") return null;
    if (tail.session_id && tail.session_id !== activeSession.id) return null;
    const qcard = tail.meta?.questionCard;
    if (!qcard || !Array.isArray(qcard.options) || qcard.options.length < 2) return null;
    return { messageId: tail.id, card: qcard };
  }, [sending, activeSession, messages]);

  const activeQuestionCard = activeQuestionInfo?.card ?? null;
  const activeQuestionMsgId = activeQuestionInfo?.messageId ?? null;

  useEffect(() => {
    submittingCardRef.current = false;
    setSubmittingCardOptId(null);
  }, [activeQuestionCard?.id, activeQuestionMsgId]);

  const bannerReceiptForCard = liveIntentResolution?.operationReceipt;
  const hasHighRiskBanner = Boolean(
    liveIntentResolution &&
      (liveIntentResolution.pendingOperationId ||
        bannerReceiptForCard?.pendingOperationId ||
        bannerReceiptForCard?.pendingApproval ||
        bannerReceiptForCard?.status === "awaiting_approval" ||
        liveIntentResolution.strategy === "confirm_high_risk" ||
        liveIntentResolution.strategy === "confirm_constraint_conflict")
  );
  const isCardAside = Boolean(
    activeQuestionCard &&
      (hasHighRiskBanner || asideByCardId[activeQuestionCard.id])
  );

  const handleQuestionSingle = async (opt: QuestionCardOption) => {
    if (!activeQuestionCard || sending || submittingCardRef.current) return;
    submittingCardRef.current = true;
    setSubmittingCardOptId(opt.id);
    const trimmed = input.trim();
    const text = trimmed ? `${opt.label}\n${trimmed}` : opt.label;
    const sendChoice = onSendSilentChoice || onSend;
    try {
      const accepted = await Promise.resolve(sendChoice(text));
      if (accepted !== false && trimmed) {
        setInput((cur) => (cur.trim() === trimmed ? "" : cur));
      }
    } catch {
      onToast("发送选项失败，请重试");
    } finally {
      submittingCardRef.current = false;
      setSubmittingCardOptId(null);
    }
  };

  const handleQuestionMulti = async (opts: QuestionCardOption[]) => {
    if (!activeQuestionCard || opts.length === 0 || sending || submittingCardRef.current) return;
    submittingCardRef.current = true;
    setSubmittingCardOptId("__multi__");
    const trimmed = input.trim();
    const base = `我选择：${opts.map((o) => o.label).join("、")}`;
    const text = trimmed ? `${base}\n补充说明：${trimmed}` : base;
    const sendChoice = onSendSilentChoice || onSend;
    try {
      const accepted = await Promise.resolve(sendChoice(text));
      if (accepted !== false && trimmed) {
        setInput((cur) => (cur.trim() === trimmed ? "" : cur));
      }
    } catch {
      onToast("发送选项失败，请重试");
    } finally {
      submittingCardRef.current = false;
      setSubmittingCardOptId(null);
    }
  };

  const ideaBlocked = input.trim() !== "" && input !== lastSuggestedIdeaRef.current;
  const handleSuggestIdea = () => {
    if (ideaBlocked) return;
    const next = pickNextCreativeIdea(engineKind, lastSuggestedIdeaRef.current || input);
    lastSuggestedIdeaRef.current = next;
    setHistCursor(-1);
    setInput(next);
    textareaRef.current?.focus();
  };

  useEffect(() => {
    const sid = activeSession?.id;
    if (!sid || sid !== lastDraftSessionRef.current) return;
    try {
      const key = `gamecraft.draft.v1.${sid}`;
      if (input.trim()) window.localStorage.setItem(key, input);
      else window.localStorage.removeItem(key);
    } catch {}
  }, [input, activeSession?.id]);

  useEffect(() => {
    if (!transferDraft || transferDraft.sessionId !== activeSession?.id || transferDraft.projectId !== projectId || activeSession?.project_id !== projectId) return;
    setInput(transferDraft.text);
    setHistCursor(-1);
    onDraftConsumed?.();
    textareaRef.current?.focus();
  }, [transferDraft, projectId, activeSession?.id]);

  // Close inline snapshot lightbox on Escape
  useEffect(() => {
    if (!lightboxSnap) return;
    if (lightboxCloseTimerRef.current !== null) {
      window.clearTimeout(lightboxCloseTimerRef.current);
      lightboxCloseTimerRef.current = null;
    }
    setLightboxClosing(false);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeLightbox();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [lightboxSnap]);

  useEffect(
    () => () => {
      if (lightboxCloseTimerRef.current !== null) {
        window.clearTimeout(lightboxCloseTimerRef.current);
        lightboxCloseTimerRef.current = null;
      }
    },
    []
  );

  // Snap to latest message immediately when a session finishes loading or when sending starts
  useLayoutEffect(() => {
    const el = feedRef.current;
    if (!el) return;
    const sid = activeSession?.id || "__default__";
    const isInitialLoadForSession = messages.length > 0 && lastSnappedSessionRef.current !== sid;
    if (isInitialLoadForSession) {
      lastSnappedSessionRef.current = sid;
      stickToBottomRef.current = true;
      prevScrollTopRef.current = 0;
      clearInitialSnapTimers();
      scrollFeedToBottom(true);
      const bag = initialSnapTimersRef.current;
      bag.raf = window.requestAnimationFrame(() => {
        bag.raf = null;
        if (stickToBottomRef.current && !hasActiveFeedSelection()) scrollFeedToBottom();
      });
      for (const delay of [90, 260]) {
        const tid = window.setTimeout(() => {
          bag.timers = bag.timers.filter((x) => x !== tid);
          if (stickToBottomRef.current && !hasActiveFeedSelection()) scrollFeedToBottom();
        }, delay);
        bag.timers.push(tid);
      }
      return;
    }
    if (stickToBottomRef.current && !hasActiveFeedSelection()) {
      scheduleScrollBottom();
    }
  }, [activeSession?.id, messages, activity, liveTools.length, liveText.length,
      effectiveModelState?.modelCommentary, effectiveModelState?.answerDraft, effectiveModelState?.streamedText.length,
      clearInitialSnapTimers, hasActiveFeedSelection, scheduleScrollBottom, scrollFeedToBottom]);

  useEffect(() => {
    if (sending) {
      stickToBottomRef.current = true;
      scrollFeedToBottom();
    }
  }, [sending, scrollFeedToBottom]);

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

  const availableCommands = useMemo(() => canCaptureStudio ? SLASH_COMMANDS :
    SLASH_COMMANDS.filter(c => !["capture", "playtest", "decompose", "status"].includes(c.action)), [canCaptureStudio]);
  const filteredSlash = useMemo(() => {
    if (popupKind !== "slash") return [];
    return availableCommands.filter((c) => `${c.cmd} ${c.desc}`.toLowerCase().includes(popupQuery));
  }, [popupKind, popupQuery, availableCommands]);

  const effortSpec = useMemo(
    () => resolveModelEffortSpec(modelCatalog, provider, model),
    [modelCatalog, provider, model]
  );

  const displayEffort = useMemo<EffortLevel>(() => {
    if (effortSpec.options.length === 0) return effort;
    if (effortSpec.fixedEffort && effortSpec.options.some((o) => o.value === effortSpec.fixedEffort)) {
      return effortSpec.fixedEffort;
    }
    if (effortSpec.options.some((o) => o.value === effort)) {
      return effort;
    }
    return effortSpec.defaultEffort || effortSpec.options[0].value;
  }, [effortSpec, effort]);

  const IMAGE_FILE_EXT_RE = /\.(png|jpe?g|webp|gif|bmp|avif|ico|svg)$/i;
  const TEXT_SNIPPET_EXT_RE =
    /\.(txt|md|markdown|json|jsonc|ya?ml|toml|ini|cfg|csv|log|lua|luau|py|ts|tsx|js|jsx|mjs|cjs|css|scss|html?|xml|cs|gd|tscn|tres|shader|gdshader|glsl|hlsl|rs|go|c|h|cpp|hpp|sh|ps1|bat)$/i;

  const isImageLikeFile = (file?: File | null, pathHint = "") =>
    Boolean((file?.type || "").startsWith("image/") || IMAGE_FILE_EXT_RE.test(file?.name || pathHint));

  const toProjectRelativePath = (localPath: string, root: string): string | null => {
    const cleanRoot = (root || "").trim().replace(/\\/g, "/").replace(/\/+$/, "");
    const cleanPath = (localPath || "").trim().replace(/\\/g, "/").replace(/\/+$/, "");
    if (!cleanRoot || !cleanPath) return null;
    const isWinPath = /^[a-z]:\//i.test(cleanRoot) || cleanRoot.startsWith("//");
    const prefix = cleanRoot + "/";
    if (isWinPath) {
      if (!cleanPath.toLowerCase().startsWith(prefix.toLowerCase())) return null;
      return cleanPath.slice(prefix.length) || null;
    }
    if (!cleanPath.startsWith(prefix)) return null;
    return cleanPath.slice(prefix.length) || null;
  };

  const isFileOrCanvasDrag = (dt: DataTransfer | null | undefined): boolean => {
    if (getActiveDragItem()) return true;
    if (!dt) return false;
    const types = Array.from(dt.types || []);
    if (types.includes(GAMECRAFT_DRAG_MIME) || types.includes("Files")) return true;
    return Boolean(dt.files && dt.files.length > 0);
  };

  const insertTextIntoComposer = (snippet: string) => {
    if (!snippet) return;
    const el = textareaRef.current;
    if (el && !el.disabled) {
      const start = el.selectionStart ?? input.length;
      const end = el.selectionEnd ?? input.length;
      setInput((prev) => {
        const before = prev.slice(0, start);
        const after = prev.slice(end);
        const leadSep = before && !/[\s\n]$/.test(before) ? "\n" : "";
        const trailSep = after && !/^[\s\n]/.test(after) ? "\n" : "";
        const next = before + leadSep + snippet + trailSep + after;
        const caret = before.length + leadSep.length + snippet.length;
        window.requestAnimationFrame(() => {
          const ta = textareaRef.current;
          if (ta) {
            ta.focus();
            ta.setSelectionRange(caret, caret);
          }
        });
        return next;
      });
      setHistCursor(-1);
      return;
    }
    setInput((prev) => (prev ? `${prev}\n${snippet}` : snippet));
    setHistCursor(-1);
    textareaRef.current?.focus();
  };

  const readImageFile = (file: File) => {
    if (!isImageLikeFile(file)) return;
    if (!projectId) {
      onToast("请先选择一个工程后再附加图片");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        onUploadImage(reader.result, file.name || "粘贴参考图");
      }
    };
    reader.readAsDataURL(file);
  };

  const processDroppedFiles = (rawFiles: File[], nativePaths: string[]) => {
    const entries: Array<{ file?: File; nativePath: string }> = [];
    if (nativePaths.length > 0) {
      const remaining = [...rawFiles];
      for (let i = 0; i < nativePaths.length; i++) {
        const np = nativePaths[i];
        const base = np.replace(/\\/g, "/").split("/").pop()?.toLowerCase() || "";
        let matchIdx = i < remaining.length && remaining[i]?.name.toLowerCase() === base ? i : -1;
        if (matchIdx < 0 && base) {
          matchIdx = remaining.findIndex((f) => f.name.toLowerCase() === base);
        }
        const matched = matchIdx >= 0 ? remaining.splice(matchIdx, 1)[0] : undefined;
        entries.push({ file: matched, nativePath: np });
      }
    } else {
      for (const f of rawFiles) {
        entries.push({ file: f, nativePath: "" });
      }
    }

    if (entries.length === 0) return;

    const mentionAdded: string[] = [];
    const insertedPaths: string[] = [];
    const browserFallbackNames: string[] = [];
    let imageCount = 0;
    let uploadedCount = 0;
    let textReadCount = 0;

    for (const { file, nativePath } of entries) {
      if (isImageLikeFile(file, nativePath)) {
        if (file && file.size > 0 && projectId) {
          readImageFile(file);
          imageCount += 1;
        } else if (nativePath) {
          const rel = toProjectRelativePath(nativePath, projectRoot);
          if (rel) {
            onAddMentionFile(rel);
            mentionAdded.push(rel.split("/").pop() || rel);
          } else if (projectId && onImportAttachmentPath) {
            uploadedCount += 1;
            void Promise.resolve(onImportAttachmentPath(nativePath));
          } else {
            insertedPaths.push(nativePath);
          }
        } else if (!projectId) {
          onToast("请先选择一个工程后再附加图片");
        }
        continue;
      }

      if (nativePath) {
        const rel = toProjectRelativePath(nativePath, projectRoot);
        if (rel) {
          onAddMentionFile(rel);
          mentionAdded.push(rel.split("/").pop() || rel);
          continue;
        }
      }

      // External non-image files (e.g. .zip/.7z/.rar/.pdf/.glb/.mp3/.md):
      // Upload directly into project attachments/ so they render as real file chips
      // above the composer and remain readable inside the Agent project boundary.
      if (file && file.size > 0 && projectId && onUploadAttachment) {
        uploadedCount += 1;
        void Promise.resolve(onUploadAttachment(file));
        continue;
      }

      if (nativePath) {
        const looksLikeFile = /\.[a-z0-9]{1,12}$/i.test(nativePath.replace(/\\/g, "/").split("/").pop() || "");
        if (projectId && onImportAttachmentPath && (!file || file.size > 0 || looksLikeFile)) {
          uploadedCount += 1;
          void Promise.resolve(onImportAttachmentPath(nativePath));
        } else {
          insertedPaths.push(nativePath);
        }
        continue;
      }

      if (file) {
        if (!projectId) {
          onToast("请先选择一个工程后再附加文件");
          continue;
        }
        if (TEXT_SNIPPET_EXT_RE.test(file.name) && file.size > 0 && file.size <= 64 * 1024) {
          textReadCount += 1;
          const reader = new FileReader();
          reader.onload = () => {
            if (typeof reader.result === "string") {
              const snippet = `[文件: ${file.name}]\n\`\`\`\n${reader.result}\n\`\`\``;
              insertTextIntoComposer(snippet);
              onToast(`已读取并插入文件内容：${file.name}`);
            }
          };
          reader.readAsText(file);
        } else {
          browserFallbackNames.push(file.name);
        }
      }
    }

    if (insertedPaths.length > 0) {
      insertTextIntoComposer(insertedPaths.join("\n"));
    } else if (browserFallbackNames.length > 0) {
      insertTextIntoComposer(browserFallbackNames.map((n) => `[文件: ${n}]`).join("\n"));
    }

    if (mentionAdded.length > 0 && insertedPaths.length === 0 && imageCount === 0 && uploadedCount === 0) {
      onToast(
        mentionAdded.length === 1
          ? `已拖入项目文件：@${mentionAdded[0]}`
          : `已拖入 ${mentionAdded.length} 个项目文件`
      );
    } else if (insertedPaths.length > 0) {
      const label = insertedPaths[0].replace(/\\/g, "/").split("/").pop() || insertedPaths[0];
      onToast(
        insertedPaths.length === 1
          ? `已插入文件路径：${label}`
          : `已插入 ${insertedPaths.length} 个文件路径`
      );
    } else if (browserFallbackNames.length > 0 && textReadCount === 0 && imageCount === 0 && uploadedCount === 0) {
      onToast(`已加入文件引用：${browserFallbackNames.join("、")}`);
    }

    textareaRef.current?.focus();
  };

  const handlePaste = (e: React.ClipboardEvent) => {
    const dt = e.clipboardData;
    if (!dt) return;

    // Preserve native text paste whenever plain text is present (prevents Word/WPS/WeChat/Excel
    // rich-text clipboards that also carry an image preview bitmap from hijacking text paste).
    const plainText = dt.getData("text/plain") || "";
    if (plainText.length > 0) {
      return;
    }

    const imageFiles: File[] = [];
    const otherFiles: File[] = [];
    const seenNames = new Set<string>();

    const items = dt.items;
    if (items) {
      for (let i = 0; i < items.length; i++) {
        if (items[i].kind === "file") {
          const f = items[i].getAsFile();
          if (!f) continue;
          const key = `${f.name}:${f.size}:${f.type}`;
          if (seenNames.has(key)) continue;
          seenNames.add(key);
          if (isImageLikeFile(f)) imageFiles.push(f);
          else otherFiles.push(f);
        }
      }
    }
    if (dt.files && dt.files.length > 0) {
      for (let i = 0; i < dt.files.length; i++) {
        const f = dt.files[i];
        const key = `${f.name}:${f.size}:${f.type}`;
        if (seenNames.has(key)) continue;
        seenNames.add(key);
        if (isImageLikeFile(f)) imageFiles.push(f);
        else otherFiles.push(f);
      }
    }

    if (imageFiles.length > 0 && otherFiles.length === 0) {
      e.preventDefault();
      for (const img of imageFiles) {
        readImageFile(img);
      }
      return;
    }

    if (otherFiles.length > 0) {
      e.preventDefault();
      const allFiles = [...imageFiles, ...otherFiles];
      const pyReadFiles = (window as any).pywebview?.api?.read_clipboard_files;
      if (typeof pyReadFiles === "function") {
        Promise.resolve(pyReadFiles())
          .then((paths) => {
            const list = Array.isArray(paths) ? paths.map((p) => String(p)).filter(Boolean) : [];
            processDroppedFiles(allFiles, list);
          })
          .catch(() => processDroppedFiles(allFiles, []));
      } else {
        processDroppedFiles(allFiles, []);
      }
      return;
    }

    // Explorer Ctrl+C on a file/folder may yield empty clipboardData in some WebView2 builds.
    const pyReadFiles = (window as any).pywebview?.api?.read_clipboard_files;
    if (typeof pyReadFiles === "function") {
      Promise.resolve(pyReadFiles())
        .then((paths) => {
          const list = Array.isArray(paths) ? paths.map((p) => String(p)).filter(Boolean) : [];
          if (list.length > 0) processDroppedFiles([], list);
        })
        .catch(() => {});
    }
  };

  const handleDrop = (e: React.DragEvent) => {
    const canvasItem = readNativeCanvasDrag(e);
    if (!canvasItem && !isFileOrCanvasDrag(e.dataTransfer)) {
      dragDepthRef.current = 0;
      setDragOver(false);
      return;
    }

    e.preventDefault();
    dragDepthRef.current = 0;
    setDragOver(false);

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

    const fileList = e.dataTransfer?.files;
    if (!fileList || !fileList.length) return;
    const droppedFiles = Array.from(fileList);

    const wv = (window as any).chrome?.webview;
    if (wv && typeof wv.postMessageWithAdditionalObjects === "function") {
      let settled = false;
      const finish = (paths: string[]) => {
        if (settled) return;
        settled = true;
        window.removeEventListener("gamecraft:native-files-dropped", onNativePaths);
        window.clearTimeout(timer);
        processDroppedFiles(droppedFiles, paths);
      };
      const onNativePaths = (ev: Event) => {
        const raw = (ev as CustomEvent<{ paths?: unknown }>).detail?.paths;
        const paths = Array.isArray(raw) ? raw.map((p) => String(p)).filter(Boolean) : [];
        finish(paths);
      };
      const timer = window.setTimeout(() => finish([]), 260);
      window.addEventListener("gamecraft:native-files-dropped", onNativePaths, { once: true });
      try {
        wv.postMessageWithAdditionalObjects("GameCraftFilesDropped", fileList);
      } catch {
        finish([]);
      }
      return;
    }

    processDroppedFiles(droppedFiles, []);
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
    if (!trimmed || draftConsumed.current || (!activeSession && onChooseEngine)) return;
    draftConsumed.current = true;
    const exactSlash = availableCommands.find((c) => c.cmd === trimmed);
    if (exactSlash) {
      selectSlash(exactSlash);
      return;
    }
    setHistCursor(-1);
    setPopupKind("none");
    if (sending && !forceQueue && onSteerLive) {
      setInput("");
      onSteerLive(input);
      return;
    }
    if (sending && !onQueuePrompt) {
      draftConsumed.current = false;
      return;
    }
    const sent = sending ? onQueuePrompt!(input) : onSend(input);
    if (!sent) {
      setInput("");
      return;
    }
    void sent.then((accepted) => {
      if (accepted === false) draftConsumed.current = false;
      else setInput(current => current === input ? "" : current);
    }, () => {
      draftConsumed.current = false;
      onToast("发送状态未确认，已保留草稿。请先核对任务记录。");
    });
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.nativeEvent as any).isComposing || (e.nativeEvent as any).keyCode === 229) return;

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

    if (activeQuestionCard && !isCardAside && !sending) {
      if (e.key === "Escape") {
        e.preventDefault();
        setAsideByCardId((prev) => ({ ...prev, [activeQuestionCard.id]: true }));
        return;
      }
      if (
        (e.metaKey || e.ctrlKey) &&
        e.key === "Enter" &&
        !activeQuestionCard.multiSelect &&
        !input.trim()
      ) {
        e.preventDefault();
        const target =
          activeQuestionCard.options.find((opt) => opt.recommended) ||
          activeQuestionCard.options[0];
        if (target) void handleQuestionSingle(target);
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
        const recalled = userHistory[nextIdx];
        setInput(recalled);
        window.requestAnimationFrame(() => {
          const el = textareaRef.current;
          if (el) el.setSelectionRange(recalled.length, recalled.length);
        });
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
        const met = m.meta?.metrics ?? m.meta?.workflow?.metrics;
        const tools = m.tool_events || [];
        const failed = tools.filter((t) => !t.ok);
        md = [
          `# GameCraft · 历史轮次摘要 (${m.id})`,
          `- 模型：${met ? modelSummary(met) : "未知"}`,
          met ? `- 耗时：${met.durationSec == null ? "-" : fmtDuration(met.durationSec)} · Token：${met.totalTokens ?? "-"} · 缓存：${met.cacheHitPct == null ? "-" : met.cacheHitPct + "%"} · 估算：${fmtUsd(met.costUsd) || "-"}` : "",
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

  // Coalesce consecutive Gemini Web MCP single-step sync messages into one clean continuous timeline rail
  const displayEntries = useMemo(() => {
    const out: Array<{ msg: ChatMessage; isPureMcpSync: boolean; key: string }> = [];
    for (const m of messages) {
      if (m.role === "user" && m.meta?.hiddenInChat) continue;
      const isMcp =
        m.role === "assistant" &&
        Boolean(m.tool_events && m.tool_events.length > 0) &&
        (m.meta?.source === "gemini_web_mcp" ||
          (typeof m.content === "string" && m.content.trim().startsWith("**【Gemini 网页 · 已同步执行】**")));
      const prev = out[out.length - 1];
      if (isMcp && prev && prev.isPureMcpSync) {
        prev.msg = {
          ...prev.msg,
          id: m.id,
          created_at: m.created_at || prev.msg.created_at,
          tool_events: [...(prev.msg.tool_events || []), ...(m.tool_events || [])],
          snapshot: m.snapshot || prev.msg.snapshot,
          content: `${prev.msg.content}\n${m.content}`,
        };
      } else {
        out.push({ msg: m, isPureMcpSync: isMcp, key: m.id });
      }
    }
    return out;
  }, [messages]);

  // Derive the source card from the latest durable compensation, including after a reload.
  const receiptForDisplay = useMemo(() => {
    const key = (r: OperationReceipt, turnId: string, operationId: string) =>
      JSON.stringify([r.projectId, r.sessionId, turnId, operationId]);
    const byOperation = new Map<string, OperationReceipt>();
    for (const m of messages) {
      const r = m.meta?.operationReceipt ?? m.meta?.workflow?.operationReceipt;
      const src = r?.recoverySource;
      if (m.role === "system" && r && src?.turnId && src.operationId && r.sessionId === m.session_id)
        byOperation.set(key(r, src.turnId, src.operationId), r);
    }
    return (m: ChatMessage): OperationReceipt | null => {
      const r = m.meta?.operationReceipt ?? m.meta?.workflow?.operationReceipt;
      if (!r || !r.sessionId || m.session_id !== r.sessionId || r.recoverySource) return r ?? null;
      // A fresh conflict/preview after undoing the compensation supersedes its historical notice.
      if (r.conflictDiagnostics && r.conflictDiagnostics.userDecision !== "applied") return r;
      const ids = [r.conflictDiagnostics?.operationId, ...(r.recoveries ?? []).map(item => item.operationId)];
      const matches = ids.flatMap(id => id ? [byOperation.get(key(r, r.turnId, id))] : [])
        .filter((item): item is OperationReceipt => Boolean(item?.recoverySource));
      const linked = matches[0];
      if (!linked?.recoverySource) return r;
      const source = linked.recoverySource;
      if (r.conflictDiagnostics && source.operationId !== r.conflictDiagnostics.operationId) return r;
      if (linked.status === "undone" || linked.mutationStatus === "undone") {
        return { ...r, conflictDiagnostics: null, hostSummary: "局部恢复已撤回，文件回到恢复前的版本。" };
      }
      if (linked.status !== "committed" && linked.status !== "completed") return r;
      return { ...r, hostSummary: "已局部恢复，保留了其他修改。",
        conflictDiagnostics: { operationId: source.operationId, target: source.target, userDecision: "applied" } };
    };
  }, [messages]);

  // The composer owns stop/steering while the model speaks. Keep approvals,
  // failures and undo controls visible, but never repeat a matching terminal receipt.
  const latestMessage = messages.at(-1);
  const inlineReceipt = latestMessage && latestMessage.role !== "user"
    ? receiptForDisplay(latestMessage) : null;
  const bannerReceipt = liveIntentResolution?.operationReceipt;
  const redundantBanner = !liveIntentResolution?.pendingOperationId &&
    !liveIntentResolution?.constraintConflicts?.length && (
      ((liveIntentResolution?.strategy === "agent_direct" || liveIntentResolution?.strategy === "runtime") &&
        ((sending && bannerReceipt?.status === "executing") ||
          (bannerReceipt?.status === "answered" && !bannerReceipt.hostSummary && !bannerReceipt.undoable)) &&
        bannerReceipt.mutated === false && !bannerReceipt.pendingOperationId && !bannerReceipt.pendingApproval &&
        !bannerReceipt.conflictDiagnostics && !liveIntentResolution.spokenPlan) ||
      (sending && !bannerReceipt && liveIntentResolution?.strategy === "execute_with_checkpoint" &&
        !liveIntentResolution.spokenPlan && !liveIntentResolution.systemHint) ||
      ((liveIntentResolution?.strategy === "runtime" || liveIntentResolution?.strategy === "agent_direct") &&
        !liveIntentResolution.extractedConstraints?.length && !!inlineReceipt?.operationId &&
        bannerReceipt?.operationId === inlineReceipt.operationId &&
        bannerReceipt.turnId === inlineReceipt.turnId && bannerReceipt.projectId === inlineReceipt.projectId &&
        bannerReceipt.sessionId === inlineReceipt.sessionId && !bannerReceipt.pendingApproval &&
        !bannerReceipt.pendingOperationId && !bannerReceipt.conflictDiagnostics &&
        bannerReceipt.status === inlineReceipt.status &&
        ["committed", "completed", "partial", "blocked", "failed", "cancelled", "undone", "unknown", "interrupted"].includes(bannerReceipt.status) &&
        bannerReceipt.mutationStatus === inlineReceipt.mutationStatus && bannerReceipt.mutated === inlineReceipt.mutated &&
        bannerReceipt.goalCoverage === inlineReceipt.goalCoverage && bannerReceipt.hostSummary === inlineReceipt.hostSummary &&
        bannerReceipt.reason === inlineReceipt.reason && bannerReceipt.undoable === inlineReceipt.undoable &&
        (!canUndoReceipt(bannerReceipt) || canUndoReceipt(inlineReceipt)))
    );

  // Send a new request through the selected model. Never replay a tool call or an approval.
  const lastMessage = displayEntries[displayEntries.length - 1]?.msg;
  const lastReceipt = lastMessage && receiptForDisplay(lastMessage);
  const canResume = !sending && !!activeSession && activeSession.project_id === projectId &&
    lastMessage?.session_id === activeSession.id && lastMessage.role !== "user" &&
    !!lastReceipt?.turnId && lastReceipt.sessionId === activeSession.id && lastReceipt.projectId === projectId &&
    ["partial", "cancelled", "interrupted"].includes(String(lastReceipt.status)) &&
    !["unknown", "undone"].includes(String(lastReceipt.mutationStatus));

  const prevUserByIdx = useMemo(() => {
    const map: Array<ChatMessage | undefined> = new Array(displayEntries.length);
    let lastUser: ChatMessage | undefined;
    for (let i = 0; i < displayEntries.length; i++) {
      map[i] = lastUser;
      if (displayEntries[i].msg.role === "user") lastUser = displayEntries[i].msg;
    }
    return map;
  }, [displayEntries]);

  // Antigravity-style left-edge conversation turn jump dots (with thumbnail preview + drag-scrub support)
  const turnAnchors = useMemo(() => {
    const list: Array<{
      key: string;
      turnNo: number;
      preview: string;
      time: string;
      isMcp: boolean;
      pickCount: number;
      thumbUrl: string;
    }> = [];
    let turnNo = 0;
    for (let i = 0; i < displayEntries.length; i++) {
      const { msg: m, isPureMcpSync, key } = displayEntries[i];
      if (m.role === "user") {
        turnNo += 1;
        const clean = (m.content || "").replace(/\s+/g, " ").trim();
        const firstPickThumb =
          m.picks?.find((p) => p.cropUrl || p.annotatedUrl)?.cropUrl ||
          m.picks?.find((p) => p.annotatedUrl)?.annotatedUrl ||
          "";
        const nextEntry = displayEntries[i + 1];
        const nextSnapThumb =
          !firstPickThumb && nextEntry?.msg.role === "assistant" && nextEntry.msg.snapshot?.imageUrl
            ? nextEntry.msg.snapshot.imageUrl
            : "";
        list.push({
          key,
          turnNo,
          preview: clean ? (clean.length > 72 ? `${clean.slice(0, 72)}…` : clean) : "（附带图片 / 选区指令）",
          time: m.created_at ? m.created_at.slice(11, 16) : "",
          isMcp: false,
          pickCount: m.picks?.length || 0,
          thumbUrl: firstPickThumb || nextSnapThumb,
        });
      } else if (isPureMcpSync && (i === displayEntries.length - 1 || displayEntries[i - 1]?.msg.role !== "user")) {
        turnNo += 1;
        const cnt = m.tool_events?.length || 0;
        list.push({
          key,
          turnNo,
          preview: `Gemini 网页同步 · 已执行 ${cnt} 步操作`,
          time: m.created_at ? m.created_at.slice(11, 16) : "",
          isMcp: true,
          pickCount: 0,
          thumbUrl: m.snapshot?.imageUrl || "",
        });
      }
    }
    return list;
  }, [displayEntries]);

  const turnAnchorsRef = useRef(turnAnchors);
  turnAnchorsRef.current = turnAnchors;

  const anchorScrollRafRef = useRef<number | null>(null);
  const syncActiveAnchor = React.useCallback(() => {
    if (anchorScrollRafRef.current !== null) return;
    anchorScrollRafRef.current = window.requestAnimationFrame(() => {
      anchorScrollRafRef.current = null;
      const feed = feedRef.current;
      const anchors = turnAnchorsRef.current;
      if (!feed || anchors.length === 0 || typeof IntersectionObserver === "undefined") return;
      if (feed.scrollHeight - feed.scrollTop - feed.clientHeight < 36) {
        const lastKey = anchors[anchors.length - 1].key;
        setActiveAnchorKey((prev) => (prev === lastKey ? prev : lastKey));
      }
    });
  }, []);

  useEffect(() => {
    const feed = feedRef.current;
    const anchors = turnAnchorsRef.current;
    if (!feed || anchors.length === 0 || typeof IntersectionObserver === "undefined") return;
    const visible = new Set<string>();
    const io = new IntersectionObserver(
      (entries) => {
        for (const en of entries) {
          const k = (en.target as HTMLElement).dataset.anchorKey;
          if (!k) continue;
          if (en.isIntersecting) visible.add(k);
          else visible.delete(k);
        }
        if (visible.size === 0) return;
        for (const a of turnAnchorsRef.current) {
          if (visible.has(a.key)) {
            setActiveAnchorKey((prev) => (prev === a.key ? prev : a.key));
            break;
          }
        }
      },
      { root: feed, rootMargin: "-10% 0px -65% 0px", threshold: 0 },
    );
    for (const a of anchors) {
      const node = msgNodeMapRef.current[a.key];
      if (node) { node.dataset.anchorKey = a.key; io.observe(node); }
    }
    return () => {
      io.disconnect();
      if (anchorScrollRafRef.current !== null) {
        window.cancelAnimationFrame(anchorScrollRafRef.current);
        anchorScrollRafRef.current = null;
      }
    };
  }, [turnAnchors.length, activeSession?.id]);

  useEffect(() => {
    if (!activeAnchorKey) return;
    const btn = dotBtnMapRef.current[activeAnchorKey];
    if (btn) btn.scrollIntoView({ block: "nearest" });
  }, [activeAnchorKey]);

  const jumpToAnchor = (anchorKey: string, isLast: boolean, instant = false) => {
    const node = msgNodeMapRef.current[anchorKey];
    if (!node) return;
    stickToBottomRef.current = isLast;
    setActiveAnchorKey(anchorKey);
    node.scrollIntoView({ behavior: instant ? "auto" : "smooth", block: "start" });
    if (!instant) {
      setFlashedAnchorKey(anchorKey);
      if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
      flashTimerRef.current = window.setTimeout(() => {
        flashTimerRef.current = null;
        setFlashedAnchorKey("");
      }, 1150);
    }
  };

  const scrubCleanupRef = useRef<(() => void) | null>(null);
  useEffect(() => {
    return () => {
      if (flashTimerRef.current !== null) {
        window.clearTimeout(flashTimerRef.current);
        flashTimerRef.current = null;
      }
      scrubCleanupRef.current?.();
      scrubCleanupRef.current = null;
    };
  }, []);

  // Drag-scrub vertically along left turn dots for instant iOS-style timeline navigation
  const handleDotRailPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || turnAnchorsRef.current.length < 2) return;
    scrubCleanupRef.current?.();
    const findNearestAnchor = (clientY: number) => {
      const list = turnAnchorsRef.current;
      let bestIdx = 0;
      let bestDist = Infinity;
      for (let i = 0; i < list.length; i++) {
        const btn = dotBtnMapRef.current[list[i].key];
        if (!btn) continue;
        const r = btn.getBoundingClientRect();
        const dist = Math.abs(clientY - (r.top + r.height / 2));
        if (dist < bestDist) {
          bestDist = dist;
          bestIdx = i;
        }
      }
      return { item: list[bestIdx], isLast: bestIdx === list.length - 1 };
    };

    const startY = e.clientY;
    let scrubbing = false;
    let lastKey = "";

    const onMove = (ev: PointerEvent) => {
      if (!scrubbing && Math.abs(ev.clientY - startY) < 6) return;
      if (!scrubbing) {
        scrubbing = true;
        setScrubbingDots(true);
      }
      const { item, isLast } = findNearestAnchor(ev.clientY);
      if (item && item.key !== lastKey) {
        lastKey = item.key;
        setHoveredAnchorKey(item.key);
        jumpToAnchor(item.key, isLast, true);
      }
    };

    const detach = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      if (scrubCleanupRef.current === detach) scrubCleanupRef.current = null;
    };

    const onUp = () => {
      detach();
      if (scrubbing) {
        setScrubbingDots(false);
        setHoveredAnchorKey("");
      }
    };

    scrubCleanupRef.current = detach;
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  };

  const openFilePathRef = useRef(onOpenFilePath);
  openFilePathRef.current = onOpenFilePath;

  const handleFileLinkClick = React.useCallback((filePath: string) => {
    if (openFilePathRef.current) {
      openFilePathRef.current(filePath);
      return;
    }
    navigator.clipboard?.writeText(filePath).catch(() => {});
    const base = filePath.split(/[\\/]/).pop() || filePath;
    toastRef.current(`已复制文件路径：${base}`);
  }, []);

  // The same host evidence is displayed for a model reply and a standalone system notice.
  function renderReceipt(m: ChatMessage, idx: number) {
    const system = m.role === "system";
    const prevUser = prevUserByIdx[idx];
    const receipt = receiptForDisplay(m);
    const wf = m.meta?.workflow;
    const hostReceipt = wf?.hostReceipt ?? receipt?.hostReceipt ?? null;
    const mutationStatus = receipt?.mutationStatus || wf?.mutationStatus || "";
    const goalCoverage = receipt?.goalCoverage || wf?.goalCoverage || "";
    const allGoalsVerified =
      typeof receipt?.allGoalsVerified === "boolean"
        ? receipt.allGoalsVerified
        : wf?.allGoalsVerified;
    const verifiedCount =
      typeof receipt?.verifiedCount === "number"
        ? receipt.verifiedCount
        : wf?.verifiedCount;
    const verifiedTargets = Array.isArray(receipt?.verifiedTargets)
      ? receipt!.verifiedTargets.filter(Boolean)
      : Array.isArray(wf?.verifiedTargets)
      ? wf!.verifiedTargets.filter(Boolean)
      : [];
    const systemError = (m.meta?.systemError || (typeof wf?.error === "string" ? wf.error : "") || "").trim();
    const receiptStatus = String(receipt?.status || wf?.status || (systemError || m.id.startsWith("err_") ? "failed" : ""));
    const isUndone =
      receiptStatus === "undone" ||
      mutationStatus === "undone" ||
      goalCoverage === "undone";
    const statusOpts = {
      goalCoverage,
      mutationStatus,
      mutated: receipt?.mutated ?? wf?.mutated,
      allGoalsVerified,
    };
    const fallbackSummary =
      !isUndone && typeof verifiedCount === "number" && verifiedCount > 0
        ? `已核验 ${verifiedCount} 项修改${verifiedTargets.length ? `：${verifiedTargets.join("、")}` : ""}`
        : "";
    const hostSummary = (receipt?.hostSummary || wf?.hostSummary || hostReceipt?.summary || fallbackSummary || "").trim();
    const conflictDiagnostics = receipt?.conflictDiagnostics === null ? null : receipt?.conflictDiagnostics ?? wf?.conflictDiagnostics ?? null;
    const hostItems = Array.isArray(hostReceipt?.items) ? hostReceipt!.items.filter((it) => it && String(it.summary || "").trim()) : [];
    const reasonText = (receipt?.reason || "").trim();
    const pendingApprovalObj = receipt?.pendingApproval ?? wf?.pendingApproval ?? null;
    const pendingOpId = String(
      receipt?.pendingOperationId ||
        (pendingApprovalObj && typeof pendingApprovalObj.id === "string" ? pendingApprovalObj.id : "") ||
        ""
    ).trim();
    const savedDraftDeliv: TurnDeliverable | null =
      m.meta?.deliverable ??
      receipt?.deliverable ??
      (receipt?.draftId
        ? {
            type: "model_3d",
            name: "已保存模型草稿",
            status: receipt.previewBound === false ? "saved_unbound" : "ready",
            draftId: receipt.draftId,
            draftVersionId: receipt.draftVersionId ?? undefined,
            draftSaved: receipt.draftSaved ?? true,
            previewBound: receipt.previewBound,
            canvasVisible: receipt.canvasVisible,
            placedInStudio: receipt.placedInStudio,
            bindError: receipt.bindError,
            recoveryAvailable: receipt.recoveryAvailable ?? true,
            turnId: receipt.turnId,
            sessionId: receipt.sessionId,
            projectId: receipt.projectId,
            operationId: receipt.operationId,
            targetPanel: "modeling_editor",
          }
        : null);
    const isSavedUnbound = Boolean(
      savedDraftDeliv?.draftId &&
        (savedDraftDeliv.status === "saved_unbound" ||
          (savedDraftDeliv.draftSaved !== false &&
            (savedDraftDeliv.previewBound === false || receipt?.previewBound === false)))
    );
    const showSavedRecoveryInReceipt = Boolean(!isUndone && isSavedUnbound && (system || !m.meta?.deliverable));
    const canShowUndo = !isUndone && Boolean(onUndoLatestIntent) && canUndoReceipt(receipt);
    const approvalState =
      pendingApprovalObj && typeof pendingApprovalObj.state === "string"
        ? pendingApprovalObj.state
        : "pending";
    const livePendingId = liveIntentResolution?.pendingOperationId ?? bannerReceipt?.pendingOperationId ??
      bannerReceipt?.pendingApproval?.id;
    const approvalInBanner = !!pendingOpId && pendingOpId === livePendingId &&
      (["confirm_high_risk", "confirm_constraint_conflict", "awaiting_approval"].includes(liveIntentResolution?.strategy ?? "") ||
        bannerReceipt?.status === "awaiting_approval") &&
      (!bannerReceipt?.status || ["awaiting_approval", "awaiting_confirmation"].includes(bannerReceipt.status)) &&
      (!bannerReceipt?.pendingApproval?.state || bannerReceipt.pendingApproval.state === "pending") &&
      !liveIntentResolution?.confirmedByUser;
    const isWaitingApproval = !isUndone && !approvalInBanner &&
      Boolean(pendingOpId) &&
      Boolean(onConfirmPendingIntent) &&
      approvalState === "pending" &&
      (receiptStatus === "awaiting_approval" ||
        receiptStatus === "awaiting_confirmation" ||
        receiptStatus === "waiting_user");
    const verification = receipt?.hostVerification ?? wf?.hostVerification;
    const missing = receipt?.missingEvidenceDetails ?? wf?.missingEvidenceDetails ?? verification?.missingEvidenceDetails;
    const kinds = new Set(Array.isArray(missing) ? missing.flatMap(item => item?.missingKinds ?? []) : []);
    const writeVerified = receipt?.codeWriteVerified ?? wf?.codeWriteVerified ?? verification?.codeWriteVerified;
    const played = receipt?.playtestVerified ?? wf?.playtestVerified ?? verification?.playtestVerified;
    const uncertain = receiptStatus === "unknown" || mutationStatus === "unknown";
    const stopped = receiptStatus === "cancelled" || receiptStatus === "interrupted";
    const failed = receiptStatus === "blocked" || receiptStatus === "failed";
    const warning = !isUndone && (failed || uncertain || isSavedUnbound || receiptStatus === "partial" ||
      goalCoverage === "incomplete" || mutationStatus === "partial" || verification?.conflictWithModelReply ||
      kinds.size > 0 || (verification?.blockingFailuresCount ?? 0) > 0);
    const content = m.content.trim();
    const reason = systemError || (warning || stopped || isWaitingApproval || system ? reasonText : "");
    // A provider can return the same text (or a truncated copy) in both fields.
    // Only deduplicate the display. Status and available actions come from the receipt.
    const note = isUndone ? (system && !receipt?.recoverySource ? content : "") :
      system ? reason || content : content.includes(reason) ? "" : reason;
    const summary = hostSummary !== content || system ? hostSummary : "";
    const plainReply = !receiptStatus || receiptStatus === "answered" ||
      (["completed", "verified"].includes(receiptStatus) && receipt?.readOnly === true);
    if (!system && (content || !summary) && plainReply && !warning && !note && !conflictDiagnostics &&
      !verification?.priorTurnFailureCount && !verification?.staleEvidenceCount &&
      !statusOpts.mutated && !isUndone && !canShowUndo && !isWaitingApproval && !receipt?.visualComparison &&
      !receipt?.partialUndo && !writeVerified && !played && !receipt?.draftSaved && !receipt?.placedInStudio &&
      (!mutationStatus || mutationStatus === "none") && (!goalCoverage || goalCoverage === "unlisted")) {
        return receipt && mutationStatus === "none" && receiptStatus === "answered"
          ? <small className="muted">本轮未写入工程</small> : null;
      }

    const tier = isUndone ? null : receiptTierInfo(receipt, receiptStatus);
    const mutation = mutationStatusLabel(mutationStatus);
    const coverage = goalCoverageDisplayLabel(goalCoverage);
    const conflict = !isUndone && conflictDiagnostics;
    const pendingEvidence = kinds.size > 0 || (verification?.staleEvidenceCount ?? 0) > 0;
    const verifiedWithPending = receiptStatus === "partial" && mutationStatus === "verified" &&
      writeVerified === true && statusOpts.mutated === true && (pendingEvidence || (verification?.priorTurnFailureCount ?? 0) > 0);
    const status = conflict
      ? conflict.userDecision === "applied" ? "已局部恢复"
        : conflict.userDecision === "keep_current" ? "已保留人工修改" : "撤回遇到冲突"
      : receipt?.partialUndo && !isUndone && !uncertain ? "已撤回部分修改"
      : verifiedWithPending ? "写入已核验"
      : executionStatusLabel(receiptStatus, statusOpts);
    const facts: string[] = [];
    if (!isUndone && !conflict && !receipt?.partialUndo) {
      if (uncertain && stopped) facts.push(receiptStatus === "cancelled" ? "已停止" : "任务中断");
      if (failed && (statusOpts.mutated || uncertain)) facts.push(receiptStatus === "blocked" ? "后续步骤受阻" : "执行失败");
      if (!uncertain && stopped && statusOpts.mutated) facts.push("已保留修改");
      if (!uncertain && writeVerified && !verifiedWithPending) facts.push("写入已核验");
      if (kinds.has("playtest")) facts.push("试玩待验证");
      else if (played === true) facts.push("试玩已验证");
      if (kinds.has("write")) facts.push(writeVerified ? "其余修改待核验" : "写入待核验");
      else if (kinds.has("readback")) facts.push("回读待核验");
      if (kinds.has("build_artifact")) facts.push("构建待验证");
      if (kinds.has("export_artifact")) facts.push("导出待验证");
      if (kinds.has("reverify") || (verification?.staleEvidenceCount ?? 0) > 0) facts.push("需重新核验");
      if ((verification?.priorTurnFailureCount ?? 0) > 0) facts.push("前序问题待处理");
      if (verification?.conflictWithModelReply) facts.push("回复与核验结果不一致");
    }
    if (verifiedWithPending && !facts.length) facts.push("仍有步骤待核对");
    const showSummary = Boolean(summary && (system || !content) && (!note || note === summary));
    const undoItems = canShowUndo ? (receipt?.recoveries ?? []).filter(item =>
      item.kind === "undo" && item.operationId && item.operationId !== conflictDiagnostics?.operationId &&
      item.undoable !== false && !item.undone) : [];
    const hasDetails = Boolean(tier || mutation || coverage || (summary && !showSummary && summary !== note) ||
      (!isUndone && hostItems.length > 0) || undoItems.length);
    const headline = (
      <>
        {warning && !conflict && <AlertTriangle size={14} aria-hidden />}
        <span data-testid={system ? "system-status-badge" : "receipt-status-badge"}>{status || "执行记录"}</span>
        {facts.map(fact => <span key={fact} className="gc-result-fact">{fact}</span>)}
      </>
    );
    return (
      <div className={"gc-result" + (warning ? " is-warning" : "")}
        data-testid={!system && !hasDetails ? "message-receipt-card" : undefined}
        data-receipt-status={receiptStatus} data-workflow-status={wf?.status}>
        {showSummary && <div data-testid="receipt-host-summary">{summary}</div>}
        {note && !(showSummary && note === summary) && <div data-testid={system ? "system-message-detail" : "receipt-reason"}>{note}</div>}
        <div className="gc-result-row" data-testid={system ? "system-execution-summary" : "execution-summary"}>
          {hasDetails ? (
            <details className="gc-result-details">
              <summary title="查看执行详情">{headline}<ChevronRight size={14} aria-hidden /></summary>
              <div className="gc-result-body" data-testid={system ? "system-receipt-details" : "message-receipt-card"}
                data-receipt-status={receiptStatus}>
                {(tier || mutation || coverage) && <div className="gc-result-tags">
                  {tier && <span data-testid="receipt-tier-badge" data-tier={tier.key}>{tier.label}</span>}
                  {mutation && <span data-testid="receipt-mutation-badge">{mutation}</span>}
                  {coverage && <span data-testid="receipt-coverage-badge">{coverage}</span>}
                </div>}
                {summary && !showSummary && summary !== note && <div data-testid="receipt-host-summary">{summary}</div>}
                {!isUndone && hostItems.length > 0 && <ul>
                  {hostItems.map((item, i) => <li key={item.callId || i}>{item.summary}</li>)}
                </ul>}
                {receipt && undoItems.length > 0 && <div className="gc-result-actions">
                  {undoItems.map(item => (
                    <button type="button" key={item.operationId} className="btn btn-sm btn-ghost"
                      data-testid={"receipt-btn-undo-op-" + item.operationId}
                      onClick={() => onUndoLatestIntent?.(receipt, { scope: "operation", operationId: item.operationId })}>
                      <RotateCcw size={12} /> 撤回 {item.target || (item.tool && describeToolAction(item.tool).label) || "此项"}
                    </button>
                  ))}
                </div>}
              </div>
            </details>
          ) : (status || facts.length > 0) && <div className="gc-result-label">{headline}</div>}
          {canShowUndo && receipt && !conflictDiagnostics && <button type="button" className="btn btn-ghost btn-sm"
            data-testid="receipt-btn-undo" onClick={() => onUndoLatestIntent?.(receipt)}>
            <RotateCcw size={12} /> 撤回
          </button>}
        </div>
        {receipt && conflict && <ConflictRecoveryCard receipt={receipt} diagnostics={conflict}
          onRecover={onRecoverConflict} readOnly={sending || mode !== "agent"} />}
        {showSavedRecoveryInReceipt && <span data-testid="receipt-saved-unbound-badge">草稿已保存，画布连接失败</span>}
        <div className="gc-result-actions">
          {showSavedRecoveryInReceipt && savedDraftDeliv && <>
            <button type="button" className="btn btn-sm" data-testid="receipt-btn-open-draft"
              onClick={() => onOpenSavedDraft ? onOpenSavedDraft(savedDraftDeliv) : onOpenDeliverableWorkbench?.(savedDraftDeliv)}>
              打开草稿
            </button>
            <button type="button" className="btn btn-sm" data-testid="receipt-btn-retry-display"
              onClick={() => onRetryDeliverableDisplay ? onRetryDeliverableDisplay(savedDraftDeliv) : onOpenSavedDraft?.(savedDraftDeliv)}>
              重试显示
            </button>
          </>}
          {isWaitingApproval && <>
            <button type="button" className="btn btn-primary btn-sm" data-testid="receipt-btn-approve"
              onClick={() => onConfirmPendingIntent?.(pendingOpId, "confirm", [])}>确认执行</button>
            <button type="button" className="btn btn-sm" data-testid="receipt-btn-reject"
              onClick={() => onConfirmPendingIntent?.(pendingOpId, "cancel", [])}>取消</button>
          </>}
          {system && !sending && !isUndone && receiptStatus === "blocked" && prevUser && receipt?.mutated === false && mutationStatus !== "unknown" && (
            <button type="button" className="btn btn-sm" disabled={Boolean(input.trim())}
              onClick={() => { setInput(prevUser.content); textareaRef.current?.focus(); }}>
              <Pencil size={11} /> 载入原指令
            </button>
          )}
          {!sending && !isUndone && receiptStatus === "failed" && prevUser && !uncertain &&
            (statusOpts.mutated === false || (!receipt && !wf && !m.tool_events?.length)) && (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => (onRetryMessage ? onRetryMessage(prevUser) : onSend(prevUser.content))}
            >
              <RotateCcw size={11} /> {prevUser.picks?.length ? "一键重试（含原图轮廓）" : "一键重试"}
            </button>
          )}
          {!sending && !isUndone && receiptStatus === "failed" && (
            <button type="button" className="btn btn-sm" onClick={onManageProviders}>
              <SlidersHorizontal size={11} /> 检查代理 / 切换模型
            </button>
          )}
        </div>
        {!isUndone && receipt?.visualComparison && (() => {
          const vc = receipt.visualComparison;
          const vcBeforeUrl = receipt.beforeImageUrl || vc.beforeImageUrl || null;
          const vcAfterUrl = receipt.afterImageUrl || vc.afterImageUrl || null;
          const vcOpMatches = !vc.operationId || !receipt.operationId || vc.operationId === receipt.operationId;
          const vcOpId = vc.operationId || receipt.operationId;
          const vcReason =
            vc.reason ||
            vc.comparabilityReason ||
            (Array.isArray(vc.comparabilityReasons) && vc.comparabilityReasons.length > 0
              ? vc.comparabilityReasons.join("；")
              : "");
          if (vc.comparable === true && vcOpMatches && vcBeforeUrl && vcAfterUrl) {
            return (
              <div
                data-testid="receipt-visual-compare"
                style={{
                  display: "grid",
                  gap: 6,
                  padding: "6px 8px",
                  borderRadius: 8,
                  border: "1px solid rgba(56, 189, 248, 0.28)",
                  background: "var(--bg-surface)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6, fontSize: 11 }}>
                  <span style={{ color: "var(--ink-2)", fontWeight: 600 }}>视觉前后对比（同机位可比）</span>
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                  <img src={vcBeforeUrl} alt="修改前" style={{ width: "100%", borderRadius: 6, objectFit: "cover", maxHeight: 120 }} />
                  <img src={vcAfterUrl} alt="修改后" style={{ width: "100%", borderRadius: 6, objectFit: "cover", maxHeight: 120 }} />
                </div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    data-testid="receipt-compare-accept"
                    onClick={() => onToast("已接受本次视觉修改")}
                  >
                    接受
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    data-testid="receipt-compare-continue"
                    onClick={() => onSend(`继续基于操作 ${vcOpId} 优化视觉效果`)}
                  >
                    继续
                  </button>
                  {canShowUndo && !conflictDiagnostics && (
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      data-testid="receipt-compare-undo"
                      onClick={() => onUndoLatestIntent?.(receipt, { scope: "operation", operationId: vcOpId })}
                    >
                      撤回此操作
                    </button>
                  )}
                </div>
              </div>
            );
          }
          if (vc.comparable === false || !vcOpMatches) {
            return (
              <div
                role="status"
                data-testid="receipt-visual-compare-blocked"
                style={{
                  padding: "5px 8px",
                  borderRadius: 6,
                  border: "1px solid rgba(245, 158, 11, 0.35)",
                  background: "rgba(245, 158, 11, 0.08)",
                  color: "var(--gc-warning)",
                  fontSize: 11,
                }}
              >
                前后画面不可直接对比：{!vcOpMatches ? "视觉对比证据与当前操作编号不一致" : (vcReason || "机位、代次或帧时序不一致")}
              </div>
            );
          }
          return null;
        })()}
      </div>
    );
  }


  const showChatDropOverlay = dragOver || Boolean(pointerDropItem);

  return (
    <section
      className={`chat-pane ${showChatDropOverlay ? "is-drop-target" : ""} ${rightCollapsed && pinnedWidthPx == null ? "is-expanded-full" : ""}`}
      style={
        pinnedWidthPx != null
          ? { width: `${pinnedWidthPx}px`, flex: `0 0 ${pinnedWidthPx}px` }
          : { width: `var(--chat-w, ${widthPercent}%)` }
      }
      onDragEnter={(e) => {
        if (!isFileOrCanvasDrag(e.dataTransfer)) return;
        e.preventDefault();
        dragDepthRef.current += 1;
        setDragOver(true);
      }}
      onDragOver={(e) => {
        if (!isFileOrCanvasDrag(e.dataTransfer)) return;
        e.preventDefault();
        if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
        if (!dragOver) setDragOver(true);
      }}
      onDragLeave={(e) => {
        if (!dragOver && dragDepthRef.current === 0) return;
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
                : "松开即可将文件、图片或路径加入对话"}
            </span>
          </div>
        </div>
      )}

      <div className="chat-feed-wrap">
        {turnAnchors.length >= 2 && (
          <nav
            className={`dc-turn-dots ${scrubbingDots ? "is-scrubbing" : ""}`}
            aria-label="历史对话快速跳转（点击或按住上下滑扫）"
            onMouseLeave={() => {
              if (!scrubbingDots) setHoveredAnchorKey("");
            }}
          >
            <div className="dc-turn-dots-track" onPointerDown={handleDotRailPointerDown}>
              {turnAnchors.map((a, aIdx) => {
                const isActive = activeAnchorKey ? activeAnchorKey === a.key : aIdx === turnAnchors.length - 1;
                const isLast = aIdx === turnAnchors.length - 1;
                return (
                  <button
                    key={a.key}
                    ref={(el) => {
                      dotBtnMapRef.current[a.key] = el;
                    }}
                    type="button"
                    className={`dc-turn-dot-btn ${isActive ? "active" : ""} ${a.isMcp ? "mcp" : ""} ${a.thumbUrl ? "has-media" : ""}`}
                    onMouseEnter={() => setHoveredAnchorKey(a.key)}
                    onFocus={() => setHoveredAnchorKey(a.key)}
                    onBlur={() => setHoveredAnchorKey((cur) => (cur === a.key ? "" : cur))}
                    onClick={() => jumpToAnchor(a.key, isLast)}
                    aria-label={`跳到第 ${a.turnNo} 轮：${a.preview}`}
                  >
                    <span className="dc-turn-dot" />
                  </button>
                );
              })}
            </div>
            {hoveredAnchorKey && (() => {
              const target = turnAnchors.find((x) => x.key === hoveredAnchorKey);
              const btn = dotBtnMapRef.current[hoveredAnchorKey];
              if (!target) return null;
              const parentRect = btn?.closest(".dc-turn-dots")?.getBoundingClientRect();
              const btnRect = btn?.getBoundingClientRect();
              const maxBottomPad = target.thumbUrl ? 128 : 44;
              const topOffset =
                parentRect && btnRect
                  ? Math.max(4, Math.min(parentRect.height - maxBottomPad, btnRect.top - parentRect.top + btnRect.height / 2))
                  : 16;
              return (
                <div className="dc-turn-tooltip" style={{ top: topOffset }}>
                  {target.thumbUrl && (
                    <img className="dc-turn-tooltip-thumb" src={target.thumbUrl} alt="" />
                  )}
                  <div className="dc-turn-tooltip-meta">
                    <span className="mono">#{target.turnNo}</span>
                    {target.isMcp && <span className="dc-turn-tooltip-tag">Gemini 同步</span>}
                    {target.pickCount > 0 && <span className="dc-turn-tooltip-tag">含选区×{target.pickCount}</span>}
                    {target.time && <span className="mono" style={{ marginLeft: "auto" }}>{target.time}</span>}
                  </div>
                  <div className="dc-turn-tooltip-text">{target.preview}</div>
                </div>
              );
            })()}
          </nav>
        )}
        <div
          className={`chat-feed ${turnAnchors.length >= 2 ? "has-turn-dots" : ""}`}
          ref={feedRef}
          onPointerDown={(e) => {
            if (e.button === 0 && !(e.target as HTMLElement | null)?.closest("button, a, input, textarea, select")) {
              isSelectingFeedRef.current = true;
            }
          }}
          onMouseDown={(e) => {
            if (e.button === 0 && !(e.target as HTMLElement | null)?.closest("button, a, input, textarea, select")) {
              isSelectingFeedRef.current = true;
            }
          }}
          onScroll={() => {
            handleFeedScroll();
            syncActiveAnchor();
          }}
          onWheel={(e) => {
            if (e.deltaY < 0) stickToBottomRef.current = false;
          }}
        >
        <div className="chat-feed-inner" ref={feedInnerRef}>
        {messages.length === 0 && !sending && (
          <div className="welcome-wrap minimal">
            <img src="/icon.png" alt="GameCraft" className="welcome-hero-icon" />
            <div className="welcome-title">{activeSession ? "你想做一款什么游戏？" : "选择引擎，开始创作"}</div>
            <div className="welcome-sub">
              {activeSession ? "说说你的想法，或拖入一张参考图。生成的素材会出现在画布里。" : "新建工程，或回到已有工程继续开发。"}
            </div>
            {activeSession && (
              <button
                type="button"
                className="gc-idea-btn"
                data-testid="welcome-idea-btn"
                disabled={ideaBlocked}
                title={ideaBlocked ? "清空当前输入后可再次推荐创意" : "随机填入一条游戏创意灵感"}
                onClick={handleSuggestIdea}
              >
                🎲 推荐创意
              </button>
            )}
          </div>
        )}

        {displayEntries.map(({ msg: m, isPureMcpSync, key: entryKey }, idx) =>
          m.role === "user" ? (() => {
            const picks = m.picks || [];
            const imagePicks = picks.filter((p) => Boolean(p.cropUrl || p.annotatedUrl));
            const textOnlyPicks = picks.filter((p) => !p.cropUrl && !p.annotatedUrl);
            const mentioned = m.meta?.mentionedFiles || [];
            const rawText = (m.content || "").trim();
            const lineCount = rawText ? rawText.split(/\r?\n/).length : 0;
            const isLongUserMsg = lineCount > 6 || rawText.length > 340;
            const isExpanded = Boolean(expandedUserMsgs[m.id]);
            const timeLabel = m.created_at ? m.created_at.slice(11, 16) : "";
            return (
              <div
                key={entryKey}
                ref={(el) => {
                  msgNodeMapRef.current[entryKey] = el;
                }}
                className={`msg-block user dc-user-turn ${flashedAnchorKey === entryKey ? "dc-jump-flash" : ""}`}
              >
                {imagePicks.length > 0 && (
                  <div className="dc-user-media-row">
                    {imagePicks.map((p) => {
                      const lbl =
                        p.anchor?.primary?.ownerModel?.name ||
                        p.anchor?.primary?.hitInstance?.name ||
                        p.anchor?.hitMesh?.name ||
                        p.anchor?.silhouette?.label ||
                        "附图";
                      const pos = p.anchor?.primary?.worldPosition || p.anchor?.hitMesh?.localPosition;
                      const hasContour = Boolean(p.anchor?.silhouette?.polygons && p.anchor.silhouette.polygons.length > 0);
                      const subCnt = m.meta?.focusedPartPaths?.length || 0;
                      const tip = [
                        lbl,
                        hasContour ? "含选中轮廓" : "",
                        subCnt > 0 ? `${subCnt} 个子部件` : "",
                        pos ? `坐标 (${pos[0]}, ${pos[1]}, ${pos[2]})` : "",
                        "点击在右侧实机视口定位",
                      ]
                        .filter(Boolean)
                        .join(" · ");
                      return (
                        <button
                          key={p.id}
                          type="button"
                          className="dc-user-media-card"
                          title={tip}
                          onClick={() => onInspectPick?.(p, m.meta?.focusedPartPaths)}
                        >
                          <img src={p.cropUrl || p.annotatedUrl} alt={lbl} />
                          <span className="dc-user-media-cap">
                            <span className="dc-user-media-lbl">{lbl}</span>
                            {hasContour && <span className="dc-user-media-tag">轮廓</span>}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}

                {(textOnlyPicks.length > 0 || mentioned.length > 0) && (
                  <div className="dc-user-meta-chips">
                    {textOnlyPicks.map((p) => {
                      const lbl =
                        p.anchor?.primary?.ownerModel?.name ||
                        p.anchor?.primary?.hitInstance?.name ||
                        p.anchor?.hitMesh?.name ||
                        `(${p.u.toFixed(2)}, ${p.v.toFixed(2)})`;
                      return (
                        <button
                          key={p.id}
                          type="button"
                          className="dc-user-micro-chip"
                          title="点击在右侧实机视口定位"
                          onClick={() => onInspectPick?.(p, m.meta?.focusedPartPaths)}
                        >
                          <span>{lbl}</span>
                        </button>
                      );
                    })}
                    {mentioned.map((fp) => (
                      <span key={fp} className="dc-user-micro-chip file" title={fp}>
                        <FileCode2 size={11} />
                        <span>{fp.split(/[\\/]/).pop() || fp}</span>
                      </span>
                    ))}
                  </div>
                )}

                {rawText && (
                  <div className={`dc-user-bubble ${isLongUserMsg && !isExpanded ? "is-clamped" : ""}`}>
                    <div className="dc-user-text">{m.content}</div>
                    {isLongUserMsg && (
                      <button
                        type="button"
                        className="dc-user-expand-btn"
                        onClick={() =>
                          setExpandedUserMsgs((prev) => ({
                            ...prev,
                            [m.id]: !prev[m.id],
                          }))
                        }
                      >
                        {isExpanded ? "收起" : `展开全部 (${rawText.length} 字)`}
                      </button>
                    )}
                  </div>
                )}

                <div className="dc-user-foot">
                  {m.meta?.accessMode && <span className="dc-user-time">
                    {m.meta.accessMode === "preview" ? "仅预览" : MODE_OPTIONS.find(o => o.value === m.meta?.accessMode)?.label}
                  </span>}
                  {timeLabel && <span className="dc-user-time mono">{timeLabel}</span>}
                  <div className="dc-user-actions">
                    <button
                      type="button"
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
                      type="button"
                      className="btn btn-ghost btn-icon sm"
                      title={
                        picks.length > 0
                          ? `载回输入框编辑重发（含 ${picks.length} 个原图与选区轮廓）`
                          : "载回输入框编辑重发"
                      }
                      onClick={() => {
                        setInput(m.content);
                        onRestoreToComposer?.(m);
                        textareaRef.current?.focus();
                        const pCnt = picks.length;
                        const fCnt = mentioned.length;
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
                      type="button"
                      className="btn btn-ghost btn-icon sm"
                      title={
                        picks.length > 0
                          ? `重新发送该指令（附带原图与 ${picks.length} 个选区轮廓）`
                          : "重新发送该指令"
                      }
                      disabled={sending}
                      onClick={() => (onRetryMessage ? onRetryMessage(m) : onSend(m.content))}
                    >
                      <RotateCcw size={11} />
                    </button>
                  </div>
                </div>
              </div>
            );
          })() : m.role === "system" ? (
            <React.Fragment key={entryKey}>
              <AgentTurnHistory message={m} onClickFileLink={handleFileLinkClick} />
              <div
                ref={(el) => { msgNodeMapRef.current[entryKey] = el; }}
                data-testid="system-message-card"
                data-receipt-status={receiptForDisplay(m)?.status || m.meta?.workflow?.status}
                className={"msg-block system ag-system-msg " + (flashedAnchorKey === entryKey ? "dc-jump-flash" : "")}
              >
                {renderReceipt(m, idx)}
              </div>
            </React.Fragment>
          ) : (
            <div
              key={entryKey}
              ref={(el) => {
                msgNodeMapRef.current[entryKey] = el;
              }}
              className={`msg-block assistant ag-assistant-msg ${flashedAnchorKey === entryKey ? "dc-jump-flash" : ""}`}
            >
              <AgentTurnHistory message={m} sync={isPureMcpSync} onClickFileLink={handleFileLinkClick} />

              {!isPureMcpSync && m.content.trim().length > 0 && (
                <div className="ag-model-reply" data-testid="assistant-model-reply">
                  <MarkdownRenderer text={m.content} onClickFileLink={handleFileLinkClick} />
                </div>
              )}

              {m.meta?.deliverable && (() => {
                const d = m.meta.deliverable!;
                const isInvalid = d.status === "invalid_model" || d.status === "failed";
                const isSavedUnbound = Boolean(
                  d.draftId && (d.status === "saved_unbound" || (d.draftSaved === true && d.previewBound === false))
                );
                const isEditableDraft = Boolean(d.draftId);
                const criticInfo = m.meta?.workflow?.critic;
                const criticSkipped = Boolean(
                  criticInfo?.skipped === true || m.meta?.workflow?.criticDisplayStatus === "skipped"
                );
                const previewSrc = d.previewImageUrl || d.previewImage || "";
                const statsParts: string[] = [];
                if (typeof d.meshCount === "number" && d.meshCount > 0) statsParts.push(`${d.meshCount} 网格`);
                if (typeof d.triCount === "number" && d.triCount > 0) statsParts.push(`${d.triCount.toLocaleString()} 面`);
                if (typeof d.partCount === "number" && d.partCount > 0) statsParts.push(`${d.partCount} 部件`);
                return (
                  <div
                    className={`dc-deliverable-card ${isInvalid ? "is-invalid" : isSavedUnbound ? "is-saved-unbound" : "is-ready"}`}
                    data-testid="deliverable-card"
                  >
                    <div className="dc-deliverable-head">
                      {previewSrc && (
                        <img
                          className="dc-deliverable-thumb"
                          src={previewSrc}
                          alt={`${d.name} 预览`}
                        />
                      )}
                      <div className="dc-deliverable-body">
                        <div className="dc-deliverable-title-row">
                          <strong className="dc-deliverable-title">{d.name}</strong>
                          {isSavedUnbound && (
                            <span
                              className="gc-asset-chip is-warning"
                              data-testid="deliverable-saved-unbound-badge"
                            >
                              草稿已保存，画布连接失败
                            </span>
                          )}
                          {!isInvalid && !isSavedUnbound && (
                            <span className="gc-asset-chip">
                              {d.previewType === "interactive_3d" ? "3D 交互预览" : "图片预览"}
                            </span>
                          )}
                          {isEditableDraft && (
                            <span className="gc-asset-chip">
                              可编辑模型草稿
                            </span>
                          )}
                          {canCaptureStudio && (
                            <span className="gc-asset-chip">
                              {d.placedInStudio ? "已投放 Studio" : "未投放 Studio"}
                            </span>
                          )}
                          {criticSkipped && (
                            <span className="gc-asset-chip" data-testid="critic-skipped-badge">
                              独立评审跳过
                            </span>
                          )}
                        </div>
                        {statsParts.length > 0 && (
                          <div className="dc-deliverable-stats">{statsParts.join(" · ")}</div>
                        )}
                        {isSavedUnbound && d.bindError && (
                          <div className="dc-deliverable-status is-warning" role="status">
                            画布连接失败：{d.bindError}
                          </div>
                        )}
                        {isInvalid && (
                          <div className="dc-deliverable-status is-error" role="alert">
                            模型预览不可用：{d.error || "资产损坏或无法解析"}
                          </div>
                        )}
                      </div>
                    </div>
                    <div className="dc-deliverable-actions">
                      {isSavedUnbound ? (
                        <>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            data-testid="receipt-btn-open-draft"
                            onClick={() => (onOpenSavedDraft ? onOpenSavedDraft(d) : onOpenDeliverableWorkbench?.(d))}
                          >
                            打开已保存草稿
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            data-testid="receipt-btn-retry-display"
                            onClick={() => (onRetryDeliverableDisplay ? onRetryDeliverableDisplay(d) : onOpenSavedDraft?.(d))}
                          >
                            重试显示
                          </button>
                        </>
                      ) : !isInvalid && (
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() => (onInspectDeliverable3D ? onInspectDeliverable3D(d) : onOpenDeliverableWorkbench?.(d))}
                        >
                          3D 旋转查看
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => (onRefineDeliverable ? onRefineDeliverable(d) : onSend(`继续精修「${d.name}」`))}
                      >
                        改款 / 精修
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => (onExportDeliverable ? onExportDeliverable(d) : d.primaryAsset && onOpenFilePath?.(d.primaryAsset))}
                      >
                        导出
                      </button>
                      {canCaptureStudio && !isInvalid && !d.placedInStudio && (
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={() => (onPlaceDeliverableInStudio ? onPlaceDeliverableInStudio(d) : onSend(`把「${d.name}」放到 Studio 场景中`))}
                        >
                          主动投放 Studio
                        </button>
                      )}
                    </div>
                  </div>
                );
              })()}

              {m.meta?.workflow?.suggestedEngine && !sending && (
                <div className="gc-engine-suggestion">
                  {onChooseEngine && prevUserByIdx[idx]?.session_id === activeSession?.id && (
                    <button className="btn btn-sm btn-primary" type="button"
                      onClick={() => onChooseEngine(prevUserByIdx[idx]?.content || "")}>选择引擎并带上指令</button>
                  )}
                  <button className="btn btn-sm" type="button" onClick={onManageProjects}>切换已有工程</button>
                </div>
              )}
              {m.meta?.questionCard && activeQuestionMsgId !== m.id && (() => {
                const rawIdx = messages.findIndex((x) => x.id === m.id);
                const nextUser = rawIdx >= 0 ? messages.slice(rawIdx + 1).find((x) => x.role === "user") : undefined;
                return <QuestionCardHistoryTag card={m.meta.questionCard} chosenText={nextUser?.content || ""} />;
              })()}
              {m.meta?.decision && (() => {
                const rawIdx = messages.findIndex((x) => x.id === m.id);
                const answeredInRaw = rawIdx >= 0
                  ? messages.slice(rawIdx + 1).some((x) => x.role === "user")
                  : displayEntries.slice(idx + 1).some((x) => x.msg.role === "user");
                const sendChoice = onSendSilentChoice || onSend;
                return (
                  <DecisionCard
                    decision={m.meta.decision}
                    answered={answeredInRaw}
                    disabled={sending}
                    onChoose={(label, desc) => {
                      const text = desc
                        ? `我选择方案「${label}」（${desc}），请按此方案继续执行。`
                        : `我选择「${label}」，请按此方案继续执行。`;
                      sendChoice(text);
                    }}
                  />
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
                  <div className="msg-snap-actions" onClick={(e) => e.stopPropagation()}>
                    {onAttachSnapshot && (
                      <button
                        type="button"
                        className="msg-snap-act-btn"
                        title="直接引用此实机图进输入框继续修改"
                        onClick={() => {
                          onAttachSnapshot(m.snapshot!);
                          textareaRef.current?.focus();
                        }}
                      >
                        <ImagePlus size={11} />
                        <span>引用续改</span>
                      </button>
                    )}
                    <button
                      type="button"
                      className="msg-snap-act-btn icon-only"
                      title="放大预览此实机截图"
                      onClick={() => setLightboxSnap(m.snapshot!)}
                    >
                      <Maximize2 size={11} />
                    </button>
                  </div>
                  <div className="msg-snap-foot">
                    <span className="msg-snap-title">
                      <Camera size={12} /> {m.snapshot.title}
                    </span>
                    <span className="msg-snap-cta">指哪改哪 →</span>
                  </div>
                </div>
              )}

              {(() => {
                const receiptNode = !isPureMcpSync ? renderReceipt(m, idx) : null;
                const changedFiles = extractChangedFiles(m.tool_events);
                const diffStats = summarizeToolDiffStats(m.tool_events);
                const hasDiffStats = diffStats.added > 0 || diffStats.removed > 0;
                if (!receiptNode && changedFiles.length === 0) return null;
                const isFilesExp = Boolean(expandedFileCards[entryKey]);
                const isUnified = Boolean(receiptNode && changedFiles.length > 0);
                return (
                  <div
                    className={`ag-msg-outcome-dock ${isUnified ? "is-unified" : ""}`}
                    data-testid="outcome-dock"
                    data-unified={isUnified ? "true" : "false"}
                  >
                    {changedFiles.length > 0 && (
                      <div className={`dc-files-changed-card ${isFilesExp ? "is-open" : ""}`}>
                        <div className="dc-files-changed-row">
                          <button
                            type="button"
                            className="dc-files-changed-left"
                            onClick={() =>
                              setExpandedFileCards((prev) => ({ ...prev, [entryKey]: !prev[entryKey] }))
                            }
                            title={isFilesExp ? "收起更改文件清单" : "展开查看所有更改的文件"}
                          >
                            <span className={`tool-timeline-chevron ${isFilesExp ? "open" : ""}`}>
                              <ChevronRight size={12} />
                            </span>
                            <span className="dc-files-changed-count">{changedFiles.length} 个文件已更改</span>
                            {hasDiffStats && (
                              <span className="ag-tl-diff dc-files-diff-stats" data-testid="files-diff-stats">
                                {diffStats.added > 0 && <span className="ag-tl-diff-add">+{diffStats.added}</span>}
                                {diffStats.removed > 0 && <span className="ag-tl-diff-del">-{diffStats.removed}</span>}
                              </span>
                            )}
                            {!isFilesExp && (
                              <span className="dc-files-changed-names mono" title={changedFiles.join("\n")}>
                                {changedFiles.slice(0, 3).map((f) => f.split(/[\\/]/).pop() || f).join(" · ")}
                                {changedFiles.length > 3 ? " 等" : ""}
                              </span>
                            )}
                          </button>
                          {onOpenDiff && (
                            <button type="button" className="dc-files-review-btn" onClick={onOpenDiff}>
                              <FileCode2 size={12} />
                              <span>审查</span>
                            </button>
                          )}
                        </div>
                        {isFilesExp && (
                          <div className="dc-files-changed-list">
                            {changedFiles.map((fp) => {
                              const parts = fp.split(/[\\/]/);
                              const base = parts.pop() || fp;
                              const dir = parts.join("/");
                              return (
                                <button
                                  key={fp}
                                  type="button"
                                  className="dc-files-changed-item"
                                  title={fp}
                                  onClick={() => {
                                    navigator.clipboard?.writeText(fp).catch(() => {});
                                    if (onOpenDiff) onOpenDiff();
                                    else handleFileLinkClick(fp);
                                  }}
                                >
                                  <FileCode2 size={11} className="dc-files-item-ico" />
                                  <span className="dc-files-item-base mono">{base}</span>
                                  {dir && <span className="dc-files-item-dir mono">{dir}</span>}
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    )}
                    {receiptNode}
                  </div>
                );
              })()}

              <div className="ag-msg-footer">
                <div className="ag-msg-footer-left">
                  {m.meta?.metrics || m.meta?.workflow?.metrics ? (
                    <MessageTelemetryHover
                      metrics={m.meta.metrics ?? m.meta.workflow!.metrics!}
                      rulesApplied={m.meta.rulesApplied}
                    />
                  ) : (
                    <span className="ag-tel-item mono">{m.created_at?.slice(11, 16)}</span>
                  )}
                </div>
                <div className="ag-msg-footer-actions">
                  {(() => {
                    const result = receiptForDisplay(m);
                    const cpEv = [...(m.tool_events || [])].reverse().find((e) => e.checkpoint_id);
                    const cpId = cpEv?.checkpoint_id || "";
                    const canUndoCp =
                      Boolean(cpId) &&
                      Boolean(onUndoCheckpoint) &&
                      !sending &&
                      !isPureMcpSync &&
                      !result?.conflictDiagnostics &&
                      !canUndoReceipt(result) &&
                      (result?.mutationStatus ?? m.meta?.workflow?.mutationStatus) === "verified" &&
                      ["committed", "completed", "verified"].includes(result?.status ?? m.meta?.workflow?.status ?? "");
                    if (!canUndoCp) return null;
                    return (
                      <button
                        type="button"
                        className="btn btn-ghost btn-icon sm ag-footer-undo-btn"
                        data-testid="footer-btn-undo-checkpoint"
                        disabled={undoingCpId === cpId}
                        title="撤回本轮代码修改"
                        aria-label="撤回本轮修改"
                        onClick={async () => {
                          setUndoingCpId(cpId);
                          try {
                            await onUndoCheckpoint?.(cpId);
                          } finally {
                            setUndoingCpId("");
                          }
                        }}
                      >
                        {undoingCpId === cpId ? <Loader2 size={12} className="spin" /> : <Undo2 size={12} />}
                      </button>
                    );
                  })()}
                  <button
                    className="btn btn-ghost btn-icon sm"
                    title="复制本轮诊断报告（发给 Antigravity 查错优化）"
                    onClick={() => handleCopyDiagnostic(m)}
                  >
                    {copiedDiagId === m.id ? <Check size={12} color="var(--green)" /> : <Activity size={12} />}
                  </button>
                  {m.content.trim().length > 0 && (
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
                  )}
                  {(() => {
                    const prevUser = prevUserByIdx[idx];
                    const result = receiptForDisplay(m);
                    if (!prevUser || result?.conflictDiagnostics ||
                      (result?.status ?? m.meta?.workflow?.status) === "unknown" ||
                      (result?.mutationStatus ?? m.meta?.workflow?.mutationStatus) === "unknown") return null;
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
            </div>
          )
        )}

        {/* Resume button is integrated directly into the composer send button */}

        {sending && (hasNarration || hasStreamText || !!activity || liveTools.length > 0) && (() => {
          const isAnswerDraftOnly = Boolean(
            effectiveModelState?.answerDraft && !liveText && !effectiveModelState.streamedText
          );
          const streamBody = isAnswerDraftOnly
            ? effectiveModelState?.answerDraft || ""
            : liveText || effectiveModelState?.streamedText || "";
          const normalizedStream = sanitizeModelStreamDelta(streamBody).trim();
          const rawNotes = effectiveModelState?.modelCommentary;
          const liveNotes =
            rawNotes && rawNotes.length > 0 && normalizedStream
              ? (() => {
                  const last = rawNotes[rawNotes.length - 1];
                  const lastText =
                    typeof last?.text === "string" ? sanitizeModelStreamDelta(last.text).trim() : "";
                  return lastText && lastText === normalizedStream ? rawNotes.slice(0, -1) : rawNotes;
                })()
              : rawNotes;
          return (
            <div className="msg-block assistant ag-assistant-msg">
              <AgentModelUpdates
                notes={liveNotes}
                actions={liveTools}
                live
                onClickFileLink={handleFileLinkClick}
              />
              {hasStreamText && (
                <div ref={streamNode} className="dc-live-md-wrap" data-testid="model-streamed-text">
                  {isAnswerDraftOnly ? (
                    <span style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{streamBody}</span>
                  ) : (
                    <MarkdownRenderer text={streamBody} onClickFileLink={handleFileLinkClick} />
                  )}
                </div>
              )}
              {active && (
                <AgentTurnActivity
                  key={JSON.stringify([activeSession?.id, streamRequestId])}
                  label={activity}
                  state={effectiveModelState}
                  actions={liveTools}
                  model={model}
                  onClickFileLink={handleFileLinkClick}
                />
              )}
            </div>
          );
        })()}
          <div ref={endRef} />
          </div>
        </div>

        <button
          type="button"
          className={`scroll-bottom-pill ${showScrollBottom ? "visible" : ""} ${sending ? "is-live" : ""}`}
          onClick={() => {
            stickToBottomRef.current = true;
            setShowScrollBottom(false);
            endRef.current?.scrollIntoView({ behavior: "smooth" });
          }}
          title="平滑回到底部并恢复自动跟滚"
        >
          {sending && <span className="scroll-live-dot" aria-hidden="true" />}
          <ChevronDown size={13} />
          <span>回到底部</span>
        </button>
      </div>

      {/* Inline Snapshot Lightbox Preview (Transparent Liquid Glass) */}
      {lightboxSnap && (
        <div className={`dc-snap-lightbox-backdrop ${lightboxClosing ? "closing" : ""}`} onClick={closeLightbox}>
          <div className="dc-snap-lightbox-card" onClick={(e) => e.stopPropagation()}>
            <div className="dc-snap-lightbox-head">
              <span className="dc-snap-lightbox-title">
                <Camera size={13} />
                <span>{lightboxSnap.title || "实机截图预览"}</span>
              </span>
              <div className="dc-snap-lightbox-acts">
                {onAttachSnapshot && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      onAttachSnapshot(lightboxSnap);
                      closeLightbox();
                      textareaRef.current?.focus();
                    }}
                  >
                    <ImagePlus size={12} /> 引用续改
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => {
                    const s = lightboxSnap;
                    closeLightbox();
                    onOpenSnapshot(s);
                  }}
                >
                  去实机视口指哪改哪
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-icon sm"
                  onClick={closeLightbox}
                  title="关闭预览 (Esc)"
                >
                  <X size={14} />
                </button>
              </div>
            </div>
            <div className="dc-snap-lightbox-body">
              <img src={lightboxSnap.imageUrl} alt={lightboxSnap.title || "实机截图"} />
            </div>
          </div>
        </div>
      )}

      {/* Composer with Genex Multi-Model Picker + Effort + Paste/Drop Image */}
      <div className="composer-area">
        <div className="composer-column" ref={composerColRef}>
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

        {liveIntentResolution &&
          (hasHighRiskBanner ||
            (!redundantBanner &&
              !(
                activeQuestionCard &&
                !isCardAside &&
                !canUndoReceipt(bannerReceipt) &&
                !bannerReceipt?.conflictDiagnostics &&
                !["failed", "blocked", "unknown"].includes(String(bannerReceipt?.status || ""))
              ))) && (
          <IntentResolutionBanner
            resolution={liveIntentResolution}
            variant="chat"
            onUndo={(receipt) => onUndoLatestIntent?.(receipt)}
            onConfirmPending={(pendingOperationId, decision, targets) => {
              onConfirmPendingIntent?.(pendingOperationId, decision, targets);
            }}
            onDismiss={onDismissIntentResolution}
          />
        )}

        {activeQuestionCard && (
          <ChatQuestionCard
            card={activeQuestionCard}
            aside={isCardAside}
            disabled={sending}
            submittingOptionId={submittingCardOptId}
            composerText={input}
            isMac={isMac}
            onSelectSingle={(opt) => void handleQuestionSingle(opt)}
            onSubmitMulti={(opts) => void handleQuestionMulti(opts)}
            onToggleAside={(nextAside) =>
              setAsideByCardId((prev) => ({ ...prev, [activeQuestionCard.id]: nextAside }))
            }
          />
        )}

        {queuedPrompts.length > 0 && (
          <div className="queue-bar">
            <span className="queue-label">待发队列 ({queuedPrompts.length})</span>
            <div className="queue-list">
              {queuedPrompts.map((qp, idx) => (
                <div key={`${idx}_${qp.slice(0, 12)}`} className="queue-item">
                  <span className="queue-item-text" title={qp}>
                    {idx + 1}. {qp}
                  </span>
                  <div className="queue-item-acts">
                    {sending && onSteerLive && (
                      <button
                        type="button"
                        className="queue-act-btn primary"
                        title="立刻插话注入当前执行"
                        onClick={() => {
                          onSteerLive(qp);
                          onRemoveQueued?.(idx);
                        }}
                      >
                        <Send size={9} /> 插话
                      </button>
                    )}
                    <button
                      type="button"
                      className="queue-act-btn"
                      title="拉回输入框重新编辑"
                      onClick={() => {
                        setInput(qp);
                        onRemoveQueued?.(idx);
                        textareaRef.current?.focus();
                      }}
                    >
                      <Pencil size={9} />
                    </button>
                    {onRemoveQueued && (
                      <button
                        type="button"
                        className="queue-act-btn"
                        title="从队列移除"
                        onClick={() => onRemoveQueued(idx)}
                      >
                        <X size={10} />
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {sending && liveSteers.length > 0 && (
          <div className="gc-progress-steers" aria-live="polite">
            {liveSteers.slice(-3).map((item, idx) => {
              const se = typeof item === "string" ? {id: String(idx), text: item, state: "queued"} : item;
              return (
                <span key={se.id} className={`gc-steer-pill state-${se.state}`} data-testid={`progress-steer-${se.state}`}>
                  {se.state === "applied" ? "已应用调整" : "已收到调整"}：{se.text.slice(0, 28)}
                </span>
              );
            })}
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
                const isArchiveFile = /\.(zip|rar|7z|tar|gz|tgz|bz2|xz)$/i.test(fp);
                return (
                  <div key={fp} className={`ctx-chip file${isArchiveFile ? " is-archive" : ""}`} title={fp}>
                    {isImgFile && projectId ? (
                      <img src={api.thumbUrl(fp, projectId, 80)} alt={fp} />
                    ) : isArchiveFile ? (
                      <FileArchive size={12} color="var(--amber)" />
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
            disabled={!activeSession && !!onChooseEngine}
            placeholder={
              sending
                ? "补充要求，按 Enter 发送…"
                : activeQuestionCard && !isCardAside
                ? "也可以直接输入你自己的想法（或按 Esc 暂存选项）…"
                : attachedPicks.length > 0
                ? "描述对已选中 3D 位置或参考图的修改要求…"
                : `发消息、拖入文件/图片，或输入 / 快捷指令…`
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
            multiple
            style={{ display: "none" }}
            onChange={(e) => {
              const picked = Array.from(e.target.files || []);
              if (picked.length > 0) processDroppedFiles(picked, []);
              e.target.value = "";
            }}
          />

          <div className={`composer-adv-wrap ${showAdvancedBar ? "open" : ""}`}>
            <div>
              <div className="composer-adv-row">
                {mode === "agent" && (
                  <div
                    className="speed-pill"
                    title="切换任务模式。推理强度单独设置，快速模式也保留你选择的推理强度。"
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
                      className={effectiveSpeed === "auto" ? "active" : ""}
                      onClick={() => onChangeSpeed("auto")}
                    >
                      自动
                    </button>
                    <button
                      ref={(el) => { speedBtnRefs.current.fast = el; }}
                      type="button"
                      className={effectiveSpeed === "fast" ? "active" : ""}
                      onClick={() => onChangeSpeed("fast")}
                    >
                      快速
                    </button>
                  </div>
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
            <div className="composer-bar-left">
              <CodexModelReasoningPicker
                groups={modelCatalog}
                provider={provider}
                model={model}
                effort={displayEffort}
                effortOptions={effortSpec.options}
                loading={loadingCatalog}
                onSelectModel={onSelectModel}
                onChangeEffort={onChangeEffort}
                onRefresh={onRefreshCatalog}
                onManageProviders={onManageProviders}
                onSwitchToGeminiWeb={onSwitchToGeminiWeb}
              />
              {platformLabel && (
                <button
                  type="button"
                  className="composer-folder-pill"
                  title="管理与切换工程目录"
                  disabled={sending}
                  onClick={onManageProjects}
                >
                  <FolderOpen size={11.5} />
                  <span className="composer-folder-label">{platformLabel}</span>
                  <ChevronDown size={10} />
                </button>
              )}
              {activeSession && assetCount > 0 && onOpenAssets && (
                <button
                  type="button"
                  className="composer-folder-pill is-subtle"
                  title={`查看当前工程画布素材（${assetCount} 项）`}
                  onClick={onOpenAssets}
                >
                  <ImagePlus size={11.5} />
                  <span>{assetCount}</span>
                </button>
              )}
              {!activeSession && onChooseEngine && (
                <button
                  type="button"
                  className="composer-folder-pill is-accent"
                  onClick={() => onChooseEngine()}
                >
                  选择游戏引擎
                </button>
              )}
              {canCaptureStudio && <button
                type="button"
                className={`btn btn-ghost btn-icon sm composer-snap-btn ${activeSnapshot ? "has-snap" : ""}`}
                title={
                  activeSnapshot
                    ? `一键附当前实机图「${activeSnapshot.title || "最新快照"}」（Shift+点击重新抓拍）`
                    : "立即抓取 Roblox Studio 实机画面"
                }
                onClick={(e) => {
                  if (activeSnapshot && onAttachSnapshot && !e.shiftKey) {
                    onAttachSnapshot(activeSnapshot);
                    textareaRef.current?.focus();
                  } else {
                    onQuickAction("capture");
                  }
                }}
              >
                <Camera size={13} />
              </button>}
              <button
                type="button"
                className="btn btn-ghost btn-icon sm"
                title="添加文件、压缩包或参考图（支持拖拽与 Ctrl+V）"
                onClick={() => fileInputRef.current?.click()}
              >
                <Paperclip size={13} />
              </button>
              <PopoverMenu value={mode} options={MODE_OPTIONS} onChange={onChangeMode}
                direction="up" bordered title="本条消息的工程权限" />
              <button
                type="button"
                className={`btn btn-ghost btn-sm composer-adv-toggle ${showAdvancedBar ? "active-subtle" : ""}`}
                title="展开/收起高级控制（模式 / 自动·快速 / @ /）"
                onClick={() => setShowAdvancedBar((v) => !v)}
              >
                <SlidersHorizontal size={11} />
                <span className="composer-adv-lbl">高级</span>
                {!showAdvancedBar && mode === "agent" && effectiveSpeed !== "auto" && (
                  <span className="wf-tag auto" style={{ padding: "0 4px", fontSize: 9.5 }}>
                    快速
                  </span>
                )}
              </button>
            </div>

            <div className="composer-bar-right">
              {activeSession?.cli_conversation_id && provider.startsWith("cli_") && (
                <span
                  className="composer-resume-dot"
                  title={`已绑定 CLI 原生会话续接：${activeSession.cli_conversation_id}`}
                >
                  续接
                </span>
              )}
              {sending ? (
                <>
                  {input.trim() && onSteerLive && (
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      style={{ borderRadius: 999, height: 26, padding: "0 10px" }}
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
                      style={{ borderRadius: 999, height: 26 }}
                      onClick={() => submit(true)}
                      title="加入待发送队列，等本轮结束后执行"
                    >
                      + 排队
                    </button>
                  )}
                  <button
                    type="button"
                    className="composer-send-btn stop"
                    onClick={handleStopWithCancelState}
                    disabled={stopping}
                    title={stopping ? "正在停止" : "停止执行"}
                    aria-label={stopping ? "正在停止" : "停止执行"}
                  >
                    <Square size={11} fill="currentColor" />
                  </button>
                </>
              ) : canResume && !input.trim() && attachedPicks.length === 0 && mentionedFiles.length === 0 ? (
                <button
                  type="button"
                  className="composer-send-btn resume"
                  data-testid="composer-resume-btn"
                  title="使用当前模型核对进度，仅继续未完成的部分"
                  aria-label="继续上次任务"
                  onClick={() =>
                    onResumeTask
                      ? onResumeTask()
                      : onSend(
                          "请继续上次中断的任务，先核对当前状态，保留已经完成的改动，只处理尚未完成的部分。"
                        )
                  }
                >
                  <Play size={11} fill="currentColor" />
                  <span>继续上次任务</span>
                </button>
              ) : (
                <button
                  type="button"
                  className="composer-send-btn"
                  onClick={() => submit(false)}
                  disabled={!input.trim()}
                  title="Enter 发送（Shift+Enter 换行）"
                  aria-label="发送消息"
                >
                  <ArrowUp size={15} strokeWidth={2.4} />
                </button>
              )}
            </div>
          </div>
        </div>
        </div>
      </div>
    </section>
  );
};
