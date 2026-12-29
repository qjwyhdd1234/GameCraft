import React, { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Boxes, ChevronDown, Keyboard, Layers, Map as MapIcon, PanelLeft, Play, Pause, RefreshCw, Send, Sparkles, UserRound, X } from "lucide-react";
import { EntityInspector, type DraftPreview } from "./EntityInspector";
import { RenderStage3D, partBounds, type EntityStageState, type StagePart, type StageSocket, type VfxStageState } from "./RenderStage3D";
import type { DraftOpenResult, ToonMaterialProfile, TurnDeliverable } from "../types";
import { api, getAuthHeaders } from "../api";

export type WorkbenchTab = "entity" | "map" | "playable" | "workbench" | "vfx" | "multi" | "m4";
export type EditingSource = "demo" | "draft" | "studio" | "library";
export interface EditingContext {
  projectId: string;
  sessionId: string;
  editorId: WorkbenchTab;
  source: EditingSource;
  activeDraftId: string | null;
  draftVersionId: string | null;
  targetObjectId: string | null;
  revision: number;
}
export const STAGE_TABS: WorkbenchTab[] = ["workbench", "vfx", "entity"];
export type StageAgent = (action: string, payload: Record<string, any>) => Promise<Record<string, any>>;
export const viewActions = new Set([
  "camera", "wireframe", "sockets", "manual_panels", "manual_cmd", "split_live",
  "vfx_play", "vfx_speed", "vfx_backdrop", "vfx_on_prop", "model_select_part",
  "entity_jump", "gizmo",
]);

const PART_LABELS: Record<string, string> = {
  block: "方块", box: "方块", sphere: "球体", ball: "球体", cylinder: "圆柱", cone: "圆锥", wedge: "楔形",
};

export type WorkbenchScopeLabel = "本地草案" | "素材版本" | "单个实例" | "多个实例" | "实机全局";
export type LifecycleStage = "generated" | "previewed" | "applied" | "verified" | "saved";

export const LIFECYCLE_LABELS: Record<LifecycleStage, string> = {
  generated: "已生成",
  previewed: "已预览",
  applied: "已应用",
  verified: "已验证",
  saved: "已保存",
};

export interface ActionFailureInfo {
  label: string;
  code: string;
  where: string;
  preserved: string;
  notDone: string;
  nextAction: string;
}

export interface VfxBindingRecord {
  objectId: string;
  vfxId: string;
  socketName: string;
  scope: "instance_only" | "draft_all";
  status: "bound" | "playing" | "stopped" | "detached";
  verified: boolean;
  updatedAt: string;
}

export function buildActionFailureInfo(label: string, data: any, err?: unknown): ActionFailureInfo {
  const rawCode = String(
    data?.error || data?.code || (err instanceof Error ? err.message : err ? String(err) : "unknown_error")
  ).trim();
  const detailMsg = String(data?.message || data?.detail || "").trim();
  const lower = `${rawCode} ${detailMsg}`.toLowerCase();

  const rec = data?.recovery && typeof data.recovery === "object" ? data.recovery : null;
  let where = String(rec?.stage || data?.where || data?.stage || label || "操作执行");
  let preserved = String(
    Array.isArray(rec?.preserved)
      ? rec.preserved.join("、")
      : rec?.preserved
        ? rec.preserved
        : Array.isArray(data?.preserved)
          ? data.preserved.join("、")
          : data?.preserved || "已有工程内容与未受影响对象保持不变"
  );
  const remIds = Array.isArray(rec?.remainingObjectIds)
    ? rec.remainingObjectIds
    : Array.isArray(data?.remainingObjectIds)
      ? data.remainingObjectIds
      : [];
  let notDone = String(
    Array.isArray(rec?.notDone)
      ? rec.notDone.join("、")
      : rec?.notDone
        ? rec.notDone
        : Array.isArray(data?.notDone)
          ? data.notDone.join("、")
          : remIds.length
            ? `剩余 ${remIds.length} 项未执行（${remIds.slice(0, 4).join(", ")}）`
            : data?.notDone || "本次目标变更未完成写入"
  );
  let nextAction = String(
    Array.isArray(rec?.nextActions) && rec.nextActions.length
      ? rec.nextActions.join(" / ")
      : rec?.nextAction
        ? rec.nextAction
        : Array.isArray(data?.choices) && data.choices.length
          ? data.choices.join(" / ")
          : data?.nextAction || "请核对当前目标与连接状态后重试"
  );

  if (lower.includes("stale_draft_version")) {
    where = "草稿版本校验";
    preserved = "本地未保存修改与现有实机实例未受影响";
    notDone = "未覆盖入库或写回旧版本";
    nextAction = "请先刷新或重新加载最新草稿版本后再提交";
  } else if (lower.includes("version_locked")) {
    where = "版本锁保护";
    preserved = "已锁定版本与现有场景保持原样";
    notDone = "未覆写锁定草稿";
    nextAction = "请另存为新草稿或先解除版本锁定后再保存";
  } else if (lower.includes("halted_studio_mismatch") || lower.includes("跨工程") || lower.includes("工程已切换") || lower.includes("项目已切换")) {
    where = "工程/会话身份校验";
    const doneCount = Array.isArray(data?.completedObjectIds) ? data.completedObjectIds.length : 0;
    preserved = doneCount > 0 ? `已核对原工程完成 ${doneCount} 项，新工程零写入` : "当前新工程零写入，原工程内容保持不变";
    notDone = Array.isArray(data?.remainingObjectIds) && data.remainingObjectIds.length
      ? `已停止剩余 ${data.remainingObjectIds.length} 项执行`
      : "已立即停止后续写入";
    nextAction = "请切回原工程核对已完成项后再继续";
  } else if (lower.includes("target_not_found") || lower.includes("no_linked_objects") || lower.includes("draft not found")) {
    where = "目标对象定位";
    preserved = "当前草稿与场景内容保持不变";
    notDone = "未执行修改或写回";
    nextAction = "请重新选中或拉取有效对象后重试";
  } else if (lower.includes("locked") || lower.includes("锁定")) {
    where = "对象锁定保护";
    preserved = "被锁定对象保持原样";
    notDone = "已跳过受保护/锁定对象";
    nextAction = "如需修改请先在场景中解锁对应对象";
  } else if (lower.includes("network") || lower.includes("timeout") || lower.includes("offline") || lower.includes("未连接")) {
    where = "通信连接";
    preserved = "本地草稿已保留在工作台";
    notDone = "外部执行结果待核对（禁止自动重放）";
    nextAction = "请确认 Studio 连接正常并先回读实际状态后再决定是否继续";
  } else if (detailMsg && !data?.nextAction) {
    nextAction = `${detailMsg}（核对状态后可重试）`;
  }

  return { label, code: rawCode || "operation_failed", where, preserved, notDone, nextAction };
}

export interface ManualPartOverlay {
  added: StagePart[];
  overrides: Record<string, Partial<StagePart>>;
  removed: string[];
}

function emptyManualOverlay(): ManualPartOverlay {
  return { added: [], overrides: {}, removed: [] };
}

function isOverlayNonEmpty(ov: ManualPartOverlay): boolean {
  return ov.added.length > 0 || ov.removed.length > 0 || Object.keys(ov.overrides).length > 0;
}

function mergePartsWithOverlay(baseParts: StagePart[], overlay: ManualPartOverlay): StagePart[] {
  const removedSet = new Set(overlay.removed);
  const merged: StagePart[] = [];
  const usedNames = new Set<string>();
  for (const bp of baseParts) {
    if (removedSet.has(bp.name)) continue;
    const patch = overlay.overrides[bp.name];
    const next: StagePart = patch ? { ...bp, ...patch } : bp;
    merged.push(next);
    usedNames.add(next.name);
  }
  for (const ap of overlay.added) {
    let candidate = ap.name;
    let idx = 1;
    while (usedNames.has(candidate)) {
      candidate = `${ap.name}_${idx}`;
      idx += 1;
    }
    const clone: StagePart = candidate === ap.name ? ap : { ...ap, name: candidate };
    merged.push(clone);
    usedNames.add(clone.name);
  }
  return merged;
}

function diffPartsToOverlay(baseParts: StagePart[], nextParts: StagePart[]): ManualPartOverlay {
  const baseByName = new Map(baseParts.map((p) => [p.name, p]));
  const nextNames = new Set(nextParts.map((p) => p.name));
  const removed = baseParts.filter((p) => !nextNames.has(p.name)).map((p) => p.name);
  const added: StagePart[] = [];
  const overrides: Record<string, Partial<StagePart>> = {};

  for (const np of nextParts) {
    const bp = baseByName.get(np.name);
    if (!bp) {
      added.push(np);
      continue;
    }
    const patch: Partial<StagePart> = {};
    let changed = false;
    if ((np.shape || "block") !== (bp.shape || "block")) { patch.shape = np.shape; changed = true; }
    if (JSON.stringify(np.pos) !== JSON.stringify(bp.pos)) { patch.pos = np.pos; changed = true; }
    if (JSON.stringify(np.rot || [0, 0, 0]) !== JSON.stringify(bp.rot || [0, 0, 0])) { patch.rot = np.rot; changed = true; }
    if (JSON.stringify(np.size) !== JSON.stringify(bp.size)) { patch.size = np.size; changed = true; }
    if ((np.color || "") !== (bp.color || "")) { patch.color = np.color; changed = true; }
    if ((np.material || "") !== (bp.material || "")) { patch.material = np.material; changed = true; }
    if ((np.transparency ?? 0) !== (bp.transparency ?? 0)) { patch.transparency = np.transparency; changed = true; }
    if (changed) overrides[np.name] = patch;
  }

  return { added, overrides, removed };
}

function overlayStorageKey(projectId: string, draftId: string): string {
  return `gc_wb_manual_overlay:${projectId}:${draftId}`;
}

function persistOverlayToStorage(projectId: string, draftId: string, overlay: ManualPartOverlay): void {
  if (!projectId || !draftId || typeof window === "undefined" || !window.localStorage) return;
  try {
    const key = overlayStorageKey(projectId, draftId);
    if (isOverlayNonEmpty(overlay)) {
      window.localStorage.setItem(key, JSON.stringify({ v: 1, overlay, updatedAt: Date.now() }));
    } else {
      window.localStorage.removeItem(key);
    }
  } catch {
    // Ignore storage quota or restricted context errors
  }
}

function loadOverlayFromStorage(projectId: string, draftId: string): ManualPartOverlay | null {
  if (!projectId || !draftId || typeof window === "undefined" || !window.localStorage) return null;
  try {
    const raw = window.localStorage.getItem(overlayStorageKey(projectId, draftId));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const ov = parsed?.overlay;
    if (!ov || !Array.isArray(ov.added) || !Array.isArray(ov.removed) || typeof ov.overrides !== "object" || !ov.overrides) {
      return null;
    }
    return { added: ov.added, overrides: ov.overrides, removed: ov.removed };
  } catch {
    return null;
  }
}

function extractDraftToonFields(raw: any): Partial<ToonMaterialProfile> | null {
  if (!raw || typeof raw !== "object") return null;
  const out: Partial<ToonMaterialProfile> = {};
  if (raw.shading === "toon" || raw.shading === "pbr") out.shading = raw.shading;
  if (typeof raw.bands === "number" && Number.isFinite(raw.bands)) out.bands = raw.bands;
  if (typeof raw.shadowThreshold === "number" && Number.isFinite(raw.shadowThreshold)) out.shadowThreshold = raw.shadowThreshold;
  if (typeof raw.shadowSoftness === "number" && Number.isFinite(raw.shadowSoftness)) out.shadowSoftness = raw.shadowSoftness;
  if (typeof raw.shadowTint === "string" && raw.shadowTint.trim()) out.shadowTint = raw.shadowTint;
  if (typeof raw.rimColor === "string" && raw.rimColor.trim()) out.rimColor = raw.rimColor;
  if (typeof raw.rimStrength === "number" && Number.isFinite(raw.rimStrength)) out.rimStrength = raw.rimStrength;
  if (typeof raw.roughness === "number" && Number.isFinite(raw.roughness)) out.roughness = raw.roughness;
  if (typeof raw.metalness === "number" && Number.isFinite(raw.metalness)) out.metalness = raw.metalness;
  else if (typeof raw.metallic === "number" && Number.isFinite(raw.metallic)) out.metalness = raw.metallic;
  if (typeof raw.lightAzimuth === "number" && Number.isFinite(raw.lightAzimuth)) out.lightAzimuth = raw.lightAzimuth;
  if (typeof raw.lightElevation === "number" && Number.isFinite(raw.lightElevation)) out.lightElevation = raw.lightElevation;
  if (raw.outline && typeof raw.outline === "object") {
    const outline: ToonMaterialProfile["outline"] = {};
    if (typeof raw.outline.enabled === "boolean") outline.enabled = raw.outline.enabled;
    if (typeof raw.outline.width === "number" && Number.isFinite(raw.outline.width)) outline.width = raw.outline.width;
    if (typeof raw.outline.color === "string" && raw.outline.color.trim()) outline.color = raw.outline.color;
    if (Object.keys(outline).length > 0) out.outline = outline;
  }
  if (Array.isArray(raw.lightDirection) && raw.lightDirection.length === 3) {
    const [lx, ly, lz] = raw.lightDirection.map(Number);
    const len = Math.hypot(lx, ly, lz);
    if (Number.isFinite(len) && len > 1e-5) {
      if (out.lightAzimuth === undefined) out.lightAzimuth = Math.round((Math.atan2(lx, lz) * 180) / Math.PI);
      if (out.lightElevation === undefined) out.lightElevation = Math.round((Math.asin(Math.max(-1, Math.min(1, ly / len))) * 180) / Math.PI);
    }
  }
  return Object.keys(out).length > 0 ? out : null;
}

function mergeDraftToonProfiles(
  base?: Partial<ToonMaterialProfile> | null,
  slot?: Partial<ToonMaterialProfile> | null,
  override?: Partial<ToonMaterialProfile> | null
): ToonMaterialProfile | null {
  if (!base && !slot && !override) return null;
  const mergedOutline = {
    ...(base?.outline || {}),
    ...(slot?.outline || {}),
    ...(override?.outline || {}),
  };
  const merged: ToonMaterialProfile = {
    ...(base || {}),
    ...(slot || {}),
    ...(override || {}),
    ...(Object.keys(mergedOutline).length > 0 ? { outline: mergedOutline } : {}),
  };
  return Object.keys(merged).length > 0 ? merged : null;
}

export function resolveDraftRenderInput(
  draft: any,
  partsOverride?: StagePart[]
): {
  parts: StagePart[];
  toonProfile: ToonMaterialProfile | null;
  materials: Record<string, any> | null;
} {
  const rawMaterials =
    draft?.materials && typeof draft.materials === "object" && !Array.isArray(draft.materials)
      ? (draft.materials as Record<string, any>)
      : null;
  const topToon = extractDraftToonFields(draft?.toonProfile);
  const rawParts: StagePart[] = Array.isArray(partsOverride)
    ? partsOverride
    : Array.isArray(draft?.parts)
      ? draft.parts
      : [];
  const parts = rawParts.map((part: any) => {
    const slotKey = String(part?.materialId || part?.material || "").trim();
    const slotRaw = slotKey && rawMaterials ? rawMaterials[slotKey] : null;
    const slotToon = extractDraftToonFields(slotRaw);
    const partToon = extractDraftToonFields(part?.toonProfile);
    const resolvedToon = mergeDraftToonProfiles(topToon, slotToon, partToon);
    const nextRoughness =
      typeof part?.roughness === "number"
        ? part.roughness
        : typeof slotToon?.roughness === "number"
          ? slotToon.roughness
          : undefined;
    const nextMetalness =
      typeof part?.metalness === "number"
        ? part.metalness
        : typeof slotToon?.metalness === "number"
          ? slotToon.metalness
          : undefined;
    if (!resolvedToon && nextRoughness === undefined && nextMetalness === undefined) {
      return part as StagePart;
    }
    return {
      ...part,
      ...(resolvedToon ? { toonProfile: resolvedToon } : {}),
      ...(nextRoughness !== undefined ? { roughness: nextRoughness } : {}),
      ...(nextMetalness !== undefined ? { metalness: nextMetalness } : {}),
    } as StagePart;
  });
  return {
    parts,
    toonProfile: topToon,
    materials: rawMaterials,
  };
}

function computePartsDimensions(parts: StagePart[], scale: [number, number, number]): [number, number, number] {
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
  for (const p of parts) {
    const [x0, x1, y0, y1, z0, z1] = partBounds(p);
    minX = Math.min(minX, x0); maxX = Math.max(maxX, x1);
    minY = Math.min(minY, y0); maxY = Math.max(maxY, y1);
    minZ = Math.min(minZ, z0); maxZ = Math.max(maxZ, z1);
  }
  if (!Number.isFinite(minX)) {
    return [Math.max(0.1, scale[0]), Math.max(0.1, scale[1]), Math.max(0.1, scale[2])];
  }
  return [
    Math.max(0.1, Number(((maxX - minX) * scale[0]).toFixed(2))),
    Math.max(0.1, Number(((maxY - minY) * scale[1]).toFixed(2))),
    Math.max(0.1, Number(((maxZ - minZ) * scale[2]).toFixed(2))),
  ];
}

async function apiJson(url: string, init?: RequestInit): Promise<any> {
  const res = await fetch(url, {
    ...init,
    headers: getAuthHeaders({ "Content-Type": "application/json", ...((init?.headers as Record<string, string>) || {}) }),
  });
  const data = await res.json();
  if (!res.ok) throw Error(data.detail || data.error || "请求失败");
  return data;
}

export const CreatorWorkbenchPane: React.FC<{
  tab: WorkbenchTab;
  project: string;
  session?: string;
  pick: { path: string } | null;
  connected: boolean;
  live: boolean;
  splitLive?: boolean;
  onToggleSplitLive?: () => void;
  studioEnabled?: boolean;
  leaveGuardRef?: React.RefObject<(() => string) | null>;
  onLive: () => void;
  onTabChange: (tab: WorkbenchTab) => void;
  onSendCommand?: (text: string) => Promise<string>;
  agentRef: React.RefObject<StageAgent | null>;
  workbenchActionRef?: React.RefObject<((action: string, payload: Record<string, any>) => Promise<Record<string, any>>) | null>;
  agentJob?: { title: string; stage: string };
  modelChat?: boolean;
  modelProgress?: string;
  canvasOnly?: boolean;
  onReturnToEditor?: () => void;
  onToggleChat?: () => void;
  draftRequest?: TurnDeliverable | null;
  onDraftHandled?: (request: TurnDeliverable, result?: DraftOpenResult) => void;
  commandEvent?: { seq: number; action: string; payload: Record<string, any> } | null;
  onClose: () => void;
}> = ({ tab, project, session, pick, connected, live, splitLive, studioEnabled = true, leaveGuardRef, onToggleSplitLive, onLive, onTabChange, onSendCommand, commandEvent, modelChat, modelProgress, canvasOnly, onReturnToEditor, onToggleChat, draftRequest, onDraftHandled, onClose, agentRef, workbenchActionRef, agentJob }) => {
  const [statusMsg, setStatusMsg] = useState("");
  const [localStageCmd, setLocalStageCmd] = useState<{ seq: number; action: string; payload: Record<string, any> } | null>(null);
  const [lastJson, setLastJson] = useState("");
  const [manualPanels, setShowManualPanels] = useState(true);
  const showManualPanels = manualPanels && !canvasOnly;
  const [showCmdBar, setShowCmdBar] = useState(false);
  const [cmdInput, setCmdInput] = useState("");
  const [cmdSending, setCmdSending] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [activeFlowMode, setActiveFlowMode] = useState<string>(tab === "workbench" ? "standalone_prop_asset" : "direct_3d_map");

  const [assets, setAssets] = useState<any[]>([]);
  const [mapState, setMapState] = useState<any>(null);
  const [layout, setLayout] = useState({ maxItems: 24, minSpacing: 6, seed: 42, assetIds: [] as string[] });
  const [placements, setPlacements] = useState<any[]>([]);
  const [scatterPlanId, setScatterPlanId] = useState<string>("");
  const [scatterAssetVersions, setScatterAssetVersions] = useState<Record<string, string> | null>(null);
  const [generatedMapAsset, setGeneratedMapAsset] = useState<{ id: string; parts: any[] }>();
  const mapPayload = { ...layout,
    ...(generatedMapAsset && layout.assetIds.length === 1 && layout.assetIds[0] === generatedMapAsset.id
      ? { generatedParts: generatedMapAsset.parts } : {}), region: [-40, -40, 40, 40], density: 0.02, projectId: project };
  const mapView = useRef<SVGSVGElement>(null);
  const [entityDraft, setEntityDraft] = useState<DraftPreview>();
  const [undoDraft, setUndoDraft] = useState<{ revision: string; restore: () => void; jobId?: string }>();
  const renderedDraft = useRef<object | null>(null);
  const [playSessionId, setPlaySessionId] = useState("");
  const [walkSpeed, setWalkSpeed] = useState(16);
  const [jumpPower, setJumpPower] = useState(50);
  const [commitKeys, setCommitKeys] = useState<string[]>(["walkSpeed"]);
  const [inspectedId, setInspectedId] = useState("");
  const [targetIds, setTargetIds] = useState("");
  const selectedIds = Array.from(new Set(targetIds.split(/[,，\s]+/).filter(Boolean)));
  const [drafts, setDrafts] = useState<any[]>([]);
  const [replaceScope, setReplaceScope] = useState<"instance_only" | "selected_references">("instance_only");
  const [workbenchMounted, setWorkbenchMounted] = useState(tab === "workbench");
  useEffect(() => { if (tab === "workbench") setWorkbenchMounted(true); }, [tab]);
  const [lifecycleState, setLifecycleState] = useState<LifecycleStage>("generated");
  const [studioDirtyAfterWrite, setStudioDirtyAfterWrite] = useState(false);
  const [lastFailure, setLastFailure] = useState<ActionFailureInfo | null>(null);
  const actionInFlightRef = useRef<Set<string>>(new Set());
  const [busyKeys, setBusyKeys] = useState<string[]>([]);
  const [selectedVfxPresetId, setSelectedVfxPresetId] = useState<string>("");
  const [vfxSocketName, setVfxSocketName] = useState<string>("Socket_VFX");
  const [vfxAttachScope, setVfxAttachScope] = useState<"instance_only" | "draft_all">("instance_only");
  const [vfxBindings, setVfxBindings] = useState<Record<string, VfxBindingRecord>>({});
  const [lastWritebackInfo, setLastWritebackInfo] = useState<{ objectId: string; replacementId: string } | null>(null);
  const [modelLoad, setModelLoad] = useState(0);
  const [stageParts, setStageParts] = useState<StagePart[]>([]);
  const [stageSockets, setStageSockets] = useState<StageSocket[]>([]);
  type LoadedTargetInfo = { objectId: string; path: string; name: string; className: string; isSingleMesh: boolean; partCount: number; totalPartCount?: number; truncated?: boolean; hasDuplicateNames?: boolean; pivot?: number[]; baselineVersionId?: string; studioId?: string } | null;
  type ModelUndoSnapshot = {
    parts: StagePart[];
    sockets: StageSocket[];
    selected: string;
    title: string;
    loadedTarget: LoadedTargetInfo;
    editingCtx: EditingContext;
    targetIds: string;
    scaleXYZ: [number, number, number];
    tintHex: string;
    legacyDraftId: string;
    stageDirty?: boolean;
    manualOverlay?: ManualPartOverlay;
    parametricBaseParts?: StagePart[] | null;
    jobId?: string;
  };
  const [stageTitle, setStageTitle] = useState("空白画布");
  const [loadedTarget, setLoadedTarget] = useState<LoadedTargetInfo>(null);
  const [loadError, setLoadError] = useState("");
  const [targetReplacements, setTargetReplacements] = useState<Record<string, string>>({});
  const [selectedPartName, setSelectedPartName] = useState("");
  const [scaleXYZ, setScaleXYZ] = useState<[number, number, number]>([1, 1, 1]);
  const [tintHex, setTintHex] = useState("");
  const [vfxPresets, setVfxPresets] = useState<any[]>([]);
  const [vfxState, setVfxState] = useState<VfxStageState>({
    playing: true, speed: 1, backdrop: "night", showProp: false,
    layers: {
      core: { enabled: false, intensity: 1.0, color: "#ff9e2c" },
      sparks: { enabled: false, rate: 28, color: "#fde047" },
      smoke: { enabled: false, opacity: 0.45, color: "#94a3b8" },
      light: { enabled: false, range: 14, color: "#fbbf24" },
    },
  });
  useEffect(() => {
    setSelectedVfxPresetId("");
  }, [vfxState.layers, project]);
  useEffect(() => {
    setVfxTimelinePreview(null);
    setVfxBudgetAudit(null);
  }, [selectedVfxPresetId]);
  const [entityStage, setEntityStage] = useState<EntityStageState>({
    name: "标准角色试测体", walkSpeed: 16, jumpPower: 50, jumpHeight: 7.2,
    health: 100, maxHealth: 100, transparency: 0, lightRange: 0, autoRotate: true,
  });
  const [entityDirty, setEntityDirty] = useState(0);
  const [entityJumpTick, setEntityJumpTick] = useState(0);
  const rendered = useRef<StagePart[] | null>(null);
  const renderMetaRef = useRef<{
    mounted: boolean;
    width: number;
    height: number;
    nonEmpty: boolean;
    visible: boolean;
    occluded: boolean;
    renderedAtMs: number;
    materials?: Record<string, any> | null;
    toonProfile?: ToonMaterialProfile | null;
    materialKeys?: string[];
    shading?: "pbr" | "toon";
  } | null>(null);
  const [previous, setPrevious] = useState<{ before: StagePart[]; after: StagePart[]; selection: string; tint: string; jobId?: string } | null>(null);
  const [modelUndoStack, setModelUndoStack] = useState<ModelUndoSnapshot[]>([]);
  const [modelRedoStack, setModelRedoStack] = useState<ModelUndoSnapshot[]>([]);
  const [newPartShape, setNewPartShape] = useState<"block" | "ball" | "cylinder" | "cone" | "wedge">("block");
  const [loadingModel, setLoadingModel] = useState(false);
  const [readingDraft, setReadingDraft] = useState(false);
  const [mapCatalog, setMapCatalog] = useState<any>(null);
  const [assetCatalog, setAssetCatalog] = useState<any>(null);
  const [vfxCatalog, setVfxCatalog] = useState<any>(null);
  const [terrainOp, setTerrainOp] = useState<string>("raise");
  const [terrainMat, setTerrainMat] = useState<string>("Grass");
  const [spatialAudit, setSpatialAudit] = useState<any>(null);
  const [selectedModelSubcat, setSelectedModelSubcat] = useState<string>("props");
  const [assetAudit, setAssetAudit] = useState<any>(null);
  const [activeDraftToonProfile, setActiveDraftToonProfile] = useState<ToonMaterialProfile | null>(null);
  const [activeDraftMaterials, setActiveDraftMaterials] = useState<Record<string, any> | null>(null);
  const activeDraftToonProfileRef = useRef<ToonMaterialProfile | null>(null);
  const activeDraftMaterialsRef = useRef<Record<string, any> | null>(null);
  useEffect(() => { activeDraftToonProfileRef.current = activeDraftToonProfile; }, [activeDraftToonProfile]);
  useEffect(() => { activeDraftMaterialsRef.current = activeDraftMaterials; }, [activeDraftMaterials]);
  const [historicalPreview, setHistoricalPreview] = useState<{
    draftId: string;
    versionId: string;
    currentVersionId: string;
    versionNumber?: number;
    label?: string;
    savedAt?: string;
    name: string;
    category?: string;
    parts: StagePart[];
    scaleXYZ?: [number, number, number];
    tintHex?: string;
    vfxSockets?: StageSocket[];
    toonProfile?: ToonMaterialProfile | null;
    materials?: Record<string, any> | null;
    studioPlacementPreflight?: any;
  } | null>(null);
  const editingRevisionRef = useRef(0);
  const [editingCtx, setEditingCtx] = useState<EditingContext>({
    projectId: project,
    sessionId: session || "",
    editorId: tab,
    source: "demo",
    activeDraftId: null,
    draftVersionId: null,
    targetObjectId: null,
    revision: 0,
  });
  const stagePartsRef = useRef<StagePart[]>(stageParts);
  const stageSocketsRef = useRef<StageSocket[]>(stageSockets);
  const selectedPartNameRef = useRef<string>(selectedPartName);
  const stageTitleRef = useRef<string>(stageTitle);
  const loadedTargetRef = useRef<LoadedTargetInfo>(loadedTarget);
  const editingCtxRef = useRef<EditingContext>(editingCtx);
  const targetIdsRef = useRef<string>(targetIds);
  const scaleXYZRef = useRef<[number, number, number]>(scaleXYZ);
  const tintHexRef = useRef<string>(tintHex);
  const legacyDraftIdRef = useRef<string>("");
  const [stageDirty, setStageDirty] = useState(false);
  const stageDirtyRef = useRef(false);
  const manualOverlayRef = useRef<ManualPartOverlay>(emptyManualOverlay());
  const parametricBasePartsRef = useRef<StagePart[] | null>(null);
  const [persistingDraft, setPersistingDraft] = useState(false);
  // Switching chats remounts every editor, including any hidden model tab.
  React.useImperativeHandle(leaveGuardRef, () => () => {
    if (loadingModel || readingDraft || persistingDraft || actionInFlightRef.current.size)
      return "编辑器正在读写，请稍后再新建对话。";
    if (stageDirtyRef.current) return "建模编辑器里还有未保存的修改。请先保存，再新建对话。";
    if (entityDirty) return "角色配置还有未应用的修改。请先应用或重置，再新建对话。";
    return "";
  }, [loadingModel, readingDraft, persistingDraft, entityDirty]);
  const overlaySyncTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const modelUndoStackRef = useRef<ModelUndoSnapshot[]>(modelUndoStack);
  const modelRedoStackRef = useRef<ModelUndoSnapshot[]>(modelRedoStack);
  const previousRef = useRef(previous);

  useEffect(() => { stagePartsRef.current = stageParts; }, [stageParts]);
  useEffect(() => { stageSocketsRef.current = stageSockets; }, [stageSockets]);
  useEffect(() => { selectedPartNameRef.current = selectedPartName; }, [selectedPartName]);
  useEffect(() => { stageTitleRef.current = stageTitle; }, [stageTitle]);
  useEffect(() => { loadedTargetRef.current = loadedTarget; }, [loadedTarget]);
  useEffect(() => { editingCtxRef.current = editingCtx; }, [editingCtx]);
  useEffect(() => { targetIdsRef.current = targetIds; }, [targetIds]);
  useEffect(() => { scaleXYZRef.current = scaleXYZ; }, [scaleXYZ]);
  useEffect(() => { tintHexRef.current = tintHex; }, [tintHex]);
  useEffect(() => { modelUndoStackRef.current = modelUndoStack; }, [modelUndoStack]);
  useEffect(() => { modelRedoStackRef.current = modelRedoStack; }, [modelRedoStack]);
  useEffect(() => { previousRef.current = previous; }, [previous]);

  const setStagePartsSync = useCallback((next: StagePart[]) => {
    stagePartsRef.current = next;
    setStageParts(next);
  }, []);
  const setStageSocketsSync = useCallback((next: StageSocket[]) => {
    stageSocketsRef.current = next;
    setStageSockets(next);
  }, []);
  const setSelectedPartNameSync = useCallback((next: string | ((cur: string) => string)) => {
    const resolved = typeof next === "function" ? next(selectedPartNameRef.current) : next;
    selectedPartNameRef.current = resolved;
    setSelectedPartName(resolved);
  }, []);
  const setStageTitleSync = useCallback((next: string) => {
    stageTitleRef.current = next;
    setStageTitle(next);
  }, []);
  const setLoadedTargetSync = useCallback((next: LoadedTargetInfo | ((prev: LoadedTargetInfo) => LoadedTargetInfo)) => {
    const resolved = typeof next === "function" ? next(loadedTargetRef.current) : next;
    loadedTargetRef.current = resolved;
    setLoadedTarget(resolved);
  }, []);
  const setTargetIdsSync = useCallback((next: string) => {
    targetIdsRef.current = next;
    setTargetIds(next);
  }, []);
  const setScaleXYZSync = useCallback((next: [number, number, number]) => {
    scaleXYZRef.current = next;
    setScaleXYZ(next);
  }, []);
  const setTintHexSync = useCallback((next: string) => {
    tintHexRef.current = next;
    setTintHex(next);
  }, []);
  const setLegacyDraftIdSync = useCallback((next: string) => {
    legacyDraftIdRef.current = next;
    setLegacyDraftId(next);
  }, []);
  const setStageDirtySync = useCallback((next: boolean) => {
    stageDirtyRef.current = next;
    setStageDirty(next);
  }, []);
  const syncOverlayToServer = useCallback((draftId: string, overlay: ManualPartOverlay, immediate = false) => {
    const tid = String(draftId || "").trim();
    if (!tid) return;
    if (overlaySyncTimerRef.current) {
      clearTimeout(overlaySyncTimerRef.current);
      overlaySyncTimerRef.current = null;
    }
    const push = () => {
      overlaySyncTimerRef.current = null;
      const url = `/api/workbench/assets/${encodeURIComponent(tid)}/manual-overlay`;
      if (isOverlayNonEmpty(overlay)) {
        void apiJson(url, {
          method: "PUT",
          body: JSON.stringify({ overlay }),
        }).catch(() => {});
      } else {
        void apiJson(url, { method: "DELETE" }).catch(() => {});
      }
    };
    if (immediate) push();
    else overlaySyncTimerRef.current = setTimeout(push, 180);
  }, []);

  const fetchServerManualOverlay = useCallback(async (draftId: string): Promise<ManualPartOverlay | null> => {
    const tid = String(draftId || "").trim();
    if (!tid) return null;
    try {
      const res = await apiJson(`/api/workbench/assets/${encodeURIComponent(tid)}/manual-overlay`);
      const ov = res?.overlay;
      if (res?.ok && ov && Array.isArray(ov.added) && Array.isArray(ov.removed) && typeof ov.overrides === "object" && ov.overrides) {
        return { added: ov.added, overrides: ov.overrides, removed: ov.removed };
      }
    } catch {
      // Offline / 404 fallback handled by caller
    }
    return null;
  }, []);

  useEffect(() => () => {
    if (overlaySyncTimerRef.current) {
      clearTimeout(overlaySyncTimerRef.current);
      overlaySyncTimerRef.current = null;
    }
  }, []);

  const setManualOverlaySync = useCallback((next: ManualPartOverlay, persistDraftId?: string, opts?: { skipServer?: boolean; immediate?: boolean }) => {
    manualOverlayRef.current = next;
    const tid = persistDraftId !== undefined ? persistDraftId : (legacyDraftIdRef.current || (editingCtxRef.current.source === "draft" ? (editingCtxRef.current.activeDraftId || "") : ""));
    if (tid) {
      persistOverlayToStorage(projectRef.current, tid, next);
      if (!opts?.skipServer) syncOverlayToServer(tid, next, Boolean(opts?.immediate));
    }
  }, [syncOverlayToServer]);
  const clearParametricOverlay = useCallback(() => {
    parametricBasePartsRef.current = null;
    manualOverlayRef.current = emptyManualOverlay();
    if (overlaySyncTimerRef.current) {
      clearTimeout(overlaySyncTimerRef.current);
      overlaySyncTimerRef.current = null;
    }
  }, []);
  const setModelUndoStackSync = useCallback((next: ModelUndoSnapshot[] | ((prev: ModelUndoSnapshot[]) => ModelUndoSnapshot[])) => {
    const resolved = typeof next === "function" ? next(modelUndoStackRef.current) : next;
    modelUndoStackRef.current = resolved;
    setModelUndoStack(resolved);
  }, []);
  const setModelRedoStackSync = useCallback((next: ModelUndoSnapshot[] | ((prev: ModelUndoSnapshot[]) => ModelUndoSnapshot[])) => {
    const resolved = typeof next === "function" ? next(modelRedoStackRef.current) : next;
    modelRedoStackRef.current = resolved;
    setModelRedoStack(resolved);
  }, []);
  const setPreviousSync = useCallback((next: typeof previous | ((prev: typeof previous) => typeof previous)) => {
    const resolved = typeof next === "function" ? next(previousRef.current) : next;
    previousRef.current = resolved;
    setPrevious(resolved);
  }, []);
  const setEditingCtxSync = useCallback((next: EditingContext | ((prev: EditingContext) => EditingContext)) => {
    const resolved = typeof next === "function" ? next(editingCtxRef.current) : next;
    editingCtxRef.current = resolved;
    setEditingCtx(resolved);
  }, []);

  const bumpEditingContext = useCallback((patch: Partial<EditingContext>) => {
    const nextRev = ++editingRevisionRef.current;
    setEditingCtxSync((prev) => ({
      ...prev,
      projectId: project,
      sessionId: session || "",
      editorId: tab,
      ...patch,
      revision: nextRev,
    }));
    return nextRev;
  }, [project, session, tab, setEditingCtxSync]);
  const [legacyDraftId, setLegacyDraftId] = useState<string>("");
  useEffect(() => { legacyDraftIdRef.current = legacyDraftId; }, [legacyDraftId]);
  const [vfxEventType, setVfxEventType] = useState<string>("OnHit");
  const [vfxCueType, setVfxCueType] = useState<string>("emit");
  const [vfxBudgetAudit, setVfxBudgetAudit] = useState<any>(null);
  const [vfxTimelinePreview, setVfxTimelinePreview] = useState<any>(null);
  useEffect(() => {
    void Promise.all([
      apiJson("/api/map-editor/catalog").then((r) => { if (r?.ok) setMapCatalog(r); }).catch(() => {}),
      apiJson("/api/workbench/assets/catalog").then((r) => { if (r?.ok) setAssetCatalog(r); }).catch(() => {}),
      apiJson("/api/workbench/vfx/catalog").then((r) => { if (r?.ok) setVfxCatalog(r); }).catch(() => {}),
    ]);
  }, []);
  useEffect(() => {
    bumpEditingContext({ source: "demo", activeDraftId: null, draftVersionId: null, targetObjectId: null });
    setLoadedTargetSync(null);
    setTargetIdsSync("");
    setLegacyDraftIdSync("");
    setStageDirtySync(false);
    clearParametricOverlay();
    setLoadError("");
    setSelectedPartNameSync("");
    setPreviousSync(null);
    setModelUndoStackSync([]);
    setModelRedoStackSync([]);
    setTargetReplacements({});
    setM4DecisionNote("");
    setM4DecisionError("");
    setM4DecisionBusy("");
  }, [project, session]);
  const loadId = useRef(0);
  const revision = React.useMemo(() => crypto.randomUUID(), [tab, project, session, stageParts, selectedPartName, stageTitle, loadedTarget, stageSockets, scaleXYZ, tintHex, pick?.path, loadingModel, readingDraft, loadError, editingCtx.revision]);
  React.useLayoutEffect(() => {
    if (tab !== "workbench") return;
    const handle: StageAgent = async (action, payload) => {
      if (payload.editor && payload.editor !== tab) return { ok: false, error: "编辑器已切换。", loading: true };
      if (loadingModel || readingDraft) return { ok: false, error: "正在载入选中的模型，请稍后再试。", loading: true };
      if (loadError) return { ok: false, error: loadError };
      if (action === "agent.stage_snapshot") {
        const readyBy = performance.now() + 2500;
        while (rendered.current !== stageParts && agentRef.current === handle && performance.now() < readyBy) {
          await new Promise(resolve => setTimeout(resolve, 30));
        }
        if (agentRef.current !== handle) return { ok: false, error: "建模目标已切换，请重试。" };
        if (rendered.current !== stageParts) return { ok: false, error: "建模画面还在加载，请稍后重试。" };
        const parts = stageParts.map(part => tintHex && (!selectedPartName || selectedPartName === part.name) ? { ...part, color: tintHex } : part);
        const rMeta = renderMetaRef.current;
        return {
          ok: true, editor: tab, revision, renderRevision: revision, project, session, dirty: stageDirtyRef.current, title: stageTitle, parts, selectedPartName, scaleXYZ, sockets: stageSockets,
          draftId: editingCtx.activeDraftId, versionId: editingCtx.draftVersionId,
          objectId: loadedTarget?.objectId || "", path: loadedTarget?.path || "",
          targetObjectId: loadedTarget?.objectId || "", targetPath: loadedTarget?.path || "",
          className: loadedTarget?.className || "", isSingleMesh: Boolean(loadedTarget?.isSingleMesh),
          truncated: Boolean(loadedTarget?.truncated), hasDuplicateNames: Boolean(loadedTarget?.hasDuplicateNames),
          studioPlacementPreflight: activeDraftPreflight,
          editorActive: tab === "workbench",
          canvasMounted: Boolean(rMeta?.mounted),
          canvasWidth: Number(rMeta?.width || 0),
          canvasHeight: Number(rMeta?.height || 0),
          canvasNonEmpty: Boolean(rMeta?.nonEmpty),
          canvasVisible: Boolean(rMeta?.visible),
          canvasOccluded: Boolean(rMeta?.occluded),
          rendererRendered: rendered.current === stageParts,
          materials: activeDraftMaterialsRef.current,
          toonProfile: activeDraftToonProfileRef.current,
          renderedMaterials: rMeta?.materials ?? null,
          renderedToonProfile: rMeta?.toonProfile ?? null,
          renderedMaterialKeys: rMeta?.materialKeys ?? [],
          renderedShading: rMeta?.shading ?? null,
        };
      }
      if (action === "agent.restore_build") {
        const top = modelUndoStackRef.current.at(-1);
        if (!top?.jobId || top.jobId !== payload.jobId || payload.revision !== revision ||
            payload.draftId !== editingCtx.activeDraftId || stageDirtyRef.current) {
          return {ok:false,error:"目标或编辑记录已改变，保留当前画布。"};
        }
        flushSync(() => { undoModelEdit(); });
        return await agentRef.current?.("agent.stage_snapshot",{editor:"workbench"}) || {ok:false};
      }
      if (action === "agent.bind_draft") {
        const prev = previousRef.current;
        if (payload.revision !== revision || !prev || !payload.jobId || prev.jobId !== payload.jobId ||
            prev.after !== stageParts || !payload.draftId || !payload.versionId) {
          return { ok: false, error: "画布已修改，生成结果已单独保存。" };
        }
        flushSync(() => {
          bumpEditingContext({ source: "draft", activeDraftId: payload.draftId, draftVersionId: payload.versionId, targetObjectId: null });
          setStageDirtySync(false);
          setLifecycleState("saved");
          setStatusMsg("已保存当前模型 · 可选中部件继续对话修改");
        });
        void refreshAll();
        return { ok: true };
      }
      const parts: StagePart[] = payload.parts;
      const reqOid = typeof payload.targetObjectId === "string" ? payload.targetObjectId : "";
      const reqPath = typeof payload.targetPath === "string" ? payload.targetPath : "";
      if ((reqOid && reqOid !== (loadedTarget?.objectId || "")) || (reqPath && reqPath !== (loadedTarget?.path || ""))) {
        return { ok: false, error: "建模目标已切换，未覆盖当前模型。" };
      }
      if (action !== "agent.stage_apply" || payload.revision !== revision || !Array.isArray(parts) || !parts.length || parts.length > 256) {
        return { ok: false, error: "当前模型或选区已变化，未覆盖你的修改。" };
      }
      const applyJobId = typeof payload.jobId === "string" && payload.jobId ? payload.jobId : undefined;
      const preAgentSnap: ModelUndoSnapshot = {
        parts: stageParts,
        sockets: stageSockets,
        selected: selectedPartName,
        title: stageTitle,
        loadedTarget,
        editingCtx,
        targetIds,
        scaleXYZ,
        tintHex,
        legacyDraftId,
        stageDirty: stageDirtyRef.current,
        manualOverlay: manualOverlayRef.current,
        parametricBaseParts: parametricBasePartsRef.current,
        jobId: applyJobId,
      };
      const nextOverlay = parametricBasePartsRef.current
        ? diffPartsToOverlay(parametricBasePartsRef.current, parts)
        : manualOverlayRef.current;
      const hasIncomingMaterials = Object.prototype.hasOwnProperty.call(payload, "materials");
      const hasIncomingToon = Object.prototype.hasOwnProperty.call(payload, "toonProfile");
      const nextMaterials = hasIncomingMaterials
        ? (payload.materials && typeof payload.materials === "object" && !Array.isArray(payload.materials) ? payload.materials : null)
        : (payload.beginBuild ? null : activeDraftMaterialsRef.current);
      const nextToon = hasIncomingToon
        ? (payload.toonProfile && typeof payload.toonProfile === "object" ? payload.toonProfile : null)
        : (payload.beginBuild ? null : activeDraftToonProfileRef.current);
      const resolvedIncoming = resolveDraftRenderInput(
        { materials: nextMaterials, toonProfile: nextToon },
        parts
      );
      flushSync(() => {
        setPreviousSync((prev) =>
          applyJobId && prev?.jobId === applyJobId
            ? { ...prev, after: resolvedIncoming.parts }
            : { before: stageParts, after: resolvedIncoming.parts, selection: selectedPartName, tint: tintHex, jobId: applyJobId }
        );
        setModelUndoStackSync((stack) => {
          const top = stack[stack.length - 1];
          if (applyJobId && top?.jobId === applyJobId) return stack;
          return [...stack.slice(-29), preAgentSnap];
        });
        setModelRedoStackSync([]);
        if (payload.beginBuild) {
          clearParametricOverlay();
          bumpEditingContext({ source: "demo", activeDraftId: null, draftVersionId: null, targetObjectId: null });
          setLegacyDraftIdSync("");
          setLoadedTargetSync(null);
          setTargetIdsSync("");
          if (!payload.editing) {
            setStageSocketsSync([]);
            setSelectedPartNameSync("");
            setScaleXYZSync([1, 1, 1]);
          }
        }
        if (payload.buildTitle) {
          setStageTitleSync(payload.buildTitle);
          setLifecycleState("generated");
          if (!payload.editing && !payload.keepCamera) setModelLoad(n => n + 1);
        }
        activeDraftMaterialsRef.current = resolvedIncoming.materials;
        activeDraftToonProfileRef.current = resolvedIncoming.toonProfile;
        setActiveDraftMaterials(resolvedIncoming.materials);
        setActiveDraftToonProfile(resolvedIncoming.toonProfile);
        setStagePartsSync(resolvedIncoming.parts);
        setStageDirtySync(true);
        if (parametricBasePartsRef.current) setManualOverlaySync(nextOverlay);
        setTintHexSync("");
        if (!resolvedIncoming.parts.some(part => part.name === selectedPartName)) setSelectedPartNameSync("");
        setStatusMsg("正在核对后台 Agent 的建模预览…");
      });
      const deadline = performance.now() + 3000;
      const expectedParts = stagePartsRef.current;
      while (rendered.current !== expectedParts && agentRef.current && performance.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 30));
      }
      const actual = await agentRef.current?.("agent.stage_snapshot", {});
      if (rendered.current !== expectedParts || !actual?.ok) return { ok: false, error: "画面已切换或渲染未确认，请检查预览。" };
      setStatusMsg(payload.buildTitle ? payload.label + " · " + expectedParts.length + " 个部件 · 尚未保存" : "后台 Agent 已更新建模预览 · 未写入实机");
      return actual;
    };
    agentRef.current = handle;
    return () => { agentRef.current = null; };
  }, [agentRef, revision]);
  const draftRevision = React.useMemo(() => crypto.randomUUID(), [
    tab, project, session, pick?.path, tab === "vfx" && vfxState, tab === "entity" && entityDraft,
    tab === "map" && layout, tab === "map" && placements, tab === "map" && assets,
  ]);
  React.useLayoutEffect(() => {
    if (!["entity", "map", "vfx"].includes(tab)) return;
    const handle: StageAgent = async (action, payload) => {
      if (payload.editor && payload.editor !== tab) return { ok: false, error: "编辑器已切换。", loading: true };
      const base = { ok: true, editor: tab, project, session, revision: draftRevision };
      if (action === "agent.stage_snapshot") {
        const deadline = performance.now() + 2000;
        if (tab === "map") {

          if (placements.length && mapView.current?.childElementCount !== placements.length) {
            return { ok: false, error: "地图落点未显示。" };
          }
          return { ...base, title: "地图布局", values: layout, placements,
            assets: Object.fromEntries(assets.filter(item => item.license !== "builtin" && item.source !== "builtin_primitive").map(item => [item.assetId || item.id, item.name || item.id])) };
        }
        const expected = tab === "vfx" ? vfxState : entityStage;
        while (agentRef.current === handle && renderedDraft.current !== expected && performance.now() < deadline) {
          await new Promise(resolve => setTimeout(resolve, 25));
        }
        if (agentRef.current !== handle || renderedDraft.current !== expected) {
          return { ok: false, error: "目标变化或尚未完成渲染。" };
        }
        if (tab === "vfx") {
          const values = Object.fromEntries(Object.entries(vfxState.layers).flatMap(([layer, props]) =>
            Object.entries(props).map(([key, value]) => [layer + "." + key, value])));
          return { ...base, title: "分层特效", values };
        }
        if (!entityDraft || entityDraft.blocked) return { ok: false, error: "请检查角色选择和草稿数值。" };
        const fields = Object.fromEntries(Object.entries(entityDraft.fields).filter(([, field]) =>
          typeof field.value === "number" || typeof field.value === "boolean"));
        const values = Object.fromEntries(Object.keys(fields).map(key => [key, entityDraft.values[key]]));
        return { ...base, title: entityDraft.name, path: entityDraft.path, fields, values };
      }
      if (action !== "agent.stage_apply" || payload.editor !== tab || payload.revision !== draftRevision || !payload.values) {
        return { ok: false, error: "目标或草稿已变化，未覆盖修改。" };
      }
      let restore: () => void;
      if (tab === "map") {
        if (!Array.isArray(payload.placements) || (!payload.placements.length && !payload.restoreEmpty) || payload.placements.length > 120) {
          return { ok: false, error: "缺少有效的地图落点。" };
        }
        if (payload.refineId) {
          const original = placements.find(p => p.objectId === payload.refineId);
          const changed = payload.placements.find((p: any) => p.objectId === payload.refineId);
          if (!original?.parts?.length || !changed?.parts?.length || original.locked ||
              stageDirtyRef.current || loadingModel || readingDraft || pick?.path || !onTabChange) {
            return { ok: false, error: "请先保存当前建模草稿并取消其他目标的选择。" };
          }
          const saved = captureModelSnapshot();
          const stack = modelUndoStackRef.current, redo = modelRedoStackRef.current;
          const prior = previousRef.current;
          flushSync(() => {
            setLoadedTargetSync(null);
            bumpEditingContext({ source: "demo", targetObjectId: null, activeDraftId: null, draftVersionId: null });
            setScaleXYZSync([1,1,1]); setTintHexSync(""); setSelectedPartNameSync("");
            setStageTitleSync(original.name); setStageSocketsSync([]);
            setStagePartsSync(original.parts); setModelLoad(v=>v+1);
            onTabChange("workbench");
          });
          const inspect = async (editor: string) => agentRef.current?.("agent.stage_snapshot",{editor});
          const start = await inspect("workbench");
          if (!start?.ok || start.project !== project || start.session !== session ||
              stagePartsRef.current !== original.parts || stageDirtyRef.current) {
            return {ok:false,error:"建模目标已改变，未回填地图。"};
          }
          const preview = await agentRef.current?.("agent.stage_apply", {
            editor:"workbench",revision:start.revision,parts:changed.parts,jobId:payload.jobId
          });
          if (!preview?.ok) return {ok:false,error:"建模画面确认失败，未回填地图。"};
          await new Promise(resolve=>setTimeout(resolve,450));
          const latest = await inspect("workbench");
          if (!latest?.ok || latest.revision !== preview.revision || stagePartsRef.current !== changed.parts) {
            return {ok:false,error:"建模编辑期间目标发生变化，已保留现场。"};
          }
          flushSync(() => {
            restoreModelSnapshot(saved); setPreviousSync(prior);
            setModelUndoStackSync(stack); setModelRedoStackSync(redo);
            onTabChange("map");
          });
          const current = await inspect("map");
          if (!current?.ok || current.project !== project || current.session !== session ||
              current.placements !== placements || current.values !== layout) {
            return {ok:false,error:"地图已变化，未覆盖落点。"};
          }
          const result = await agentRef.current?.("agent.stage_apply",{
            ...payload,refineId:undefined,revision:current.revision
          });
          return {...result,refined:payload.refineId};
        }
        const first = payload.placements.find((p:any)=>payload.values.assetIds.includes(p.assetId));
        const generated = first?.assetId?.startsWith("generated_") && Array.isArray(first.parts)
          ? { id: first.assetId as string, parts: first.parts } : undefined;
        restore = () => {
          setLayout(layout); setPlacements(placements); setGeneratedMapAsset(generatedMapAsset);
          setScatterPlanId(""); setScatterAssetVersions(null);
        };
        flushSync(() => {
          setLayout(payload.values); setPlacements(payload.placements); setGeneratedMapAsset(generated);
          setScatterPlanId(""); setScatterAssetVersions(null);
        });
      } else if (tab === "vfx") {
        const layers = structuredClone(vfxState.layers);
        for (const [layer, fields] of Object.entries(layers)) {
          for (const key of Object.keys(fields)) {
            const value = payload.values[layer + "." + key];
            if (typeof value !== typeof Reflect.get(fields, key)) return { ok: false, error: "特效参数不匹配。" };
            Reflect.set(fields, key, value);
          }
        }
        restore = () => setVfxState(vfxState);
        flushSync(() => setVfxState({ ...vfxState, layers }));
      } else {
        if (!entityDraft || entityDraft.blocked) return { ok: false, error: "角色未就绪。" };
        restore = () => entityDraft.edit(entityDraft.values);
        flushSync(() => entityDraft.edit(payload.values));
      }
      const actual = await agentRef.current?.("agent.stage_snapshot", { editor: tab });
      if (!actual?.ok || actual.revision === draftRevision) return { ok: false, error: "未确认画面更新，请检查草稿。" };
      const applyJobId = typeof payload.jobId === "string" && payload.jobId ? payload.jobId : undefined;
      setUndoDraft((prev) =>
        applyJobId && prev?.jobId === applyJobId
          ? { revision: actual.revision, restore: prev.restore, jobId: applyJobId }
          : { revision: actual.revision, restore, jobId: applyJobId }
      );
      setStatusMsg("后台 Agent 已更新" + actual.title + "预览 · 未写入实机");
      return actual;
    };
    agentRef.current = handle;
    return () => { agentRef.current = null; };
  }, [agentRef, draftRevision]);

  const lastAutoPulledRef = React.useRef<string>("");
  const [engineCaps, setEngineCaps] = useState<any>(null);
  const [targetEngine, setTargetEngine] = useState<"godot" | "roblox">("godot");
  const [engineObjectId, setEngineObjectId] = useState("");
  const [mustPreserve, setMustPreserve] = useState("雨夜暖光节奏, 三盏营地路灯");
  const [proposal, setProposal] = useState("把场景改成正午晴天强光");
  const [touches, setTouches] = useState("雨夜暖光节奏");
  const [savedCard, setSavedCard] = useState<any>(null);
  const [cardReady, setCardReady] = useState(false);
  const cardUrl = `/api/m4/creative-card/${encodeURIComponent(project)}`;
  const commandSession = JSON.stringify([project, session || ""]);
  const [m4Compare, setM4Compare] = useState<any>(null);
  const [m4Runs, setM4Runs] = useState<any[]>([]);
  const [m4EvalResult, setM4EvalResult] = useState<any>(null);
  const [m4DecisionNote, setM4DecisionNote] = useState("");
  const [m4DecisionError, setM4DecisionError] = useState("");
  const [m4DecisionBusy, setM4DecisionBusy] = useState("");
  const projectRef = useRef(project);
  projectRef.current = project;
  useEffect(() => {
    if (tab !== "m4" || !project || cardReady) return;
    let cur = true;
    apiJson(cardUrl).then((d) => {
      if (!cur || !d?.ok) return;
      setSavedCard(d.card);
      if (d.card) setMustPreserve(d.card.mustPreserve.join("，"));
      setCardReady(true);
    }).catch(() => { if (cur) setStatusMsg("读取当前项目创意卡失败"); });
    return () => { cur = false; };
  }, [tab, project, cardReady, cardUrl]);

  const actionSeq = useRef(0);
  useEffect(() => { actionSeq.current++; setStatusMsg(""); setLastJson(""); setMoreOpen(false); }, [tab]);

  const runAction = useCallback(async (label: string, fn: () => Promise<any>) => {
    const req = ++actionSeq.current;
    setLastFailure(null);
    setStatusMsg(`执行中: ${label}...`);
    try {
      const data = await fn();
      if (req !== actionSeq.current) return null;
      setLastJson(JSON.stringify(data, null, 2));
      if (data?.ok && (data?.batchId || data?.studioId || data?.replacementId || data?.opId || data?.terrainOp)) {
        const st = await apiJson("/api/map-editor/state").catch(() => null);
        if (req === actionSeq.current && st?.ok) setMapState(st.state ?? st);
      }
      if (data?.ok !== true) {
        const info = buildActionFailureInfo(label, data);
        setLastFailure(info);
        setStatusMsg(`${label} 未完成 · ${info.where}：${info.code}`);
        return null;
      }
      const isPreview = typeof data.estimatedCount === "number" || label.includes("预览") || label.includes("采样") || label.includes("审计");
      const isDraftSave = label.includes("草稿") || label.includes("快照");
      const isStudioWrite = Boolean(
        data?.batchId ||
        data?.replacementId ||
        data?.attachedObjectId ||
        (Array.isArray(data?.updatedObjectIds) && data.updatedObjectIds.length > 0) ||
        (Array.isArray(data?.syncedMapObjectIds) && data.syncedMapObjectIds.length > 0) ||
        (Array.isArray(data?.placedObjectIds) && data.placedObjectIds.length > 0) ||
        (Array.isArray(data?.objectIds) && data.objectIds.length > 0) ||
        label.includes("写回") ||
        label.includes("投放") ||
        label.includes("撒播") ||
        label.includes("挂载") ||
        label.includes("提交撒点")
      ) && !isPreview && !isDraftSave;
      if (isDraftSave) {
        setLifecycleState("saved");
      } else if (isPreview) {
        setLifecycleState("previewed");
      } else if (isStudioWrite) {
        setLifecycleState(data?.readbackVerified === true || data?.verified === true ? "verified" : "applied");
        setStudioDirtyAfterWrite(true);
        setStudioSavedConfirmed(false);
      }
      setStatusMsg(
        data.status === "partially_undone"
          ? `已移除 ${data.removedIds.length} 件，保留 ${data.preservedConflicts.length} 件改动`
          : typeof data.estimatedCount === "number"
            ? `已预览：预计可放置 ${data.estimatedCount} 件，尚未写入实机`
            : isDraftSave
              ? `${label} 完成 · 仅保存本地草稿版本（未写入 Studio）`
              : isStudioWrite
                ? `${label} ${data?.readbackVerified ? "已验证" : "已应用"} · Studio 工程尚未保存（需在 Studio 按 Ctrl+S）`
                : `${label} 完成`
      );
      return data;
    } catch (e: any) {
      if (req === actionSeq.current) {
        const info = buildActionFailureInfo(label, null, e);
        setLastFailure(info);
        setStatusMsg(`${label} 异常 · ${info.where}：${info.code}`);
      }
      return null;
    }
  }, []);

  const isActionBusy = useCallback((key: string) => busyKeys.includes(key), [busyKeys]);

  const runLockedAction = useCallback(async <T,>(key: string, fn: () => Promise<T>): Promise<T | null> => {
    if (actionInFlightRef.current.has(key)) {
      return null;
    }
    actionInFlightRef.current.add(key);
    setBusyKeys((prev) => (prev.includes(key) ? prev : [...prev, key]));
    try {
      return await fn();
    } finally {
      actionInFlightRef.current.delete(key);
      setBusyKeys((prev) => prev.filter((k) => k !== key));
    }
  }, []);

  const extractMapObjectToWorkbench = useCallback(async (objectId: string) => {
    const oid = objectId.trim();
    if (!oid) return;
    await runLockedAction("extract-map-object", async () => {
      const res = await runAction("从地图实例提取精修", () =>
        apiJson("/api/workbench/flow/extract-from-map", {
          method: "POST",
          body: JSON.stringify({ objectId: oid, projectId: project }),
        })
      );
      if (res?.ok && res.draft?.draftId) {
        const nextDraftId = String(res.draft.draftId);
        const nextVerId = res.draft.versionId ? String(res.draft.versionId) : null;
        if (Array.isArray(res.draft.parts) && res.draft.parts.length) {
          setStagePartsSync(res.draft.parts);
          parametricBasePartsRef.current = res.draft.parts;
          setManualOverlaySync(emptyManualOverlay(), nextDraftId);
        }
        if (Array.isArray(res.draft.vfxSockets)) setStageSocketsSync(res.draft.vfxSockets);
        setStageTitleSync(String(res.draft.name || oid));
        setTargetIdsSync(oid);
        setReplaceScope("instance_only");
        setStageDirtySync(false);
        bumpEditingContext({ source: "draft", activeDraftId: nextDraftId, draftVersionId: nextVerId, targetObjectId: oid });
        onTabChange("workbench");
      }
    });
  }, [runLockedAction, runAction, project, bumpEditingContext, onTabChange, setStagePartsSync, setManualOverlaySync, setStageSocketsSync, setStageTitleSync, setTargetIdsSync, setStageDirtySync]);
  const pullStudioSnapshot = useCallback(async (path?: string, objectId?: string, useSelection = false): Promise<{ ok: boolean; error?: string; objectId?: string; partCount?: number }> => {
    const request = ++loadId.current;
    const reqRev = bumpEditingContext({ source: "studio", activeDraftId: null, draftVersionId: null, targetObjectId: null });
    setLoadingModel(true);
    setLoadError("");
    setLoadedTargetSync(null);
    setTargetIdsSync("");
    setLegacyDraftIdSync("");
    setSelectedPartNameSync("");
    const body = useSelection
      ? { path: "", objectId: "", useSelection: true, assignId: true }
      : { path: path || pick?.path || "", objectId: objectId || inspectedId || "", useSelection: false, assignId: true };
    let res: any = null;
    let rawError = "";
    try {
      res = await runAction("拉取 Studio 3D 几何快照", async () => {
        try {
          const data = await apiJson("/api/workbench/studio-mesh-snapshot", {
            method: "POST",
            body: JSON.stringify(body),
          });
          if (data?.ok !== true) rawError = String(data?.error || data?.message || "target_load_failed");
          return data;
        } catch (err: any) {
          rawError = err?.message || String(err);
          throw err;
        }
      });
    } finally {
      if (request === loadId.current) setLoadingModel(false);
    }
    if (request !== loadId.current || reqRev !== editingRevisionRef.current) {
      return { ok: false, error: "load_superseded" };
    }
    if (res?.ok && Array.isArray(res.parts) && res.parts.length) {
      const nextOid = String(res.objectId || "");
      setStagePartsSync(res.parts);
      setStageSocketsSync(Array.isArray(res.sockets) ? res.sockets : []);
      setScaleXYZSync([1, 1, 1]); setTintHexSync(""); setPreviousSync(null); setModelUndoStackSync([]); setModelRedoStackSync([]);
      setStageDirtySync(false);
      clearParametricOverlay();
      setStageTitleSync(String(res.name || "Studio 模型"));
      setLoadedTargetSync({
        objectId: nextOid,
        path: String(res.path || ""),
        name: String(res.name || ""),
        className: String(res.className || ""),
        isSingleMesh: Boolean(res.isSingleMesh),
        partCount: Number(res.partCount || res.parts.length),
        totalPartCount: Number(res.totalPartCount || res.partCount || res.parts.length),
        truncated: Boolean(res.truncated),
        hasDuplicateNames: Boolean(res.hasDuplicateNames),
        pivot: Array.isArray(res.pivot) ? res.pivot : undefined,
        baselineVersionId: res.baselineVersionId ? String(res.baselineVersionId) : undefined,
        studioId: res.studioId ? String(res.studioId) : undefined,
      });
      setSelectedPartNameSync("");
      setLoadError("");
      if (nextOid) setTargetIdsSync(nextOid);
      setEditingCtxSync((prev) => ({
        ...prev,
        source: "studio",
        activeDraftId: null,
        draftVersionId: null,
        targetObjectId: nextOid || null,
      }));
      return { ok: true, objectId: nextOid, partCount: res.parts.length };
    } else {
      const errMsg = String(res?.error || rawError || "target_load_failed");
      setLoadedTargetSync(null);
      setTargetIdsSync("");
      setEditingCtxSync((prev) => ({ ...prev, source: "demo", targetObjectId: null }));
      setLoadError(String(res?.error || rawError || "目标模型载入失败，已清空旧目标以防误写回。"));
      return { ok: false, error: errMsg };
    }
  }, [pick?.path, inspectedId, runAction, bumpEditingContext, setLoadedTargetSync, setTargetIdsSync, setLegacyDraftIdSync, setSelectedPartNameSync, setStagePartsSync, setStageSocketsSync, setScaleXYZSync, setTintHexSync, setPreviousSync, setModelUndoStackSync, setModelRedoStackSync, setStageTitleSync, setEditingCtxSync]);

  useEffect(() => {
    if (!connected || !pick?.path || (tab !== "workbench" && tab !== "vfx")) return;
    const key = `${tab}:${pick.path}`;
    if (lastAutoPulledRef.current === key) return;
    lastAutoPulledRef.current = key;
    void pullStudioSnapshot(pick.path);
  }, [tab, pick?.path, connected, pullStudioSnapshot]);

  // Resolve the exact draft from the shared workbench, never the last list entry.
  useEffect(() => {
    if (!draftRequest?.draftId || tab !== "workbench" ||
        (draftRequest.sessionId && draftRequest.sessionId !== session)) return;
    const request = draftRequest;
    const draftId = draftRequest.draftId;
    const requestedVersionId = draftRequest.draftVersionId ? String(draftRequest.draftVersionId).trim() : "";
    const isExplicitHistoryOfActiveDraft =
      Boolean(requestedVersionId) &&
      draftId === editingCtxRef.current.activeDraftId &&
      Boolean(editingCtxRef.current.draftVersionId) &&
      requestedVersionId !== editingCtxRef.current.draftVersionId;
    const rev = editingRevisionRef.current;
    const before = stagePartsRef.current;
    const blocked = () => stageDirtyRef.current || actionInFlightRef.current.size > 0 ||
      editingRevisionRef.current !== rev || stagePartsRef.current !== before;
    const keep = "已保留当前编辑。请先保存修改或等待操作结束，再从聊天卡片打开新草稿。";
    if (!isExplicitHistoryOfActiveDraft && (blocked() || loadingModel || persistingDraft)) {
      setStatusMsg(keep);
      onDraftHandled?.(request, { ok: false, draftId, errorCode: "blocked_busy_or_dirty", error: keep });
      return;
    }
    let cancelled = false;
    let handledResult: DraftOpenResult = { ok: false, draftId, errorCode: "cancelled", error: "草稿打开已取消" };
    setReadingDraft(true);
    setStatusMsg("正在读取建模草稿…");
    void apiJson(`/api/workbench/assets/${encodeURIComponent(draftId)}/draft`).then(async ({ draft: d }) => {
      if (cancelled) return;
      if (!d || d.draftId !== draftId || !Array.isArray(d.parts) || !d.parts.length)
        throw Error("草稿内容缺失，已保留当前模型。");
      if (request.projectId && d.projectId && d.projectId !== request.projectId)
        throw Error("草稿不属于当前工程，已保留当前模型。");
      if (requestedVersionId && d.versionId !== requestedVersionId) {
        const hist = await apiJson(
          `/api/workbench/assets/${encodeURIComponent(draftId)}/versions/${encodeURIComponent(requestedVersionId)}`
        );
        if (cancelled) return;
        const histParts: StagePart[] = Array.isArray(hist?.parts)
          ? hist.parts
          : Array.isArray(hist?.version?.state?.parts)
            ? hist.version.state.parts
            : [];
        if (!hist?.ok || !histParts.length) {
          throw Error("草稿已有新版本且未找到指定历史版本，已保留当前模型。");
        }
        const histState = (hist.version && typeof hist.version.state === "object" && hist.version.state) || {};
        const resolvedName = String(hist.name || histState.name || d.name || draftId);
        const resolvedVersionId = String(hist.versionId || requestedVersionId);
        const histRender = resolveDraftRenderInput(
          {
            ...d,
            ...histState,
            toonProfile: hist.toonProfile ?? histState.toonProfile ?? d.toonProfile,
            materials: hist.materials ?? histState.materials ?? d.materials,
          },
          histParts
        );
        setHistoricalPreview({
          draftId,
          versionId: resolvedVersionId,
          currentVersionId: String(hist.currentVersionId || d.versionId || ""),
          versionNumber: typeof hist.versionNumber === "number" ? hist.versionNumber : undefined,
          label: typeof hist.label === "string" ? hist.label : undefined,
          savedAt: typeof hist.savedAt === "string" ? hist.savedAt : undefined,
          name: resolvedName,
          category: String(histState.category || d.category || "props"),
          parts: histRender.parts,
          scaleXYZ: Array.isArray(histState.scaleXYZ) && histState.scaleXYZ.length === 3 ? histState.scaleXYZ : (d.scaleXYZ || [1, 1, 1]),
          tintHex: String(histState.tintHex || ""),
          vfxSockets: Array.isArray(histState.vfxSockets) ? histState.vfxSockets : [],
          toonProfile: histRender.toonProfile,
          materials: histRender.materials,
          studioPlacementPreflight: hist.studioPlacementPreflight,
        });
        handledResult = {
          ok: true,
          draftId,
          versionId: resolvedVersionId,
          name: resolvedName,
          partCount: histParts.length,
        };
        setStatusMsg(`已打开历史版本 ${resolvedVersionId}（只读预览），当前最新 ${d.versionId} 未被覆盖。`);
        return;
      }
      if (blocked() || loadingModel || persistingDraft) {
        handledResult = { ok: false, draftId, errorCode: "blocked_busy_or_dirty", error: keep };
        setStatusMsg(keep);
        return;
      }
      setHistoricalPreview(null);
      const tree = d.proceduralType === "tree";
      const legacy = tree || Boolean(d.propPresetId);
      const base = d.baseParts || d.parts;
      let overlay = d.manualOverlay || emptyManualOverlay();
      if (legacy && !isOverlayNonEmpty(overlay)) {
        const remote = await fetchServerManualOverlay(draftId);
        if (cancelled) return;
        if (blocked()) {
          handledResult = { ok: false, draftId, errorCode: "blocked_busy_or_dirty", error: keep };
          setStatusMsg(keep);
          return;
        }
        overlay = remote && isOverlayNonEmpty(remote) ? remote : loadOverlayFromStorage(project, draftId) || overlay;
      }
      const mergedParts: StagePart[] = legacy && isOverlayNonEmpty(overlay) ? mergePartsWithOverlay(base, overlay) : d.parts;
      const resolvedRender = resolveDraftRenderInput(d, mergedParts);
      const nextParts: StagePart[] = resolvedRender.parts;
      flushSync(() => {
        clearParametricOverlay();
        bumpEditingContext({ source: "draft", activeDraftId: draftId, draftVersionId: d.versionId, targetObjectId: null });
        setLegacyDraftIdSync(legacy ? draftId : "");
        parametricBasePartsRef.current = legacy ? base : null;
        manualOverlayRef.current = overlay;
        setLoadedTargetSync(null);
        setLoadError("");
        setTargetIdsSync("");
        setTargetReplacements({});
        setLastWritebackInfo(null);
        setSelectedPartNameSync("");
        setPreviousSync(null);
        setModelUndoStackSync([]);
        setModelRedoStackSync([]);
        setSelectedModelSubcat(d.category || "props");
        setScaleXYZSync(d.scaleXYZ || [1, 1, 1]);
        setTintHexSync(d.tintHex || "");
        setActiveDraftToonProfile(resolvedRender.toonProfile);
        setActiveDraftMaterials(resolvedRender.materials);
        setStagePartsSync(nextParts);
        setModelLoad(n => n + 1);
        setStageSocketsSync(d.vfxSockets || []);
        setStageTitleSync(d.name);
        setActiveFlowMode("standalone_prop_asset");
        setStageDirtySync(legacy && isOverlayNonEmpty(overlay));
        setLifecycleState("saved");
        setDrafts(prev => [...prev.filter(item => item.draftId !== draftId), d]);
        setReadingDraft(false);
      });
      const deadline = performance.now() + 2500;
      while (!cancelled && rendered.current !== nextParts && performance.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 25));
      }
      if (cancelled) return;
      if (rendered.current !== nextParts) {
        setStagePreviewFailed(true);
        handledResult = {
          ok: false,
          draftId: d.draftId,
          versionId: d.versionId,
          name: d.name,
          partCount: nextParts.length,
          errorCode: "canvas_render_timeout",
          error: "画布未确认渲染草稿",
        };
        setStatusMsg(`草稿 ${d.name} 已加载，但画布渲染未确认`);
        return;
      }
      setStagePreviewFailed(false);
      handledResult = {
        ok: true,
        draftId: d.draftId,
        versionId: d.versionId,
        name: d.name,
        partCount: nextParts.length,
      };
      setStatusMsg(`已加载 ${d.name}（${nextParts.length} 个部件）`);
    }).catch(err => {
      if (!cancelled) {
        const msg = err instanceof Error ? err.message : String(err);
        const errorCode = msg.includes("版本") ? "version_mismatch" : msg.includes("工程") ? "project_mismatch" : "load_failed";
        handledResult = { ok: false, draftId, errorCode, error: msg };
        setStatusMsg(`打开草稿失败，${msg}`);
      }
    }).finally(() => {
      if (!cancelled) { setReadingDraft(false); onDraftHandled?.(request, handledResult); }
    });
    return () => { cancelled = true; setReadingDraft(false); };
  }, [draftRequest, project, session, tab]);

  const commandHandlersRef = useRef<{[k: string]: (...args: any[]) => any}>({});
  const consumedCommandSeqRef = useRef<number>(0);

  useEffect(() => {
    if (!commandEvent || commandEvent.seq === consumedCommandSeqRef.current) return;
    consumedCommandSeqRef.current = commandEvent.seq;
    const { action, payload } = commandEvent;
    if (!viewActions.has(action)) {
      setStatusMsg("不支持的工作台动作。");
      return;
    }
    if (action === "manual_panels") {
      setShowManualPanels((v) => (typeof payload.value === "boolean" ? payload.value : !v));
      setStatusMsg(payload.value === false ? "已隐藏手动面板" : "已显示手动面板");
    } else if (action === "manual_cmd") {
      setShowCmdBar((v) => (typeof payload.value === "boolean" ? payload.value : !v));
      setStatusMsg(payload.value === false ? "已收起手动指令栏" : "已打开手动指令栏");
    } else if (action === "vfx_play") {
      setVfxState((v) => ({ ...v, playing: Boolean(payload.value) }));
      setStatusMsg(payload.value ? "特效舞台：已继续播放" : "特效舞台：已暂停");
    } else if (action === "vfx_speed") {
      const sp = Number(payload.value) || 1;
      setVfxState((v) => ({ ...v, speed: sp }));
      setStatusMsg(`特效舞台：${sp}x 倍速`);
    } else if (action === "vfx_backdrop") {
      const bd = payload.value === "dusk" || payload.value === "day" ? payload.value : "night";
      setVfxState((v) => ({ ...v, backdrop: bd }));
      setStatusMsg(`特效舞台：已切换环境背景`);
    } else if (action === "vfx_on_prop") {
      setVfxState((v) => ({ ...v, showProp: Boolean(payload.value) }));
      setStatusMsg(payload.value ? "特效舞台：挂在模型上预览" : "特效舞台：孤立预览");
    } else if (action === "model_select_part") {
      const nm = String(payload.name || payload.partName || "").trim();
      setSelectedPartNameSync(nm); setStatusMsg(nm ? `建模舞台：已选中部件「${nm}」` : "建模舞台：已取消选中");
    } else if (action === "gizmo") {
      const labels: Record<string, string> = { translate: "移动操柄", rotate: "旋转操柄", scale: "缩放操柄", off: "已关闭操柄" };
      const m = String(payload.mode || "off");
      setStatusMsg(`建模舞台：${labels[m] || m}`);
    } else if (action === "entity_jump") {
      setEntityJumpTick((n) => n + 1);
      setStatusMsg("实体舞台：正在试跳预览");
    }
  }, [commandEvent]);

  const refreshSeqRef = useRef(0);

  const refreshAll = useCallback(async () => {
    const reqSeq = ++refreshSeqRef.current;
    try {
      const assetsUrl = project
        ? `/api/workbench/assets?project_id=${encodeURIComponent(project)}`
        : "/api/workbench/assets";
      const load = (scope: WorkbenchTab[], url: string) => scope.includes(tab) ? apiJson(url) : null;
      const [a, s, d, v, vm, c, cmp, r] = await Promise.all([
        load(["map"], "/api/map-editor/assets"), load(["map"], "/api/map-editor/state"),
        load(["workbench"], assetsUrl), load(["vfx", "workbench"], "/api/workbench/vfx"),
        load(["vfx"], "/api/workbench/vfx/mounts"),
        load(["multi"], "/api/multi-engine/capabilities"), load(["m4"], "/api/m4/compare?task_type=camp_playable"),
        load(["m4"], "/api/m4/runs"),
      ]);
      if (reqSeq !== refreshSeqRef.current) return;
      if (a?.assets) setAssets(old => JSON.stringify(old) === JSON.stringify(a.assets) ? old : a.assets);
      if (s?.ok) setMapState(s.state ?? s);
      if (d?.drafts) {
        setDrafts(d.drafts);
        const curDraftId = editingCtxRef.current.activeDraftId;
        if (curDraftId && !stageDirtyRef.current) {
          const fresh = d.drafts.find((item: any) => item?.draftId === curDraftId);
          if (fresh) {
            const freshRender = resolveDraftRenderInput(fresh, stagePartsRef.current);
            setActiveDraftToonProfile(freshRender.toonProfile);
            setActiveDraftMaterials(freshRender.materials);
          }
        }
      }
      if (v?.presets) setVfxPresets(v.presets.filter((p: any) => p.vfxId && p.vfxId !== "wind_lantern_flame"));
      if (vm?.ok && Array.isArray(vm.mounts)) {
        const nextBindings: Record<string, VfxBindingRecord> = {};
        for (const m of vm.mounts) {
          const oid = String(m.targetObjectId || "");
          if (!oid || !m.vfxId) continue;
          const pState = String(m.playbackState || (m.enabled === false ? "stopped" : "playing"));
          nextBindings[oid] = {
            objectId: oid,
            vfxId: String(m.vfxId),
            socketName: String(m.socketName || "Socket_VFX"),
            scope: "instance_only",
            status: m.mountStatus === "detached"
              ? "detached"
              : pState === "stopped"
                ? "stopped"
                : "playing",
            verified: m.readbackStatus === "verified",
            updatedAt: new Date().toISOString(),
          };
        }
        setVfxBindings(nextBindings);
      }
      if (c?.engines) setEngineCaps(c);
      if (cmp?.ok) setM4Compare(cmp);
      if (r?.runs) setM4Runs(r.runs.filter((run: any) => run.projectId === project));
    } catch {
      if (reqSeq !== refreshSeqRef.current) return;
      setStatusMsg("读取数据失败，请刷新重试");
    }
  }, [tab, project]);

  useEffect(() => {
    void refreshAll();
    const upd = () => { if (tab === "map") void refreshAll(); };
    const onWbUndo = () => { commandHandlersRef.current.globalUndo?.(); };
    window.addEventListener("gamecraft-map-updated", upd);
    window.addEventListener("gamecraft-workbench-undo", onWbUndo);
    return () => {
      window.removeEventListener("gamecraft-map-updated", upd);
      window.removeEventListener("gamecraft-workbench-undo", onWbUndo);
    };
  }, [refreshAll, project, tab]);

  const buildWbContext = useCallback((frameB64?: string) => {
    const curPart = stageParts.find((p) => p.name === selectedPartName) || null;
    return {
      open: true,
      activeEditor: tab,
      project,
      stageTitle,
      stagePartCount: stageParts.length,
      stagePartsTruncated: stageParts.length > 256,
      stageParts: stageParts.slice(0, 256).map((pt) => ({
        name: pt.name, shape: pt.shape, size: pt.size, pos: pt.pos, rot: pt.rot, color: pt.color,
      })),
      selectedPartName,
      selectedPart: curPart ? {
        name: curPart.name,
        shape: curPart.shape || "block",
        pos: curPart.pos,
        size: curPart.size,
        rot: curPart.rot || [0, 0, 0],
        color: curPart.color,
        material: curPart.material || "SmoothPlastic",
        transparency: curPart.transparency ?? 0,
      } : null,
      undoCount: modelUndoStack.length,
      redoCount: modelRedoStack.length,
      editingSource: editingCtx.source,
      activeDraftId: editingCtx.activeDraftId,
      draftVersionId: editingCtx.draftVersionId,
      stageDirty,
      scaleXYZ,
      tintHex,
      sockets: stageSockets.map((s) => s.name),
      draftCount: drafts.length,
      vfx: vfxState,
      entity: { name: entityStage.name, walkSpeed: entityStage.walkSpeed, jumpPower: entityStage.jumpPower, health: entityStage.health, maxHealth: entityStage.maxHealth, dirty: entityDirty },
      map: { assetCount: assets.length, batchCount: (mapState?.batches ?? []).length },
      ...(frameB64 ? { stageFrameJpegB64: frameB64 } : {}),
    };
  }, [tab, project, stageTitle, stageParts, selectedPartName, modelUndoStack.length, modelRedoStack.length, editingCtx.source, editingCtx.activeDraftId, editingCtx.draftVersionId, stageDirty, scaleXYZ, tintHex, stageSockets, drafts.length, vfxState, entityStage, entityDirty, assets.length, mapState]);

  useEffect(() => {
    void apiJson("/api/workbench/context", { method: "POST", body: JSON.stringify(buildWbContext()) }).catch(() => {});
  }, [buildWbContext]);

  useEffect(() => {
    return () => {
      void apiJson("/api/workbench/context", { method: "POST", body: JSON.stringify({ open: false, activeEditor: "", project: projectRef.current, selectedPart: "" }) }).catch(() => {});
    };
  }, []);

  const handleStageFrame = useCallback((jpegDataUrl: string) => {
    void apiJson("/api/workbench/context", { method: "POST", body: JSON.stringify(buildWbContext(jpegDataUrl)) }).catch(() => {});
  }, [buildWbContext]);

  const handleSendManualCmd = async () => {
    if (!cmdInput.trim() || cmdSending) return;
    setCmdSending(true);
    try {
      if (!onSendCommand) throw new Error("指令通道未连接");
      const message = await onSendCommand(cmdInput);
      setCmdInput("");
      setStatusMsg(message);
    } catch (error) {
      setStatusMsg(error instanceof Error ? error.message : "发送失败，请重试。");
    } finally { setCmdSending(false); }
  };

  const selectedPart = stageParts.find((p) => p.name === selectedPartName) || null;

  const uniquePartName = (base: string, existing: StagePart[]) => {
    const clean = (base || "Part").trim().replace(/\s+/g, "_") || "Part";
    const names = new Set(existing.map((p) => p.name));
    if (!names.has(clean)) return clean;
    let idx = 1;
    while (names.has(`${clean}_${idx}`)) idx += 1;
    return `${clean}_${idx}`;
  };

  const captureModelSnapshot = (): ModelUndoSnapshot => ({
    parts: stagePartsRef.current,
    sockets: stageSocketsRef.current,
    selected: selectedPartNameRef.current,
    title: stageTitleRef.current,
    loadedTarget: loadedTargetRef.current,
    editingCtx: editingCtxRef.current,
    targetIds: targetIdsRef.current,
    scaleXYZ: scaleXYZRef.current,
    tintHex: tintHexRef.current,
    legacyDraftId: legacyDraftIdRef.current,
    stageDirty: stageDirtyRef.current,
    manualOverlay: manualOverlayRef.current,
    parametricBaseParts: parametricBasePartsRef.current,
  });

  const restoreModelSnapshot = (snap: ModelUndoSnapshot) => {
    setLifecycleState(snap.editingCtx.activeDraftId && !snap.stageDirty ? "saved" : "generated");
    setStagePartsSync(snap.parts);
    setStageSocketsSync(snap.sockets);
    setSelectedPartNameSync(snap.selected);
    setStageTitleSync(snap.title);
    setLoadedTargetSync(snap.loadedTarget);
    setEditingCtxSync(snap.editingCtx);
    setTargetIdsSync(snap.targetIds);
    setScaleXYZSync(snap.scaleXYZ);
    setTintHexSync(snap.tintHex);
    setLegacyDraftIdSync(snap.legacyDraftId);
    if (snap.parametricBaseParts !== undefined) {
      parametricBasePartsRef.current = snap.parametricBaseParts;
    }
    if (snap.manualOverlay !== undefined) {
      if (snap.parametricBaseParts) setManualOverlaySync(snap.manualOverlay, snap.legacyDraftId);
      else manualOverlayRef.current = snap.manualOverlay;
    }
    if (snap.stageDirty !== undefined) {
      setStageDirtySync(snap.stageDirty);
    }
    setLoadError("");
  };

  const commitStageEdit = (nextParts: StagePart[], opts?: { sockets?: StageSocket[]; selected?: string; status?: string; preSnapshot?: ModelUndoSnapshot }) => {
    const snap = opts?.preSnapshot ?? captureModelSnapshot();
    setModelUndoStackSync((prev) => [...prev.slice(-29), snap]);
    setModelRedoStackSync([]);
    setStagePartsSync(nextParts);
    setStageDirtySync(true);
    if (parametricBasePartsRef.current) {
      const nextOverlay = diffPartsToOverlay(parametricBasePartsRef.current, nextParts);
      setManualOverlaySync(nextOverlay);
    }
    if (opts?.sockets) setStageSocketsSync(opts.sockets);
    if (opts?.selected !== undefined) setSelectedPartNameSync(opts.selected);
    if (opts?.status) setStatusMsg(opts.status);
  };

  const persistDirtyDraftIfNeeded = async (
    currentDraftId: string,
    opts?: { actionLabel?: string; versionLabel?: string }
  ): Promise<{ ok: boolean; draftId: string; draftVersionId?: string; persisted: boolean }> => {
    if (!stageDirtyRef.current && currentDraftId) {
      return {
        ok: true,
        draftId: currentDraftId,
        draftVersionId: editingCtxRef.current.draftVersionId || undefined,
        persisted: false,
      };
    }
    const curParts = stagePartsRef.current;
    const curSel = selectedPartNameRef.current;
    const curTint = tintHexRef.current;
    const curScale = scaleXYZRef.current;
    const curSockets = stageSocketsRef.current;
    const effectiveParts = curParts.map((p) =>
      curTint && (!curSel || curSel === p.name) ? { ...p, color: curTint } : p
    );
    const dims = computePartsDimensions(effectiveParts, curScale);
    setPersistingDraft(true);
    let saveRes: any = null;
    try {
      if (currentDraftId) {
        saveRes = await runAction(opts?.actionLabel || "自动保存本地修改为新草稿版本", () =>
          apiJson(`/api/workbench/assets/${encodeURIComponent(currentDraftId)}/versions/save`, {
            method: "POST",
            body: JSON.stringify({
              label: opts?.versionLabel || "manual_overlay_autosave",
              note: "自动保存工作台本地未保存修改",
              parts: effectiveParts,
              scaleXYZ: curScale,
              tintHex: curTint,
              vfxSockets: curSockets,
              expectedVersionId: editingCtxRef.current.draftVersionId || undefined,
            }),
          })
        );
      } else {
        saveRes = await runAction(opts?.actionLabel || "自动保存本地修改为新草稿版本", () =>
          apiJson("/api/workbench/assets/draft", {
            method: "POST",
            body: JSON.stringify({
              name: loadedTargetRef.current?.name || stageTitleRef.current || "CustomAsset",
              category: selectedModelSubcat || "prop",
              dimensions: dims,
              scaleXYZ: curScale,
              tintHex: curTint,
              parts: effectiveParts,
              loadedTarget: loadedTargetRef.current,
              vfxSockets: curSockets,
              tags: ["manual_edit"],
            }),
          })
        );
      }
    } finally {
      setPersistingDraft(false);
    }
    const nextDraftId = String(saveRes?.draft?.draftId || saveRes?.draftId || "");
    const nextVersionIdRaw = saveRes?.versionId || saveRes?.version?.versionId || saveRes?.draft?.versionId || "";
    const nextVersionId = nextVersionIdRaw ? String(nextVersionIdRaw) : undefined;
    if (!saveRes?.ok || !nextDraftId) {
      const reason = String(saveRes?.error || "");
      if (reason === "stale_draft_version") {
        setStatusMsg("草稿版本已过期（stale_draft_version），请重新加载后再提交");
      } else if (reason === "version_locked") {
        setStatusMsg("草稿已锁定（version_locked），无法覆盖保存");
      } else {
        setStatusMsg("自动保存未保存修改失败，已取消提交以避免丢失手工部件");
      }
      return { ok: false, draftId: currentDraftId, persisted: false };
    }
    if (currentDraftId) {
      persistOverlayToStorage(projectRef.current, currentDraftId, emptyManualOverlay());
      if (overlaySyncTimerRef.current) {
        clearTimeout(overlaySyncTimerRef.current);
        overlaySyncTimerRef.current = null;
      }
      manualOverlayRef.current = emptyManualOverlay();
    }
    if (nextDraftId !== currentDraftId) {
      persistOverlayToStorage(projectRef.current, nextDraftId, emptyManualOverlay());
    }
    setStageDirtySync(false);
    bumpEditingContext({
      source: "draft",
      activeDraftId: nextDraftId,
      draftVersionId: nextVersionId || null,
      targetObjectId: null,
    });
    if (saveRes.draft) {
      setDrafts((prev) => {
        const rest = prev.filter((item: any) => item.draftId !== nextDraftId);
        return [...rest, saveRes.draft];
      });
    }
    return { ok: true, draftId: nextDraftId, draftVersionId: nextVersionId, persisted: true };
  };

  const undoModelEdit = () => {
    const undoStack = modelUndoStackRef.current;
    if (!undoStack.length) {
      return { ok: false, mutated: false, error: "当前没有可撤销的建模操作。", spokenSummary: "当前没有可撤销的建模操作。", partCount: stagePartsRef.current.length, selectedPartName: selectedPartNameRef.current };
    }
    const prev = undoStack[undoStack.length - 1];
    const currentSnap = captureModelSnapshot();
    setModelUndoStackSync((s) => s.slice(0, -1));
    setModelRedoStackSync((r) => [...r.slice(-29), currentSnap]);
    restoreModelSnapshot(prev);
    if (prev.jobId && previousRef.current?.jobId === prev.jobId) setPreviousSync(null);
    setStatusMsg("已撤销上一步建模操作");
    return { ok: true, mutated: true, spokenSummary: "已撤销上一步建模操作。", partCount: prev.parts.length, selectedPartName: prev.selected };
  };

  const redoModelEdit = () => {
    const redoStack = modelRedoStackRef.current;
    if (!redoStack.length) {
      return { ok: false, mutated: false, error: "当前没有可重做的建模操作。", spokenSummary: "当前没有可重做的建模操作。", partCount: stagePartsRef.current.length, selectedPartName: selectedPartNameRef.current };
    }
    const next = redoStack[redoStack.length - 1];
    const currentSnap = captureModelSnapshot();
    setModelRedoStackSync((r) => r.slice(0, -1));
    setModelUndoStackSync((s) => [...s.slice(-29), currentSnap]);
    restoreModelSnapshot(next);
    setStatusMsg("已重做建模操作");
    return { ok: true, mutated: true, spokenSummary: "已重做建模操作。", partCount: next.parts.length, selectedPartName: next.selected };
  };

  const handleAddPart = (shapeOverride?: "block" | "ball" | "cylinder" | "cone" | "wedge") => {
    const curParts = stagePartsRef.current;
    const curSelName = selectedPartNameRef.current;
    const curSel = curParts.find((p) => p.name === curSelName) || null;
    const shape = shapeOverride || newPartShape;
    const shapeLabel: Record<string, string> = { block: "Block", ball: "Sphere", cylinder: "Cylinder", cone: "Cone", wedge: "Wedge" };
    const name = uniquePartName(shapeLabel[shape] || "Part", curParts);
    const anchorY = curSel ? Number((curSel.pos[1] + curSel.size[1] * 0.5 + 0.6).toFixed(2)) : 0.6;
    const anchorX = curSel ? curSel.pos[0] : 0;
    const anchorZ = curSel ? curSel.pos[2] : 0;
    const nextPart: StagePart = {
      name,
      shape,
      pos: [anchorX, anchorY, anchorZ],
      size: [1.2, 1.2, 1.2],
      color: "#60a5fa",
      material: "SmoothPlastic",
      transparency: 0,
    };
    const nextParts = [...curParts, nextPart];
    commitStageEdit(nextParts, { selected: name, status: `已新增部件「${name}」` });
    return { ok: true, mutated: true, spokenSummary: `已新增部件「${name}」。`, partCount: nextParts.length, selectedPartName: name };
  };

  const handleDuplicatePart = () => {
    const curParts = stagePartsRef.current;
    const curSelName = selectedPartNameRef.current;
    const curSel = curParts.find((p) => p.name === curSelName) || null;
    if (!curSel) {
      const msg = "你还没有选中需要复制的部件，请先点选一个部件，或者告诉我要复制哪个部分。";
      setStatusMsg(msg);
      return { ok: false, mutated: false, needsClarification: true, error: msg, spokenSummary: msg, partCount: curParts.length, selectedPartName: "" };
    }
    const name = uniquePartName(`${curSel.name}_Copy`, curParts);
    const clone: StagePart = {
      ...curSel,
      name,
      pos: [Number((curSel.pos[0] + 0.8).toFixed(2)), curSel.pos[1], curSel.pos[2]],
      size: [...curSel.size] as [number, number, number],
      rot: curSel.rot ? ([...curSel.rot] as [number, number, number]) : undefined,
    };
    const nextParts = [...curParts, clone];
    commitStageEdit(nextParts, { selected: name, status: `已复制部件「${name}」` });
    return { ok: true, mutated: true, spokenSummary: `已复制部件「${name}」。`, partCount: nextParts.length, selectedPartName: name };
  };

  const handleMirrorPartX = () => {
    const curParts = stagePartsRef.current;
    const curSelName = selectedPartNameRef.current;
    const curSel = curParts.find((p) => p.name === curSelName) || null;
    if (!curSel) {
      const msg = "你还没有选中需要镜像的部件，请先点选一个部件，或者告诉我要镜像哪个部分。";
      setStatusMsg(msg);
      return { ok: false, mutated: false, needsClarification: true, error: msg, spokenSummary: msg, partCount: curParts.length, selectedPartName: "" };
    }
    const name = uniquePartName(`${curSel.name}_Mirror`, curParts);
    const mx = Number((-curSel.pos[0]).toFixed(2));
    const mirrored: StagePart = {
      ...curSel,
      name,
      pos: [mx === curSel.pos[0] ? Number((mx + 1.0).toFixed(2)) : mx, curSel.pos[1], curSel.pos[2]],
      size: [...curSel.size] as [number, number, number],
      rot: curSel.rot ? ([curSel.rot[0], -curSel.rot[1], -curSel.rot[2]] as [number, number, number]) : undefined,
    };
    const nextParts = [...curParts, mirrored];
    commitStageEdit(nextParts, { selected: name, status: `已 X 轴镜像生成「${name}」` });
    return { ok: true, mutated: true, spokenSummary: `已 X 轴镜像生成「${name}」。`, partCount: nextParts.length, selectedPartName: name };
  };

  const handleGroundSnap = () => {
    const curParts = stagePartsRef.current;
    const curSelName = selectedPartNameRef.current;
    if (!curParts.length) {
      const msg = "当前舞台没有可贴地的部件。";
      setStatusMsg(msg);
      return { ok: false, mutated: false, error: msg, spokenSummary: msg, partCount: 0, selectedPartName: "" };
    }
    const curSel = curParts.find((p) => p.name === curSelName) || null;
    if (curSel) {
      const snappedY = Number((Math.abs(curSel.size[1]) * 0.5).toFixed(2));
      if (Math.abs(curSel.pos[1] - snappedY) < 0.001) {
        const msg = `部件「${curSel.name}」已经贴地，无需调整。`;
        setStatusMsg(msg);
        return { ok: false, mutated: false, error: msg, spokenSummary: msg, partCount: curParts.length, selectedPartName: curSel.name };
      }
      const next = curParts.map((p) => (p.name === curSel.name ? { ...p, pos: [p.pos[0], snappedY, p.pos[2]] as [number, number, number] } : p));
      commitStageEdit(next, { status: `已将部件「${curSel.name}」贴地对齐 (Y=0)` });
      return { ok: true, mutated: true, spokenSummary: `已将部件「${curSel.name}」贴地对齐。`, partCount: next.length, selectedPartName: curSel.name };
    }
    let minY = Infinity;
    for (const p of curParts) minY = Math.min(minY, p.pos[1] - Math.abs(p.size[1]) * 0.5);
    if (!Number.isFinite(minY) || Math.abs(minY) < 0.001) {
      const msg = "当前模型已经贴地，无需调整。";
      setStatusMsg(msg);
      return { ok: false, mutated: false, error: msg, spokenSummary: msg, partCount: curParts.length, selectedPartName: curSelName };
    }
    const next = curParts.map((p) => ({ ...p, pos: [p.pos[0], Number((p.pos[1] - minY).toFixed(2)), p.pos[2]] as [number, number, number] }));
    const changed = next.some((p, idx) => Math.abs(p.pos[1] - curParts[idx].pos[1]) >= 0.001);
    if (!changed) {
      const msg = "当前模型已经贴地，无需调整。";
      setStatusMsg(msg);
      return { ok: false, mutated: false, error: msg, spokenSummary: msg, partCount: curParts.length, selectedPartName: curSelName };
    }
    commitStageEdit(next, { status: `已将整体模型贴地对齐 (偏移 ${(-minY).toFixed(2)}m)` });
    return { ok: true, mutated: true, spokenSummary: "已将整体模型贴地对齐。", partCount: next.length, selectedPartName: curSelName };
  };

  const handleDeletePart = () => {
    const curParts = stagePartsRef.current;
    const curSel = curParts.find((p) => p.name === selectedPartNameRef.current) || null;
    if (!curSel || curParts.length <= 1) return;
    const removed = curSel.name;
    const next = curParts.filter((p) => p.name !== removed);
    commitStageEdit(next, { selected: "", status: `已删除部件「${removed}」` });
  };

  const handleUpdateSelectedPart = (patch: Partial<StagePart>) => {
    const curParts = stagePartsRef.current;
    const curSel = curParts.find((p) => p.name === selectedPartNameRef.current) || null;
    if (!curSel) return;
    if (patch.name !== undefined) {
      const trimmed = patch.name.trim();
      if (!trimmed || (trimmed !== curSel.name && curParts.some((p) => p.name === trimmed))) return;
      const next = curParts.map((p) => (p.name === curSel.name ? { ...p, ...patch, name: trimmed } : p));
      commitStageEdit(next, { selected: trimmed });
      return;
    }
    const next = curParts.map((p) => (p.name === curSel.name ? { ...p, ...patch } : p));
    commitStageEdit(next);
  };

  const handleAddSocket = () => {
    const curParts = stagePartsRef.current;
    const curSockets = stageSocketsRef.current;
    const curSelName = selectedPartNameRef.current;
    const curSel = curParts.find((p) => p.name === curSelName) || null;
    const existing = new Set(curSockets.map((s) => s.name));
    let idx = curSockets.length + 1;
    while (existing.has(`Socket_${idx}`)) idx += 1;
    const name = `Socket_${idx}`;
    let offset: [number, number, number] = [0, 3, 0];
    if (curSel) {
      offset = [curSel.pos[0], Number((curSel.pos[1] + Math.abs(curSel.size[1]) * 0.5).toFixed(2)), curSel.pos[2]];
    } else if (curParts.length) {
      const maxY = Math.max(...curParts.map((p) => p.pos[1] + Math.abs(p.size[1]) * 0.5));
      offset = [0, Number(maxY.toFixed(2)), 0];
    }
    commitStageEdit(curParts, { sockets: [...curSockets, { name, offset }], status: `已新增挂点「${name}」` });
    return { ok: true, mutated: true, spokenSummary: `已新增挂点「${name}」。`, partCount: curParts.length, selectedPartName: curSelName };
  };

  const handleRemoveSocket = (name: string) => {
    const curParts = stagePartsRef.current;
    const nextSockets = stageSocketsRef.current.filter((s) => s.name !== name);
    commitStageEdit(curParts, { sockets: nextSockets, status: `已移除挂点「${name}」` });
  };

  const handleTransformPart = (
    name: string,
    patch: { pos: [number, number, number]; size: [number, number, number]; rot: [number, number, number] }
  ) => {
    const curParts = stagePartsRef.current;
    const next = curParts.map((p) => (p.name === name ? { ...p, ...patch } : p));
    commitStageEdit(next, { status: `已通过 3D 操柄调整部件「${name}」` });
  };

  if (workbenchActionRef) {
    workbenchActionRef.current = async (action: string, payload: Record<string, any>) => {
      if (!viewActions.has(action)) return { ok: false, error: "不支持的工作台动作。" };
      if (action === "manual_panels") {
        setShowManualPanels((v) => (typeof payload.value === "boolean" ? payload.value : !v));
        setStatusMsg(payload.value === false ? "已隐藏手动面板" : "已显示手动面板");
        return { ok: true, action };
      }
      if (action === "manual_cmd") {
        setShowCmdBar((v) => (typeof payload.value === "boolean" ? payload.value : !v));
        setStatusMsg(payload.value === false ? "已收起手动指令栏" : "已打开手动指令栏");
        return { ok: true, action };
      }
      if (action === "vfx_play") {
        setVfxState((v) => ({ ...v, playing: Boolean(payload.value) }));
        setStatusMsg(payload.value ? "特效舞台：已继续播放" : "特效舞台：已暂停");
        return { ok: true, action };
      }
      if (action === "vfx_speed") {
        const sp = Number(payload.value) || 1;
        setVfxState((v) => ({ ...v, speed: sp }));
        setStatusMsg(`特效舞台：${sp}x 倍速`);
        return { ok: true, action };
      }
      if (action === "vfx_backdrop") {
        const bd = payload.value === "dusk" || payload.value === "day" ? payload.value : "night";
        setVfxState((v) => ({ ...v, backdrop: bd }));
        setStatusMsg("特效舞台：已切换环境背景");
        return { ok: true, action };
      }
      if (action === "vfx_on_prop") {
        setVfxState((v) => ({ ...v, showProp: Boolean(payload.value) }));
        setStatusMsg(payload.value ? "特效舞台：挂在模型上预览" : "特效舞台：孤立预览");
        return { ok: true, action };
      }
      if (action === "model_select_part") {
        const nm = String(payload.name || payload.partName || "").trim();
        setSelectedPartNameSync(nm);
        setStatusMsg(nm ? `建模舞台：已选中部件「${nm}」` : "建模舞台：已取消选中");
        return { ok: true, action, selectedPartName: nm };
      }
      if (action === "camera" || action === "wireframe" || action === "sockets" || action === "gizmo") {
        if (action === "gizmo") {
          const labels: Record<string, string> = { translate: "移动操柄", rotate: "旋转操柄", scale: "缩放操柄", off: "已关闭操柄" };
          const m = String(payload.mode || "off");
          setStatusMsg(`建模舞台：${labels[m] || m}`);
        }
        setLocalStageCmd({ seq: Date.now() + Math.random(), action, payload });
        return { ok: true, action };
      }
      if (action === "entity_jump") {
        setEntityJumpTick((n) => n + 1);
        setStatusMsg("实体舞台：正在试跳预览");
        return { ok: true, action };
      }
      return { ok: true, action };
    };
  }
  useEffect(() => () => {
    if (workbenchActionRef) workbenchActionRef.current = null;
  }, [workbenchActionRef]);

  const batches = (mapState?.batches ?? []).filter((b: any) => !b.meta?.projectId || b.meta.projectId === project);
  const recentBatch = batches[0];
  const undoBatch = batches.find((b: any) => b.status === "committed");
  const terrainHistoryList = Array.isArray(mapState?.terrainHistory) ? mapState.terrainHistory : [];
  const latestTerrainOp = terrainHistoryList[0];
  const undoTerrainOp = terrainHistoryList.find((t: any) => t?.status === "committed" && t?.reversible);
  commandHandlersRef.current.globalUndo = () => {
    if (tab === "workbench") {
      if (modelUndoStack.length > 0) {
        undoModelEdit();
        return;
      }
      if (previous) {
        setStageParts(previous.before);
        setSelectedPartName(previous.selection);
        setTintHex(previous.tint);
        setPrevious(null);
        setStatusMsg("已撤销 Agent 预览修改");
        return;
      }
      setStatusMsg("当前建模工作台没有可撤销的操作");
      return;
    }
    if (tab === "vfx" || tab === "entity") {
      if (undoDraft && undoDraft.revision === draftRevision) {
        undoDraft.restore();
        setUndoDraft(undefined);
        setStatusMsg("已撤销上一步预览修改");
        return;
      }
      setStatusMsg("当前工作台没有可撤销的操作");
      return;
    }
    if (tab === "map") {
      if (undoDraft && undoDraft.revision === draftRevision) {
        undoDraft.restore();
        setUndoDraft(undefined);
        setStatusMsg("已撤销上一步地图预览修改");
        return;
      }
      const parseOpSeq = (item: any): number => {
        const n = Number(item?.opSeq);
        return Number.isFinite(n) && n > 0 ? n : 0;
      };
      const parseCreatedAt = (item: any): number => {
        const raw = item?.createdAt;
        if (typeof raw === "number" && Number.isFinite(raw)) return raw;
        const n = Number(raw);
        if (Number.isFinite(n)) return n;
        const ts = typeof raw === "string" ? Date.parse(raw) : NaN;
        return Number.isFinite(ts) ? ts / 1000 : 0;
      };
      const compareOps = (a: any, b: any): number => {
        const aSeq = parseOpSeq(a);
        const bSeq = parseOpSeq(b);
        if (aSeq > 0 && bSeq > 0) {
          if (aSeq !== bSeq) return aSeq - bSeq;
          return parseCreatedAt(a) - parseCreatedAt(b);
        }
        if (aSeq > 0) return 1;
        if (bSeq > 0) return -1;
        return parseCreatedAt(a) - parseCreatedAt(b);
      };
      const pickLatestOp = (list: any[]) =>
        list
          .filter((item: any) => item && item.status !== "undone")
          .reduce<any>((best, cur) => (!best || compareOps(cur, best) > 0 ? cur : best), null);
      const latestBatchCandidate = pickLatestOp(batches);
      const latestTerrainCandidate = pickLatestOp(terrainHistoryList);
      const pickTerrain = Boolean(
        latestTerrainCandidate && (
          !latestBatchCandidate || compareOps(latestTerrainCandidate, latestBatchCandidate) >= 0
        ),
      );
      if (pickTerrain && latestTerrainCandidate) {
        if (latestTerrainCandidate.status !== "committed" || !latestTerrainCandidate.reversible) {
          setStatusMsg(`最近一次地形操作（${latestTerrainCandidate.label || latestTerrainCandidate.opId}）状态为 ${latestTerrainCandidate.status || "不可撤"}，已停止自动撤销，未回退更早操作。`);
          return;
        }
        void runAction("撤销地形操作", () =>
          apiJson("/api/map-editor/terrain/undo", {
            method: "POST",
            body: JSON.stringify({ opId: latestTerrainCandidate.opId }),
          }),
        );
        return;
      }
      if (latestBatchCandidate) {
        if (latestBatchCandidate.status !== "committed") {
          setStatusMsg(`最近一次地图批次（${latestBatchCandidate.label || latestBatchCandidate.batchId}）不可撤销，已停止自动撤销，未回退更早操作。`);
          return;
        }
        void runAction("整批撤销", () =>
          apiJson("/api/map-editor/undo", {
            method: "POST",
            body: JSON.stringify({ batchId: latestBatchCandidate.batchId || "", projectId: project }),
          }),
        );
        return;
      }
      setStatusMsg("当前地图没有可撤销的记录");
      return;
    }
    setStatusMsg("当前工作台没有可撤销的操作");
  };
  const effectivePartsForPreflight = React.useMemo(
    () =>
      stageParts.map((p) =>
        tintHex && (!selectedPartName || selectedPartName === p.name) ? { ...p, color: tintHex } : p
      ),
    [stageParts, tintHex, selectedPartName]
  );
  const localPlacementPreflight = React.useMemo(() => {
    const allowedShapes = new Set(["block", "box", "cube", "ball", "sphere", "cylinder", "wedge", "cornerwedge"]);
    const partCount = effectivePartsForPreflight.length;
    const exceedsPartLimit = partCount > 96;
    const unsupportedShapes = Array.from(
      new Set(
        effectivePartsForPreflight
          .map((p) => String(p.shape || "block").toLowerCase())
          .filter((s) => !allowedShapes.has(s))
      )
    );
    const warnings: string[] = [];
    if (exceedsPartLimit) warnings.push(`当前 ${partCount} 部件，超过 Studio 单次放置上限 96 件（不会静默截断）。`);
    if (unsupportedShapes.length > 0) {
      warnings.push(`含不支持无损转换的形状：${unsupportedShapes.join("、")}（不会自动替换）。`);
    }
    return {
      compatible: partCount >= 1 && !exceedsPartLimit && unsupportedShapes.length === 0,
      maxParts: 96,
      partCount,
      exceedsPartLimit,
      unsupportedShapes,
      warnings,
      reason: warnings.join(" "),
    };
  }, [effectivePartsForPreflight]);
  const activeDraftPreflight = React.useMemo(() => {
    if (editingCtx.source === "draft" && editingCtx.activeDraftId && !stageDirty) {
      const matched = drafts.find((d: any) => d.draftId === editingCtx.activeDraftId);
      const serverPreflight = matched?.studioPlacementPreflight;
      if (serverPreflight && typeof serverPreflight === "object") {
        return serverPreflight as {
          compatible: boolean;
          maxParts: number;
          partCount: number;
          exceedsPartLimit: boolean;
          unsupportedShapes: string[];
          warnings?: string[];
          reason?: string;
        };
      }
    }
    return stageParts.length > 0 ? localPlacementPreflight : null;
  }, [editingCtx.source, editingCtx.activeDraftId, stageDirty, drafts, stageParts.length, localPlacementPreflight]);
  const [stagePreviewFailed, setStagePreviewFailed] = useState(false);
  const [stageReloadSeq, setStageReloadSeq] = useState(0);
  const [studioSavedConfirmed, setStudioSavedConfirmed] = useState(false);

  const isStageTab = STAGE_TABS.includes(tab);
  const moreTabs: [WorkbenchTab, string][] = [["playable", "可玩样板"], ["multi", "多引擎"], ["m4", "M4 创意卡"]];
  const currentScope: WorkbenchScopeLabel = (() => {
    if (tab === "workbench") {
      if (editingCtx.source === "studio") return replaceScope === "instance_only" ? "单个实例" : "多个实例";
      if (editingCtx.source === "draft") {
        if (replaceScope === "selected_references" && selectedIds.length > 1) return "多个实例";
        return stageDirty ? "本地草案" : "素材版本";
      }
      return "本地草案";
    }
    if (tab === "map") return placements.length > 0 ? "多个实例" : "实机全局";
    if (tab === "vfx") {
      if (selectedIds.length === 1) return "单个实例";
      if (selectedIds.length > 1) return "多个实例";
      return "本地草案";
    }
    if (tab === "entity") return pick?.path || loadedTarget ? "单个实例" : "本地草案";
    return "本地草案";
  })();

  return (
    <aside className={`gc-creator ${isStageTab ? "is-stage-mode" : ""} ${!showManualPanels ? "is-voice-minimal" : ""}`} aria-label="创作工作台">
      <header className="gc-wb-topbar">
        <div className="gc-wb-brand"><Boxes size={16} /><strong>创作工作台</strong></div>
        <nav className="gc-wb-primary-tabs" aria-label="核心编辑器">
          {studioEnabled && <button type="button" aria-pressed={tab === "map"} onClick={() => onTabChange("map")}><MapIcon size={13} /><span>地图编辑器</span></button>}
          <button type="button" aria-pressed={tab === "workbench"} onClick={() => onTabChange("workbench")}><Boxes size={13} /><span>建模编辑器</span></button>
          <button type="button" aria-pressed={tab === "vfx"} onClick={() => onTabChange("vfx")}><Sparkles size={13} /><span>特效编辑器</span></button>
          {studioEnabled && <>
            <button type="button" aria-pressed={tab === "entity"} onClick={() => onTabChange("entity")}><UserRound size={13} /><span>实体角色配置器</span></button>
            <div className="gc-wb-more-wrap">
              <button type="button" aria-pressed={["playable", "multi", "m4"].includes(tab)} onClick={() => setMoreOpen((v) => !v)}>
                <span>{moreTabs.find(([k]) => k === tab)?.[1] || "更多"}</span><ChevronDown size={12} />
              </button>
              {moreOpen && (
                <div className="gc-wb-more-menu">
                  {moreTabs.map(([k, lbl]) => (
                    <button key={k} type="button" aria-pressed={tab === k} onClick={() => { onTabChange(k); setMoreOpen(false); }}>{lbl}</button>
                  ))}
                </div>
              )}
            </div>
          </>}
        </nav>
        <div className="gc-wb-actions">
          {(isStageTab || tab === "map") && onToggleChat &&
            <button type="button" aria-pressed={modelChat} onClick={onToggleChat}>{modelChat ? "收起对话" : "展开对话"}</button>}
          <button type="button" aria-pressed={showManualPanels} onClick={() => { if (canvasOnly) { onReturnToEditor?.(); setShowManualPanels(true); } else setShowManualPanels(v => !v); }} title="展开/收起手动面板"><PanelLeft size={13} /><span>{canvasOnly ? "返回编辑器" : "手动面板"}</span></button>
          <button type="button" aria-pressed={showCmdBar} onClick={() => setShowCmdBar((v) => !v)} title="展开/收起手动指令输入框"><Keyboard size={13} /><span>手动指令</span></button>
          {studioEnabled && (isStageTab && onToggleSplitLive ? (
            <button type="button" aria-pressed={Boolean(splitLive)} onClick={onToggleSplitLive}>
              <i className={connected ? "gc-dot ready" : "gc-dot"} /><span>{splitLive ? "仅看渲染舞台" : "实机对比"}</span>
            </button>
          ) : (
            <button type="button" onClick={onLive}>
              <i className={connected ? "gc-dot ready" : "gc-dot"} /><span>{connected ? (live ? "实机地图" : "查看实机") : "连接实机"}</span>
            </button>
          ))}
          <button type="button" aria-label="刷新工作台" onClick={refreshAll}><RefreshCw size={13} /></button>
          <button type="button" aria-label="关闭工作台" onClick={onClose}><X size={15} /></button>
        </div>
      </header>
      {studioEnabled && <>
        <div className="gc-row" style={{ padding: "6px 12px", gap: 6, flexWrap: "wrap", borderBottom: "1px solid var(--border-subtle, rgba(255,255,255,0.08))", alignItems: "center" }} aria-label="非强制线性创作流入口">
          <span style={{ fontSize: 11, opacity: 0.72 }}>创作入口：</span>
          {([
            ["concept_first", "效果图先行", "map"],
            ["direct_3d_map", "直出 3D 地图", "map"],
            ["standalone_prop_asset", "单件部件", "workbench"],
            ["standalone_character", "角色模型", "workbench"],
            ["local_refinement", "局部精修", "workbench"],
          ] as const).map(([modeId, label, targetTab]) => (
            <button
              key={modeId}
              type="button"
              className={activeFlowMode === modeId ? "btn btn-primary sm" : "btn btn-ghost sm"}
              aria-pressed={activeFlowMode === modeId}
              onClick={async () => {
                setActiveFlowMode(modeId);
                onTabChange(targetTab);
                await runAction(`切换创作入口：${label}`, () => apiJson("/api/workbench/flow/start", { method: "POST", body: JSON.stringify({ entryMode: modeId }) }));
              }}
            >{label}</button>
          ))}
        </div>
      </>}
      <div className="gc-row" style={{ padding: "4px 12px", gap: 8, flexWrap: "wrap", borderBottom: "1px solid var(--border-subtle, rgba(255,255,255,0.06))", alignItems: "center", fontSize: 11 }} aria-label="目标作用域与状态提示">
        <span className="gc-asset-chip" data-testid="wb-scope-badge">编辑范围 · {currentScope}</span>
        <span className="gc-asset-chip" data-testid="wb-lifecycle-badge">状态：{tab === "workbench" && modelProgress ? "制作中" : tab === "workbench" && !stageParts.length ? "待创建" : LIFECYCLE_LABELS[lifecycleState]}</span>
        <span className="gc-asset-chip" data-testid="wb-layer-badges">
          <span data-testid={editingCtx.activeDraftId ? "wb-draft-ref" : undefined}
            data-draft-id={editingCtx.activeDraftId || undefined} data-version={editingCtx.draftVersionId || undefined}>
            {editingCtx.source === "draft" && !stageDirty ? "本地草稿已保存" : "本地草稿未保存"}
          </span>
          {" · "}
          {stagePreviewFailed ? "3D 预览未就绪" : rendered.current === stageParts && stageParts.length > 0 ? "3D 预览已渲染" : "3D 预览待渲染"}
          {studioEnabled && <>
            {" · "}
            {tab === "vfx"
              ? (Object.values(vfxBindings).some((b) => b.status !== "detached") ? "已挂接 Studio" : "未挂接 Studio")
              : (lifecycleState === "applied" || lifecycleState === "verified" ? "已入场 Studio" : "未入场 Studio")}
            {" · "}
            {studioDirtyAfterWrite ? "工程未保存" : studioSavedConfirmed ? "工程已保存" : "工程状态待核"}
          </>}
        </span>
        {studioEnabled && studioDirtyAfterWrite && (
          <span style={{ color: "var(--warning, #fbbf24)" }} data-testid="wb-studio-save-hint">
            Studio 已改动但工程尚未保存，请在 Studio 中按 Ctrl+S 保存后复核
          </span>
        )}
      </div>
      {lastFailure && (
        <div role="alert" className="gc-notice" data-testid="wb-failure-banner" style={{ fontSize: 12, padding: "8px 12px", border: "1px solid rgba(248, 113, 113, 0.45)", background: "rgba(248, 113, 113, 0.12)", display: "flex", justifyContent: "space-between", gap: 10 }}>
          <div style={{ display: "grid", gap: 2 }}>
            <strong>{lastFailure.label} 未完成（{lastFailure.code}）</strong>
            <span>位置：{lastFailure.where} · 保住：{lastFailure.preserved}</span>
            <span>未执行：{lastFailure.notDone}</span>
            <span>下一步：{lastFailure.nextAction}</span>
          </div>
          <button type="button" className="btn btn-ghost sm" onClick={() => setLastFailure(null)}>关闭提示</button>
        </div>
      )}
      {agentJob ? <div role="status" className="gc-notice gc-wb-status"><progress aria-label="制作中" /> {agentJob.stage} · {agentJob.title}</div>
        : (modelProgress || statusMsg) && <div role="status" className="gc-notice gc-wb-status">{modelProgress || statusMsg}</div>}
      {historicalPreview && tab === "workbench" && (
        <div
          role="region"
          aria-label="历史版本只读预览"
          data-testid="wb-historical-preview-panel"
          style={{
            fontSize: 12,
            padding: "8px 12px",
            margin: "4px 12px",
            borderRadius: 8,
            border: "1px solid rgba(56, 189, 248, 0.45)",
            background: "rgba(15, 23, 42, 0.65)",
            display: "grid",
            gap: 6,
          }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ color: "#7dd3fc" }}>
              历史版本只读预览 · {historicalPreview.name} @ {historicalPreview.versionId}
              {historicalPreview.label ? `（${historicalPreview.label}）` : ""}
            </strong>
            <span style={{ opacity: 0.85, fontSize: 11 }}>
              当前最新：{historicalPreview.currentVersionId || "未知"} · {historicalPreview.parts.length} 个部件
            </span>
          </div>
          <div style={{ opacity: 0.82, fontSize: 11 }}>
            只读预览与当前编辑态分离，不会覆盖或回滚当前版本及未保存手改。
          </div>
          {studioEnabled && historicalPreview.studioPlacementPreflight?.compatible === false && (
            <div style={{ color: "#fde68a", fontSize: 11 }} data-testid="wb-history-preflight-warning">
              入场预检提示：{historicalPreview.studioPlacementPreflight.reason || "该历史版本暂不满足直接入场 Studio 条件"}
            </div>
          )}
          <div className="gc-row" style={{ gap: 6, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-primary sm"
              data-testid="wb-history-save-as-new"
              disabled={isActionBusy("history-save-as-new")}
              onClick={() => void runLockedAction("history-save-as-new", async () => {
                const dims = computePartsDimensions(historicalPreview.parts, historicalPreview.scaleXYZ || [1, 1, 1]);
                const res = await runAction("基于历史版本另存为新草稿", () =>
                  apiJson("/api/workbench/assets/draft", {
                    method: "POST",
                    body: JSON.stringify({
                      name: `${historicalPreview.name} (${historicalPreview.versionId})`,
                      category: historicalPreview.category || selectedModelSubcat || "props",
                      dimensions: dims,
                      scaleXYZ: historicalPreview.scaleXYZ || [1, 1, 1],
                      tintHex: historicalPreview.tintHex || "",
                      parts: historicalPreview.parts,
                      vfxSockets: historicalPreview.vfxSockets || [],
                      tags: ["from_history", historicalPreview.draftId, historicalPreview.versionId],
                    }),
                  })
                );
                if (res?.ok && res.draft?.draftId) {
                  setDrafts((prev) => [...prev.filter((item: any) => item.draftId !== res.draft.draftId), res.draft]);
                  setStatusMsg(`已基于 ${historicalPreview.versionId} 另存为新草稿 ${res.draft.draftId}（当前版本未改动）`);
                }
              })}
            >
              另存为新版本
            </button>
            {studioEnabled && <>
              <button
                type="button"
                className="btn btn-ghost sm"
                data-testid="wb-history-confirm-place"
                disabled={historicalPreview.studioPlacementPreflight?.compatible === false || isActionBusy("history-confirm-place")}
                onClick={() => void runLockedAction("history-confirm-place", async () => {
                  await runAction("确认将历史版本放入 Studio", () =>
                    apiJson("/api/workbench/flow/promote-to-map", {
                      method: "POST",
                      body: JSON.stringify({
                        draftId: historicalPreview.draftId,
                        draftVersionId: historicalPreview.versionId,
                        mode: "place",
                        position: [0, 0, 0],
                      }),
                    })
                  );
                })}
              >
                确认放入 Studio
              </button>
            </>}
            <button
              type="button"
              className="btn btn-ghost sm"
              data-testid="wb-history-close"
              onClick={() => setHistoricalPreview(null)}
            >
              关闭预览
            </button>
          </div>
        </div>
      )}
      {undoDraft?.revision === draftRevision && <button className="btn btn-ghost sm" onClick={() => {
        undoDraft.restore(); setUndoDraft(undefined); setStatusMsg("已撤销上一步预览修改");
      }}>撤销 Agent 预览修改</button>}
      {tab === "map" && (
        <div className="gc-scroll gc-layout-map">
          {pick && (
            <div className="gc-pick-bridge">
              <span className="gc-pick-path" title={pick.path}>已点选 · {pick.path.split(".").pop()}</span>
              <div className="gc-pick-btns">
                <button type="button" onClick={() => { onTabChange("workbench"); void pullStudioSnapshot(pick.path); }}>去建模修改</button>
                <button type="button" disabled={isActionBusy("extract-map-object")} onClick={() => void extractMapObjectToWorkbench(inspectedId || selectedIds[0] || pick.path.split(".").pop() || "")}>提取精修</button>
                <button type="button" onClick={() => { onTabChange("vfx"); void pullStudioSnapshot(pick.path); }}>加特效</button>
                <button type="button" onClick={() => onTabChange("entity")}>改实体数据</button>
              </div>
            </div>
          )}
          {placements.length > 0 && <section className="gc-map-section">
            <h4>俯视草稿 · {placements.length} 个落点 · 间距 ≥ {layout.minSpacing}</h4>
            <svg ref={mapView} viewBox="-42 -42 84 84" role="img" aria-label="地图落点预览"
              style={{ width: "100%", height: 200, background: "var(--tool-tint)", borderRadius: 12 }}>
              {placements.map(item => <circle key={item.objectId} cx={item.pos[0]} cy={item.pos[2]} r={1.5}
                fill={item.color || "#3b936b"} stroke="currentColor" strokeWidth={0.18}><title>{item.name} · {item.parts?.length ?? 0} 个部件</title></circle>)}
            </svg>
          </section>}
          <div className="gc-map-section">
            <h4>撒点与植树工具（80×80 · 道路/坡度/锁定避让）</h4>
            <div className="gc-row" style={{ flexWrap: "wrap", gap: 6 }}>
              <label style={{ fontSize: 12 }}>目标数量 <input type="number" min={1} max={120} value={layout.maxItems} onChange={event => {
                setLayout({ ...layout, maxItems: Math.max(1, Math.min(120, Math.round(Number(event.target.value) || 1))) });
                setPlacements([]);
                setScatterPlanId("");
                setScatterAssetVersions(null);
              }} style={{ width: 58 }} /></label>
              <label style={{ fontSize: 12 }}>最小间距 <input type="number" min={2} max={30} value={layout.minSpacing} onChange={event => {
                setLayout({ ...layout, minSpacing: Math.max(2, Math.min(30, Number(event.target.value) || 6)) });
                setPlacements([]);
                setScatterPlanId("");
                setScatterAssetVersions(null);
              }} style={{ width: 52 }} /></label>
              <label style={{ fontSize: 12 }}>Seed <input type="number" value={layout.seed} onChange={event => {
                setLayout({ ...layout, seed: Math.round(Number(event.target.value) || 1) });
                setPlacements([]);
                setScatterPlanId("");
                setScatterAssetVersions(null);
              }} style={{ width: 58 }} /></label>
              <button className="btn btn-primary sm" disabled={!layout.assetIds.length || !!agentJob} onClick={async () => {
                const preview = await runAction("预览营地撒点", () => apiJson("/api/map-editor/scatter/estimate", { method: "POST", body: JSON.stringify(mapPayload) }));
                if (preview?.placements) {
                  setPlacements(preview.placements);
                  setScatterPlanId(String(preview.planId || ""));
                  setScatterAssetVersions(preview.assetVersions && typeof preview.assetVersions === "object" ? preview.assetVersions : null);
                }
              }}>预览撒点</button>
              <button className="btn btn-ghost sm" disabled={!placements.length || !scatterPlanId || !!agentJob || isActionBusy("scatter-apply")} onClick={() => void runLockedAction("scatter-apply", () => runAction("提交撒点批次", () => apiJson("/api/map-editor/scatter/apply", { method: "POST", body: JSON.stringify({ planId: scatterPlanId, projectId: project, ...(scatterAssetVersions && Object.keys(scatterAssetVersions).length ? { assetVersions: scatterAssetVersions } : {}) }) })))}>写入 Studio</button>
            </div>
            <div style={{ fontSize: 11, color: "var(--ink-2)", marginTop: 6 }}>选择要撒播的资产</div>
            <div className="gc-row" style={{ flexWrap: "wrap", gap: 5, marginTop: 4 }}>
              {generatedMapAsset && <button type="button" className="btn btn-ghost sm"
                aria-pressed={layout.assetIds.includes(generatedMapAsset.id)}
                onClick={() => {
                  setLayout({ ...layout, assetIds: [generatedMapAsset.id] });
                  setPlacements([]); setScatterPlanId(""); setScatterAssetVersions(null);
                }}>原创素材 · {generatedMapAsset.parts.length} 部件</button>}
              {assets.slice(0, 16).map((a: any) => {
                const aid = String(a.assetId || a.id || "");
                const active = layout.assetIds.includes(aid);
                return (
                  <button
                    key={aid}
                    type="button"
                    className={active ? "btn btn-primary sm" : "btn btn-ghost sm"}
                    aria-pressed={active}
                    onClick={() => {
                      const nextIds = active
                        ? layout.assetIds.filter((id) => id !== aid)
                        : [...layout.assetIds.filter(id => id !== generatedMapAsset?.id), aid];
                      setLayout({ ...layout, assetIds: nextIds });
                      setPlacements([]);
                      setScatterPlanId("");
                      setScatterAssetVersions(null);
                    }}
                  >{a.proceduralType === "tree" ? `🌲 ${a.name}` : a.name}</button>
                );
              })}
            </div>
          </div>
          <div className="gc-map-section">
            <h4>素材库（{assets.length}）与批次撤销（{batches.length}）</h4>
            <div className="gc-chip-grid">
              {assets.slice(0, 12).map((a: any) => <span key={a.assetId} className="gc-asset-chip">{a.name} ({a.category})</span>)}
            </div>
            <div className="gc-row" style={{ marginTop: 8 }}>
              <button className="btn btn-ghost sm" disabled={!undoBatch} onClick={() => runAction("整批撤销", () => apiJson("/api/map-editor/undo", { method: "POST", body: JSON.stringify({ batchId: undoBatch?.batchId || "", projectId: project }) }))}>整批撤销</button>
              <button className="btn btn-ghost sm" disabled={!undoBatch} onClick={() => runAction("跳过冲突撤销", () => apiJson("/api/map-editor/undo", { method: "POST", body: JSON.stringify({ batchId: undoBatch?.batchId || "", projectId: project, skipConflicts: true }) }))}>跳过冲突撤销</button>
            </div>
            {recentBatch && (() => {
              const statusLabels: Record<string, string> = {
                committed: "已核对",
                partially_undone: "部分撤销",
                undone: "已撤销",
                uncertain: "待核对",
                failed: "失败",
                pending: "待提交",
              };
              const label = recentBatch.label || recentBatch.batchId || "未命名批次";
              const st = statusLabels[String(recentBatch.status || "")] || String(recentBatch.status || "未知");
              const objectIds: string[] = Array.isArray(recentBatch.objectIds) ? recentBatch.objectIds : [];
              const removedSet = new Set<string>(Array.isArray(recentBatch.removedIds) ? recentBatch.removedIds : []);
              const refsById = new Map<string, any>();
              if (Array.isArray(recentBatch.instanceRefs)) {
                for (const ref of recentBatch.instanceRefs) {
                  if (ref && ref.objectId) refsById.set(String(ref.objectId), ref);
                }
              }
              return (
                <div style={{ fontSize: 11, color: "var(--ink-2)", marginTop: 4 }}>
                  <div>最近批次：{label} · {st} {objectIds.length} 件</div>
                  {objectIds.length > 0 && (
                    <div className="gc-chip-grid" style={{ marginTop: 6 }} aria-label="投放对象单件撤销列表">
                      {objectIds.slice(0, 12).map((oid: string) => {
                        const ref = refsById.get(oid);
                        const itemName = String(ref?.name || ref?.assetName || oid);
                        const isRemoved = removedSet.has(oid) || recentBatch.status === "undone";
                        return (
                          <span key={oid} className="gc-asset-chip" style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                            <span>{itemName}</span>
                            <button
                              type="button"
                              className="btn btn-ghost sm"
                              disabled={isRemoved}
                              style={{ padding: "1px 6px", fontSize: 10 }}
                              aria-label={`单独撤销 ${itemName}`}
                              onClick={() => runAction(
                                `单独撤销 ${itemName}`,
                                () => apiJson("/api/map-editor/undo-batch-item", {
                                  method: "POST",
                                  body: JSON.stringify({
                                    batchId: recentBatch.batchId || "",
                                    objectId: oid,
                                    projectId: project,
                                  }),
                                }),
                              )}
                            >
                              {isRemoved ? "已撤" : "单件撤销"}
                            </button>
                          </span>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })()}
            <div className="gc-row" style={{ marginTop: 6 }}>
              <button className="btn btn-ghost sm" disabled={!undoBatch} onClick={() => runAction("批量撤销(2步)", () => apiJson("/api/map-editor/undo-batches", { method: "POST", body: JSON.stringify({ count: 2, skipConflicts: true }) }))}>批量撤销</button>
              <button className="btn btn-ghost sm" onClick={() => runAction("重做上一批次", () => apiJson("/api/map-editor/redo", { method: "POST" }))}>重做批次</button>
            </div>
          </div>
          <div className="gc-map-section">
            <h4>地形雕刻与空间验证（15 项关卡/光照小分类）</h4>
            {mapCatalog?.subcategories && (
              <div className="gc-chip-grid" style={{ marginBottom: 8 }}>
                {mapCatalog.subcategories.map((sc: any) => <span key={sc.id} className="gc-asset-chip">{sc.label}</span>)}
              </div>
            )}
            <div className="gc-row" style={{ flexWrap: "wrap", gap: 6 }}>
              <select aria-label="地形笔刷" value={terrainOp} onChange={(e) => setTerrainOp(e.target.value)}>
                <option value="raise">抬升地形</option>
                <option value="lower">下凹/挖坑</option>
                <option value="flatten">平整台地</option>
                <option value="smooth">平滑过渡</option>
                <option value="paint_biome">生态地表绘制</option>
                <option value="carve_path">雕刻道路</option>
              </select>
              <select aria-label="地表材质" value={terrainMat} onChange={(e) => setTerrainMat(e.target.value)}>
                <option value="Grass">Grass</option>
                <option value="Rock">Rock</option>
                <option value="Sand">Sand</option>
                <option value="Snow">Snow</option>
                <option value="Mud">Mud</option>
                <option value="Cobblestone">Cobblestone</option>
              </select>
              <button className="btn btn-primary sm" onClick={() => runAction("执行地形雕刻", () => apiJson("/api/map-editor/terrain/sculpt", { method: "POST", body: JSON.stringify({ op: terrainOp, center: [0, 0, 0], radius: 18, height: 6, material: terrainMat }) }))}>执行雕刻</button>
              <button className="btn btn-ghost sm" onClick={() => runAction("撤销地形操作", () => apiJson("/api/map-editor/terrain/undo", { method: "POST", body: JSON.stringify({}) }))}>撤销地形</button>
              <button className="btn btn-ghost sm" onClick={async () => {
                const res = await runAction("空间布局验证", () => apiJson("/api/map-editor/validate-spatial", { method: "POST", body: JSON.stringify({}) }));
                if (res?.ok !== undefined) setSpatialAudit(res);
              }}>空间验证</button>
            </div>
            {spatialAudit && <div style={{ fontSize: 11, color: "var(--ink-2)", marginTop: 6 }}>空间健康分：{spatialAudit.score}/100 · 问题数：{spatialAudit.issueCount ?? (spatialAudit.issues?.length || 0)}</div>}
          </div>
        </div>
      )}
      {workbenchMounted && (
        <div className="gc-layout-3col" hidden={tab !== "workbench"}>
          {showManualPanels && (
            <section className="gc-panel-col">
              <h4>部件大纲与资产</h4>
              {studioEnabled && <>
                <div className="gc-row">
                  <button className="btn btn-primary sm" onClick={() => pullStudioSnapshot("", "", true)}>拉取 Studio 选中</button>
                </div>
              </>}
              <div className="gc-row" style={{ flexWrap: "wrap", gap: 4, marginTop: 6 }} aria-label="部件快速编辑工具栏">
                <select aria-label="新增部件形状" value={newPartShape} onChange={(e) => setNewPartShape(e.target.value as any)} style={{ fontSize: 11 }}>
                  <option value="block">方块</option>
                  <option value="ball">球体</option>
                  <option value="cylinder">圆柱</option>
                  <option value="cone">圆锥</option>
                  <option value="wedge">楔形</option>
                </select>
                <button type="button" className="btn btn-ghost sm" onClick={() => handleAddPart()}>+ 部件</button>
                <button type="button" className="btn btn-ghost sm" disabled={!selectedPart} onClick={handleDuplicatePart}>复制</button>
                <button type="button" className="btn btn-ghost sm" disabled={!selectedPart} onClick={handleMirrorPartX}>X镜像</button>
                <button type="button" className="btn btn-ghost sm" onClick={handleGroundSnap}>贴地</button>
                <button type="button" className="btn btn-ghost sm" disabled={!selectedPart || stageParts.length <= 1} onClick={handleDeletePart}>删除</button>
                <button type="button" className="btn btn-ghost sm" disabled={!modelUndoStack.length} onClick={undoModelEdit}>撤销</button>
                <button type="button" className="btn btn-ghost sm" disabled={!modelRedoStack.length} onClick={redoModelEdit}>重做</button>
              </div>
              {loadError && (
                <div className="gc-notice" style={{ fontSize: 11 }}>{loadError}</div>
              )}
              {loadedTarget && (
                <div className="gc-notice" style={{ fontSize: 11 }}>
                  {loadedTarget.truncated
                    ? `只读预览（${loadedTarget.name} · 共 ${loadedTarget.totalPartCount || loadedTarget.partCount} 部件，超过 64 截断）：已禁止写回实机`
                    : loadedTarget.hasDuplicateNames
                      ? `只读预览（${loadedTarget.name} · 存在同名部件）：已禁止按名称原位写回`
                      : loadedTarget.isSingleMesh
                        ? `单一 MeshPart（${loadedTarget.name}）：仅支持整体缩放/染色或整件替换，不支持拆分局部部件`
                        : `多部件 ${loadedTarget.className}（${loadedTarget.name} · ${stageParts.length} 部件）：支持单部件精修并原位放回`}
                </div>
              )}
              <div className="gc-tree-list">
                {stageParts.map((pt) => (
                  <button key={pt.name} type="button" className="gc-tree-item" aria-pressed={selectedPartName === pt.name} onClick={() => setSelectedPartNameSync((cur) => cur === pt.name ? "" : pt.name)}>
                    <span className="gc-swatch" style={{ background: pt.color }} /><span>{pt.name}</span><small>{PART_LABELS[pt.shape || "block"] || "部件"}</small>
                  </button>
                ))}
              </div>
              <div className="gc-row" style={{ justifyContent: "space-between", alignItems: "center" }}>
                <h4 style={{ margin: 0 }}>挂点 ({stageSockets.length}) · 草稿 ({drafts.length})</h4>
                <button type="button" className="btn btn-ghost sm" onClick={handleAddSocket}>+ 挂点</button>
              </div>
              <div className="gc-chip-grid">
                {stageSockets.map((sk) => (
                  <span key={sk.name} className="gc-asset-chip" style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                    ● {sk.name}
                    <button type="button" aria-label={`移除挂点 ${sk.name}`} onClick={() => handleRemoveSocket(sk.name)} style={{ border: "none", background: "transparent", color: "inherit", cursor: "pointer", padding: "0 2px", fontSize: 11 }}>×</button>
                  </span>
                ))}
              </div>
              <button className="btn btn-ghost sm" disabled={!stageParts.length} onClick={async () => {
                const curParts = stagePartsRef.current;
                const curSel = selectedPartNameRef.current;
                const curTint = tintHexRef.current;
                const curScale = scaleXYZRef.current;
                const effectiveParts = curParts.map((p) =>
                  curTint && (!curSel || curSel === p.name) ? { ...p, color: curTint } : p
                );
                const dims = computePartsDimensions(effectiveParts, curScale);
                const res = await runAction("新建模型草稿", () => apiJson("/api/workbench/assets/draft", { method: "POST", body: JSON.stringify({ projectId: project, name: loadedTarget?.name || stageTitle.split(" ")[0] || "CustomAsset", category: selectedModelSubcat || "prop", dimensions: dims, scaleXYZ: curScale, tintHex: curTint, parts: effectiveParts, loadedTarget, vfxSockets: stageSockets }) }));
                if (res?.ok && res.draft?.draftId) {
                  clearParametricOverlay();
                  setLegacyDraftIdSync("");
                  setStageDirtySync(false);
                  bumpEditingContext({ source: "draft", activeDraftId: String(res.draft.draftId), draftVersionId: res.draft.versionId ? String(res.draft.versionId) : null, targetObjectId: null });
                  setLoadedTarget(null);
                }
                refreshAll();
              }}>保存为草稿{stageDirty ? " *" : ""}</button>
              {stageDirty && (
                <div className="gc-notice" style={{ fontSize: 11, marginTop: 4 }} data-testid="stage-dirty-indicator">
                  {studioEnabled ? "有未保存的本地修改 · 投放、写回或导出前将自动保存为新草稿版本" : "有未保存的修改，请保存为草稿。"}
                </div>
              )}
            </section>
          )}
          <section className="gc-stage-col">
            {previous?.after === stageParts && !tintHex && <button className="btn btn-ghost sm" onClick={() => {
              if (modelUndoStack.length > 0) {
                const top = modelUndoStack[modelUndoStack.length - 1];
                if (top.parts === previous.before || (previous.jobId && top.jobId === previous.jobId)) {
                  undoModelEdit();
                  setPrevious(null);
                  setStatusMsg("已撤销上次 Agent 预览修改");
                  return;
                }
              }
              setStagePartsSync(previous.before); setSelectedPartNameSync(previous.selection); setTintHexSync(previous.tint);
              setPreviousSync(null); setStatusMsg("已撤销上次 Agent 预览修改");
            }}>撤销 Agent 预览修改</button>}
            {studioEnabled && tab === "workbench" && activeDraftPreflight && !activeDraftPreflight.compatible && (
              <div
                role="alert"
                data-testid="wb-placement-preflight-alert"
                style={{
                  padding: "6px 10px",
                  marginBottom: 6,
                  borderRadius: 8,
                  border: "1px solid rgba(245, 158, 11, 0.45)",
                  background: "rgba(245, 158, 11, 0.12)",
                  color: "#fde68a",
                  fontSize: 11.5,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                  flexWrap: "wrap",
                }}
              >
                <span>
                  入场预检：{activeDraftPreflight.exceedsPartLimit ? `部件数 ${activeDraftPreflight.partCount}/${activeDraftPreflight.maxParts} 超限` : ""}
                  {activeDraftPreflight.exceedsPartLimit && activeDraftPreflight.unsupportedShapes?.length ? "；" : ""}
                  {activeDraftPreflight.unsupportedShapes?.length ? `不支持形状：${activeDraftPreflight.unsupportedShapes.join("、")}` : ""}
                  {activeDraftPreflight.reason ? ` · ${activeDraftPreflight.reason}` : ""}
                  （已完整保留本地草稿，不会静默截断或替换）
                </span>
              </div>
            )}
            {stagePreviewFailed && (
              <div
                role="alert"
                data-testid="wb-preview-retry-bar"
                style={{
                  padding: "6px 10px",
                  marginBottom: 6,
                  borderRadius: 8,
                  border: "1px solid rgba(248, 113, 113, 0.42)",
                  background: "rgba(248, 113, 113, 0.12)",
                  color: "#fecaca",
                  fontSize: 11.5,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                }}
              >
                <span>3D 预览尚未确认渲染完成。</span>
                <button
                  type="button"
                  className="btn btn-ghost sm"
                  data-testid="wb-btn-retry-preview"
                  onClick={() => {
                    setStagePreviewFailed(false);
                    setModelLoad((n) => n + 1);
                    setStageReloadSeq((n) => n + 1);
                    if (editingCtx.source === "draft" && editingCtx.activeDraftId) {
                      setStatusMsg("正在重新打开并渲染当前草稿预览…");
                    }
                  }}
                >
                  重新打开 / 重试预览
                </button>
              </div>
            )}
            <RenderStage3D key={`modeling-${stageReloadSeq}`} active={tab === "workbench"} mode="modeling" emptyMessage={modelProgress ? "正在等待后台返回首批部件…" : undefined} fitOnLoad={modelLoad} title={loadedTarget ? `${loadedTarget.name} (${stageParts.length} 部件)` : stageTitle} parts={stageParts} sockets={stageSockets} selectedPartName={selectedPartName} onSelectPart={setSelectedPartNameSync} onTransformPart={handleTransformPart} scaleVec={scaleXYZ} tintHex={tintHex || undefined} toonProfile={activeDraftToonProfile} materials={activeDraftMaterials} stageCommand={localStageCmd ?? (commandEvent && viewActions.has(commandEvent.action) ? commandEvent : null)} onFrameCaptured={handleStageFrame} onRendered={(parts, meta) => { rendered.current = parts; renderMetaRef.current = meta || null; setStagePreviewFailed(false); }} />
          </section>
          {showManualPanels && (
            <section className="gc-panel-col">
              {selectedPart ? (
                <div style={{ border: "1px solid var(--line, rgba(255,255,255,0.1))", borderRadius: 8, padding: 8, marginBottom: 10 }} aria-label="单部件精修面板">
                  <h4 style={{ marginTop: 0 }}>单部件精修 · {selectedPart.name}</h4>
                  <div className="gc-row" style={{ gap: 6, marginBottom: 6 }}>
                    <label style={{ fontSize: 11, flex: 1 }}>名称 <input aria-label="部件名称" value={selectedPart.name} onChange={(e) => handleUpdateSelectedPart({ name: e.target.value })} style={{ width: "100%" }} /></label>
                    <label style={{ fontSize: 11 }}>形状
                      <select aria-label="部件形状" value={selectedPart.shape || "block"} onChange={(e) => handleUpdateSelectedPart({ shape: e.target.value })}>
                        <option value="block">方块</option>
                        <option value="ball">球体</option>
                        <option value="cylinder">圆柱</option>
                        <option value="cone">圆锥</option>
                        <option value="wedge">楔形</option>
                      </select>
                    </label>
                  </div>
                  <div className="gc-row" style={{ gap: 6, marginBottom: 6, alignItems: "center" }}>
                    <label style={{ fontSize: 11 }}>颜色 <input aria-label="部件颜色" type="color" value={selectedPart.color || "#94a3b8"} onChange={(e) => handleUpdateSelectedPart({ color: e.target.value })} /></label>
                    <label style={{ fontSize: 11, flex: 1 }}>材质
                      <select aria-label="部件材质" value={selectedPart.material || "SmoothPlastic"} onChange={(e) => handleUpdateSelectedPart({ material: e.target.value })} style={{ width: "100%" }}>
                        {["SmoothPlastic", "Plastic", "Wood", "WoodPlanks", "Metal", "Slate", "Concrete", "Neon", "Glass", "Grass", "Fabric"].map((m) => (
                          <option key={m} value={m}>{m}</option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <label className="gc-slider-row"><span>透明度 ({(selectedPart.transparency ?? 0).toFixed(2)})</span><input aria-label="部件透明度" type="range" min={0} max={0.95} step={0.05} value={selectedPart.transparency ?? 0} onChange={(e) => handleUpdateSelectedPart({ transparency: Number(e.target.value) })} /></label>
                  <div style={{ fontSize: 11, opacity: 0.8, marginTop: 4 }}>位置 (X / Y / Z)</div>
                  <div className="gc-row" style={{ gap: 4, marginBottom: 4 }}>
                    {(["X", "Y", "Z"] as const).map((axis, i) => (
                      <input key={axis} aria-label={`部件位置${axis}`} type="number" step={0.1} value={Number((selectedPart.pos[i] ?? 0).toFixed(2))} onChange={(e) => {
                        const nextPos: [number, number, number] = [...selectedPart.pos] as [number, number, number];
                        nextPos[i] = Number(e.target.value) || 0;
                        handleUpdateSelectedPart({ pos: nextPos });
                      }} style={{ width: "32%" }} />
                    ))}
                  </div>
                  <div style={{ fontSize: 11, opacity: 0.8 }}>尺寸 (W / H / D)</div>
                  <div className="gc-row" style={{ gap: 4, marginBottom: 4 }}>
                    {(["W", "H", "D"] as const).map((dim, i) => (
                      <input key={dim} aria-label={`部件尺寸${dim}`} type="number" min={0.05} step={0.1} value={Number((selectedPart.size[i] ?? 1).toFixed(2))} onChange={(e) => {
                        const nextSize: [number, number, number] = [...selectedPart.size] as [number, number, number];
                        nextSize[i] = Math.max(0.05, Number(e.target.value) || 0.05);
                        handleUpdateSelectedPart({ size: nextSize });
                      }} style={{ width: "32%" }} />
                    ))}
                  </div>
                  <div style={{ fontSize: 11, opacity: 0.8 }}>旋转角度 (RX / RY / RZ°)</div>
                  <div className="gc-row" style={{ gap: 4 }}>
                    {(["RX", "RY", "RZ"] as const).map((rotAxis, i) => (
                      <input key={rotAxis} aria-label={`部件旋转${rotAxis}`} type="number" step={5} value={Math.round(((selectedPart.rot?.[i] ?? 0) * 180) / Math.PI)} onChange={(e) => {
                        const cur = selectedPart.rot ? [...selectedPart.rot] : [0, 0, 0];
                        cur[i] = ((Number(e.target.value) || 0) * Math.PI) / 180;
                        handleUpdateSelectedPart({ rot: cur as [number, number, number] });
                      }} style={{ width: "32%" }} />
                    ))}
                  </div>
                </div>
              ) : (
                <div style={{ fontSize: 11, color: "var(--ink-2)", marginBottom: 8 }}>提示：点击左侧部件大纲或 3D 舞台中的部件，即可精修单个部件的位置、尺寸、旋转、形状与材质。</div>
              )}
              <h4>{studioEnabled ? "造型精修（先试测，再替换）" : "造型精修"}</h4>
              <label className="gc-slider-row"><span>宽度 X ({scaleXYZ[0].toFixed(2)})</span><input type="range" min={0.4} max={2.2} step={0.05} value={scaleXYZ[0]} onChange={(e) => { setScaleXYZSync([Number(e.target.value), scaleXYZ[1], scaleXYZ[2]]); setStageDirtySync(true); }} /></label>
              <label className="gc-slider-row"><span>高度 Y ({scaleXYZ[1].toFixed(2)})</span><input type="range" min={0.4} max={2.2} step={0.05} value={scaleXYZ[1]} onChange={(e) => { setScaleXYZSync([scaleXYZ[0], Number(e.target.value), scaleXYZ[2]]); setStageDirtySync(true); }} /></label>
              <label className="gc-slider-row"><span>纵深 Z ({scaleXYZ[2].toFixed(2)})</span><input type="range" min={0.4} max={2.2} step={0.05} value={scaleXYZ[2]} onChange={(e) => { setScaleXYZSync([scaleXYZ[0], scaleXYZ[1], Number(e.target.value)]); setStageDirtySync(true); }} /></label>
              <label className="gc-slider-row"><span>部件/整体染色</span><input type="color" value={tintHex || "#52b788"} onChange={(e) => { setTintHexSync(e.target.value); setStageDirtySync(true); }} /><button type="button" onClick={() => { setTintHexSync(""); setStageDirtySync(true); }}>还原</button></label>
              {studioEnabled && <>
                <h4>同步回 Studio 实机</h4>
                <input aria-label="目标物件 ID" value={targetIds} onChange={(e) => setTargetIds(e.target.value)} placeholder="Studio 物件 ID（可逗号分隔）" />
                <select value={replaceScope} onChange={(e) => setReplaceScope(e.target.value as any)}>
                  <option value="instance_only">仅替换当前物件</option>
                  <option value="selected_references">替换选中同类</option>
                </select>
                <div className="gc-row">
                  {(() => {
                    const targetKey = loadedTarget ? (loadedTarget.objectId || loadedTarget.path) : "";
                    const activeReplacementId = targetKey ? (targetReplacements[targetKey] || "") : "";
                    const blockedReadOnly = loadingModel || Boolean(loadError) || Boolean(loadedTarget?.truncated) || Boolean(loadedTarget?.hasDuplicateNames);
                    return (
                      <>
                        <button className="btn btn-primary sm" disabled={blockedReadOnly || isActionBusy("apply-stage-parts") || isActionBusy("replace-in-place") || editingCtx.projectId !== project || (!(loadedTarget && editingCtx.source === "studio" && replaceScope === "instance_only") && (!(editingCtx.source === "draft" && editingCtx.activeDraftId) || !selectedIds.length))} onClick={async () => {
                          if (loadedTarget && editingCtx.source === "studio" && replaceScope === "instance_only") {
                            await runLockedAction("apply-stage-parts", async () => {
                            const res = await runAction("多部件原位写回实机", () => apiJson("/api/workbench/assets/apply-stage-parts", {
                              method: "POST",
                              body: JSON.stringify({
                                targetObjectId: loadedTarget.objectId || selectedIds[0] || "",
                                targetPath: loadedTarget.path || "",
                                parts: stageParts,
                                sockets: stageSockets,
                                scaleXYZ,
                                tintHex,
                                selectedPartName,
                                scope: "instance_only",
                                registerToLibrary: true,
                                assetName: loadedTarget.name || stageTitle,
                                baselineVersionId: loadedTarget.baselineVersionId || undefined,
                                expectedStudioId: loadedTarget.studioId || undefined,
                              }),
                            }));
                            if (res?.ok && res.replacementId && targetKey) {
                              setTargetReplacements((prev) => ({ ...prev, [targetKey]: String(res.replacementId) }));
                            }
                            if (res?.ok && res.baselineVersionId) {
                              setLoadedTarget((prev) => prev ? {
                                ...prev,
                                baselineVersionId: String(res.baselineVersionId),
                                studioId: res.studioId ? String(res.studioId) : prev.studioId,
                              } : prev);
                            }
                            });
                          } else {
                            await runLockedAction("replace-in-place", async () => {
                            const res = await runAction("原地替换回实机", () => apiJson("/api/workbench/assets/replace-in-place", {
                              method: "POST",
                              body: JSON.stringify({
                                targetObjectIds: selectedIds,
                                draftId: editingCtx.source === "draft" ? (editingCtx.activeDraftId || "") : "",
                                scope: replaceScope,
                                registerToLibrary: true,
                                expectedStudioId: loadedTarget?.studioId || undefined,
                              }),
                            }));
                            if (res?.ok && res.replacementId && targetKey) {
                              setTargetReplacements((prev) => ({ ...prev, [targetKey]: String(res.replacementId) }));
                            }
                            });
                          }
                        }}>应用并替换回实机</button>
                        <button className="btn btn-ghost sm" disabled={loadingModel || (Boolean(loadedTarget) && !activeReplacementId)} onClick={async () => {
                          const body = loadedTarget
                            ? { replacementId: activeReplacementId, targetObjectId: loadedTarget.objectId || "", targetPath: loadedTarget.path || "" }
                            : {};
                          const res = await runAction("回滚上一版", () => apiJson("/api/workbench/assets/rollback", { method: "POST", body: JSON.stringify(body) }));
                          if (res?.ok && targetKey) {
                            setTargetReplacements((prev) => {
                              const next = { ...prev };
                              delete next[targetKey];
                              return next;
                            });
                          }
                        }}>回滚</button>
                      </>
                    );
                  })()}
                </div>
              </>}
              <div style={{ marginTop: 12, borderTop: "1px solid var(--line)", paddingTop: 10 }}>
                <h4>模型分类与版本</h4>
                <div className="gc-row" style={{ flexWrap: "wrap", gap: 6, marginBottom: 6 }}>
                  <select aria-label="建模小分类" value={selectedModelSubcat} onChange={(e) => setSelectedModelSubcat(e.target.value)}>
                    {(assetCatalog?.subcategories || [{ id: "props", label: "通用场景道具" }]).map((sc: any) => (
                      <option key={sc.id} value={sc.id}>{sc.label}</option>
                    ))}
                  </select>
                </div>
                {(() => {
                  const activeDraftId = editingCtx.source === "draft" ? (editingCtx.activeDraftId || "") : "";
                  return (
                    <div className="gc-row" style={{ flexWrap: "wrap", gap: 6 }}>
                      {studioEnabled && <>
                        <button
                          type="button"
                          className="btn btn-primary sm"
                          disabled={!activeDraftId || readingDraft || loadingModel || persistingDraft || isActionBusy("register-draft")}
                          onClick={() => void runLockedAction("register-draft", async () => {
                            const saved = await persistDirtyDraftIfNeeded(activeDraftId, { actionLabel: "保存模型修改为新草稿版本" });
                            if (!saved.ok) return;
                            const res = await runAction("模型入库并前往地图", () => apiJson("/api/workbench/flow/promote-to-map", {
                              method: "POST",
                              body: JSON.stringify({ draftId: saved.draftId, draftVersionId: saved.draftVersionId || undefined, mode: "register" }),
                            }));
                            if (res?.ok && res.assetId) {
                              setLayout((prev) => ({ ...prev, assetIds: [String(res.assetId)] }));
                              setPlacements([]);
                              setScatterPlanId("");
                              setScatterAssetVersions(null);
                              onTabChange("map");
                            }
                          })}
                        >入库并前往地图</button>
                      </>}
                      <button className="btn btn-ghost sm" disabled={!activeDraftId || persistingDraft} onClick={async () => {
                        if (stageDirtyRef.current) {
                          await persistDirtyDraftIfNeeded(activeDraftId, { actionLabel: "保存版本快照", versionLabel: `snapshot_${selectedModelSubcat}` });
                          return;
                        }
                        const saved = await runAction("保存版本快照", () => apiJson(`/api/workbench/assets/${encodeURIComponent(activeDraftId)}/versions/save`, { method: "POST", body: JSON.stringify({ label: `snapshot_${selectedModelSubcat}`, expectedVersionId: editingCtxRef.current.draftVersionId || undefined }) }));
                        if (saved?.ok && saved.versionId && editingCtxRef.current.activeDraftId === activeDraftId) {
                          bumpEditingContext({ draftVersionId: saved.versionId });
                        }
                      }}>保存快照</button>
                      <button className="btn btn-ghost sm" disabled={!activeDraftId} onClick={() => runAction("切换版本锁定", () => apiJson(`/api/workbench/assets/${activeDraftId}/versions/lock`, { method: "POST", body: JSON.stringify({ locked: true, reason: "工作台手动保护" }) }))}>版本锁定</button>
                      <button className="btn btn-ghost sm" disabled={!activeDraftId} onClick={() => runAction("校验骨骼与挂点", () => apiJson(`/api/workbench/assets/${activeDraftId}/rig/validate`))}>骨骼校验</button>
                      <button className="btn btn-ghost sm" disabled={!activeDraftId || persistingDraft || isActionBusy("export-bundle")} onClick={() => void runLockedAction("export-bundle", async () => {
                        const saved = await persistDirtyDraftIfNeeded(activeDraftId, { actionLabel: "导出前保存本地修改为新草稿版本" });
                        if (!saved.ok) return;
                        await runAction("导出往返资产包", () => apiJson(`/api/workbench/assets/${saved.draftId}/export`));
                      })}>导出往返包</button>
                      {studioEnabled && <>
                        <button className="btn btn-primary sm" disabled={!activeDraftId || readingDraft || loadingModel || persistingDraft || isActionBusy("promote-place")} onClick={() => void runLockedAction("promote-place", async () => {
                          const saved = await persistDirtyDraftIfNeeded(activeDraftId, { actionLabel: "投放前保存本地修改为新草稿版本" });
                          if (!saved.ok) return;
                          await runAction("入库并投放地图", () => apiJson("/api/workbench/flow/promote-to-map", { method: "POST", body: JSON.stringify({ draftId: saved.draftId, draftVersionId: saved.draftVersionId || undefined, mode: "place", position: [0, 0, 0] }) }));
                        })}>入库投放地图</button>
                        <button className="btn btn-ghost sm" disabled={!activeDraftId || readingDraft || loadingModel || persistingDraft || isActionBusy("promote-scatter")} onClick={() => void runLockedAction("promote-scatter", async () => {
                          const saved = await persistDirtyDraftIfNeeded(activeDraftId, { actionLabel: "撒播前保存本地修改为新草稿版本" });
                          if (!saved.ok) return;
                          await runAction("入库并撒播成林", () => apiJson("/api/workbench/flow/promote-to-map", { method: "POST", body: JSON.stringify({ draftId: saved.draftId, draftVersionId: saved.draftVersionId || undefined, mode: "scatter", maxItems: 8, minSpacing: 6 }) }));
                        })}>撒播进地图</button>
                        <button className="btn btn-ghost sm" disabled={!activeDraftId || readingDraft || loadingModel || persistingDraft || isActionBusy("writeback")} onClick={() => void runLockedAction("writeback", async () => {
                          const saved = await persistDirtyDraftIfNeeded(activeDraftId, { actionLabel: "写回前保存本地修改为新草稿版本" });
                          if (!saved.ok) return;
                          const wbScope = replaceScope === "instance_only" ? "single" : "selected_references";
                          const idemKey = `wb_${saved.draftId}_${saved.draftVersionId || "cur"}_${selectedIds.join(",") || "auto"}`;
                          const res = await runAction("精修原位写回地图", () => apiJson("/api/workbench/flow/writeback", { method: "POST", body: JSON.stringify({ draftId: saved.draftId, draftVersionId: saved.draftVersionId || undefined, projectId: project, scope: wbScope, idempotencyKey: idemKey, ...(selectedIds.length ? { targetObjectIds: selectedIds } : {}) }) }));
                          if (res?.ok && res.replacementId) {
                            const oid = String((Array.isArray(res.targetObjectIds) && res.targetObjectIds[0]) || selectedIds[0] || "");
                            if (oid) setLastWritebackInfo({ objectId: oid, replacementId: String(res.replacementId) });
                          }
                        })}>写回地图</button>
                        {lastWritebackInfo && (
                          <button className="btn btn-ghost sm" disabled={isActionBusy("undo-instance-edit")} onClick={() => void runLockedAction("undo-instance-edit", async () => {
                            const res = await runAction("撤销实例修改", () => apiJson("/api/workbench/flow/undo-instance-edit", { method: "POST", body: JSON.stringify({ objectId: lastWritebackInfo.objectId, replacementId: lastWritebackInfo.replacementId, expectedStudioId: loadedTarget?.studioId || undefined, projectId: project }) }));
                            if (res?.ok) setLastWritebackInfo(null);
                          })}>撤销实例修改</button>
                        )}
                      </>}
                      <button className="btn btn-ghost sm" disabled={!activeDraftId} onClick={async () => {
                        const res = await runAction("资产质量审计", () => apiJson(`/api/workbench/assets/${activeDraftId}/audit`));
                        if (res?.score !== undefined) setAssetAudit(res);
                      }}>质量审计</button>
                    </div>
                  );
                })()}
                {assetAudit && <div style={{ fontSize: 11, color: "var(--ink-2)", marginTop: 6 }}>资产质量分：{assetAudit.score}/100 · 错误 {assetAudit.errorCount} / 警告 {assetAudit.warningCount}</div>}
              </div>
            </section>
          )}
        </div>
      )}
      {tab === "vfx" && (
        <div className="gc-layout-vfx">
          <div className="gc-layout-vfx-main">
            {showManualPanels && (
              <section className="gc-panel-col">
                <h4><Layers size={13} /> 分层特效</h4>
                <div className="gc-vfx-layer">
                  <label><input type="checkbox" checked={vfxState.layers.core.enabled} onChange={(e) => setVfxState((s) => ({ ...s, layers: { ...s.layers, core: { ...s.layers.core, enabled: e.target.checked } } }))} /> 核心焰心</label>
                  <input type="color" value={vfxState.layers.core.color} onChange={(e) => setVfxState((s) => ({ ...s, layers: { ...s.layers, core: { ...s.layers.core, color: e.target.value } } }))} />
                  <input type="range" min={0.4} max={2.0} step={0.1} value={vfxState.layers.core.intensity} onChange={(e) => setVfxState((s) => ({ ...s, layers: { ...s.layers, core: { ...s.layers.core, intensity: Number(e.target.value) } } }))} />
                </div>
                <div className="gc-vfx-layer">
                  <label><input type="checkbox" checked={vfxState.layers.sparks.enabled} onChange={(e) => setVfxState((s) => ({ ...s, layers: { ...s.layers, sparks: { ...s.layers.sparks, enabled: e.target.checked } } }))} /> 飘散火星</label>
                  <input type="color" value={vfxState.layers.sparks.color} onChange={(e) => setVfxState((s) => ({ ...s, layers: { ...s.layers, sparks: { ...s.layers.sparks, color: e.target.value } } }))} />
                  <input type="range" min={8} max={70} step={2} value={vfxState.layers.sparks.rate} onChange={(e) => setVfxState((s) => ({ ...s, layers: { ...s.layers, sparks: { ...s.layers.sparks, rate: Number(e.target.value) } } }))} />
                </div>
                <div className="gc-vfx-layer">
                  <label><input type="checkbox" checked={vfxState.layers.smoke.enabled} onChange={(e) => setVfxState((s) => ({ ...s, layers: { ...s.layers, smoke: { ...s.layers.smoke, enabled: e.target.checked } } }))} /> 轻烟层 ({vfxState.layers.smoke.opacity.toFixed(2)})</label>
                  <input type="range" min={0.05} max={1} step={0.05} value={vfxState.layers.smoke.opacity} onChange={(e) => {
                    const v = Number(e.target.value);
                    setVfxState((s) => ({ ...s, layers: { ...s.layers, smoke: { ...s.layers.smoke, opacity: v } } }));
                  }} />
                </div>
                <div className="gc-vfx-layer">
                  <label><input type="checkbox" checked={vfxState.layers.light.enabled} onChange={(e) => setVfxState((s) => ({ ...s, layers: { ...s.layers, light: { ...s.layers.light, enabled: e.target.checked } } }))} /> 暖光晕 ({vfxState.layers.light.range}m)</label>
                  <input type="range" min={4} max={32} step={1} value={vfxState.layers.light.range} onChange={(e) => setVfxState((s) => ({ ...s, layers: { ...s.layers, light: { ...s.layers.light, range: Number(e.target.value) } } }))} />
                </div>
                <button type="button" className="btn btn-ghost sm"
                  disabled={!!agentJob || isActionBusy("save-vfx") || !Object.values(vfxState.layers).some(l => l.enabled)}
                  onClick={() => void runLockedAction("save-vfx", async () => {
                    const layers = Object.entries(vfxState.layers).filter(([, layer]) => layer.enabled).map(([id, layer]) => {
                      const { enabled, ...params } = layer;
                      return { layerId: "layer_" + id, name: id, type: id === "light" ? "light" : "particle", enabled, params };
                    });
                    const data = await runAction("保存当前特效", () => apiJson("/api/workbench/vfx/create", {
                      method: "POST", body: JSON.stringify({ name: "分层特效 · " + new Date().toLocaleString(), layers }),
                    }));
                    if (data?.ok && data.preset?.vfxId) {
                      setVfxPresets(list => [...list.filter(p => p.vfxId !== data.preset.vfxId), data.preset]);
                      setSelectedVfxPresetId(data.preset.vfxId);
                    }
                  })}>保存当前特效</button>
                <h4>{studioEnabled ? "挂载已保存的特效到 Studio" : "已保存的特效"}</h4>
                <div className="gc-row" style={{ gap: 6, flexWrap: "wrap", marginBottom: 6 }}>
                  <select aria-label="已保存的特效" value={selectedVfxPresetId} onChange={(e) => setSelectedVfxPresetId(e.target.value)} style={{ flex: 1 }}>
                    <option value="">选择特效作品</option>
                    {vfxPresets.map((p: any) => <option key={p.vfxId} value={p.vfxId}>{p.name || p.vfxId}</option>)}
                  </select>
                  {studioEnabled && <>
                    <select aria-label="特效挂载作用域" value={vfxAttachScope} onChange={(e) => setVfxAttachScope(e.target.value as "instance_only" | "draft_all")}>
                      <option value="instance_only">仅当前实例（不影响同类）</option>
                      <option value="draft_all">同步草稿关联全部实例</option>
                    </select>
                  </>}
                </div>
                {studioEnabled && <>
                  <div className="gc-row" style={{ gap: 6, flexWrap: "wrap", marginBottom: 6 }}>
                    <input aria-label="目标物件 ID" value={targetIds} onChange={(e) => setTargetIds(e.target.value)} placeholder="输入目标物件 ID（如 house_a）" style={{ flex: 1 }} />
                    <input aria-label="特效挂点名称" value={vfxSocketName} onChange={(e) => setVfxSocketName(e.target.value)} placeholder="挂点名" style={{ width: 120 }} />
                  </div>
                  <button
                    className="btn btn-primary sm"
                    disabled={!selectedVfxPresetId || selectedIds.length !== 1 || isActionBusy("vfx-attach")}
                    onClick={() => void runLockedAction("vfx-attach", async () => {
                      const oid = selectedIds[0];
                      const sock = vfxSocketName.trim() || "Socket_VFX";
                      const flowDraftId = editingCtxRef.current.source === "draft" ? (editingCtxRef.current.activeDraftId || "") : "";
                      const targetList = vfxAttachScope === "instance_only" ? [oid] : selectedIds;
                      const res = await runAction("挂载特效到实机挂点", () =>
                        apiJson("/api/workbench/flow/attach-vfx", {
                          method: "POST",
                          body: JSON.stringify({
                            vfxId: selectedVfxPresetId,
                            draftId: flowDraftId,
                            socketName: sock,
                            propagateToMap: true,
                            scope: vfxAttachScope,
                            targetObjectIds: targetList,
                            syncDraftSocket: vfxAttachScope === "draft_all",
                            projectId: project,
                            expectedStudioId: loadedTarget?.studioId || undefined,
                          }),
                        })
                      );
                      if (res?.ok) {
                        const boundIds: string[] = Array.isArray(res.completedObjectIds) && res.completedObjectIds.length
                          ? res.completedObjectIds.map(String)
                          : Array.isArray(res.syncedMapObjectIds) && res.syncedMapObjectIds.length
                            ? res.syncedMapObjectIds.map(String)
                            : [String(res.attachedObjectId || oid)];
                        const nextStatus: VfxBindingRecord["status"] = res.playing === false ? "stopped" : "playing";
                        setVfxBindings((prev) => {
                          const copy = { ...prev };
                          for (const id of boundIds) {
                            copy[id] = {
                              objectId: id,
                              vfxId: selectedVfxPresetId,
                              socketName: sock,
                              scope: vfxAttachScope,
                              status: nextStatus,
                              verified: Boolean(res.readbackVerified ?? res.verified ?? false),
                              updatedAt: new Date().toISOString(),
                            };
                          }
                          return copy;
                        });
                      }
                    })}
                  >应用并挂载到实机</button>
                  {Object.keys(vfxBindings).length > 0 && (
                    <div style={{ marginTop: 8, display: "grid", gap: 4 }} aria-label="实机特效绑定列表" data-testid="vfx-binding-list">
                      <div style={{ fontSize: 11, opacity: 0.78 }}>已回执绑定（{Object.keys(vfxBindings).length}）：</div>
                      {Object.values(vfxBindings).map((b) => (
                        <div key={b.objectId} className="gc-asset-chip" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, fontSize: 11, flexWrap: "wrap" }}>
                          <span>{b.objectId} · {b.vfxId}@{b.socketName} · {b.status === "playing" ? "播放中" : b.status === "stopped" ? "已停用" : b.status === "detached" ? "已解绑" : "已绑定"}{b.verified ? "（已回读）" : "（待回读）"}</span>
                          {b.status !== "detached" && (
                            <span className="gc-row" style={{ gap: 4 }}>
                              <button
                                type="button"
                                className="btn btn-ghost sm"
                                disabled={isActionBusy(`vfx-toggle:${b.objectId}`)}
                                onClick={() => void runLockedAction(`vfx-toggle:${b.objectId}`, async () => {
                                  const nextEnabled = b.status === "stopped";
                                  const res = await runAction(nextEnabled ? "启用实机特效" : "停用实机特效", () =>
                                    apiJson(`/api/workbench/vfx/${encodeURIComponent(b.vfxId)}/enabled`, {
                                      method: "POST",
                                      body: JSON.stringify({
                                        targetObjectId: b.objectId,
                                        socketName: b.socketName,
                                        enabled: nextEnabled,
                                        projectId: project,
                                        expectedStudioId: loadedTarget?.studioId || undefined,
                                      }),
                                    })
                                  );
                                  if (res?.ok) {
                                    setVfxBindings((prev) => ({
                                      ...prev,
                                      [b.objectId]: {
                                        ...b,
                                        status: res.playbackState === "stopped" || res.enabled === false ? "stopped" : "playing",
                                        verified: Boolean(res.readbackVerified ?? res.verified ?? false),
                                        updatedAt: new Date().toISOString(),
                                      },
                                    }));
                                  }
                                })}
                              >{b.status === "stopped" ? "播放" : "停用"}</button>
                              <button
                                type="button"
                                className="btn btn-ghost sm"
                                disabled={isActionBusy(`vfx-detach:${b.objectId}`)}
                                onClick={() => void runLockedAction(`vfx-detach:${b.objectId}`, async () => {
                                  const res = await runAction("解绑实机特效", () =>
                                    apiJson(`/api/workbench/vfx/${encodeURIComponent(b.vfxId)}/detach`, {
                                      method: "POST",
                                      body: JSON.stringify({
                                        targetObjectId: b.objectId,
                                        socketName: b.socketName,
                                        projectId: project,
                                        expectedStudioId: loadedTarget?.studioId || undefined,
                                      }),
                                    })
                                  );
                                  if (res?.ok) {
                                    setVfxBindings((prev) => ({
                                      ...prev,
                                      [b.objectId]: {
                                        ...b,
                                        status: "detached",
                                        verified: Boolean(res.readbackVerified ?? res.verified ?? false),
                                        updatedAt: new Date().toISOString(),
                                      },
                                    }));
                                  }
                                })}
                              >解绑</button>
                            </span>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </>}
                <fieldset disabled={!selectedVfxPresetId} style={{ marginTop: 12, border: 0, padding: 0 }}>
                  <h4>已选作品 · 时间轴 / 事件联动 / 性能预算</h4>
                  {vfxCatalog?.subcategories && (
                    <div className="gc-chip-grid" style={{ marginBottom: 6 }}>
                      {vfxCatalog.subcategories.map((sc: any) => <span key={sc.id} className="gc-asset-chip">{sc.label}</span>)}
                    </div>
                  )}
                  <div className="gc-row" style={{ flexWrap: "wrap", gap: 6, marginBottom: 6 }}>
                    <select aria-label="时间轴Cue类型" value={vfxCueType} onChange={(e) => setVfxCueType(e.target.value)}>
                      <option value="emit">emit (发射)</option>
                      <option value="light_pulse">light_pulse (光脉冲)</option>
                      <option value="shader_param">shader_param (材质参数)</option>
                      <option value="camera_shake">camera_shake (震屏)</option>
                      <option value="hitstop">hitstop (顿帧)</option>
                      <option value="sfx_cue">sfx_cue (音效触发)</option>
                    </select>
                    <button className="btn btn-ghost sm" onClick={() => runAction("添加时间轴Cue", () => apiJson(`/api/workbench/vfx/${encodeURIComponent(selectedVfxPresetId)}/timeline/cue`, { method: "POST", body: JSON.stringify({ timeSec: 0.45, actionType: vfxCueType, layerId: vfxPresets.find(p => p.vfxId === selectedVfxPresetId)?.layers?.[0]?.layerId }) }))}>加时间轴Cue</button>
                    <button className="btn btn-ghost sm" onClick={async () => {
                      const res = await runAction("时间轴帧采样", () => apiJson(`/api/workbench/vfx/${encodeURIComponent(selectedVfxPresetId)}/timeline/preview?sample_count=6`));
                      if (res?.frames) setVfxTimelinePreview(res);
                    }}>帧预览</button>
                  </div>
                  <div className="gc-row" style={{ flexWrap: "wrap", gap: 6, marginBottom: 6 }}>
                    <select aria-label="事件触发类型" value={vfxEventType} onChange={(e) => setVfxEventType(e.target.value)}>
                      <option value="KeyframeMarker">KeyframeMarker</option>
                      <option value="OnHit">OnHit</option>
                      <option value="OnCast">OnCast</option>
                      <option value="OnDeath">OnDeath</option>
                      <option value="OnDestroy">OnDestroy</option>
                      <option value="OnWeatherChange">OnWeatherChange</option>
                      <option value="OnFootstep">OnFootstep</option>
                    </select>
                    <button className="btn btn-ghost sm" onClick={() => runAction("绑定事件触发器", () => apiJson(`/api/workbench/vfx/${encodeURIComponent(selectedVfxPresetId)}/events/bind`, { method: "POST", body: JSON.stringify({ eventType: vfxEventType, socketName: vfxSocketName.trim() || "Socket_VFX", poolSize: 8 }) }))}>绑定事件</button>
                  </div>
                  <div className="gc-row" style={{ flexWrap: "wrap", gap: 6 }}>
                    <button className="btn btn-ghost sm" onClick={() => runAction("导出特效复用包", () => apiJson(`/api/workbench/vfx/${encodeURIComponent(selectedVfxPresetId)}/export`))}>导出复用包</button>
                    <button className="btn btn-ghost sm" onClick={async () => {
                      const res = await runAction("移动端性能预算审计", () => apiJson(`/api/workbench/vfx/${encodeURIComponent(selectedVfxPresetId)}/audit?platform=mobile`));
                      if (res?.score !== undefined) setVfxBudgetAudit(res);
                    }}>预算审计</button>
                  </div>
                  {vfxTimelinePreview && <div style={{ fontSize: 11, color: "var(--ink-2)", marginTop: 4 }}>时间轴：{vfxTimelinePreview.durationSec}s · {vfxTimelinePreview.sampleCount} 采样帧</div>}
                  {vfxBudgetAudit && <div style={{ fontSize: 11, color: "var(--ink-2)", marginTop: 4 }}>预算评分：{vfxBudgetAudit.score}/100 · 估算粒子 {vfxBudgetAudit.estimatedActiveParticles}/{vfxBudgetAudit.particleBudget}</div>}
                </fieldset>
              </section>
            )}
            <section className="gc-stage-col">
              <RenderStage3D mode="vfx" parts={stageParts} title="特效渲染舞台 · 当前分层预览" vfx={vfxState} onRendered={() => { renderedDraft.current = vfxState; }} stageCommand={localStageCmd ?? (commandEvent && viewActions.has(commandEvent.action) ? commandEvent : null)} onFrameCaptured={handleStageFrame} />
            </section>
          </div>
          <footer className="gc-vfx-timeline">
            <button type="button" onClick={() => setVfxState((s) => ({ ...s, playing: !s.playing }))}>{vfxState.playing ? <Pause size={13} /> : <Play size={13} />}<span>{vfxState.playing ? "暂停" : "播放"}</span></button>
            {[0.5, 1, 2].map((sp) => <button key={sp} type="button" aria-pressed={vfxState.speed === sp} onClick={() => setVfxState((s) => ({ ...s, speed: sp }))}>{sp}x</button>)}
            <span className="gc-sep" />
            {([["night", "暗夜"], ["dusk", "黄昏"], ["day", "白天"]] as const).map(([bd, lbl]) => <button key={bd} type="button" aria-pressed={vfxState.backdrop === bd} onClick={() => setVfxState((s) => ({ ...s, backdrop: bd }))}>{lbl}</button>)}
            <button type="button" disabled={!stageParts.length} aria-pressed={vfxState.showProp} onClick={() => setVfxState((s) => ({ ...s, showProp: !s.showProp }))}>{vfxState.showProp ? "隐藏当前模型" : "显示当前模型"}</button>
          </footer>
        </div>
      )}

      <div className="gc-layout-entity" hidden={tab !== "entity"}>
        <section className="gc-stage-col">
          <div className="gc-entity-stage-bar">
            <span className="gc-badge-pill">{entityDirty > 0 ? `试测草稿中（${entityDirty} 项待应用，尚未改实机）` : "实时 3D 数值试测舞台"}</span>
            <div className="gc-row">
              <button type="button" className="btn btn-primary sm" onClick={() => setEntityJumpTick((n) => n + 1)}>试跳预览</button>
              {studioEnabled && <button type="button" className="btn btn-ghost sm" onClick={() => pullStudioSnapshot("", "", true)}>拉取实机造型</button>}
            </div>
          </div>
          {tab === "entity" && <RenderStage3D mode="entity" title={`实体试测 · ${entityStage.name}`} entity={entityStage} onRendered={() => { renderedDraft.current = entityStage; }} jumpTrigger={entityJumpTick} stageCommand={localStageCmd ?? (commandEvent && viewActions.has(commandEvent.action) ? commandEvent : null)} onFrameCaptured={handleStageFrame} />}
        </section>
        <section hidden={!showManualPanels} className="gc-panel-col gc-entity-inspector-col">
            <EntityInspector project={project} pick={pick} connected={connected} onTarget={setInspectedId} onDraftChange={(p) => {
              setEntityDraft(p);
              setEntityDirty(p.dirty);
              setEntityStage({
                name: p.name,
                walkSpeed: Number(p.values.WalkSpeed ?? 16),
                jumpPower: Number(p.values.JumpPower ?? 50),
                jumpHeight: Number(p.values.JumpHeight ?? 7.2),
                health: Number(p.values.Health ?? 100),
                maxHealth: Number(p.values.MaxHealth ?? 100),
                transparency: Number(p.values.Transparency ?? 0),
                lightRange: Number(p.values.Range ?? 0),
                autoRotate: Boolean(p.values.AutoRotate ?? true),
              });
            }} />
          </section>
      </div>

      {["playable", "multi", "m4"].includes(tab) && (
        <div className="gc-scroll">
          {tab === "playable" && (
            <div style={{ display: "grid", gap: 10 }}>
              <div className="gc-notice">这里调整样板的公共手感。单独调整角色，请使用「实体角色配置器」。</div>
              <div className="gc-row" style={{ flexWrap: "wrap" }}>
                <button className="btn btn-primary sm" onClick={async () => { const res = await runAction("创建雨夜找路会话", () => apiJson("/api/playable/create", { method: "POST", body: JSON.stringify({ templateId: "rainy_night_wayfinding", deployNow: false }) })); if (res?.session?.sessionId) setPlaySessionId(res.session.sessionId); }}>创建雨夜找路样板</button>
                {playSessionId && (
                  <>
                    <button className="btn btn-ghost sm" onClick={() => runAction("部署到 Studio", () => apiJson(`/api/playable/${playSessionId}/deploy`, { method: "POST", body: "{}" }))}>部署到测试场景</button>
                    <button className="btn btn-ghost sm" onClick={() => runAction("切换手感: 稳重", () => apiJson(`/api/playable/${playSessionId}/variant`, { method: "POST", body: JSON.stringify({ variant: "grounded" }) }))}>方案A 稳重</button>
                    <button className="btn btn-ghost sm" onClick={() => runAction("切换手感: 灵敏", () => apiJson(`/api/playable/${playSessionId}/variant`, { method: "POST", body: JSON.stringify({ variant: "responsive" }) }))}>方案B 灵敏</button>
                    <button className="btn btn-ghost sm" onClick={() => runAction("选择性写回", () => apiJson(`/api/playable/${playSessionId}/commit`, { method: "POST", body: JSON.stringify({ keys: commitKeys }) }))}>仅写回选中项</button>
                  </>
                )}
              </div>
              <div className="gc-row" style={{ flexWrap: "wrap", fontSize: 12 }}>
                <label>步速 ({walkSpeed}) <input type="range" min={8} max={32} value={walkSpeed} onChange={(e) => { const v = Number(e.target.value); setWalkSpeed(v); if (playSessionId) runAction("热调步速", () => apiJson(`/api/playable/${playSessionId}/tune`, { method: "POST", body: JSON.stringify({ patch: { walkSpeed: v } }) })); }} /></label>
                <label>跳跃 ({jumpPower}) <input type="range" min={25} max={80} value={jumpPower} onChange={(e) => { const v = Number(e.target.value); setJumpPower(v); if (playSessionId) runAction("热调跳跃", () => apiJson(`/api/playable/${playSessionId}/tune`, { method: "POST", body: JSON.stringify({ patch: { jumpPower: v } }) })); }} /></label>
              </div>
            </div>
          )}
          {tab === "multi" && (
            <div style={{ display: "grid", gap: 10 }}>
              <div className="gc-row" style={{ flexWrap: "wrap" }}>
                <select value={targetEngine} onChange={(e) => setTargetEngine(e.target.value as any)}><option value="godot">Godot 4 (.tscn)</option><option value="roblox">Roblox Studio</option></select>
                <input value={engineObjectId} onChange={(e) => setEngineObjectId(e.target.value)} placeholder="对象 ID（例如 lamp_mid）" style={{ flex: 1, minWidth: 180 }} />
                <button className="btn btn-primary sm" disabled={!engineObjectId.trim()} onClick={() => runAction("读取对象状态", () => apiJson("/api/multi-engine/execute", { method: "POST", body: JSON.stringify({ engine: targetEngine, action: "select", objectId: engineObjectId.trim(), sessionId: commandSession }) }))}>读取选中</button>
                <button className="btn btn-ghost sm" onClick={() => runAction("撤销命令", () => apiJson("/api/multi-engine/execute", { method: "POST", body: JSON.stringify({ engine: targetEngine, action: "undo", sessionId: commandSession }) }))}>撤销</button>
              </div>
              {engineCaps && <div style={{ fontSize: 12, color: "var(--ink-2)" }}>能力对齐声明 parityClaim={String(engineCaps.parityClaim)}</div>}
            </div>
          )}
          {tab === "m4" && (
            <div style={{ display: "grid", gap: 10 }}>
              <div className="gc-row" style={{ flexWrap: "wrap" }}>
                <input value={mustPreserve} onChange={(e) => setMustPreserve(e.target.value)} placeholder="必须保留项" style={{ flex: 1 }} />
                <button className="btn btn-primary sm" onClick={async () => { const res = await runAction("保存创意卡", () => apiJson("/api/m4/creative-card", { method: "POST", body: JSON.stringify({ projectId: project, playerRole: savedCard?.playerRole || "营地探索者", coreLoop: savedCard?.coreLoop || "雨夜点亮营地路灯并探索", targetEmotion: savedCard?.targetEmotion || "温暖与微悬疑", uniqueRule: savedCard?.uniqueRule || "保留雨夜暖光节奏", mustPreserve: mustPreserve.split(/[,，]/).map((s) => s.trim()).filter(Boolean) }) })); if (res?.card) setSavedCard(res.card); }}>保存创意卡</button>
                <button className="btn btn-ghost sm" onClick={async () => { await runAction("预算受限试构", () => apiJson("/api/m4/run", { method: "POST", body: JSON.stringify({ taskType: "camp_playable", projectId: project, budgetSeconds: 180, budgetUsd: 1.5, moduleName: "lighting" }) })); refreshAll(); }}>发起试构</button>
              </div>
              <div className="gc-row" style={{ flexWrap: "wrap" }}>
                <input value={proposal} onChange={(e) => setProposal(e.target.value)} placeholder="冲突检测提议" style={{ flex: 1 }} />
                <input aria-label="提议涉及的要素" value={touches} onChange={(e) => setTouches(e.target.value)} placeholder="涉及要素" style={{ flex: 1 }} />
                <button className="btn btn-ghost sm" title="冲突检测" onClick={async () => { setM4DecisionNote(""); setM4DecisionError(""); const res = await runAction("冲突检测", () => apiJson(`/api/m4/creative-card/${encodeURIComponent(project)}/evaluate`, { method: "POST", body: JSON.stringify({ proposal, touches: touches.split(/[,，]/).map((s) => s.trim()).filter(Boolean) }) })); if (res) setM4EvalResult(res); }}>评估扩展影响</button>
              </div>
              {m4EvalResult && (() => {
                const localizeM4Text = (raw: string): string => {
                  const trimmed = raw.trim();
                  if (!trimmed) return "";
                  if (/^No direct conflict with mustPreserve items;?\s*review against uniqueRule before applying\.?$/i.test(trimmed)) {
                    return "未发现与保留项的直接冲突；应用前请对照核心特色规则再确认。";
                  }
                  return trimmed
                    .replace(/\bmustPreserve\b/g, "保留项")
                    .replace(/\buniqueRule\b/g, "核心特色规则");
                };
                const conflicts: string[] = Array.isArray(m4EvalResult.conflictsWithMustPreserve)
                  ? m4EvalResult.conflictsWithMustPreserve
                  : Array.isArray(m4EvalResult.conflicts)
                  ? m4EvalResult.conflicts
                  : Array.isArray(m4EvalResult.preservedConflicts)
                  ? m4EvalResult.preservedConflicts
                  : [];
                const rawImpact = String(m4EvalResult.impactSummary || "").trim();
                const isRedundantEnglishConflict = conflicts.length > 0 && /^Proposal touches preserved elements:/i.test(rawImpact);
                const impactSummary = isRedundantEnglishConflict ? "" : localizeM4Text(rawImpact);
                const warning = localizeM4Text(String(m4EvalResult.warning || "").trim());
                const decisions: string[] = Array.isArray(m4EvalResult.allowedDecisions) ? m4EvalResult.allowedDecisions : [];
                const decisionLabels: Record<string, string> = { keep: "保留原设定", update: "更新创意卡", branch: "创建新分支" };
                const hasAlert = conflicts.length > 0 || Boolean(warning);
                if (!hasAlert && !impactSummary) return null;
                const handleM4Decision = async (d: string) => {
                  const decisionKey = (d === "keep" || d === "update" || d === "branch" ? d : "keep") as "keep" | "update" | "branch";
                  setM4DecisionBusy(d);
                  setM4DecisionError("");
                  setM4DecisionNote("");
                  try {
                    const mustPreserveList = mustPreserve.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
                    const payload: {
                      decision: "keep" | "update" | "branch";
                      proposalSummary?: string;
                      conflicts?: string[];
                      updatedCard?: any;
                      branchName?: string;
                    } = {
                      decision: decisionKey,
                      proposalSummary: proposal,
                      conflicts,
                    };
                    if (decisionKey === "update") {
                      payload.updatedCard = {
                        ...(savedCard || {}),
                        projectId: project,
                        playerRole: savedCard?.playerRole || "营地探索者",
                        coreLoop: savedCard?.coreLoop || "雨夜点亮营地路灯并探索",
                        targetEmotion: savedCard?.targetEmotion || "温暖与微悬疑",
                        uniqueRule: savedCard?.uniqueRule || "保留雨夜暖光节奏",
                        mustPreserve: mustPreserveList,
                      };
                    } else if (decisionKey === "branch") {
                      payload.branchName = `${project}_branch_${Date.now().toString(36).slice(-4)}`;
                    }
                    const res = await api.submitM4CreativeCardDecision(project, payload);
                    if (!res || res.ok === false) {
                      const errText = res?.error || "后端未确认处理结果";
                      setM4DecisionError(`提交决策失败：${errText}`);
                      setStatusMsg(`创意卡决策未完成 · ${errText}`);
                      return;
                    }
                    setLastJson(JSON.stringify(res, null, 2));
                    if (res.card) {
                      setSavedCard(res.card);
                      if (Array.isArray(res.card.mustPreserve)) {
                        setMustPreserve(res.card.mustPreserve.join("，"));
                      }
                    }
                    const branchRef = res.branch?.name || res.branch?.id || res.branchProjectId || "";
                    const noteText =
                      res.message ||
                      res.note ||
                      `已选择处理方式：${decisionLabels[d] || d}${branchRef ? `（${branchRef}）` : ""}`;
                    setM4DecisionNote(noteText);
                    setStatusMsg(noteText);
                  } catch (err: any) {
                    const errText = err?.message || String(err);
                    setM4DecisionError(`提交决策失败：${errText}`);
                    setStatusMsg(`创意卡决策异常：${errText}`);
                  } finally {
                    setM4DecisionBusy("");
                  }
                };
                return (
                  <div
                    role={hasAlert ? "alert" : "status"}
                    style={{
                      fontSize: 12,
                      padding: "8px 10px",
                      borderRadius: 6,
                      background: hasAlert ? "rgba(245, 158, 11, 0.14)" : "rgba(148, 163, 184, 0.12)",
                      border: hasAlert ? "1px solid rgba(245, 158, 11, 0.35)" : "1px solid rgba(148, 163, 184, 0.28)",
                      color: "var(--ink-1)",
                      display: "flex",
                      flexDirection: "column",
                      gap: 6,
                    }}
                  >
                    <div>
                      {conflicts.length > 0
                        ? `涉及保留项：${conflicts.join("、")}（本次调整可能影响已声明保留的要素）`
                        : warning || impactSummary}
                    </div>
                    {impactSummary && conflicts.length > 0 && (
                      <div style={{ fontSize: 11.5, color: "var(--ink-2)" }}>{impactSummary}</div>
                    )}
                    {decisions.length > 0 && (
                      <div className="gc-row" style={{ flexWrap: "wrap", gap: 6 }}>
                        {decisions.map((d) => (
                          <button
                            key={d}
                            type="button"
                            className="btn btn-ghost sm"
                            disabled={m4DecisionBusy !== ""}
                            onClick={() => void handleM4Decision(d)}
                          >
                            {m4DecisionBusy === d ? `提交中…` : (decisionLabels[d] || d)}
                          </button>
                        ))}
                        <button
                          type="button"
                          className="btn btn-ghost sm"
                          data-testid="m4-btn-cancel-eval"
                          disabled={m4DecisionBusy !== ""}
                          onClick={() => {
                            setM4EvalResult(null);
                            setM4DecisionError("");
                            const note = "已取消本次创意卡冲突处理，未修改创意卡或工程。";
                            setM4DecisionNote(note);
                            setStatusMsg(note);
                          }}
                        >
                          取消（不写入）
                        </button>
                      </div>
                    )}
                    {m4DecisionError && <div style={{ fontSize: 11.5, color: "var(--danger, #f87171)" }}>{m4DecisionError}</div>}
                    {m4DecisionNote && <div style={{ fontSize: 11.5, color: "var(--accent)" }}>{m4DecisionNote}</div>}
                  </div>
                );
              })()}
              <div style={{ fontSize: 12, color: "var(--ink-2)" }}>已保存创意卡：{savedCard?.coreLoop || savedCard?.playerRole || savedCard?.title || "未保存"} ｜ 同预算对比：{m4Compare?.samples || 0} 条 ｜ 试构记录：{m4Runs.length}</div>
            </div>
          )}
          {lastJson && <details style={{ marginTop: 8 }}><summary>回执详情</summary><pre>{lastJson}</pre></details>}
        </div>
      )}

      {showCmdBar && (
        <div className="gc-wb-cmdbar">
          <Keyboard size={14} />
          <input
            value={cmdInput}
            onChange={(e) => setCmdInput(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") void handleSendManualCmd(); }}
            placeholder="手动输入指令（语音优先，也可在此直接打字发指令，如：把树冠调蓬松一点 / 移速改成 24）"
          />
          <button type="button" className="btn btn-primary sm" disabled={cmdSending || !cmdInput.trim()} onClick={() => void handleSendManualCmd()}>
            <Send size={12} /><span>{cmdSending ? "发送中…" : "发送"}</span>
          </button>
        </div>
      )}
    </aside>
  );
};
