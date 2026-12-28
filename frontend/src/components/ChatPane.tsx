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
  FileCode2,
  FolderOpen,
  Gauge,
  GitBranch,
  History,
  ImagePlus,
  ListChecks,
  Loader2,
  Maximize2,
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
  type GameCraftDragItem,
} from "../dragBridge";
import { MarkdownRenderer } from "./MarkdownRenderer";
import { ModelPicker } from "./ModelPicker";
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
  goalCoverageLabel,
  mutationStatusLabel,
  receiptTierInfo,
  reduceModelRuntimeEvent,
  requestTurnCancel,
  statusLabel,
} from "../runtimeChat";
import { IntentResolutionBanner } from "./IntentResolutionBanner";

interface Props {
  projectId: string;
  platformLabel?: string;
  onManageProjects?: () => void;
  onNewWebProject?: (text: string) => Promise<void>;
  webDraft?: { projectId: string; text: string } | null;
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
  liveCritic?: { skipped?: boolean; score?: number; pass?: boolean; summary?: string } | null;
  liveSteers?: Array<string | LiveSteerEntry>;
  turnPhase?: TurnPhase;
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
  onOpenSnapshot: (snap: Snapshot) => void;
  activeSnapshot?: Snapshot | null;
  onAttachSnapshot?: (snap: Snapshot) => void;
  onOpenMapWizard?: () => void;
  onQuickAction: (
    action: "capture" | "decompose" | "models" | "files" | "diff" | "workers" | "playtest" | "new" | "status" | "compact" | "checkpoint" | "journal" | "toggle_auto" | "builds" | "prompt",
    prompt?: string
  ) => void;
  onSend: (text: string) => void | Promise<boolean | void>;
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

function describeToolAction(rawTool: string): { label: string; icon: React.ReactNode } {
  const t = (rawTool || "").trim();
  const low = t.toLowerCase().replace(/^dreamcraft_/, "gamecraft_");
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

function cleanStepDetail(label: string, detail?: string, summary?: string): string {
  let text = (detail || summarizeToolOutput(summary) || "").trim();
  if (!text) return "";
  // Strip repeated leading label (handles accidental double-prefixed MCP step text)
  const cleanLabel = (label || "").trim();
  if (cleanLabel) {
    for (let i = 0; i < 2; i++) {
      if (text.startsWith(cleanLabel)) {
        text = text.slice(cleanLabel.length).replace(/^[\s·:：-]+/, "").trim();
      } else {
        break;
      }
    }
  }
  // Unwrap clean parenthesized notes like "(current)" or "（只读查询）"
  const parenMatch = text.match(/^[（(]([^()（）]{1,40})[）)]$/);
  if (parenMatch) {
    text = parenMatch[1].trim();
  }
  if (text.toLowerCase() === "current") return "当前视角";
  return text;
}

function ToolTimeline({
  events,
  defaultOpen = false,
  titlePrefix = "",
}: {
  events: ToolEventItem[];
  defaultOpen?: boolean;
  titlePrefix?: string;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const [showAll, setShowAll] = useState(false);
  const [expandedStep, setExpandedStep] = useState<number | null>(null);
  const [copiedStep, setCopiedStep] = useState<number | null>(null);

  useEffect(() => {
    if (defaultOpen) setOpen(true);
  }, [defaultOpen]);

  const okCount = events.filter((e) => e.ok).length;
  const errCount = events.length - okCount;
  const totalToolSec = events.reduce((acc, e) => acc + (typeof e.duration_sec === "number" ? e.duration_sec : 0), 0);
  const last = events[events.length - 1];
  const lastMeta = last ? describeToolAction(last.tool) : null;
  const lastPreviewDetail = last && lastMeta ? cleanStepDetail(lastMeta.label, last.detail, last.summary) : "";
  const maxVisible = 6;
  const hiddenCount = !showAll && events.length > maxVisible ? events.length - maxVisible : 0;
  const visibleSlice = hiddenCount > 0 ? events.slice(hiddenCount) : events;

  return (
    <div className={`ag-activity ${open ? "open" : ""}`}>
      <button type="button" className="ag-activity-head" onClick={() => setOpen((v) => !v)}>
        <span className={`dc-activity-dot ${errCount > 0 ? "err" : "ok"}`} aria-hidden="true" />
        <span className="ag-activity-title">
          {titlePrefix ? `${titlePrefix} · ` : ""}已执行 {events.length} 步操作
          {errCount > 0 ? <span className="ag-activity-err">（{errCount} 项异常）</span> : null}
          {totalToolSec > 0 ? <span className="ag-activity-meta mono"> · {fmtDuration(totalToolSec)}</span> : null}
        </span>
        {!open && lastMeta && (
          <span className="ag-activity-preview">
            {lastMeta.label}
            {lastPreviewDetail ? ` · ${lastPreviewDetail}` : ""}
          </span>
        )}
        <span className={`tool-timeline-chevron ${open ? "open" : ""}`} style={{ marginLeft: open ? "auto" : 2 }}>
          <ChevronRight size={12} />
        </span>
      </button>
      <div className={`tool-timeline-collapse ${open ? "open" : ""}`}>
        <div>
          <div className="ag-step-rail">
            {hiddenCount > 0 && (
              <button
                type="button"
                className="ag-live-more"
                style={{ marginLeft: 24, marginBottom: 2 }}
                onClick={() => setShowAll(true)}
              >
                展开更早的 {hiddenCount} 步（共 {events.length} 步）
              </button>
            )}
            {showAll && events.length > maxVisible && (
              <button
                type="button"
                className="ag-live-more"
                style={{ marginLeft: 24, marginBottom: 2 }}
                onClick={() => setShowAll(false)}
              >
                收起更早步骤，仅看最近 {maxVisible} 步
              </button>
            )}
            {visibleSlice.map((te, idxInSlice) => {
              const realIdx = hiddenCount + idxInSlice;
              const meta = describeToolAction(te.tool);
              const hasRaw = Boolean(te.summary && te.summary.trim());
              const isExp = expandedStep === realIdx;
              const secondaryText = cleanStepDetail(meta.label, te.detail, te.summary);
              return (
                <div key={realIdx} className={`ag-step-row ${te.ok ? "ok" : "err"}`}>
                  <div
                    className={`ag-step-main ${hasRaw ? "is-clickable" : ""}`}
                    onClick={() => hasRaw && setExpandedStep(isExp ? null : realIdx)}
                  >
                    <span className={`ag-step-dot ${te.ok ? "ok" : "err"}`}>
                      {te.ok ? <Check size={9} strokeWidth={3} /> : <X size={9} strokeWidth={3} />}
                    </span>
                    <span className="ag-step-ico">{meta.icon}</span>
                    <span className="ag-step-label">{meta.label}</span>
                    {secondaryText && (
                      <span className="ag-step-detail mono" title={secondaryText}>
                        {secondaryText}
                      </span>
                    )}
                    {typeof te.duration_sec === "number" && (
                      <span className="ag-step-dur mono">{fmtDuration(te.duration_sec)}</span>
                    )}
                  </div>
                  {isExp && hasRaw && (
                    <div className="ag-step-raw-box">
                      <div className="ag-step-raw-head">
                        <span className="mono">{te.tool || "输出详情"}</span>
                        <div className="ag-step-raw-acts">
                          <button
                            type="button"
                            className="ag-step-raw-btn"
                            onClick={() => {
                              navigator.clipboard?.writeText(te.summary || "").catch(() => {});
                              setCopiedStep(realIdx);
                              window.setTimeout(() => setCopiedStep((cur) => (cur === realIdx ? null : cur)), 1300);
                            }}
                          >
                            {copiedStep === realIdx ? <Check size={10} color="var(--green)" /> : <Copy size={10} />}
                            <span>{copiedStep === realIdx ? "已复制" : "复制"}</span>
                          </button>
                          <button
                            type="button"
                            className="ag-step-raw-btn"
                            onClick={() => setExpandedStep(null)}
                          >
                            收起
                          </button>
                        </div>
                      </div>
                      <pre className="ag-step-raw">{te.summary}</pre>
                    </div>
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
  ]);
  const seen = new Set<string>();
  const out: string[] = [];
  for (const te of events) {
    const low = (te.tool || "").trim().toLowerCase().replace(/^dreamcraft_/, "gamecraft_");
    if (!WRITE_TOOLS.has(low)) continue;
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

function MessageTelemetryBar({ metrics, rulesApplied }: { metrics: TurnMetrics; rulesApplied?: string[] }) {
  const attempts = Array.isArray(metrics.attempts) ? metrics.attempts.length : metrics.attempts;
  const hasTokens = metrics.totalTokens != null || metrics.inputTokens != null || metrics.outputTokens != null;
  const costStr = fmtUsd(metrics.costUsd);
  const savedStr = metrics.cacheSavedUsd && metrics.cacheSavedUsd > 0.00005 ? fmtUsd(metrics.cacheSavedUsd) : "";
  const laneLabel =
    metrics.lane === "micro_direct"
      ? "直达"
      : metrics.lane === "micro_fast"
      ? "快轨"
      : metrics.lane === "continuous"
      ? "持续"
      : "";

  const rateTip = metrics.pricingRate
    ? `估算依据 ${metrics.pricingRate.model} 官方 API 标价：输入 $${metrics.pricingRate.input}/1M · 缓存 $${metrics.pricingRate.cache}/1M · 输出 $${metrics.pricingRate.output}/1M（订阅制按配额计费，此为折合额度参考）`
    : "按模型估算折合 API 额度（订阅制以实际配额为准）";

  return (
    <div className="ag-telemetry">
      <span className="ag-tel-chip" title={metrics.provider} style={{ whiteSpace: "normal", height: "auto", overflowWrap: "anywhere" }}>
        {modelSummary(metrics)}
      </span>
      {attempts != null && <span>尝试 {attempts} 次</span>}
      {metrics.validResponses != null && <span>有效响应 {metrics.validResponses} 次</span>}
      {metrics.outerCliCalls != null && <span>CLI 调用 {metrics.outerCliCalls} 次</span>}
      {metrics.cacheHitPct != null && (
        <span className="ag-tel-item mono" title={savedStr ? "节省 ≈ " + savedStr : undefined}>
          缓存 {metrics.cacheHitPct}%
        </span>
      )}
      {hasTokens && (
        <span className="ag-tel-item mono">
          {metrics.totalTokens != null && "总计 " + fmtTokens(metrics.totalTokens)}
          {metrics.inputTokens != null && " 输入 " + fmtTokens(metrics.inputTokens)}
          {metrics.outputTokens != null && " 输出 " + fmtTokens(metrics.outputTokens)}
          {(metrics.thinkingTokens ?? 0) > 0 && " 思 " + fmtTokens(metrics.thinkingTokens)}
        </span>
      )}
      {metrics.durationSec != null && (
        <span className="ag-tel-item mono" title={metrics.ttftSec != null ? "首字延迟 " + fmtDuration(metrics.ttftSec) : undefined}>
          {fmtDuration(metrics.durationSec)}
        </span>
      )}

      {costStr && (
        <span className="ag-tel-item mono" title={rateTip}>
          {metrics.costUsd === 0 ? "$0" : costStr}
        </span>
      )}

      {laneLabel && (
        <span className="ag-tel-item">{laneLabel}</span>
      )}

      {rulesApplied && rulesApplied.length > 0 && (
        <span className="ag-tel-item" title={`已生效规矩：${rulesApplied.join(" / ")}`}>
          规矩×{rulesApplied.length}
        </span>
      )}
    </div>
  );
}

const ElapsedTimer = React.memo(function ElapsedTimer({ active }: { active: boolean }) {
  const [sec, setSec] = useState(0);
  useEffect(() => {
    if (!active) { setSec(0); return; }
    const start = Date.now();
    const t = window.setInterval(() => setSec(Math.floor((Date.now() - start) / 1000)), 1000);
    return () => window.clearInterval(t);
  }, [active]);
  return <>{String(Math.floor(sec / 60)).padStart(2, "0")}:{String(sec % 60).padStart(2, "0")}</>;
});

export const ChatPane: React.FC<Props> = ({
  projectId,
  platformLabel,
  onManageProjects,
  onNewWebProject,
  webDraft,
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
  liveStatus,
  liveText,
  liveThinking = "",
  liveTools,
  liveStages = [],
  liveRoute = null,
  liveGate = null,
  liveCritic = null,
  liveSteers = [],
  turnPhase = "idle",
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
  onOpenSnapshot,
  activeSnapshot = null,
  onAttachSnapshot,
  onOpenMapWizard,
  onQuickAction,
  onSend,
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
  const [creatingWeb, setCreatingWeb] = useState(false);
  const [webChoice, setWebChoice] = useState<{ project: string; session: string; text: string } | null>(null);
  const offerWeb = (text: string) => {
    if (!activeSession || activeSession.project_id !== projectId || sending || creatingWeb) return;
    setWebChoice({ project: projectId, session: activeSession.id, text });
  };
  useEffect(() => setWebChoice(null), [projectId, activeSession?.id, sending]);
  const choice = webChoice?.project === projectId && webChoice.session === activeSession?.id ? webChoice : null;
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
  const [dismissedDecisionIds, setDismissedDecisionIds] = useState<Record<string, boolean>>({});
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
  const [showAllLiveTools, setShowAllLiveTools] = useState(false);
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

  const streamNode = useRef<HTMLDivElement>(null);
  const hasStreamText = !!(liveText || effectiveModelState?.streamedText);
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

  useEffect(() => {
    const btn = speedBtnRefs.current[speed];
    if (btn) {
      setSpeedGlider({ left: btn.offsetLeft - 2, width: btn.offsetWidth });
    }
  }, [speed, showAdvancedBar, mode]);

  useEffect(() => {
    if (!sending) setShowAllLiveTools(false);
  }, [sending]);

  const feedRef = useRef<HTMLDivElement | null>(null);
  const msgNodeMapRef = useRef<Record<string, HTMLDivElement | null>>({});
  const dotBtnMapRef = useRef<Record<string, HTMLButtonElement | null>>({});
  const flashTimerRef = useRef<number | null>(null);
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

  const composerColRef = useRef<HTMLDivElement | null>(null);
  const feedInnerRef = useRef<HTMLDivElement | null>(null);
  const lastColCenterRef = useRef<number | null>(null);
  const flipCleanupTimerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (scrollRafRef.current !== null) cancelAnimationFrame(scrollRafRef.current);
    if (flipCleanupTimerRef.current !== null) window.clearTimeout(flipCleanupTimerRef.current);
    if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
  }, []);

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

    if (stickToBottomRef.current) {
      feed.scrollTop = feed.scrollHeight;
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

  // Keep latest message anchored cleanly during manual divider drag (rAF-throttled, zero layout thrash)
  useEffect(() => {
    const el = feedRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let rafId: number | null = null;
    const ro = new ResizeObserver(() => {
      if (!stickToBottomRef.current || rafId !== null) return;
      rafId = window.requestAnimationFrame(() => {
        rafId = null;
        if (stickToBottomRef.current && feedRef.current) {
          feedRef.current.scrollTop = feedRef.current.scrollHeight;
        }
      });
    });
    ro.observe(el);
    return () => {
      if (rafId !== null) window.cancelAnimationFrame(rafId);
      ro.disconnect();
    };
  }, []);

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
  const isMacPlatform = useMemo(() => /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent), []);
  const modKeyLabel = isMacPlatform ? "⌘" : "Ctrl+";

  // Per-session draft persistence + bottom-lock reset whenever switching sessions
  useEffect(() => {
    stickToBottomRef.current = true;
    lastSnappedSessionRef.current = "";
    const sid = activeSession?.id || "";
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
    const sid = activeSession?.id;
    if (!sid || sid !== lastDraftSessionRef.current) return;
    try {
      const key = `gamecraft.draft.v1.${sid}`;
      if (input.trim()) window.localStorage.setItem(key, input);
      else window.localStorage.removeItem(key);
    } catch {}
  }, [input, activeSession?.id]);

  useEffect(() => {
    if (!webDraft || webDraft.projectId !== projectId || activeSession?.project_id !== projectId) return;
    setInput(webDraft.text);
    setHistCursor(-1);
    onDraftConsumed?.();
    textareaRef.current?.focus();
  }, [webDraft, projectId, activeSession?.id]);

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
    if (!trimmed || draftConsumed.current) return;
    draftConsumed.current = true;
    const exactSlash = SLASH_COMMANDS.find((c) => c.cmd === trimmed);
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
      if (!feed || anchors.length === 0) return;
      if (feed.scrollHeight - feed.scrollTop - feed.clientHeight < 36) {
        const lastKey = anchors[anchors.length - 1].key;
        setActiveAnchorKey((prev) => (prev === lastKey ? prev : lastKey));
      }
    });
  }, []);

  useEffect(() => {
    const feed = feedRef.current;
    const anchors = turnAnchorsRef.current;
    if (!feed || anchors.length === 0) return;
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

  // Drag-scrub vertically along left turn dots for instant iOS-style timeline navigation
  const handleDotRailPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || turnAnchorsRef.current.length < 2) return;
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

    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      if (scrubbing) {
        setScrubbingDots(false);
        setHoveredAnchorKey("");
      }
    };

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

  const modeLabel = mode === "agent" ? "Agent" : mode === "plan" ? "Plan" : "Ask";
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
          onScroll={() => {
            handleFeedScroll();
            syncActiveAnchor();
          }}
          onWheel={(e) => {
            if (e.deltaY < 0) stickToBottomRef.current = false;
          }}
        >
        <div className="chat-feed-inner" ref={feedInnerRef}>
        {messages.length === 0 && (
          <div className="welcome-wrap minimal">
            <img src="/icon.png" alt="GameCraft" className="welcome-hero-icon" />
            <div className="welcome-title">今天想先打磨哪部分？</div>
            <div className="welcome-sub">
              直接发指令，或拖入画布素材 · <code className="mono">{modKeyLabel}V</code> 贴图 · <code className="mono">@</code> 引代码 · <code className="mono">/</code> 快捷命令
            </div>
            <div className="welcome-grid-cards">
              <button type="button" className="welcome-glass-card" onClick={() => onQuickAction("capture")}>
                <span className="welcome-card-ico cyan"><Camera size={14} /></span>
                <div className="welcome-card-body">
                  <strong>抓取实机画面</strong>
                  <span>投影 3D 坐标热区，指哪改哪</span>
                </div>
              </button>
              <button
                type="button"
                className="welcome-glass-card"
                onClick={() => (onOpenMapWizard ? onOpenMapWizard() : onQuickAction("capture"))}
              >
                <span className="welcome-card-ico purple"><Sparkles size={14} /></span>
                <div className="welcome-card-body">
                  <strong>按效果图建图</strong>
                  <span>四视角构图拆解与分阶段还原</span>
                </div>
              </button>
              <button type="button" className="welcome-glass-card" onClick={() => onQuickAction("playtest")}>
                <span className="welcome-card-ico green"><Play size={14} /></span>
                <div className="welcome-card-body">
                  <strong>Playtest 玩法验收</strong>
                  <span>真机试跑、录动图并抓报错</span>
                </div>
              </button>
              <button type="button" className="welcome-glass-card" onClick={() => onQuickAction("builds")}>
                <span className="welcome-card-ico amber"><ListChecks size={14} /></span>
                <div className="welcome-card-body">
                  <strong>继续构建清单</strong>
                  <span>查看里程碑进度与断点续建</span>
                </div>
              </button>
            </div>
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
          })() : m.role === "system" ? (() => {
            const receipt = receiptForDisplay(m);
            const wf = m.meta?.workflow;
            const hostReceipt = wf?.hostReceipt ?? receipt?.hostReceipt ?? null;
            const mutationStatus = receipt?.mutationStatus || wf?.mutationStatus || "";
            const goalCoverage = receipt?.goalCoverage || wf?.goalCoverage || "";
            const allGoalsVerified =
              typeof receipt?.allGoalsVerified === "boolean"
                ? receipt.allGoalsVerified
                : wf?.allGoalsVerified;
            const receiptStatus = String(receipt?.status || wf?.status || "failed");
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
            const verifiedCount =
              typeof receipt?.verifiedCount === "number"
                ? receipt.verifiedCount
                : wf?.verifiedCount;
            const verifiedTargets = Array.isArray(receipt?.verifiedTargets)
              ? receipt!.verifiedTargets.filter(Boolean)
              : Array.isArray(wf?.verifiedTargets)
              ? wf!.verifiedTargets.filter(Boolean)
              : [];
            const fallbackSummary =
              !isUndone && typeof verifiedCount === "number" && verifiedCount > 0
                ? `已核验 ${verifiedCount} 项修改${verifiedTargets.length ? `：${verifiedTargets.join("、")}` : ""}`
                : "";
            const hostSummary = (receipt?.hostSummary || wf?.hostSummary || hostReceipt?.summary || fallbackSummary || "").trim();
            const conflictDiagnostics = receipt?.conflictDiagnostics === null ? null : receipt?.conflictDiagnostics ?? wf?.conflictDiagnostics ?? null;
            const sysText = (
              m.meta?.systemError ||
              (typeof wf?.error === "string" ? wf.error : "") ||
              receipt?.reason ||
              m.content ||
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
            const canShowUndo = !isUndone && Boolean(onUndoLatestIntent) && canUndoReceipt(receipt);
            const mutLabel = mutationStatusLabel(mutationStatus);
            const covLabel = goalCoverageLabel(goalCoverage);
            const tier = !isUndone ? receiptTierInfo(receipt, receiptStatus) : null;
            const isWarn = (!!conflictDiagnostics && !["keep_current", "applied"].includes(conflictDiagnostics.userDecision || "")) || receiptStatus === "partial" || receiptStatus === "unknown" || isSavedUnbound;
            const neutralNotice = isUndone || receiptStatus === "cancelled" || receiptStatus === "completed" || receiptStatus === "committed";
            const toneClass = neutralNotice ? "is-neutral" : isWarn ? "is-warn" : "is-danger";
            const prevUser = prevUserByIdx[idx];
            return (
              <div
                key={entryKey}
                ref={(el) => {
                  msgNodeMapRef.current[entryKey] = el;
                }}
                data-testid="system-message-card"
                data-receipt-status={receiptStatus}
                className={`msg-block system ag-system-msg gc-receipt-card ${toneClass} ${flashedAnchorKey === entryKey ? "dc-jump-flash" : ""}`}
              >
                <div className="gc-receipt-head">
                  <span className="gc-receipt-kind">
                    系统通知
                  </span>
                  <span
                    data-testid="system-status-badge"
                    className={`gc-receipt-status ${toneClass}`}
                  >
                    {!isUndone && conflictDiagnostics
                      ? conflictDiagnostics.userDecision === "applied" ? "已局部恢复"
                        : conflictDiagnostics.userDecision === "keep_current" ? "已保留" : "撤回遇到冲突"
                      : statusLabel(receiptStatus, statusOpts)}
                  </span>
                  {tier && (
                    <span data-testid="receipt-tier-badge" data-tier={tier.key} className="gc-receipt-badge">
                      {tier.label}
                    </span>
                  )}
                  {isSavedUnbound && (
                    <span
                      data-testid="receipt-saved-unbound-badge"
                      className="gc-receipt-badge is-warn"
                    >
                      草稿已保存，画布连接失败
                    </span>
                  )}
                  {mutLabel && (
                    <span data-testid="receipt-mutation-badge" className="gc-receipt-badge">
                      {mutLabel}
                    </span>
                  )}
                  {covLabel && (
                    <span data-testid="receipt-coverage-badge" className="gc-receipt-badge muted">
                      {covLabel}
                    </span>
                  )}
                </div>
                {hostSummary && (
                  <div data-testid="receipt-host-summary" className="gc-receipt-summary">
                    {hostSummary}
                  </div>
                )}
                {receipt && conflictDiagnostics && (
                  <ConflictRecoveryCard receipt={receipt} diagnostics={conflictDiagnostics} onRecover={onRecoverConflict} readOnly={sending || mode !== "agent"} />
                )}
                {sysText && sysText !== hostSummary && !(isUndone && receipt?.recoverySource) && (
                  <div data-testid="system-message-detail" className={`gc-receipt-detail ${neutralNotice ? "is-neutral" : "is-danger"}`}>
                    {sysText}
                  </div>
                )}
                {m.tool_events && m.tool_events.length > 0 && (
                  <ToolTimeline events={m.tool_events} defaultOpen={false} />
                )}
                {(canShowUndo || isSavedUnbound || (!sending && (prevUser || receiptStatus === "failed"))) && (
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", paddingTop: 2 }}>
                    {isSavedUnbound && savedDraftDeliv && (
                      <>
                        <button
                          type="button"
                          data-testid="receipt-btn-open-draft"
                          onClick={() => (onOpenSavedDraft ? onOpenSavedDraft(savedDraftDeliv) : onOpenDeliverableWorkbench?.(savedDraftDeliv))}
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 4,
                            padding: "3px 9px",
                            borderRadius: 6,
                            border: "1px solid rgba(245, 158, 11, 0.5)",
                            background: "rgba(245, 158, 11, 0.18)",
                            color: "#fef3c7",
                            fontSize: 11,
                            fontWeight: 600,
                            cursor: "pointer",
                          }}
                        >
                          打开已保存草稿
                        </button>
                        <button
                          type="button"
                          data-testid="receipt-btn-retry-display"
                          onClick={() => (onRetryDeliverableDisplay ? onRetryDeliverableDisplay(savedDraftDeliv) : onOpenSavedDraft?.(savedDraftDeliv))}
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 4,
                            padding: "3px 9px",
                            borderRadius: 6,
                            border: "1px solid rgba(255, 255, 255, 0.18)",
                            background: "rgba(255, 255, 255, 0.07)",
                            color: "var(--ink, #e5e7eb)",
                            fontSize: 11,
                            fontWeight: 500,
                            cursor: "pointer",
                          }}
                        >
                          重试显示
                        </button>
                      </>
                    )}
                    {canShowUndo && receipt && (
                      <>
                        {(receipt.recoveries || [])
                          .filter((item) => item.kind === "undo" && item.operationId && item.operationId !== conflictDiagnostics?.operationId && item.undoable !== false && !item.undone)
                          .map((item) => (
                            <button
                              key={item.operationId}
                              type="button"
                              data-testid={`receipt-btn-undo-op-${item.operationId}`}
                              onClick={() =>
                                onUndoLatestIntent?.(receipt, {
                                  scope: "operation",
                                  operationId: item.operationId,
                                })
                              }
                              style={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 4,
                                padding: "3px 9px",
                                borderRadius: 6,
                                border: "1px solid rgba(255, 255, 255, 0.16)",
                                background: "rgba(255, 255, 255, 0.05)",
                                color: "var(--ink, #e5e7eb)",
                                fontSize: 11,
                                fontWeight: 500,
                                cursor: "pointer",
                              }}
                            >
                              <RotateCcw size={11} /> 撤回 {item.target || item.tool || item.operationId}
                            </button>
                          ))}
                        {!conflictDiagnostics && <button
                          type="button"
                          data-testid="receipt-btn-undo"
                          onClick={() => onUndoLatestIntent?.(receipt)}
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 4,
                            padding: "3px 9px",
                            borderRadius: 6,
                            border: "1px solid rgba(255, 255, 255, 0.18)",
                            background: "rgba(255, 255, 255, 0.07)",
                            color: "var(--ink, #e5e7eb)",
                            fontSize: 11,
                            fontWeight: 500,
                            cursor: "pointer",
                          }}
                        >
                          <RotateCcw size={11} /> 一键撤回
                        </button>}
                      </>
                    )}
                    {!sending && !isUndone && receiptStatus === "blocked" && prevUser && receipt?.mutated === false && mutationStatus !== "unknown" && (
                      <button type="button" className="btn btn-sm" disabled={Boolean(input.trim())}
                        onClick={() => { setInput(prevUser.content); textareaRef.current?.focus(); }}>
                        <Pencil size={11} /> 载入原指令
                      </button>
                    )}
                    {!sending && !isUndone && receiptStatus === "failed" && prevUser && (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        onClick={() => (onRetryMessage ? onRetryMessage(prevUser) : onSend(prevUser.content))}
                      >
                        <RotateCcw size={11} /> 一键重试
                      </button>
                    )}
                    {!sending && !isUndone && receiptStatus === "failed" && (
                      <button type="button" className="btn btn-sm" onClick={onManageProviders}>
                        <SlidersHorizontal size={11} /> 检查代理 / 切换模型
                      </button>
                    )}
                  </div>
                )}
              </div>
            );
          })() : (
            <div
              key={entryKey}
              ref={(el) => {
                msgNodeMapRef.current[entryKey] = el;
              }}
              className={`msg-block assistant ag-assistant-msg ${flashedAnchorKey === entryKey ? "dc-jump-flash" : ""}`}
            >
              {m.meta?.thinking && <ThinkingBlock text={m.meta.thinking} />}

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
                    style={{
                      border: `1px solid ${isInvalid ? "rgba(248,113,113,0.45)" : isSavedUnbound ? "rgba(245,158,11,0.45)" : "rgba(56,189,248,0.35)"}`,
                      background: isInvalid ? "rgba(248,113,113,0.08)" : isSavedUnbound ? "rgba(245,158,11,0.09)" : "rgba(56,189,248,0.08)",
                      borderRadius: 10,
                      padding: 10,
                      marginBottom: 8,
                      display: "grid",
                      gap: 8,
                    }}
                  >
                    <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
                      {previewSrc && (
                        <img
                          src={previewSrc}
                          alt={`${d.name} 预览`}
                          style={{ width: 76, height: 58, objectFit: "cover", borderRadius: 6, flexShrink: 0 }}
                        />
                      )}
                      <div style={{ minWidth: 0, flex: 1, display: "grid", gap: 4 }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          <strong style={{ fontSize: 13 }}>{d.name}</strong>
                          {isSavedUnbound && (
                            <span
                              className="gc-asset-chip"
                              data-testid="deliverable-saved-unbound-badge"
                              style={{ fontSize: 10, color: "var(--amber, #fbbf24)", borderColor: "rgba(245,158,11,0.45)" }}
                            >
                              草稿已保存，画布连接失败
                            </span>
                          )}
                          {!isInvalid && !isSavedUnbound && (
                            <span className="gc-asset-chip" style={{ fontSize: 10 }}>
                              {d.previewType === "interactive_3d" ? "3D 交互预览" : "图片预览"}
                            </span>
                          )}
                          {isEditableDraft && (
                            <span className="gc-asset-chip" style={{ fontSize: 10 }}>
                              可编辑模型草稿
                            </span>
                          )}
                          <span className="gc-asset-chip" style={{ fontSize: 10 }}>
                            {d.placedInStudio ? "已投放 Studio" : "未投放 Studio"}
                          </span>
                          {criticSkipped && (
                            <span className="gc-asset-chip" data-testid="critic-skipped-badge" style={{ fontSize: 10 }}>
                              独立评审跳过
                            </span>
                          )}
                        </div>
                        {statsParts.length > 0 && (
                          <div style={{ fontSize: 11, opacity: 0.78 }}>{statsParts.join(" · ")}</div>
                        )}
                        {isSavedUnbound && d.bindError && (
                          <div role="status" style={{ fontSize: 11.5, color: "#fcd34d" }}>
                            画布连接失败：{d.bindError}
                          </div>
                        )}
                        {isInvalid && (
                          <div role="alert" style={{ fontSize: 11.5, color: "#fca5a5" }}>
                            模型预览不可用：{d.error || "资产损坏或无法解析"}
                          </div>
                        )}
                      </div>
                    </div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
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
                      {!isInvalid && !d.placedInStudio && (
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

              {m.tool_events && m.tool_events.length > 0 && (
                <ToolTimeline
                  events={m.tool_events}
                  titlePrefix={isPureMcpSync ? "Gemini 网页同步" : ""}
                  defaultOpen={idx === displayEntries.length - 1 || (idx >= displayEntries.length - 3 && m.tool_events.length <= 6)}
                />
              )}

              {!isPureMcpSync && m.content.trim().length > 0 && (
                <div className="ag-model-reply" data-testid="assistant-model-reply">
                  <MarkdownRenderer text={m.content} onClickFileLink={handleFileLinkClick} />
                </div>
              )}

              {m.meta?.workflow?.suggestedEngine && !sending && (
                <div className="gc-engine-suggestion">
                  {m.meta.workflow.suggestedEngine === "web" && onNewWebProject && prevUserByIdx[idx]?.session_id === activeSession?.id && (
                    <button className="btn btn-sm btn-primary" type="button" disabled={creatingWeb}
                      onClick={() => offerWeb(prevUserByIdx[idx]?.content || "")}>转到新 Web 工程</button>
                  )}
                  <button className="btn btn-sm" type="button" onClick={onManageProjects}>切换已有工程</button>
                </div>
              )}
              {!isPureMcpSync && (() => {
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
                const receiptStatus = String(receipt?.status || wf?.status || "");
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
                const showSavedRecoveryInReceipt = Boolean(isSavedUnbound && !m.meta?.deliverable);
                const canShowUndo = !isUndone && Boolean(onUndoLatestIntent) && canUndoReceipt(receipt);
                const approvalState =
                  pendingApprovalObj && typeof pendingApprovalObj.state === "string"
                    ? pendingApprovalObj.state
                    : "pending";
                const isWaitingApproval =
                  Boolean(pendingOpId) &&
                  Boolean(onConfirmPendingIntent) &&
                  approvalState === "pending" &&
                  (receiptStatus === "awaiting_approval" ||
                    receiptStatus === "awaiting_confirmation" ||
                    receiptStatus === "waiting_user");
                const showReason = Boolean(
                  systemError ||
                    (reasonText &&
                      reasonText !== m.content.trim() &&
                      ["failed", "blocked", "partial", "unknown", "cancelled"].includes(receiptStatus))
                );
                const hasModelText = m.content.trim().length > 0;
                const showReceiptCard = Boolean(
                  conflictDiagnostics || !hasModelText ||
                    hostSummary ||
                    hostItems.length > 0 ||
                    showReason ||
                    canShowUndo ||
                    showSavedRecoveryInReceipt ||
                    isWaitingApproval ||
                    (receipt && receipt.mutated === true) ||
                    (mutationStatus && mutationStatus !== "none") ||
                    (goalCoverage && goalCoverage !== "unlisted") ||
                    [
                      "partial",
                      "unknown",
                      "cancelled",
                      "blocked",
                      "failed",
                      "waiting_user",
                      "awaiting_confirmation",
                      "awaiting_approval",
                      "undone",
                      "already_running",
                    ].includes(receiptStatus)
                );
                if (!showReceiptCard) return null;
                const isDanger = !isUndone && (receiptStatus === "failed" || receiptStatus === "blocked" || Boolean(systemError)) && receiptStatus !== "already_running";
                const isWarn = !isUndone && ((!!conflictDiagnostics && !["keep_current", "applied"].includes(conflictDiagnostics.userDecision || "")) || receiptStatus === "partial" || receiptStatus === "unknown" || isSavedUnbound);
                const isWait =
                  !isUndone &&
                  (receiptStatus === "waiting_user" ||
                    receiptStatus === "awaiting_confirmation" ||
                    receiptStatus === "awaiting_approval" ||
                    receiptStatus === "needs_clarification" || receiptStatus === "already_running");
                const toneClass = isDanger
                  ? "is-danger"
                  : isWarn
                  ? "is-warn"
                  : isWait
                  ? "is-wait"
                  : isUndone
                  ? "is-neutral"
                  : "is-ok";
                const mutLabel = mutationStatusLabel(mutationStatus);
                const covLabel = goalCoverageLabel(goalCoverage);
                const tier = !isUndone ? receiptTierInfo(receipt, receiptStatus) : null;
                return (
                  <div
                    data-testid="message-receipt-card"
                    data-receipt-status={receiptStatus || "none"}
                    className={`gc-receipt-card ${toneClass}`}
                    style={{ marginTop: hasModelText ? 8 : 0 }}
                  >
                    <div className="gc-receipt-head">
                      <span className="gc-receipt-kind">
                        系统回执
                      </span>
                      {receiptStatus && (
                        <span
                          data-testid="receipt-status-badge"
                          className={`gc-receipt-status ${toneClass}`}
                        >
                          {!isUndone && conflictDiagnostics
                            ? conflictDiagnostics.userDecision === "applied" ? "已局部恢复"
                              : conflictDiagnostics.userDecision === "keep_current" ? "已保留" : "撤回遇到冲突"
                            : statusLabel(receiptStatus, statusOpts)}
                        </span>
                      )}
                      {tier && (
                        <span data-testid="receipt-tier-badge" data-tier={tier.key} className="gc-receipt-badge">
                          {tier.label}
                        </span>
                      )}
                      {isSavedUnbound && (
                        <span data-testid="receipt-saved-unbound-badge" className="gc-receipt-badge is-warn">
                          草稿已保存，画布连接失败
                        </span>
                      )}
                      {mutLabel && (
                        <span data-testid="receipt-mutation-badge" className="gc-receipt-badge">
                          {mutLabel}
                        </span>
                      )}
                      {covLabel && (
                        <span data-testid="receipt-coverage-badge" className="gc-receipt-badge muted">
                          {covLabel}
                        </span>
                      )}
                    </div>
                    {hostSummary && (
                      <div data-testid="receipt-host-summary" className="gc-receipt-summary">
                        {hostSummary}
                      </div>
                    )}
                    {receipt && conflictDiagnostics && (
                      <ConflictRecoveryCard receipt={receipt} diagnostics={conflictDiagnostics} onRecover={onRecoverConflict} readOnly={sending || mode !== "agent"} />
                    )}
                    {!isUndone && hostItems.length > 0 && (
                      <ul className="gc-receipt-items">
                        {hostItems.map((it, itemIdx) => (
                          <li key={it.callId || itemIdx}>
                            {it.tool ? <span className="mono" style={{ opacity: 0.8 }}>{it.tool}: </span> : null}
                            {it.summary}
                          </li>
                        ))}
                      </ul>
                    )}
                    {showReason && (
                      <div data-testid="receipt-reason" className={`gc-receipt-detail ${isDanger ? "is-danger" : "is-neutral"}`}>
                        {systemError || reasonText}
                      </div>
                    )}
                    {receipt?.visualComparison && (() => {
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
                              background: "rgba(15, 23, 42, 0.45)",
                            }}
                          >
                            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6, fontSize: 11 }}>
                              <span style={{ color: "#7dd3fc", fontWeight: 600 }}>视觉前后对比（同机位可比）</span>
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
                              {canShowUndo && (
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
                              color: "#fde68a",
                              fontSize: 11,
                            }}
                          >
                            前后画面不可直接对比：{!vcOpMatches ? "视觉对比证据与当前操作编号不一致" : (vcReason || "机位、代次或帧时序不一致")}
                          </div>
                        );
                      }
                      return null;
                    })()}
                    {(canShowUndo || isWaitingApproval || showSavedRecoveryInReceipt) && (
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", paddingTop: 2 }}>
                        {showSavedRecoveryInReceipt && savedDraftDeliv && (
                          <>
                            <button
                              type="button"
                              data-testid="receipt-btn-open-draft"
                              onClick={() => (onOpenSavedDraft ? onOpenSavedDraft(savedDraftDeliv) : onOpenDeliverableWorkbench?.(savedDraftDeliv))}
                              style={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 4,
                                padding: "3px 9px",
                                borderRadius: 6,
                                border: "1px solid rgba(245, 158, 11, 0.5)",
                                background: "rgba(245, 158, 11, 0.18)",
                                color: "#fef3c7",
                                fontSize: 11,
                                fontWeight: 600,
                                cursor: "pointer",
                              }}
                            >
                              打开已保存草稿
                            </button>
                            <button
                              type="button"
                              data-testid="receipt-btn-retry-display"
                              onClick={() => (onRetryDeliverableDisplay ? onRetryDeliverableDisplay(savedDraftDeliv) : onOpenSavedDraft?.(savedDraftDeliv))}
                              style={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 4,
                                padding: "3px 9px",
                                borderRadius: 6,
                                border: "1px solid rgba(255, 255, 255, 0.18)",
                                background: "rgba(255, 255, 255, 0.07)",
                                color: "var(--ink, #e5e7eb)",
                                fontSize: 11,
                                fontWeight: 500,
                                cursor: "pointer",
                              }}
                            >
                              重试显示
                            </button>
                          </>
                        )}
                        {isWaitingApproval && (
                          <>
                            <button
                              type="button"
                              data-testid="receipt-btn-approve"
                              onClick={() => onConfirmPendingIntent?.(pendingOpId, "confirm", [])}
                              style={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 4,
                                padding: "3px 9px",
                                borderRadius: 6,
                                border: "1px solid rgba(56, 189, 248, 0.5)",
                                background: "rgba(56, 189, 248, 0.2)",
                                color: "#e0f2fe",
                                fontSize: 11,
                                fontWeight: 600,
                                cursor: "pointer",
                              }}
                            >
                              <Check size={11} /> 批准执行
                            </button>
                            <button
                              type="button"
                              data-testid="receipt-btn-reject"
                              onClick={() => onConfirmPendingIntent?.(pendingOpId, "cancel", [])}
                              style={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 4,
                                padding: "3px 9px",
                                borderRadius: 6,
                                border: "1px solid rgba(255, 255, 255, 0.14)",
                                background: "transparent",
                                color: "var(--ink-3, #9ca3af)",
                                fontSize: 11,
                                fontWeight: 500,
                                cursor: "pointer",
                              }}
                            >
                              取消
                            </button>
                          </>
                        )}
                        {canShowUndo && receipt && (
                          <>
                            {(receipt.recoveries || [])
                              .filter((item) => item.kind === "undo" && item.operationId && item.operationId !== conflictDiagnostics?.operationId && item.undoable !== false && !item.undone)
                              .map((item) => (
                                <button
                                  key={item.operationId}
                                  type="button"
                                  data-testid={`receipt-btn-undo-op-${item.operationId}`}
                                  onClick={() =>
                                    onUndoLatestIntent?.(receipt, {
                                      scope: "operation",
                                      operationId: item.operationId,
                                    })
                                  }
                                  style={{
                                    display: "inline-flex",
                                    alignItems: "center",
                                    gap: 4,
                                    padding: "3px 9px",
                                    borderRadius: 6,
                                    border: "1px solid rgba(255, 255, 255, 0.16)",
                                    background: "rgba(255, 255, 255, 0.05)",
                                    color: "var(--ink, #e5e7eb)",
                                    fontSize: 11,
                                    fontWeight: 500,
                                    cursor: "pointer",
                                  }}
                                >
                                  <RotateCcw size={11} /> 撤回 {item.target || item.tool || item.operationId}
                                </button>
                              ))}
                            {!conflictDiagnostics && <button
                              type="button"
                              data-testid="receipt-btn-undo"
                              onClick={() => onUndoLatestIntent?.(receipt)}
                              style={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 4,
                                padding: "3px 9px",
                                borderRadius: 6,
                                border: "1px solid rgba(255, 255, 255, 0.18)",
                                background: "rgba(255, 255, 255, 0.07)",
                                color: "var(--ink, #e5e7eb)",
                                fontSize: 11,
                                fontWeight: 500,
                                cursor: "pointer",
                              }}
                            >
                              <RotateCcw size={11} /> 一键撤回
                            </button>}
                          </>
                        )}
                      </div>
                    )}
                  </div>
                );
              })()}

              {m.meta?.decision && (
                <DecisionCard
                  decision={m.meta.decision}
                  answered={displayEntries.slice(idx + 1).some((x) => x.msg.role === "user")}
                  disabled={sending}
                  onChoose={(label, desc) => {
                    const text = desc
                      ? `我选择方案「${label}」（${desc}），请按此方案继续执行。`
                      : `我选择「${label}」，请按此方案继续执行。`;
                    onSend(text);
                  }}
                />
              )}

              {(m.id.startsWith("err_") || m.content.startsWith("执行出错") || Boolean(m.meta?.systemError)) &&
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
                const changedFiles = extractChangedFiles(m.tool_events);
                if (changedFiles.length === 0) return null;
                const isFilesExp = Boolean(expandedFileCards[entryKey]);
                return (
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
                );
              })()}

              <div className="ag-msg-footer">
                <div className="ag-msg-footer-left">
                  {m.meta?.workflow?.status && (
                    <span className="ag-tel-item" title={m.meta.workflow.runId}>
                      {statusLabel(m.meta.workflow.status, {
                        goalCoverage: m.meta.operationReceipt?.goalCoverage ?? m.meta.workflow.goalCoverage,
                        mutationStatus: m.meta.operationReceipt?.mutationStatus ?? m.meta.workflow.mutationStatus,
                        mutated: m.meta.operationReceipt?.mutated ?? m.meta.workflow.mutated,
                        allGoalsVerified: m.meta.operationReceipt?.allGoalsVerified ?? m.meta.workflow.allGoalsVerified,
                      })}
                    </span>
                  )}
                  {m.meta?.metrics || m.meta?.workflow?.metrics ? (
                    <MessageTelemetryBar metrics={m.meta.metrics ?? m.meta.workflow!.metrics!} rulesApplied={m.meta.rulesApplied} />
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

              {idx === displayEntries.length - 1 &&
                !sending &&
                !isPureMcpSync &&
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
          const hiddenLiveCount = showAllLiveTools ? 0 : Math.max(0, liveTools.length - 5);
          const visibleLiveTools = hiddenLiveCount > 0 ? liveTools.slice(-5) : liveTools;
          const hasRailContent = liveStages.length > 0 || Boolean(liveThinking) || liveTools.length > 0;
          const routeText = liveRoute
            ? liveRoute.lane === "model_build"
              ? "分步建模"
              : liveRoute.lane === "micro_direct"
              ? "极速直达"
              : liveRoute.microFast
              ? "极速微操"
              : liveRoute.autoRouted
              ? `自动 · ${liveRoute.resolved === "continuous" ? "持续" : "快速"}`
              : liveRoute.resolved === "continuous"
              ? "持续模式"
              : "快速模式"
            : "";
          const hasMetaLine = Boolean(
            (liveRoute && (liveRoute.domainShortLabel || routeText)) ||
              liveGate ||
              (liveCritic && (liveCritic.skipped || liveCritic.score !== undefined)) ||
              liveSteers.length > 0
          );

          return (
            <div className="msg-block assistant ag-assistant-msg">
              <div className="dc-live-stream">
                <div className="dc-live-head">
                  <div className="dc-live-focus">
                    <span className="dc-beacon" aria-hidden="true" />
                    <span className="dc-live-focus-text">
                      {turnPhase !== "idle" && turnPhase !== "sending" && /^(正在发送|正在等待后台接收|等待后台接收)/.test((liveStatus || "").trim())
                        ? "任务已接收，正在等待模型…"
                        : liveStatus || "正在执行任务…"}
                    </span>
                  </div>
                  <div className="dc-live-controls">
                    <span className="ag-live-timer mono">
                      <ElapsedTimer active={sending} />
                    </span>
                    <button type="button" className="ag-stop-btn" onClick={handleStopWithCancelState}>
                      <Square size={8} fill="currentColor" />{" "}
                      {effectiveModelState?.cancelState === "stopping" || effectiveModelState?.cancelState === "requested"
                        ? "正在停止..."
                        : effectiveModelState?.cancelState === "stopped"
                          ? "已停止"
                          : "停止"}
                    </button>
                  </div>
                </div>

                {effectiveModelState && (
                  effectiveModelState.protocol ||
                  effectiveModelState.modelId ||
                  effectiveModelState.currentTool ||
                  effectiveModelState.verificationState ||
                  effectiveModelState.cancelState !== "idle" ||
                  effectiveModelState.errorCategory
                ) && (
                  <div className="dc-live-meta" data-testid="model-runtime-bar">
                    {(effectiveModelState.protocol || effectiveModelState.modelId) && (
                      <span className="dc-meta-item mono" data-testid="model-runtime-protocol">
                        {[effectiveModelState.protocol, effectiveModelState.modelId].filter(Boolean).join(" · ")}
                      </span>
                    )}
                    {effectiveModelState.currentTool && (
                      <>
                        <span className="dc-meta-sep">·</span>
                        <span className="dc-meta-item" data-testid="model-runtime-tool">
                          工具：{effectiveModelState.currentTool}
                        </span>
                      </>
                    )}
                    {effectiveModelState.toolProgress && (
                      <>
                        <span className="dc-meta-sep">·</span>
                        <span className="dc-meta-item" data-testid="model-runtime-progress">
                          {effectiveModelState.toolProgress}
                        </span>
                      </>
                    )}
                    {effectiveModelState.verificationState && (
                      <>
                        <span className="dc-meta-sep">·</span>
                        <span className="dc-meta-item" data-testid="model-runtime-verify">
                          验证：{effectiveModelState.verificationState}
                        </span>
                      </>
                    )}
                    {effectiveModelState.cancelState !== "idle" && (
                      <>
                        <span className="dc-meta-sep">·</span>
                        <span className="dc-meta-item" data-testid="model-runtime-cancel">
                          {effectiveModelState.cancelState === "requested" || effectiveModelState.cancelState === "stopping"
                            ? "正在停止..."
                            : effectiveModelState.cancelState === "stopped"
                              ? "已停止"
                              : "停止失败"}
                        </span>
                      </>
                    )}
                    {effectiveModelState.errorCategory && effectiveModelState.modelState === "error" && (
                      <>
                        <span className="dc-meta-sep">·</span>
                        <span className="dc-meta-item" data-testid="model-runtime-error">
                          {effectiveModelState.errorCategory}
                        </span>
                      </>
                    )}
                  </div>
                )}

                {hasMetaLine && (
                  <div className="dc-live-meta">
                    {liveRoute?.domainShortLabel && (
                      <span
                        className="dc-meta-item"
                        title={liveRoute.domainLabel ? `当前专属工作流：${liveRoute.domainLabel}` : ""}
                      >
                        <span className="dc-meta-dot accent" />
                        {liveRoute.domainShortLabel}
                        {liveRoute.domainLocked ? " · 锁定" : ""}
                      </span>
                    )}
                    {liveRoute?.domainShortLabel && routeText && <span className="dc-meta-sep">·</span>}
                    {routeText && (
                      <span className="dc-meta-item" title={liveRoute?.reason || ""}>
                        {routeText}
                      </span>
                    )}
                    {liveGate && (
                      <>
                        <span className="dc-meta-sep">·</span>
                        <span className="dc-meta-item">
                          <span
                            className={`dc-meta-dot ${
                              liveGate.status === "passed" ? "ok" : liveGate.status === "checking" ? "accent" : "warn"
                            }`}
                          />
                          {liveGate.detail}
                        </span>
                      </>
                    )}
                    {liveCritic && liveCritic.skipped ? (
                      <>
                        <span className="dc-meta-sep">·</span>
                        <span className="dc-meta-item" data-testid="live-critic-skipped">
                          <span className="dc-meta-dot" />
                          独立评审跳过
                        </span>
                      </>
                    ) : liveCritic && liveCritic.score !== undefined && (
                      <>
                        <span className="dc-meta-sep">·</span>
                        <span className="dc-meta-item">
                          <span className={`dc-meta-dot ${liveCritic.pass ? "ok" : "warn"}`} />
                          评审 {liveCritic.score}/10
                        </span>
                      </>
                    )}
                    {liveSteers.map((st, si) => {
                      const entry: LiveSteerEntry = typeof st === "string"
                        ? { id: String(si), text: st, state: "queued", queuedAtMs: 0 }
                        : st;
                      return (
                        <React.Fragment key={entry.id || si}>
                          <span className="dc-meta-sep">·</span>
                          <span className={`dc-meta-item gc-steer-chip state-${entry.state}`} data-testid={`live-steer-${entry.state}`}>
                            {entry.state === "applied" ? "已应用调整" : "已收到调整"}：{entry.text.slice(0, 26)}
                          </span>
                        </React.Fragment>
                      );
                    })}
                  </div>
                )}

                {hasRailContent && (
                  <div className="dc-rail">
                    {liveStages.length > 0 && (
                      <div className="dc-stage-list">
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
                        {showAllLiveTools && liveTools.length > 5 && (
                          <button
                            type="button"
                            className="ag-live-more"
                            onClick={() => setShowAllLiveTools(false)}
                          >
                            收起早期步骤，仅看最近 5 步
                          </button>
                        )}
                        <div className="ag-step-rail">
                          {visibleLiveTools.map((t, i) => {
                            const meta = describeToolAction(t.tool);
                            const sum = t.status === "err" ? summarizeToolOutput(t.summary) : "";
                            const detailText = cleanStepDetail(meta.label, t.detail, sum);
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
                                  {detailText && (
                                    <span className="ag-step-detail mono" title={detailText}>
                                      {detailText}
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
                )}
              </div>

              {(liveText || effectiveModelState?.streamedText) ? (
                <div ref={streamNode} className="dc-live-md-wrap" data-testid="model-streamed-text">
                  <MarkdownRenderer
                    text={liveText || effectiveModelState?.streamedText || ""}
                    onClickFileLink={handleFileLinkClick}
                  />
                  <span className="dc-stream-caret" aria-hidden="true" />
                </div>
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
          <span>{sending ? "新内容生成中 · 回到底部" : "回到底部"}</span>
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

        {liveIntentResolution && (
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

        {(sending || turnPhase !== "idle") && (() => {
          const effectivePhase: TurnPhase =
            turnMeta?.stopping || turnPhase === "stopping"
              ? "stopping"
              : turnPhase !== "idle"
              ? turnPhase
              : "sending";
          const phaseLabelMap: Record<Exclude<TurnPhase, "idle">, string> = {
            sending: "正在发送",
            accepted: "任务已接收",
            waiting_model: "正在等待模型",
            tool_running: "正在执行工具",
            rendering: "画布渲染确认中",
            waiting_user: "等待确认",
            stopping: "正在停止",
          };
          const phaseLabel = phaseLabelMap[effectivePhase];
          const runningTool = [...liveTools].reverse().find((t) => t.status === "running");
          const latestDoneTool = [...liveTools].reverse().find((t) => t.status === "ok" || t.status === "err");
          const rawLiveStatus = (liveStatus || "").trim();
          const isStalePreAckStatus =
            effectivePhase !== "sending" &&
            /^(正在发送|正在等待后台接收|等待后台接收)/.test(rawLiveStatus);
          const isRedundantPhaseStatus =
            rawLiveStatus === phaseLabel ||
            rawLiveStatus === `${phaseLabel}…` ||
            rawLiveStatus === `${phaseLabel}...`;
          const filteredLiveStatus =
            isStalePreAckStatus || isRedundantPhaseStatus ? "" : rawLiveStatus;
          const activeDetail =
            effectivePhase === "tool_running" && runningTool
              ? `${describeToolAction(runningTool.tool).label}${runningTool.detail ? ` · ${runningTool.detail}` : ""}`
              : turnMeta?.lastTool && effectivePhase === "tool_running"
              ? turnMeta.lastTool
              : filteredLiveStatus;
          const recentOutcome =
            turnMeta?.lastOutcome ||
            (latestDoneTool
              ? `${describeToolAction(latestDoneTool.tool).label}${latestDoneTool.status === "err" ? "失败" : "完成"}`
              : "");
          const steerEntries: LiveSteerEntry[] = liveSteers.map((st, idx) =>
            typeof st === "string"
              ? { id: String(idx), text: st, state: "queued", queuedAtMs: 0 }
              : st
          );
          return (
            <div
              className={`gc-progress-bar phase-${effectivePhase}`}
              data-testid="composer-progress-bar"
              role="status"
              aria-live="polite"
            >
              <div className="gc-progress-main">
                <span className={`gc-progress-phase phase-${effectivePhase}`} data-testid="progress-bar-phase">
                  <span className="gc-progress-dot" aria-hidden="true" />
                  {phaseLabel}
                </span>
                {activeDetail && activeDetail !== phaseLabel && (
                  <span className="gc-progress-detail" data-testid="progress-bar-detail" title={activeDetail}>
                    {activeDetail}
                  </span>
                )}
                {recentOutcome && (
                  <span className="gc-progress-outcome" data-testid="progress-bar-outcome" title={recentOutcome}>
                    最近：{recentOutcome}
                  </span>
                )}
              </div>
              <div className="gc-progress-right">
                <span className="gc-progress-timer mono" data-testid="progress-bar-timer">
                  <ElapsedTimer active={sending} />
                </span>
                <button
                  type="button"
                  className="gc-progress-stop"
                  data-testid="progress-bar-stop-btn"
                  disabled={effectivePhase === "stopping"}
                  onClick={onStop}
                  title="立即停止派发新操作"
                  aria-label={effectivePhase === "stopping" ? "正在停止" : "停止任务"}
                >
                  <Square size={9} fill="currentColor" /> {effectivePhase === "stopping" ? "停止中" : "停止"}
                </button>
              </div>
              {steerEntries.length > 0 && (
                <div className="gc-progress-steers" data-testid="progress-bar-steers">
                  {steerEntries.slice(-3).map((se, idx) => (
                    <span
                      key={se.id || idx}
                      className={`gc-steer-pill state-${se.state}`}
                      data-testid={`progress-steer-${se.state}`}
                    >
                      {se.state === "applied" ? "已应用调整" : "已收到调整"}：{se.text.slice(0, 28)}
                    </span>
                  ))}
                </div>
              )}
            </div>
          );
        })()}

        {platformLabel && (
          <div className="gc-engine-bar">
            <button type="button" title="管理与切换工程" disabled={sending || creatingWeb} onClick={onManageProjects}>
              <FolderOpen size={12} />{platformLabel}<ChevronDown size={11} />
            </button>
            {onNewWebProject && !sending && !choice && (
              <button type="button" disabled={creatingWeb || !activeSession || activeSession.project_id !== projectId}
                onClick={() => offerWeb(input.trim() ? input : "")}><Plus size={12} />新建 Web 游戏</button>
            )}
          </div>
        )}
        {choice && onNewWebProject && !sending && (
          <div className="gc-web-transfer" role="group" aria-label="创建独立 Web 工程">
            <span>{choice.text ? "仅复制这条指令到新工程的输入框，确认后再发送。" : "创建空白 Web 工程，原工程和对话保留。"}</span>
            {choice.text && <div title={choice.text}>{choice.text}</div>}
            <div className="gc-engine-suggestion">
              <button type="button" className="btn btn-sm btn-primary" disabled={creatingWeb} onClick={async () => {
                setCreatingWeb(true);
                try { await onNewWebProject(choice.text); }
                finally { setCreatingWeb(false); setWebChoice(null); }
              }}>{choice.text ? "新建并带上指令" : "新建空白工程"}</button>
              <button type="button" className="btn btn-sm" disabled={creatingWeb} onClick={() => setWebChoice(null)}>取消</button>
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
            disabled={creatingWeb}
            placeholder={
              sending
                ? "AI 执行中… 直接输入并按 Enter 实时插话纠偏…"
                : attachedPicks.length > 0
                ? "描述对已选中 3D 位置或参考图的修改要求…"
                : `发消息、拖入画布图片，或输入 / 快捷指令…`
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
              <ModelPicker
                groups={modelCatalog}
                provider={provider}
                model={model}
                effort={displayEffort}
                loading={loadingCatalog}
                onSelect={onSelectModel}
                onRefresh={onRefreshCatalog}
                onManageProviders={onManageProviders}
                onSwitchToGeminiWeb={onSwitchToGeminiWeb}
              />
              {effortSpec.supportsEffort && effortSpec.options.length > 0 && (
                <PopoverMenu
                  value={displayEffort}
                  options={effortSpec.options}
                  onChange={onChangeEffort}
                  direction="up"
                  prefixIcon={<Gauge size={11} color="var(--ink-3)" />}
                  title={
                    effortSpec.fixedEffort
                      ? `当前模型思考强度：${displayEffort.toUpperCase()}（切换将自动匹配同系列变体）`
                      : "调整当前模型的推理思考强度"
                  }
                />
              )}
              <span
                className="composer-model-routing"
                title="模型根据用户目标、实时观察和工具契约自主选择能力与顺序，宿主只负责权限、工程范围、事务和验证"
                aria-label="模型自主选择能力"
              >
                <Wand2 size={11} color="var(--ink-3)" />
                <span>模型自主选择</span>
              </span>
              <button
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
              </button>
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
                className={`btn btn-ghost btn-sm composer-adv-toggle ${showAdvancedBar ? "active-subtle" : ""}`}
                title="展开/收起高级控制（模式 / 自动·快速·持续 / 推理强度 / @ /）"
                onClick={() => setShowAdvancedBar((v) => !v)}
              >
                <SlidersHorizontal size={11} />
                <span className="composer-adv-lbl">高级</span>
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
                    onClick={onStop}
                    title="立即终止模型与子进程"
                    aria-label="停止执行"
                  >
                    <Square size={11} fill="currentColor" />
                  </button>
                </>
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
