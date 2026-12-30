import "./AgentOutput.css";
import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import { Check, ChevronRight, Copy, SquareTerminal } from "lucide-react";
import { MarkdownRenderer } from "./MarkdownRenderer";
import { sanitizeModelStreamDelta } from "../runtimeChat";
import type {
  ChatMessage,
  LiveToolItem,
  ModelCommentary,
  ModelTurnLiveState,
  ToolEventItem,
} from "../types";

export interface DiffSummaryStats {
  added: number;
  removed: number;
}

type SemanticKind = "read" | "edit" | "build" | "verify" | "run" | "other";

interface SemanticMeta {
  kind: SemanticKind;
  verb: string;
  label: string;
}

type AnyToolItem = ToolEventItem | LiveToolItem;

const INTERNAL_WEB_ID_RE = /\b(?:web[._]|user_preview\b)/i;
const FILE_TARGET_RE =
  /(?:[\\/]|^[\w.-]+\.(?:tsx?|jsx?|mjs|cjs|luau|lua|py|css|scss|html?|jsonc?|md|toml|ya?ml|rbxlx?|glb|gltf|png|jpe?g|webp|svg|obj|stl|3mf|step|tscn|tres|gd|godot|wav|ogg|mp3)(?:#L\d+(?:-L?\d+)?)?$)/i;

const WEB_ACTION_LABELS: Record<string, { label: string; kind: SemanticKind }> = {
  inspect: { label: "检查游戏工程", kind: "read" },
  initialize: { label: "准备游戏工程", kind: "build" },
  build: { label: "构建游戏", kind: "build" },
  preview: { label: "更新试玩画面", kind: "verify" },
  status: { label: "检查试玩状态", kind: "read" },
  logs: { label: "读取运行日志", kind: "read" },
  observe_frame: { label: "查看游戏画面", kind: "verify" },
  input: { label: "测试游戏操作", kind: "verify" },
  verify: { label: "验证游戏操作", kind: "verify" },
  export: { label: "导出游戏包", kind: "build" },
};

const VERB_CHIP: Record<SemanticKind, string> = {
  read: "读",
  edit: "改",
  build: "建",
  verify: "验",
  run: "跑",
  other: "步",
};

const KIND_SUMMARY_LABEL: Record<SemanticKind, string> = {
  read: "读取",
  edit: "修改",
  build: "构建",
  verify: "验证",
  run: "运行",
  other: "操作",
};

const KIND_ORDER: SemanticKind[] = ["read", "edit", "build", "verify", "run", "other"];

function isLiveTool(item: AnyToolItem): item is LiveToolItem {
  return "status" in item;
}

function itemStatus(item: AnyToolItem): "running" | "ok" | "err" {
  if (isLiveTool(item)) return item.status;
  return item.ok ? "ok" : "err";
}

function fmtDuration(sec: number | undefined | null): string {
  const v = Number(sec ?? 0);
  if (!Number.isFinite(v) || v < 0) return "0s";
  if (v < 60) return `${v.toFixed(v < 10 ? 1 : 0)}s`;
  const m = Math.floor(Math.round(v) / 60);
  const s = Math.round(v) % 60;
  return `${m}m ${s}s`;
}

function extractItemDiffStats(item: AnyToolItem): DiffSummaryStats {
  const rawAdded =
    typeof item.linesAdded === "number" && Number.isFinite(item.linesAdded)
      ? item.linesAdded
      : typeof item.diffStats?.added === "number" && Number.isFinite(item.diffStats.added)
      ? item.diffStats.added
      : 0;
  const rawRemoved =
    typeof item.linesRemoved === "number" && Number.isFinite(item.linesRemoved)
      ? item.linesRemoved
      : typeof item.diffStats?.removed === "number" && Number.isFinite(item.diffStats.removed)
      ? item.diffStats.removed
      : 0;
  return {
    added: Math.max(0, Math.round(rawAdded)),
    removed: Math.max(0, Math.round(rawRemoved)),
  };
}

export function summarizeToolDiffStats(events?: AnyToolItem[]): DiffSummaryStats {
  if (!Array.isArray(events) || events.length === 0) {
    return { added: 0, removed: 0 };
  }
  let added = 0;
  let removed = 0;
  for (const ev of events) {
    if (!ev) continue;
    const d = extractItemDiffStats(ev);
    added += d.added;
    removed += d.removed;
  }
  return { added, removed };
}

function describeSemanticTool(rawTool: string): SemanticMeta {
  const t = (rawTool || "").trim();
  const low = t.toLowerCase().replace(/^dreamcraft_/, "gamecraft_");

  const make = (kind: SemanticKind, label: string): SemanticMeta => ({
    kind,
    verb: VERB_CHIP[kind],
    label,
  });

  if (low.startsWith("web.") || low.startsWith("web_")) {
    const action = low.slice(4);
    const hit = Object.prototype.hasOwnProperty.call(WEB_ACTION_LABELS, action)
      ? WEB_ACTION_LABELS[action]
      : null;
    return hit ? make(hit.kind, hit.label) : make("build", "处理游戏工程");
  }

  const exactMap: Record<string, [SemanticKind, string]> = {
    "project.read": ["read", "读取项目文件"],
    "project.read_range": ["read", "读取文件片段"],
    "project.read_many": ["read", "读取项目文件"],
    "project.list": ["read", "查看项目目录"],
    "project.search": ["read", "搜索项目文件"],
    "project.create": ["edit", "创建文件"],
    "project.patch": ["edit", "编辑文件"],
    "project.replace_file": ["edit", "更新文件"],
    "project.stage": ["edit", "暂存多文件修改"],
    "project.commit_stage": ["edit", "原子提交多文件改动"],
    "sprite.capabilities": ["read", "检查 2D 精灵能力"],
    "sprite.render_spec": ["build", "生成 2D 像素精灵"],
    "sprite.process_sheet": ["build", "切分对齐精灵图集"],
    "sprite.build_map_assets": ["build", "生成 2D 地图素材"],
    "sprite.process_external": ["build", "导入处理外部 2D 图"],
    "sprite.qa": ["verify", "2D 精灵质检"],
    "sfx.capabilities": ["read", "检查音效合成能力"],
    "sfx.generate": ["build", "合成程序化音效"],
    "sfx.qa": ["verify", "音效响度与波形质检"],
    "godot.inspect": ["read", "检查 Godot 4 工程"],
    "godot.read_scene": ["read", "读取 Godot 场景"],
    "godot.patch_scene": ["edit", "修改 Godot 场景"],
    "godot.verify": ["verify", "验证 Godot 工程"],
    "progress.read": ["read", "读取进度账本"],
    "progress.plan": ["edit", "规划特性进度账本"],
    "progress.update": ["edit", "更新特性进度"],
    "mcp.servers": ["read", "查看外部 MCP 服务"],
    "mcp.list_tools": ["read", "发现 MCP 工具"],
    "mcp.call": ["run", "调用外部 MCP 工具"],
    "mcp.read_resource": ["read", "读取 MCP 资源"],
    "mini.inspect": ["read", "检查小游戏工程"],
    "mini.audit": ["verify", "小游戏 4MB 预算体检"],
    "mini.build": ["build", "构建小游戏包"],
    "mini.export": ["build", "导出小游戏包"],
    "exec.run": ["run", "沙箱执行命令"],
    "tools.describe": ["read", "按需加载工具契约"],
    "tools__load": ["read", "按需加载工具契约"],
    "operation.history": ["read", "查看操作历史"],
    "operation.undo": ["edit", "安全撤销改动"],
    "operation.recover": ["edit", "恢复历史快照"],
    "skills.search": ["read", "检索领域经验"],
    "skills.read": ["read", "读取领域经验"],
    "effect.create": ["build", "制作特效"],
    "effect.patch_layer": ["edit", "调整特效图层"],
    "effect.preview": ["verify", "预览特效"],
    "model.create": ["build", "制作模型"],
    "model.patch": ["edit", "调整模型"],
    "scene.overview": ["read", "查看场景"],
    gamecraft_get_session_brief: ["read", "读取项目与记忆"],
    gamecraft_list_files: ["read", "浏览项目目录"],
    gamecraft_read_file: ["read", "读取文件"],
    gamecraft_search_files: ["read", "搜索代码"],
    gamecraft_write_file: ["edit", "写入文件"],
    gamecraft_edit_file: ["edit", "编辑文件"],
    gamecraft_run_command: ["run", "执行终端命令"],
    gamecraft_studio_status: ["read", "检查 Studio 状态"],
    gamecraft_studio_capture: ["verify", "抓取实机快照"],
    gamecraft_studio_capture_multi_angle: ["verify", "四视角实机环拍"],
    gamecraft_studio_isolate_inspect: ["verify", "单模型四视图检视"],
    gamecraft_execute_luau: ["run", "执行 Studio Luau"],
    gamecraft_playtest_verify: ["verify", "Playtest 实机验证"],
    gamecraft_studio_save: ["build", "保存 Studio 场景"],
    gamecraft_blender_run: ["build", "Blender 建模渲染"],
    gamecraft_forma_run: ["build", "Forma 3D 建模"],
    gamecraft_mesh_qa: ["verify", "3D 模型质检"],
    gamecraft_live_tune_scan: ["read", "扫描可调参数"],
    gamecraft_live_tune_patch: ["edit", "微调玩法参数"],
    gamecraft_checkpoint_create: ["build", "创建安全存档点"],
    gamecraft_sync_progress: ["other", "同步里程碑进度"],
    model_part_sculpt: ["build", "分部件精雕与母版锁定"],
    studio_scene_graph: ["read", "读取场景空间图谱"],
    studio_execute_luau: ["run", "执行 Studio 脚本"],
    studio_apply_scene_patch: ["edit", "批量修改场景"],
    studio_capture_snapshot: ["verify", "抓取实机快照"],
    studio_isolate_render_model: ["verify", "四视图隔离棚拍"],
    studio_capture_motion_preview: ["verify", "采集动态多帧预览"],
    studio_verify_gameplay: ["verify", "Playtest 实机验证"],
    studio_evidence_packet: ["verify", "几何与色差体检"],
    studio_audit_scene: ["verify", "场景体检扫描"],
    studio_sync_script: ["edit", "同步脚本至 Studio"],
    studio_save_place: ["build", "保存 Studio 场景"],
    studio_stage_save: ["build", "保存 Studio 场景"],
    studio_auto_save: ["build", "保存 Studio 场景"],
    read_file: ["read", "读取文件"],
    list_files: ["read", "浏览目录"],
    write_file: ["edit", "写入文件"],
    edit_file: ["edit", "编辑文件"],
    read_image: ["read", "查看视觉图像"],
    sculta_eval: ["build", "Sculta 3D 建模"],
    forma_eval: ["build", "Sculta 3D 建模"],
    blender_run: ["build", "Blender 建模渲染"],
    inspect_glb: ["verify", "检查 GLB 网格"],
    checkpoint: ["build", "安全存档点"],
  };

  if (Object.prototype.hasOwnProperty.call(exactMap, low)) {
    const [kind, label] = exactMap[low];
    return make(kind, label);
  }
  if (low.startsWith("qa_check_")) return make("verify", "QA 质检");
  if (low.startsWith("finish_gate:")) return make("verify", "硬验收门禁");
  if (low.startsWith("visual_critic:")) return make("verify", "冷眼视觉评审");
  if (low.startsWith("build_")) return make("build", "同步构建进度");
  if (low.startsWith("studio_")) return make("run", "操作 Studio");
  if (/read|list|search|inspect|scan|get_|status/.test(low)) {
    return make("read", /^[a-z0-9]+[._]/i.test(t) ? "读取信息" : t || "读取信息");
  }
  if (/edit|write|patch|replace|modify|update/.test(low)) {
    return make("edit", /^[a-z0-9]+[._]/i.test(t) ? "编辑文件" : t || "编辑文件");
  }
  if (/verify|test|qa|audit|check|capture|preview|critic/.test(low)) {
    return make("verify", /^[a-z0-9]+[._]/i.test(t) ? "运行验证" : t || "运行验证");
  }
  if (/build|create|render|model|sculpt|export|save/.test(low)) {
    return make("build", /^[a-z0-9]+[._]/i.test(t) ? "构建处理" : t || "构建处理");
  }
  if (/run|exec|command|luau|shell/.test(low)) {
    return make("run", /^[a-z0-9]+[._]/i.test(t) ? "执行命令" : t || "执行命令");
  }
  return make("other", /^[a-z0-9]+[._]/i.test(t) ? "执行操作" : t || "执行操作");
}

function toolCaption(item: { tool: string; detail?: string }): string {
  const detail = item.detail?.trim();
  if (/^web[._]/i.test(item.tool)) return describeSemanticTool(item.tool).label;
  return detail && detail !== item.tool && !INTERNAL_WEB_ID_RE.test(detail)
    ? detail
    : describeSemanticTool(item.tool).label;
}

function summarizeToolOutput(raw?: string): string {
  const s = (raw || "").trim();
  if (!s) return "";
  if (s.startsWith("{") && s.endsWith("}")) {
    try {
      const obj = JSON.parse(s);
      if (typeof obj?.error === "string" && obj.error.trim()) {
        return obj.error.trim().slice(0, 140);
      }
      if (typeof obj?.summary === "string" && obj.summary.trim()) {
        return obj.summary.trim().slice(0, 140);
      }
      if (
        typeof obj?.result === "string" &&
        obj.result.trim() &&
        !INTERNAL_WEB_ID_RE.test(obj.result)
      ) {
        return obj.result.trim().slice(0, 140);
      }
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
  if (INTERNAL_WEB_ID_RE.test(s)) return "";
  return s.length > 140 ? `${s.slice(0, 140)}…` : s;
}

function cleanStepDetail(label: string, detail?: string, summary?: string, target?: string): string {
  let text = (detail || "").trim();
  if (INTERNAL_WEB_ID_RE.test(text)) text = "";
  if (!text) text = summarizeToolOutput(summary);
  if (!text) return "";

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
  const parenMatch = text.match(/^[（(]([^()（）]{1,40})[）)]$/);
  if (parenMatch) text = parenMatch[1].trim();
  if (text.toLowerCase() === "current") return "当前视角";
  if (target && text === target) return "";
  return text;
}

function resolveTargetChip(item: AnyToolItem): string {
  const explicit = (item.target || "").trim();
  if (explicit && !INTERNAL_WEB_ID_RE.test(explicit)) return explicit;
  const det = (item.detail || "").trim();
  if (det && !INTERNAL_WEB_ID_RE.test(det) && FILE_TARGET_RE.test(det) && !/\s/.test(det)) {
    return det;
  }
  return "";
}

function basenameOf(path: string): string {
  const parts = path.split(/[\\/]/).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : path;
}

function countBySemanticKind(group: AnyToolItem[]): Map<SemanticKind, number> {
  const counts = new Map<SemanticKind, number>();
  for (const item of group) {
    const kind = describeSemanticTool(item.tool).kind;
    counts.set(kind, (counts.get(kind) ?? 0) + 1);
  }
  return counts;
}

function formatKindBreakdown(counts: Map<SemanticKind, number>): string {
  const parts: string[] = [];
  for (const kind of KIND_ORDER) {
    const n = counts.get(kind) ?? 0;
    if (n > 0) parts.push(`${KIND_SUMMARY_LABEL[kind]} ${n}`);
  }
  return parts.join(" · ");
}

function singleActionCaption(item: AnyToolItem): string {
  const failed = itemStatus(item) === "err";
  const label = toolCaption(item);
  if (failed) return `${label}未通过`;
  switch (item.tool) {
    case "project.read":
    case "project.read_range":
    case "project.read_many":
      return "已读取项目文件";
    case "project.patch":
    case "project.replace_file":
      return "已编辑项目文件";
    case "project.create":
      return "已创建项目文件";
    case "project.list":
      return "已查看项目目录";
    case "project.search":
      return "已搜索项目文件";
    default:
      return `已执行 · ${label}`;
  }
}

function groupSemanticCaption(group: AnyToolItem[]): { primary: string; breakdown: string } {
  if (!group.length) return { primary: "", breakdown: "" };
  if (group.length === 1) {
    return { primary: singleActionCaption(group[0]), breakdown: "" };
  }
  const failed = group.filter((a) => itemStatus(a) === "err").length;
  if (failed > 0) {
    return {
      primary: `${group.length} 项操作，${failed} 项未通过`,
      breakdown: "",
    };
  }
  const counts = countBySemanticKind(group);
  if (counts.size === 1) {
    const [onlyKind] = counts.keys();
    if (onlyKind === "read") return { primary: `读取了 ${group.length} 个文件`, breakdown: "" };
    if (onlyKind === "edit") return { primary: `编辑了 ${group.length} 个文件`, breakdown: "" };
    if (onlyKind === "build") return { primary: `完成了 ${group.length} 项构建`, breakdown: "" };
    if (onlyKind === "verify") return { primary: `完成了 ${group.length} 项验证`, breakdown: "" };
    if (onlyKind === "run") return { primary: `运行了 ${group.length} 项操作`, breakdown: "" };
  }
  return {
    primary: `已完成 ${group.length} 项操作`,
    breakdown: formatKindBreakdown(counts),
  };
}

function DiffBadge({ stats }: { stats: DiffSummaryStats }) {
  if (stats.added <= 0 && stats.removed <= 0) return null;
  return (
    <span className="ag-tl-diff" aria-label={`新增 ${stats.added} 行，删除 ${stats.removed} 行`}>
      {stats.added > 0 && <span className="ag-tl-diff-add">+{stats.added}</span>}
      {stats.removed > 0 && <span className="ag-tl-diff-del">-{stats.removed}</span>}
    </span>
  );
}

function SemanticStepRail({
  items,
  maxVisible = 8,
  onClickFileLink,
}: {
  items: AnyToolItem[];
  maxVisible?: number;
  onClickFileLink?: (path: string) => void;
}) {
  const [showAll, setShowAll] = useState(false);
  const [expandedIdx, setExpandedIdx] = useState<number | null>(null);
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);

  const hiddenCount = !showAll && items.length > maxVisible ? items.length - maxVisible : 0;
  const visibleSlice = hiddenCount > 0 ? items.slice(hiddenCount) : items;

  return (
    <div className="ag-tl-rail">
      {hiddenCount > 0 && (
        <button
          type="button"
          className="ag-tl-more-btn"
          onClick={() => setShowAll(true)}
        >
          展开更早的 {hiddenCount} 步（共 {items.length} 步）
        </button>
      )}
      {showAll && items.length > maxVisible && (
        <button
          type="button"
          className="ag-tl-more-btn"
          onClick={() => setShowAll(false)}
        >
          收起更早步骤，仅看最近 {maxVisible} 步
        </button>
      )}
      {visibleSlice.map((item, idxInSlice) => {
        const realIdx = hiddenCount + idxInSlice;
        const status = itemStatus(item);
        const meta = describeSemanticTool(item.tool);
        const sanitizedSummary = item.summary ? sanitizeModelStreamDelta(item.summary) : "";
        const hasRaw = Boolean(sanitizedSummary.trim() && !INTERNAL_WEB_ID_RE.test(sanitizedSummary));
        const isExp = expandedIdx === realIdx;
        const target = resolveTargetChip(item);
        const detailText = sanitizeModelStreamDelta(
          cleanStepDetail(meta.label, item.detail, sanitizedSummary, target)
        );
        const effectText = item.effect && !INTERNAL_WEB_ID_RE.test(item.effect)
          ? sanitizeModelStreamDelta(item.effect.trim())
          : "";
        const diff = extractItemDiffStats(item);
        const rawHeaderTitle = INTERNAL_WEB_ID_RE.test(item.tool || "")
          ? meta.label
          : item.tool || "输出详情";
        const key = (isLiveTool(item) && item.id) || `step-${realIdx}`;

        return (
          <div key={key} className={`ag-tl-step is-${status}`}>
            <div
              className={`ag-tl-step-row is-${status} ${hasRaw ? "is-clickable" : ""}`}
              onClick={() => hasRaw && setExpandedIdx(isExp ? null : realIdx)}
              role={hasRaw ? "button" : undefined}
              tabIndex={hasRaw ? 0 : undefined}
              aria-expanded={hasRaw ? isExp : undefined}
              onKeyDown={
                hasRaw
                  ? (e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setExpandedIdx(isExp ? null : realIdx);
                      }
                    }
                  : undefined
              }
            >
              <span className={`ag-tl-dot is-${status}`} aria-hidden="true" />
              <span className={`ag-tl-verb is-${meta.kind}`}>{meta.verb}</span>
              <span className="ag-tl-step-label">{meta.label}</span>
              {target &&
                (onClickFileLink && FILE_TARGET_RE.test(target) ? (
                  <button
                    type="button"
                    className="ag-tl-target-chip"
                    title={target}
                    onClick={(e) => {
                      e.stopPropagation();
                      onClickFileLink(target);
                    }}
                  >
                    {basenameOf(target)}
                  </button>
                ) : (
                  <span className="ag-tl-target-chip" title={target}>
                    {basenameOf(target)}
                  </span>
                ))}
              {effectText ? (
                <span className="ag-tl-step-effect" title={effectText}>
                  {effectText}
                </span>
              ) : (
                detailText && (
                  <span className="ag-tl-step-detail" title={detailText}>
                    {detailText}
                  </span>
                )
              )}
              <DiffBadge stats={diff} />
              {typeof item.duration_sec === "number" && (
                <span className="ag-tl-step-dur">{fmtDuration(item.duration_sec)}</span>
              )}
            </div>
            {isExp && hasRaw && (
              <div className="ag-tl-raw-box">
                <div className="ag-tl-raw-head">
                  <span className="mono">{rawHeaderTitle}</span>
                  <div className="ag-tl-raw-acts">
                    <button
                      type="button"
                      className="ag-tl-raw-btn"
                      onClick={() => {
                        navigator.clipboard?.writeText(sanitizedSummary).catch(() => {});
                        setCopiedIdx(realIdx);
                        window.setTimeout(() => setCopiedIdx((cur) => (cur === realIdx ? null : cur)), 1300);
                      }}
                    >
                      {copiedIdx === realIdx ? <Check size={10} color="var(--green)" /> : <Copy size={10} />}
                      <span>{copiedIdx === realIdx ? "已复制" : "复制"}</span>
                    </button>
                    <button
                      type="button"
                      className="ag-tl-raw-btn"
                      onClick={() => setExpandedIdx(null)}
                    >
                      收起
                    </button>
                  </div>
                </div>
                <pre className="ag-tl-raw-pre">{sanitizedSummary}</pre>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function LiveExecStreamPreview({ text }: { text: string }) {
  const preRef = useRef<HTMLPreElement | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const el = preRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [text]);

  const handleCopy = () => {
    try {
      navigator.clipboard?.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      // ignore clipboard denial in headless tests
    }
  };

  return (
    <div className="ag-tl-stream-box">
      <div className="ag-tl-stream-head">
        <span>实时输出</span>
        <button
          type="button"
          className="ag-tl-raw-btn"
          data-testid="exec-output-copy"
          onClick={handleCopy}
          title="复制命令输出"
        >
          {copied ? <Check size={11} /> : <Copy size={11} />}
          <span>{copied ? "已复制" : "复制"}</span>
        </button>
      </div>
      <pre
        ref={preRef}
        className="ag-tl-raw-pre ag-tl-stream-pre"
        data-testid="exec-output-preview"
      >
        {text}
      </pre>
    </div>
  );
}

export function AgentTurnActivity({
  label,
  state,
  actions,
  model,
  onClickFileLink,
}: {
  label: string;
  state: ModelTurnLiveState | null;
  actions: LiveToolItem[];
  model: string;
  onClickFileLink?: (path: string) => void;
}): React.ReactElement | null {
  const [open, setOpen] = useState(false);
  const regionId = useId();

  if (!label && !open) return null;
  if (label === "正在停止") {
    return (
      <div className="gc-turn-activity is-stopping" role="status" data-testid="turn-activity">
        {label}
      </div>
    );
  }

  const rows: React.ReactNode[] = [];
  if (open) {
    const steps: LiveToolItem[] = [...actions];
    const unmatched = actions.filter((a) => a.status === "running");
    for (const call of state?.activeModelTools ?? []) {
      const index = unmatched.findIndex((a) => a.id === call.id || a.tool === call.name);
      if (index >= 0) unmatched.splice(index, 1);
      else steps.push({ id: call.id, tool: call.name, status: "running" });
    }
    let cursor = 0;
    const appendActions = (end: number) => {
      while (cursor < Math.min(steps.length, end)) {
        const a = steps[cursor++];
        const statusText = a.status === "running" ? "进行中" : a.status === "ok" ? "完成" : "未通过";
        const meta = describeSemanticTool(a.tool);
        const target = resolveTargetChip(a);
        const diff = extractItemDiffStats(a);
        const summary = a.summary && summarizeToolOutput(sanitizeModelStreamDelta(a.summary));
        rows.push(
          <li key={`action-${a.id || cursor}`} className={`gc-step-${a.status} ag-tl-live-row`}>
            <div className="ag-tl-live-row-head">
              <span className={`ag-tl-dot is-${a.status}`} aria-hidden="true" />
              <span className={`ag-tl-verb is-${meta.kind}`}>{meta.verb}</span>
              <strong>{sanitizeModelStreamDelta(toolCaption(a))}</strong>
              {target &&
                (onClickFileLink && FILE_TARGET_RE.test(target) ? (
                  <button
                    type="button"
                    className="ag-tl-target-chip"
                    title={target}
                    onClick={() => onClickFileLink(target)}
                  >
                    {basenameOf(target)}
                  </button>
                ) : (
                  <span className="ag-tl-target-chip" title={target}>
                    {basenameOf(target)}
                  </span>
                ))}
              <DiffBadge stats={diff} />
              <small>
                {statusText}
                {a.duration_sec != null && ` · ${fmtDuration(a.duration_sec)}`}
              </small>
            </div>
            {summary && <p className="ag-tl-live-summary">{summary}</p>}
            {a.streamOutput && <LiveExecStreamPreview text={a.streamOutput} />}
          </li>
        );
      }
    };
    for (const note of state?.modelCommentary ?? []) {
      if (Number.isSafeInteger(note.afterTools)) appendActions(note.afterTools ?? 0);
      const text = sanitizeModelStreamDelta(note.text);
      if (text.trim()) {
        rows.push(
          <li key={`note-${note.step}`} className="gc-step-note ag-tl-live-note">
            <MarkdownRenderer text={text} onClickFileLink={onClickFileLink} />
          </li>
        );
      }
    }
    appendActions(steps.length);
  }

  return (
    <div className="gc-activity-disclosure">
      <button
        type="button"
        className="gc-turn-activity ag-tl-activity-btn"
        data-testid="turn-activity"
        aria-expanded={open}
        aria-controls={open ? regionId : undefined}
        onClick={() => setOpen((v) => !v)}
      >
        {label === "正在执行" ? (
          <span className="ag-tl-activity-icon" aria-hidden="true">
            <SquareTerminal size={13} />
          </span>
        ) : (
          <span
            className={`ag-tl-pulse-dot${state?.connectionState === "reconnecting" ? " is-reconnecting" : ""}`}
            aria-hidden="true"
          />
        )}
        <span className="ag-tl-activity-label">
          {label || "本轮步骤"}
          {state?.connectionState === "reconnecting" ? " · 重连中…" : ""}
        </span>
        <span className={`ag-tl-chevron ${open ? "is-open" : ""}`} aria-hidden="true">
          <ChevronRight size={13} />
        </span>
      </button>
      {open && (
        <section
          id={regionId}
          data-testid="activity-steps"
          className="gc-step-list ag-tl-live-panel"
          aria-label="本轮步骤"
        >
          {model && <header className="ag-tl-live-model">{model}</header>}
          {rows.length ? (
            <ol className="ag-tl-live-list">{rows}</ol>
          ) : (
            <p className="ag-tl-empty">尚无公开步骤。模型发出说明或调用工具后会在这里显示。</p>
          )}
        </section>
      )}
    </div>
  );
}

export function AgentModelUpdates({
  notes,
  actions = [],
  live = false,
  onClickFileLink,
}: {
  notes?: ModelCommentary[];
  actions?: AnyToolItem[];
  live?: boolean;
  onClickFileLink?: (path: string) => void;
}): React.ReactElement | null {
  const lines = Array.isArray(notes) ? notes : [];
  if (!lines.length && !(live && actions.length)) return null;

  const blocks: React.ReactNode[] = [];
  let offset = 0;

  function showActions(until: number) {
    if (until <= offset) return;
    const group = actions.slice(offset, until);
    const active = group.some((a) => isLiveTool(a) && a.status === "running");
    // The single activity line owns in-flight tools, including parallel batches.
    if (live && active) {
      offset = until;
      return;
    }
    const { primary, breakdown } = groupSemanticCaption(group);
    const firstKind = describeSemanticTool(group[0].tool).kind;
    const groupDiff = summarizeToolDiffStats(group);
    const totalSec = group.reduce(
      (acc, item) => acc + (typeof item.duration_sec === "number" ? item.duration_sec : 0),
      0
    );
    const singleTarget = group.length === 1 ? resolveTargetChip(group[0]) : "";

    blocks.push(
      <details key={`tools-${offset}`} className="gc-inline-actions ag-tl-group">
        <summary className="ag-tl-group-summary">
          <span className={`ag-tl-verb is-${firstKind}`}>{VERB_CHIP[firstKind]}</span>
          <span className="ag-tl-summary-text">{primary}</span>
          {singleTarget && (
            <span className="ag-tl-target-chip" title={singleTarget}>
              {basenameOf(singleTarget)}
            </span>
          )}
          {breakdown && <span className="ag-tl-summary-sub">（{breakdown}）</span>}
          <DiffBadge stats={groupDiff} />
          {totalSec > 0 && (
            <span className="ag-tl-summary-dur">· {fmtDuration(totalSec)}</span>
          )}
          <span className="ag-tl-chevron" aria-hidden="true">
            <ChevronRight size={12} />
          </span>
        </summary>
        <div className="ag-tl-group-body">
          <SemanticStepRail
            items={group}
            maxVisible={8}
            onClickFileLink={onClickFileLink}
          />
        </div>
      </details>
    );
    offset = until;
  }

  for (const note of lines) {
    if (typeof note?.text !== "string") continue;
    if (Number.isSafeInteger(note.afterTools)) {
      showActions(Math.min(actions.length, note.afterTools ?? 0));
    }
    const sanitized = sanitizeModelStreamDelta(note.text);
    if (sanitized.trim()) {
      blocks.push(
        <div key={`note-${note.step}`} className="ag-tl-note">
          <MarkdownRenderer text={sanitized} onClickFileLink={onClickFileLink} />
        </div>
      );
    }
  }
  showActions(actions.length);

  if (!blocks.length) return null;
  return (
    <div
      className="gc-model-updates ag-tl-updates"
      aria-live={live ? "polite" : "off"}
      aria-relevant="additions"
      data-testid="model-updates"
    >
      {blocks}
    </div>
  );
}

export function AgentTurnHistory({
  message,
  sync,
  onClickFileLink,
}: {
  message: ChatMessage;
  sync?: boolean;
  onClickFileLink?: (path: string) => void;
}): React.ReactElement | null {
  const notes = message.meta?.modelCommentary;
  const events = message.tool_events ?? [];
  const metricsObj = (message.meta?.metrics ?? message.meta?.workflow?.metrics) as
    | (Record<string, any> & { durationSec?: number; ttftSec?: number; firstUserVisibleSec?: number; cacheHitPct?: number; modelRequests?: number })
    | undefined;
  const seconds = metricsObj?.durationSec;
  const duration =
    typeof seconds === "number" && Number.isFinite(seconds) && seconds > 0
      ? fmtDuration(seconds)
      : "";
  const durationTip = useMemo(() => {
    if (!metricsObj) return undefined;
    const parts: string[] = [];
    const fuv =
      typeof metricsObj.firstUserVisibleSec === "number" && Number.isFinite(metricsObj.firstUserVisibleSec)
        ? metricsObj.firstUserVisibleSec
        : typeof metricsObj.ttftSec === "number" && Number.isFinite(metricsObj.ttftSec)
        ? metricsObj.ttftSec
        : null;
    if (fuv != null) parts.push(`首字 ${fmtDuration(fuv)}`);
    if (typeof metricsObj.cacheHitPct === "number" && Number.isFinite(metricsObj.cacheHitPct)) {
      parts.push(`缓存命中 ${metricsObj.cacheHitPct}%`);
    }
    if (typeof metricsObj.modelRequests === "number" && metricsObj.modelRequests > 0) {
      parts.push(`模型往返 ${metricsObj.modelRequests} 次`);
    }
    return parts.length ? parts.join(" · ") : undefined;
  }, [metricsObj]);

  const summaryInfo = useMemo(() => {
    const diff = summarizeToolDiffStats(events);
    if (!events.length) {
      return {
        label: "查看过程",
        breakdown: "",
        diff,
      };
    }
    if (events.length === 1) {
      return {
        label: singleActionCaption(events[0]),
        breakdown: "",
        diff,
      };
    }
    const failed = events.filter((e) => !e.ok).length;
    const counts = countBySemanticKind(events);
    return {
      label: failed > 0 ? `${events.length} 步，${failed} 步未通过` : `已完成 ${events.length} 步`,
      breakdown: formatKindBreakdown(counts),
      diff,
    };
  }, [events]);

  if (notes?.length && !message.content.trim() && !events.length) {
    return <AgentModelUpdates notes={notes} onClickFileLink={onClickFileLink} />;
  }
  if (!notes?.length && !events.length) return null;

  const hasNotes = Boolean(notes?.length);
  const firstKind = events.length > 0 ? describeSemanticTool(events[0].tool).kind : "other";

  return (
    <details className="gc-turn-history ag-tl-history">
      <summary>
        {sync ? (
          <span className="ag-tl-summary-ico" aria-hidden="true">
            <SquareTerminal size={13} />
          </span>
        ) : events.length > 0 ? (
          <span className={`ag-tl-verb is-${firstKind}`}>{VERB_CHIP[firstKind]}</span>
        ) : (
          <span className="ag-tl-summary-ico" aria-hidden="true">
            <SquareTerminal size={13} />
          </span>
        )}
        <span className="ag-tl-summary-text">
          {sync ? "Gemini 网页同步 · " : ""}
          {summaryInfo.label}
        </span>
        {summaryInfo.breakdown && (
          <span className="ag-tl-summary-sub">（{summaryInfo.breakdown}）</span>
        )}
        <DiffBadge stats={summaryInfo.diff} />
        {duration && (
          <span className="ag-tl-summary-dur" title={durationTip}>
            · {duration}
          </span>
        )}
        <span className="ag-tl-chevron" aria-hidden="true">
          <ChevronRight size={13} />
        </span>
      </summary>
      {hasNotes ? (
        <div className="ag-tl-history-body">
          <AgentModelUpdates
            notes={notes}
            actions={events}
            onClickFileLink={onClickFileLink}
          />
        </div>
      ) : (
        <div className="ag-tl-history-body has-rail">
          <SemanticStepRail
            items={events}
            maxVisible={8}
            onClickFileLink={onClickFileLink}
          />
        </div>
      )}
    </details>
  );
}
