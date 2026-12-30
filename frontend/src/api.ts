import type { ActiveRunSnapshot, GameEngine } from "./types";
export type { ActiveRunSnapshot, TurnDeliverable, MessageMeta, ChatMessage } from "./types";

import type {
  AgentUsageLedgerResponse,
  AppConfig,
  CcSwitchStatus,
  ChatMessage,
  CockpitAccountsResponse,
  ContentClass,
  ConflictDiagnostics,
  CustomRule,
  DesktopAppInfo,
  DiffResponse,
  FileReadResult,
  GenexBoardData,
  GenexState,
  KnowledgeBundle,
  MapDirectorState,
  McpGatewayStatus,
  VoiceAgentStatus,
  VoiceLiveModelsStatus,
  VoiceLiveSettings,
  VoiceLiveStatus,
  VoiceProposal,
  VoiceSafetyPolicy,
  ModelCatalogGroup,
  ModelInfo,
  NetworkProxyStatus,
  OperationReceipt,
  ProxyNodesResponse,
  QaModelReport,
  QaScriptReport,
  WebPreviewState,
  ProjectMemoryItem,
  ProjectMemoryListResponse,
  ProjectMemoryScopeMode,
  ProjectMemorySettingsResponse,
  ProjectMemoryUpdatePayload,
  QaSecurityReport,
  QaUiReport,
  SearchFileItem,
  Session,
  SessionHandoffBrief,
  SessionMemory,
  SessionWorkflowState,
  Snapshot,
  SpatialPick,
  StudioCompanionStatus,
  StudioLightingState,
  StudioTunableObject,
  StudioTunableUi,
  TuningOverviewResponse,
  TuningQuickFrame,
  UpdaterState,
  UsageSnapshot,
  VisualEvolutionRecord,
  WorkflowCheckpoint,
  WorkerRole,
  WorkerSandboxDiff,
  WorkerTask,
  WorkspaceFile,
} from "./types";

export interface ReqControl {
  signal?: AbortSignal;
  opId?: string;
}

export function getLocalAuthToken(): string {
  if (typeof document === "undefined") return "";
  try {
    const meta = document.querySelector('meta[name="gc-auth-token"]')?.getAttribute("content");
    if (meta && meta.trim()) return meta.trim();
  } catch {}
  try {
    const match = document.cookie.match(/(?:^|;\s*)gc_token=([^;]+)/);
    if (match && match[1]) return decodeURIComponent(match[1]).trim();
  } catch {}
  return "";
}

export function withWsAuthToken(url: string): string {
  const token = getLocalAuthToken();
  if (!token) return url;
  if (/[?&]token=/.test(url)) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}token=${encodeURIComponent(token)}`;
}

export function getAuthHeaders(extra?: Record<string, string>): Record<string, string> {
  const token = getLocalAuthToken();
  return {
    ...(token ? { "X-GameCraft-Token": token } : {}),
    ...(extra || {}),
  };
}

export class CancelableOp {
  readonly id: string;
  readonly label: string;
  private readonly ac = new AbortController();
  private _cancelled = false;
  private _started = false;
  private _finished = false;

  constructor(label = "op") {
    this.label = label;
    this.id = `op_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
  }

  get signal(): AbortSignal {
    return this.ac.signal;
  }

  get cancelled(): boolean {
    return this._cancelled || this.ac.signal.aborted;
  }

  get control(): ReqControl {
    this._started = true;
    return { signal: this.ac.signal, opId: this.id };
  }

  finish(): void {
    this._finished = true;
  }

  cancel(): void {
    if (this._cancelled) return;
    this._cancelled = true;
    try {
      this.ac.abort();
    } catch {}
    if (this._started && !this._finished) {
      fetch(`/api/ops/${encodeURIComponent(this.id)}/cancel`, {
        method: "POST",
        headers: getAuthHeaders(),
      }).catch(() => {});
    }
  }
}

export function isAbortError(err: any): boolean {
  if (!err) return false;
  if (err.name === "AbortError" || err.cancelled) return true;
  const msg = String(err.message || err);
  return msg === "操作已手动停止" || msg === "The user aborted a request." || msg.includes("AbortError");
}

function withCtrl(ctrl?: ReqControl): RequestInit & { opId?: string } {
  return ctrl ? { signal: ctrl.signal, opId: ctrl.opId } : {};
}

async function req<T>(url: string, init?: RequestInit & { opId?: string; timeoutMs?: number }): Promise<T> {
  const { opId, timeoutMs, ...rest } = init || {};
  const token = getLocalAuthToken();
  const headers: Record<string, string> = {
    ...(rest.body !== undefined ? { "Content-Type": "application/json" } : {}),
    ...(opId ? { "X-GameCraft-Op-Id": opId } : {}),
    ...(token ? { "X-GameCraft-Token": token } : {}),
    ...((rest.headers as Record<string, string>) || {}),
  };
  let timer: number | null = null;
  let signal = rest.signal;
  let localAc: AbortController | null = null;
  let onExtAbort: (() => void) | null = null;
  if (timeoutMs && timeoutMs > 0) {
    localAc = new AbortController();
    onExtAbort = () => localAc?.abort();
    if (rest.signal) {
      if (rest.signal.aborted) localAc.abort();
      else rest.signal.addEventListener("abort", onExtAbort, { once: true });
    }
    timer = window.setTimeout(() => localAc?.abort(), timeoutMs);
    signal = localAc.signal;
  }
  try {
    const res = await fetch(url, {
      ...rest,
      signal,
      headers,
    });
    if (res.status === 499) {
      const err = new Error("操作已手动停止");
      err.name = "AbortError";
      throw err;
    }
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      let body: any = null;
      try {
        body = await res.json();
        detail = body?.detail || body?.error || detail;
      } catch {}
      const apiErr = new Error(detail) as Error & { status?: number; body?: any };
      apiErr.status = res.status;
      apiErr.body = body;
      throw apiErr;
    }
    return res.json();
  } finally {
    if (timer !== null) window.clearTimeout(timer);
    if (rest.signal && onExtAbort) {
      rest.signal.removeEventListener("abort", onExtAbort);
    }
  }
}

export function getSessionActiveRun(
  sessionId: string,
  afterSeq = 0
): Promise<ActiveRunSnapshot> {
  const safeSeq = Math.max(0, Math.floor(afterSeq));
  return req<ActiveRunSnapshot>(
    `/api/chat/sessions/${encodeURIComponent(sessionId)}/active-run?after_seq=${safeSeq}`
  );
}

export const api = {
  getSessionActiveRun,
  undoRuntime: (payload: {
    sessionId: string;
    projectId: string;
    undoToken: string;
    scope?: "turn" | "operation";
    operationId?: string;
  }) =>
    req<{
      ok: boolean;
      summary?: string;
      error?: string;
      scope?: "turn" | "operation" | string;
      operationId?: string | null;
      partialUndo?: boolean;
      remainingCount?: number;
      undone?: string[];
      undoneOperationIds?: string[];
      remainingOperationIds?: string[];
      conflictDiagnostics?: ConflictDiagnostics;
    }>("/api/agent/undo", {
      method: "POST", body: JSON.stringify(payload),
    }),
  recoverOperation: (payload: {
    projectId: string;
    sessionId: string;
    operationId: string;
    mode: "preview" | "apply";
    recoveryPlanId?: string;
    confirmed?: true;
  }) =>
    req<{
      ok: boolean;
      status?: string;
      code?: string;
      summary?: string;
      error?: string;
      recoveryPlanId?: string;
      verified?: boolean;
      mutated?: boolean;
      sourceOperationId?: string;
      compensatesOperationId?: string;
      systemMessage?: ChatMessage;
      operationReceipt?: OperationReceipt;
      expiresAt?: number;
      requiresUserConfirmation?: boolean;
      diffPreview?: string;
      preservedManualEdits?: Array<Record<string, unknown>>;
      conflictDiagnostics?: ConflictDiagnostics;
      data?: Record<string, unknown>;
    }>("/api/agent/recover", {
      method: "POST", body: JSON.stringify(payload),
    }),
  undoMapBatch: (batchId: string, projectId: string) =>
    req<{ok: boolean; status?: string; error?: string; batchId?: string}>("/api/map-editor/undo", {
      method: "POST", body: JSON.stringify({ batchId, projectId }),
    }),
  getConfig: () => req<AppConfig>("/api/config"),
  patchConfig: (patch: Record<string, any>) =>
    req<AppConfig>("/api/config", { method: "PATCH", body: JSON.stringify(patch) }),
  newGameProject: (expectedProjectId: string, kind: GameEngine, name: string) =>
    req<AppConfig>("/api/projects/new-game", { method: "POST", body: JSON.stringify({ expectedProjectId, kind, name }) }),
  newWebProject: (expectedProjectId: string) =>
    req<AppConfig>("/api/projects/new-web", { method: "POST", body: JSON.stringify({ expectedProjectId }) }),
  addProject: (root: string, name?: string, kind = "roblox") =>
    req<AppConfig>("/api/projects", { method: "POST", body: JSON.stringify({ root, name, kind }) }),

  getModelsCatalog: (refresh = false) =>
    req<{ groups: ModelCatalogGroup[] }>(`/api/models/catalog${refresh ? "?refresh=true" : ""}`),
  probeProvider: (payload: { protocol: string; base_url: string; api_key: string }, ctrl?: ReqControl) =>
    req<{ ok: boolean; latencyMs: number; error?: string; models: Array<{ id: string; label: string }> }>(
      "/api/providers/probe",
      { method: "POST", body: JSON.stringify(payload), ...withCtrl(ctrl) }
    ),
  getCcSwitchStatus: () => req<CcSwitchStatus>("/api/cc-switch/status"),
  probeCcSwitch: (ccId: string, ctrl?: ReqControl) =>
    req<{ ok: boolean; latencyMs: number; error?: string; models: Array<{ id: string; label: string }> }>(
      "/api/cc-switch/probe",
      { method: "POST", body: JSON.stringify({ cc_id: ccId }), ...withCtrl(ctrl) }
    ),
  importCcSwitch: (ctrl?: ReqControl) =>
    req<{ ok: boolean; imported: number; config: AppConfig }>("/api/cc-switch/import", { method: "POST", ...withCtrl(ctrl) }),
  getKnowledge: () => req<KnowledgeBundle>("/api/knowledge"),
  saveKnowledge: (payload: {
    modelingExperience?: string;
    scenePropExperience?: string;
    mapExperience?: string;
    gameplayExperience?: string;
    uiUxExperience?: string;
    animationVfxExperience?: string;
    debugOptExperience?: string;
    designOrchestrationExperience?: string;
    audioCameraFeelExperience?: string;
    verificationRules?: string;
    userMemory?: string;
  }) => req<KnowledgeBundle>("/api/knowledge", { method: "PUT", body: JSON.stringify(payload) }),
  listRules: () => req<{ ok: boolean; rules: CustomRule[] }>("/api/rules"),
  createRule: (payload: {
    title: string;
    content: string;
    scope?: CustomRule["scope"];
    enabled?: boolean;
    priority?: number;
  }) => req<{ ok: boolean; rule: CustomRule; rules: CustomRule[] }>("/api/rules", { method: "POST", body: JSON.stringify(payload) }),
  updateRule: (ruleId: string, patch: Partial<Pick<CustomRule, "title" | "content" | "scope" | "enabled" | "priority">>) =>
    req<{ ok: boolean; rule: CustomRule; rules: CustomRule[] }>(`/api/rules/${encodeURIComponent(ruleId)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  deleteRule: (ruleId: string) =>
    req<{ ok: boolean; deletedId: string; rules: CustomRule[] }>(`/api/rules/${encodeURIComponent(ruleId)}`, {
      method: "DELETE",
    }),

  getStudioStatus: () => req<{ ok: boolean; connected: boolean; studios: any[]; error?: string }>("/api/studio/status"),

  listSessions: (projectId?: string) =>
    req<{ sessions: Session[] }>(`/api/sessions${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  createSession: (projectId: string, title = "新对话", provider?: string, expectedKind?: GameEngine) =>
    req<Session>("/api/sessions", { method: "POST", body: JSON.stringify({ project_id: projectId, title, provider, expectedKind }) }),
  updateSession: (sessionId: string, patch: { title?: string; provider?: string; gemini_web_url?: string }) =>
    req<Session>(`/api/sessions/${sessionId}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteSession: (sessionId: string) => req<{ ok: boolean }>(`/api/sessions/${sessionId}`, { method: "DELETE" }),
  listMessages: (sessionId: string) => req<{ messages: ChatMessage[] }>(`/api/sessions/${sessionId}/messages`),

  listSnapshots: (projectId?: string) =>
    req<{ snapshots: Snapshot[] }>(`/api/snapshots${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  getSnapshot: (snapshotId: string) =>
    req<{ snapshot: Snapshot; picks: SpatialPick[]; parentSnapshot: Snapshot | null }>(`/api/snapshots/${snapshotId}`),
  captureStudio: (
    payload: {
      project_id?: string;
      session_id?: string;
      title?: string;
      parent_snapshot_id?: string;
      restore_parent_camera?: boolean;
      camera_preset?: string;
      target_path?: string;
      auto_decompose?: boolean;
      multi_angle?: boolean;
      angles?: string[];
    },
    ctrl?: ReqControl
  ) => req<{ ok: boolean; snapshot: Snapshot; views?: Snapshot[] }>("/api/snapshots/capture-studio", { method: "POST", body: JSON.stringify(payload), ...withCtrl(ctrl) }),
  openAssetSnapshot: (projectId: string, relPath: string, title = "") =>
    req<{ ok: boolean; snapshot: Snapshot; contentClass: ContentClass; needsAutoDecompose: boolean }>("/api/snapshots/open-asset", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, rel_path: relPath, title }),
    }),
  getMapDirector: (projectId?: string) =>
    req<{ ok: boolean; director: MapDirectorState }>(`/api/map-director${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  setMapReference: (projectId: string, relPath: string, title = "") =>
    req<{ ok: boolean; director: MapDirectorState }>("/api/map-director/reference", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, rel_path: relPath, title }),
    }),
  lockReferenceCamera: (projectId: string, snapshotId = "", name = "对齐效果图主视角") =>
    req<{ ok: boolean; director: MapDirectorState }>("/api/map-director/lock-camera", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, snapshot_id: snapshotId, name }),
    }),
  createCompareSheet: (projectId: string, snapshotId: string) =>
    req<{ ok: boolean; snapshot: Snapshot }>("/api/map-director/compare-sheet", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, snapshot_id: snapshotId }),
    }),
  auditLiveScene: (projectId?: string, ctrl?: ReqControl) =>
    req<{ ok: boolean; audit: any }>(`/api/map-director/audit${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`, {
      method: "POST",
      ...withCtrl(ctrl),
    }),
  isolateRenderModel: (
    payload: {
      project_id?: string;
      target_path?: string;
      query?: string;
      source_snapshot_id?: string;
      pick_id?: string;
    },
    ctrl?: ReqControl
  ) =>
    req<{ ok: boolean; sheet: Snapshot; views: Snapshot[]; isolation: Record<string, any> }>("/api/studio/isolate-render", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),
  captureMotion: (
    payload: {
      project_id?: string;
      target_path?: string;
      query?: string;
      step_luau?: string;
      frame_count?: number;
      interval_sec?: number;
      in_playtest?: boolean;
      title?: string;
    },
    ctrl?: ReqControl
  ) =>
    req<{ ok: boolean; anim: Snapshot; sheet: Snapshot; motion: Record<string, any> }>("/api/studio/capture-motion", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),
  verifyGameplay: (
    payload: {
      project_id?: string;
      test_goal?: string;
      navigate_to?: string;
      key_actions?: Array<Record<string, any>>;
      client_test_luau?: string;
      server_test_luau?: string;
      capture_motion?: boolean;
      stop_after?: boolean;
    },
    ctrl?: ReqControl
  ) =>
    req<{
      ok: boolean;
      passed: boolean;
      errors: string[];
      warnings: string[];
      consoleTail: string[];
      probeResults: Record<string, any>;
      anim: Snapshot;
      sheet: Snapshot;
    }>("/api/studio/verify-gameplay", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),
  getSamStatus: () =>
    req<{
      ok: boolean;
      ready: boolean;
      provider: string;
      providerLabel: string;
      cachedImages: number;
      onnxruntimeInstalled: boolean;
      weightsReady: boolean;
    }>("/api/vision/sam-status"),
  segmentPoint: (snapshotId: string, u: number, v: number) =>
    req<{ ok: boolean; silhouette: { polygons: Array<Array<[number, number]>>; box: number[]; centroid: [number, number] } }>(
      `/api/snapshots/${snapshotId}/segment-point`,
      { method: "POST", body: JSON.stringify({ u, v }) }
    ),
  refineSegment: (
    snapshotId: string,
    payload: {
      pick_id?: string;
      prompt_points: Array<{ u: number; v: number; label: 1 | 0 }>;
      box?: number[] | null;
    },
    ctrl?: ReqControl
  ) =>
    req<{
      ok: boolean;
      silhouette: {
        polygons: Array<Array<[number, number]>>;
        box: [number, number, number, number];
        centroid: [number, number];
        iou?: number;
        engine?: string;
        providerLabel?: string;
        decodeMs?: number;
      };
      pick?: SpatialPick | null;
    }>(`/api/snapshots/${snapshotId}/segment-refine`, { method: "POST", body: JSON.stringify(payload), ...withCtrl(ctrl) }),
  decomposeSnapshot: (snapshotId: string, mode: "auto" | "sam_local" | "vlm_semantic" = "auto", ctrl?: ReqControl) =>
    req<{ ok: boolean; vlmCount: number; engine?: string; snapshot: Snapshot }>(
      `/api/snapshots/${snapshotId}/decompose?mode=${encodeURIComponent(mode)}`,
      { method: "POST", ...withCtrl(ctrl) }
    ),
  pickSnapshot: (snapshotId: string, payload: { u: number; v: number; box?: number[] | null; radius?: number }, ctrl?: ReqControl) =>
    req<{ ok: boolean; pick: SpatialPick }>(`/api/snapshots/${snapshotId}/pick`, { method: "POST", body: JSON.stringify(payload), ...withCtrl(ctrl) }),
  uploadPastedImage: (projectId: string, dataUrl: string, title = "粘贴参考图") =>
    req<{ ok: boolean; snapshot: Snapshot; pick: SpatialPick }>("/api/snapshots/upload-image", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, data_url: dataUrl, title }),
    }),
  importProjectImage: (projectId: string, relPath: string, title = "") =>
    req<{ ok: boolean; snapshot: Snapshot }>("/api/snapshots/import-image", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, rel_path: relPath, title }),
    }),
  deleteSnapshot: (snapshotId: string) =>
    req<{ ok: boolean; deletedId: string; removedFiles?: number }>(
      `/api/snapshots/${encodeURIComponent(snapshotId)}`,
      { method: "DELETE" }
    ),

  listModels: (projectId?: string) =>
    req<{ models: ModelInfo[] }>(`/api/models${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  pickModel3D: (payload: Record<string, any>, ctrl?: ReqControl) =>
    req<{ ok: boolean; snapshot: Snapshot; pick: SpatialPick }>("/api/models/pick", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),

  listFiles: (path = ".", projectId?: string) =>
    req<{ cwd: string; items: WorkspaceFile[] }>(
      `/api/workspace/files?path=${encodeURIComponent(path)}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ""}`
    ),
  readFile: (path: string, projectId?: string) =>
    req<FileReadResult>(
      `/api/workspace/read?path=${encodeURIComponent(path)}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ""}`
    ),
  searchFiles: (q = "", projectId?: string, limit = 36) =>
    req<{ items: SearchFileItem[] }>(
      `/api/workspace/search?q=${encodeURIComponent(q)}&limit=${limit}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ""}`
    ),
  getBuilds: (projectId?: string) =>
    req<{
      summary?: string;
      updatedAt?: string;
      steps: Array<{ id?: string; title: string; status: string; note?: string }>;
      boards?: Array<{ name: string; path: string; url: string }>;
      proofs: Array<{ name: string; path: string }>;
    }>(`/api/builds${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),

  getGenexState: (projectId?: string) =>
    req<GenexState>(`/api/genex/state${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  patchGenexBoard: (payload: Record<string, any>) =>
    req<{ ok: boolean; board: GenexBoardData }>("/api/genex/board", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  updateGenexBuildStep: (projectId: string, stepId: string, status: string) =>
    req<{ ok: boolean; builds: GenexState["builds"] }>("/api/genex/builds/step", {
      method: "PATCH",
      body: JSON.stringify({ project_id: projectId, step_id: stepId, status }),
    }),
  planFeatureBuild: (
    payload: {
      project_id?: string;
      goal: string;
      summary?: string;
      mode?: "append" | "replace_pending";
    },
    ctrl?: ReqControl
  ) =>
    req<{ ok: boolean; addedSteps: any[]; builds: GenexState["builds"]; stats: Record<string, number> }>("/api/builds/plan", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),
  upsertBuildStep: (payload: {
    project_id?: string;
    step_id: string;
    status?: string;
    title?: string;
    note?: string;
    proof_path?: string;
    summary?: string;
  }) =>
    req<{ ok: boolean; step: any; builds: GenexState["builds"]; stats: Record<string, number> }>("/api/builds/step", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  deleteBuildStep: (stepId: string, projectId?: string) =>
    req<{ ok: boolean; removed: number; builds: GenexState["builds"] }>(
      `/api/builds/step/${encodeURIComponent(stepId)}${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`,
      { method: "DELETE" }
    ),
  getNextBuildStep: (projectId?: string) =>
    req<{ ok: boolean; nextStep: any | null; stats: Record<string, number>; summary: string }>(
      `/api/builds/next${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`
    ),

  rawFileUrl: (relPath: string, projectId?: string) =>
    `/api/workspace/raw?path=${encodeURIComponent(relPath)}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ""}`,
  thumbUrl: (relPath: string, projectId?: string, w = 420) =>
    `/api/workspace/thumb?path=${encodeURIComponent(relPath)}&w=${w}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ""}`,
  siteFileUrl: (relPath: string, projectId: string) =>
    `/api/workspace/site/${encodeURIComponent(projectId)}/${relPath.split("/").map(encodeURIComponent).join("/")}`,

  // Orca-inspired Worker Fleet, Usage Telemetry, Line-Anchored Diff & Desktop UIA
  listWorkers: (projectId?: string) =>
    req<{ ok: boolean; workers: WorkerTask[]; needsYouCount: number; workingCount: number }>(
      `/api/workers${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`
    ),
  spawnWorker: (payload: {
    project_id?: string;
    role: WorkerRole;
    prompt: string;
    title?: string;
    provider?: string;
    model?: string;
    isolated?: boolean;
  }) => req<{ ok: boolean; worker: WorkerTask }>("/api/workers", { method: "POST", body: JSON.stringify(payload) }),
  replyWorker: (workerId: string, answer: string) =>
    req<{ ok: boolean; worker: WorkerTask }>(`/api/workers/${encodeURIComponent(workerId)}/reply`, {
      method: "POST",
      body: JSON.stringify({ answer }),
    }),
  cancelWorker: (workerId: string) =>
    req<{ ok: boolean; worker: WorkerTask }>(`/api/workers/${encodeURIComponent(workerId)}/cancel`, { method: "POST" }),
  cancelAllWorkers: () => req<{ ok: boolean }>("/api/workers/cancel-all", { method: "POST" }),
  getWorkerSandboxDiff: (workerId: string, ctrl?: ReqControl) =>
    req<WorkerSandboxDiff>(`/api/workers/${encodeURIComponent(workerId)}/sandbox-diff`, withCtrl(ctrl)),
  mergeWorkerSandbox: (workerId: string, ctrl?: ReqControl) =>
    req<{ ok: boolean; mergedCount: number; mergedFiles: string[]; deletedFiles: string[]; worker: WorkerTask }>(
      `/api/workers/${encodeURIComponent(workerId)}/merge`,
      { method: "POST", ...withCtrl(ctrl) }
    ),
  discardWorkerSandbox: (workerId: string, ctrl?: ReqControl) =>
    req<{ ok: boolean; worker: WorkerTask }>(`/api/workers/${encodeURIComponent(workerId)}/discard`, {
      method: "POST",
      ...withCtrl(ctrl),
    }),
  deleteWorker: (workerId: string) =>
    req<{ ok: boolean }>(`/api/workers/${encodeURIComponent(workerId)}`, { method: "DELETE" }),

  getUsage: (force = false) => req<UsageSnapshot>(`/api/usage${force ? "?force=true" : ""}`),
  getDiff: (projectId?: string) =>
    req<DiffResponse>(`/api/diff${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),

  listDesktopApps: () => req<{ ok: boolean; apps?: DesktopAppInfo[]; error?: string }>("/api/desktop-ui/apps"),
  captureDesktopWindow: (app: string, projectId?: string) =>
    req<{ ok: boolean; snapshot?: Snapshot; path?: string; error?: string }>("/api/desktop-ui/screenshot", {
      method: "POST",
      body: JSON.stringify({ app, project_id: projectId }),
    }),

  // Dual-Speed Workflow APIs
  steerSession: (sessionId: string, message: string, request_id: string) =>
    req<{ ok: boolean; note: { id: string; text: string; createdAt: string }; pendingCount: number }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/steer`,
      { method: "POST", body: JSON.stringify({ message, request_id }) }
    ),
  compactSession: (sessionId: string, ctrl?: ReqControl) =>
    req<{ ok: boolean; memory: SessionMemory }>(`/api/sessions/${encodeURIComponent(sessionId)}/compact`, {
      method: "POST",
      ...withCtrl(ctrl),
    }),
  getSessionWorkflow: (sessionId: string) =>
    req<SessionWorkflowState>(`/api/sessions/${encodeURIComponent(sessionId)}/workflow`),
  createCheckpoint: (payload: { project_id?: string; session_id?: string; label?: string; save_studio?: boolean }, ctrl?: ReqControl) =>
    req<{ ok: boolean; checkpoint: WorkflowCheckpoint }>("/api/checkpoints", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),
  restoreCheckpoint: (checkpointId: string, payload: { project_id?: string; restore_place?: boolean; confirm_legacy?: boolean } = {}, ctrl?: ReqControl) =>
    req<{ ok: boolean; error?: string; checkpoint: WorkflowCheckpoint; restoredFiles: string[]; notes: string[] }>(
      `/api/checkpoints/${encodeURIComponent(checkpointId)}/restore`,
      { method: "POST", body: JSON.stringify(payload), ...withCtrl(ctrl) }
    ),
  runVisualCritic: (payload: { project_id?: string; snapshot_id: string; goal?: string }, ctrl?: ReqControl) =>
    req<{ ok: boolean; critic: Record<string, any> }>("/api/workflow/critic", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),

  // GitCode Auto-Updater & Network Proxy / Clash Node APIs
  getNetworkProxy: () => req<NetworkProxyStatus>("/api/network/proxy"),
  getProxyNodes: () => req<ProxyNodesResponse>("/api/network/proxy/nodes"),
  selectProxyNode: (group: string, node: string) =>
    req<{ ok: boolean; group: string; node: string; error?: string }>("/api/network/proxy/select", {
      method: "POST",
      body: JSON.stringify({ group, node }),
    }),
  testProxyDelays: (group: string, nodes?: string[], ctrl?: ReqControl) =>
    req<{ ok: boolean; group: string; delays: Record<string, number>; error?: string }>("/api/network/proxy/test-delay", {
      method: "POST",
      body: JSON.stringify({ group, nodes }),
      ...withCtrl(ctrl),
    }),
  getUpdaterStatus: () => req<UpdaterState>("/api/updater/status"),
  checkUpdates: (payload?: { repo_url?: string; token?: string; branch?: string; include_prerelease?: boolean }, ctrl?: ReqControl) =>
    req<UpdaterState>("/api/updater/check", {
      method: "POST",
      body: JSON.stringify(payload || {}),
      ...withCtrl(ctrl),
    }),
  applyUpdate: () => req<UpdaterState>("/api/updater/apply", { method: "POST" }),
  cancelUpdate: () => req<UpdaterState>("/api/updater/cancel", { method: "POST" }),
  restartForUpdate: () => req<{ ok: boolean; restarting?: boolean; message?: string; error?: string }>("/api/updater/restart", { method: "POST" }),

  // Multi-Platform QA Endpoints (Scripts / 3D Models / Anti-Cheat Security)
  qaCheckScripts: (payload: { project_id?: string; all_files?: boolean; changed_files?: string[] }, ctrl?: ReqControl) =>
    req<QaScriptReport>("/api/qa/check-scripts", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),
  qaInstallScriptTools: (payload: { project_id?: string; tools?: string[] } = {}, ctrl?: ReqControl) =>
    req<{ ok: boolean; installed: string[]; failed: Array<{ tool: string; error: string }>; summary: string }>("/api/qa/install-script-tools", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),
  qaCheckModel: (payload: { project_id?: string; path?: string; max_triangles?: number; max_texture_side?: number }, ctrl?: ReqControl) =>
    req<QaModelReport>("/api/qa/check-model", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),
  qaCheckSecurity: (payload: { project_id?: string; max_remotes?: number; stop_after?: boolean }, ctrl?: ReqControl) =>
    req<QaSecurityReport>("/api/qa/check-security", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),
  qaCheckUi: (payload: { project_id?: string }, ctrl?: ReqControl) =>
    req<QaUiReport>("/api/qa/check-ui", {
      method: "POST",
      body: JSON.stringify(payload),
      ...withCtrl(ctrl),
    }),

  // Open-Source Roblox Studio Companion Plugin
  getStudioCompanionStatus: () => req<StudioCompanionStatus>("/api/studio/companion/status"),
  installStudioCompanion: (ctrl?: ReqControl) =>
    req<StudioCompanionStatus>("/api/studio/companion/install", { method: "POST", ...withCtrl(ctrl) }),
  uninstallStudioCompanion: (ctrl?: ReqControl) =>
    req<StudioCompanionStatus>("/api/studio/companion/uninstall", { method: "POST", ...withCtrl(ctrl) }),

  // Unified Operation Cancel API
  cancelOp: (opId: string) =>
    req<{ ok: boolean; cancelled: boolean }>(`/api/ops/${encodeURIComponent(opId)}/cancel`, { method: "POST" }),
  cancelAllOps: (opts?: { stop_workers?: boolean; stop_playtest?: boolean }) =>
    req<{ ok: boolean; cancelledCount: number }>(
      `/api/ops/cancel-all?stop_workers=${opts?.stop_workers ? "true" : "false"}&stop_playtest=${opts?.stop_playtest ? "true" : "false"}`,
      { method: "POST" }
    ),

  // Per-Turn Diagnostic Logs (Zero-Overhead Local Audit Trail)
  getLatestDiagnostics: () =>
    req<{ ok: boolean; hasLog: boolean; reportPath: string; jsonlPath: string; latest: any; reportMarkdown: string }>(
      "/api/diagnostics/latest"
    ),
  getMessageDiagnostic: (messageId: string) =>
    req<{ ok: boolean; found: boolean; record: any; reportMarkdown: string }>(
      `/api/diagnostics/message/${encodeURIComponent(messageId)}`
    ),

  // Quick-Peek & Live Tuning Workbench API
  getTuningOverview: (projectId?: string) =>
    req<TuningOverviewResponse>(
      `/api/tuning/overview${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`
    ),
  applyTuningConfig: (payload: {
    project_id?: string;
    file: string;
    configName?: string;
    line: number;
    key: string;
    type: "number" | "boolean" | "color";
    value: number | boolean | string;
    sync_studio?: boolean;
  }) =>
    req<{
      ok: boolean;
      file: string;
      line: number;
      key: string;
      oldValue: any;
      newValue: any;
      studioSynced: boolean;
    }>("/api/tuning/config/apply", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getStudioLighting: () => req<StudioLightingState>("/api/tuning/studio/lighting"),
  applyStudioLighting: (payload: {
    preset?: string;
    patch?: Record<string, any>;
    capture_frame?: boolean;
  }) =>
    req<{ ok: boolean; lighting: StudioLightingState; frame?: TuningQuickFrame }>(
      "/api/tuning/studio/lighting",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  listStudioTunableObjects: (q = "", targetPath = "", limit = 36) =>
    req<{ ok: boolean; focused: StudioTunableObject | null; objects: StudioTunableObject[] }>(
      `/api/tuning/studio/objects?q=${encodeURIComponent(q)}&target_path=${encodeURIComponent(targetPath)}&limit=${limit}`
    ),
  applyStudioObject: (payload: {
    target_path: string;
    patch: Record<string, any>;
    capture_frame?: boolean;
  }) =>
    req<{ ok: boolean; object: StudioTunableObject | null; frame?: TuningQuickFrame }>(
      "/api/tuning/studio/object/apply",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  getStudioUiTuning: () =>
    req<{ ok: boolean; screenGuis: StudioTunableUi[] }>("/api/tuning/studio/ui"),
  applyStudioUiTuning: (payload: {
    name: string;
    patch: Record<string, any>;
    capture_frame?: boolean;
  }) =>
    req<{ ok: boolean; screenGuis: StudioTunableUi[]; frame?: TuningQuickFrame }>(
      "/api/tuning/studio/ui/apply",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  captureTuningQuickFrame: (maxWidth = 960) =>
    req<TuningQuickFrame>("/api/tuning/studio/quick-frame", {
      method: "POST",
      body: JSON.stringify({ max_width: maxWidth }),
    }),
  listEvolutions: (projectId?: string, limit = 12) =>
    req<{ ok: boolean; projectId: string; evolutions: VisualEvolutionRecord[] }>(
      `/api/tuning/evolutions?limit=${limit}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ""}`
    ),
  // -- Built-In MCP Gateway & Gemini Web Sync --
  getMcpGatewayStatus: () => req<McpGatewayStatus>("/api/mcp-gateway/status"),
  startMcpGateway: (payload?: { withTunnel?: boolean; tunnelMode?: string }, ctrl?: ReqControl) =>
    req<McpGatewayStatus>("/api/mcp-gateway/start", {
      method: "POST",
      body: JSON.stringify(payload || { withTunnel: true }),
      timeoutMs: 50000,
      ...withCtrl(ctrl),
    }),
  stopMcpGateway: () =>
    req<McpGatewayStatus>("/api/mcp-gateway/stop", { method: "POST" }),
  rotateMcpSecret: () =>
    req<McpGatewayStatus>("/api/mcp-gateway/rotate-secret", { method: "POST" }),
  updateMcpGatewaySettings: (patch: Record<string, any>) =>
    req<McpGatewayStatus>("/api/mcp-gateway/settings", {
      method: "POST",
      body: JSON.stringify(patch),
    }),
  approveMcpRequest: (reqId: string, approved: boolean) =>
    req<{ ok: boolean; id: string; approved: boolean; gateway: McpGatewayStatus }>(
      `/api/mcp-gateway/approve/${encodeURIComponent(reqId)}`,
      { method: "POST", body: JSON.stringify({ approved }) }
    ),
  setMcpActiveSession: (sessionId: string) =>
    req<{ ok: boolean }>("/api/mcp-gateway/active-session", {
      method: "POST",
      body: JSON.stringify({ sessionId }),
    }),
  stageGeminiWebHandoff: (payload: {
    sessionId?: string;
    projectId?: string;
    pickIds?: string[];
    snapshotId?: string;
    imagePath?: string;
    note?: string;
    copyToClipboard?: boolean;
    copyMode?: "auto" | "image" | "text";
    focusGemini?: boolean;
    autoPaste?: boolean;
  }) =>
    req<
      SessionHandoffBrief & {
        focusedGemini?: { ok: boolean; focused: boolean; title: string };
        autoPasted?: { ok: boolean; pasted: boolean; focused: boolean; title: string };
      }
    >("/api/gemini-web/stage-handoff", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  ingestGeminiWebImage: (payload: {
    projectId?: string;
    sessionId?: string;
    srcPath?: string;
    dataBase64?: string;
    filename?: string;
    note?: string;
  }) =>
    req<{ ok: boolean; snapshot: Snapshot; relPath: string; message?: ChatMessage }>(
      "/api/gemini-web/ingest-image",
      { method: "POST", body: JSON.stringify(payload) }
    ),
  ingestLatestDownload: (payload?: { projectId?: string; sessionId?: string }) =>
    req<{ ok: boolean; snapshot: Snapshot; relPath: string; message?: ChatMessage }>(
      "/api/gemini-web/ingest-latest-download",
      { method: "POST", body: JSON.stringify(payload || {}) }
    ),
  getGeminiEmbedStatus: () =>
    req<{
      ok: boolean;
      available: boolean;
      platformSupported: boolean;
      embedMode?: string;
      browserName: string;
      embedded: boolean;
      visible: boolean;
      attachedExisting: boolean;
      geminiTitle: string;
      existingCandidateTitle: string;
      url: string;
      proxyUsed?: string;
      lastError?: string;
    }>("/api/gemini-embed/status"),
  syncGeminiEmbedBounds: (payload: {
    visible: boolean;
    x?: number;
    y?: number;
    width?: number;
    height?: number;
    dpr?: number;
    url?: string;
    autoLaunch?: boolean;
  }) =>
    req<{
      ok: boolean;
      embedded: boolean;
      visible: boolean;
      attachedExisting: boolean;
      embedMode?: string;
      browserName: string;
      geminiTitle: string;
      existingCandidateTitle: string;
      proxyUsed?: string;
      lastError?: string;
    }>("/api/gemini-embed/bounds", {
      method: "POST",
      body: JSON.stringify(payload),
      timeoutMs: 15000,
    }),
  attachExistingGemini: (payload?: { x?: number; y?: number; width?: number; height?: number; dpr?: number }) =>
    req<{
      ok: boolean;
      embedded: boolean;
      attachedExisting: boolean;
      attachedTitle?: string;
      geminiTitle: string;
      existingCandidateTitle: string;
    }>("/api/gemini-embed/attach", {
      method: "POST",
      body: JSON.stringify(payload || {}),
      timeoutMs: 10000,
    }),
  detachGeminiEmbed: (closeSpawned = true) =>
    req<{ ok: boolean; embedded: boolean }>("/api/gemini-embed/detach", {
      method: "POST",
      body: JSON.stringify({ closeSpawned }),
    }),
  focusGeminiEmbed: () =>
    req<{ ok: boolean; focused: boolean; title: string }>("/api/gemini-embed/focus", { method: "POST" }),
  reloadGeminiEmbed: () =>
    req<{ ok: boolean; embedded: boolean; visible: boolean; geminiTitle: string; url?: string }>("/api/gemini-embed/reload", {
      method: "POST",
    }),
  getGeminiDockStatus: () =>
    req<{
      ok: boolean;
      available: boolean;
      browserName: string;
      browserPath: string;
      docked: boolean;
      geminiWindowFound: boolean;
      geminiTitle: string;
      ratio: number;
      url: string;
    }>("/api/gemini-dock/status"),
  openGeminiDock: (payload?: { url?: string; ratio?: number }) =>
    req<{
      ok: boolean;
      launchedNew?: boolean;
      browserName: string;
      docked: boolean;
      geminiWindowFound: boolean;
      geminiTitle: string;
    }>("/api/gemini-dock/open", {
      method: "POST",
      body: JSON.stringify(payload || {}),
      timeoutMs: 15000,
    }),
  undockGeminiDock: () =>
    req<{ ok: boolean; docked: boolean }>("/api/gemini-dock/undock", { method: "POST" }),
  focusGeminiDock: () =>
    req<{ ok: boolean; focused: boolean; title: string }>("/api/gemini-dock/focus", { method: "POST" }),

  // AI-Native Voice Control Port
  getVoiceAgentStatus: () => req<{ ok: boolean } & VoiceAgentStatus>("/api/voice-agent/status"),
  setVoicePolicy: (policy: VoiceSafetyPolicy) =>
    req<{ ok: boolean } & VoiceAgentStatus>("/api/voice-agent/policy", {
      method: "POST",
      body: JSON.stringify({ policy }),
    }),
  callVoiceTool: (toolName: string, args: Record<string, any> = {}, clientName = "GameCraft UI") =>
    req<Record<string, any>>(`/api/voice-agent/call/${encodeURIComponent(toolName)}`, {
      method: "POST",
      headers: { "X-GameCraft-Voice-Client": clientName },
      body: JSON.stringify(args),
    }),
  respondVoiceProposal: (
    proposalId: string,
    payload: { action: "preview" | "commit" | "revert" | "generate_images" | "dismiss"; choice?: string; tweaks?: string }
  ) =>
    req<{ ok: boolean; proposal: VoiceProposal; result?: Record<string, any> }>(
      `/api/voice-agent/proposals/${encodeURIComponent(proposalId)}/respond`,
      { method: "POST", body: JSON.stringify(payload) }
    ),
  resolveVoiceApproval: (approvalId: string, approved: boolean) =>
    req<Record<string, any>>(`/api/voice-agent/approvals/${encodeURIComponent(approvalId)}/resolve`, {
      method: "POST",
      body: JSON.stringify({ approved }),
    }),
  completeVoiceHumanAction: (actionId: string, result: Record<string, any> = {}) =>
    req<{ ok: boolean; humanAction: any }>(
      `/api/voice-agent/human-actions/${encodeURIComponent(actionId)}/complete`,
      { method: "POST", body: JSON.stringify(result) }
    ),
  disconnectVoiceClient: (clientId = "") =>
    req<{ ok: boolean } & VoiceAgentStatus>("/api/voice-agent/disconnect", {
      method: "POST",
      body: JSON.stringify({ clientId }),
    }),

  // Built-In Dual-Engine Native Realtime Voice
  prepareVoice: () => req<{ ok: boolean }>("/api/voice-live/prepare", { method: "POST" }),
  getVoiceLiveStatus: () => req<{ ok: boolean } & VoiceLiveStatus>("/api/voice-live/status"),
  updateVoiceLiveConfig: (patch: Partial<VoiceLiveSettings>) =>
    req<{ ok: boolean } & VoiceLiveStatus>("/api/voice-live/config", {
      method: "POST",
      body: JSON.stringify(patch),
    }),
  downloadVoiceModels: () =>
    req<{ ok: boolean; models: VoiceLiveModelsStatus }>("/api/voice-live/models/download", {
      method: "POST",
    }),
  enrollVoiceprintPcm: (pcmBase64: string) =>
    req<{ ok: boolean; dim?: number; spokenSummary?: string; error?: string }>("/api/voice-live/voiceprint/enroll", {
      method: "POST",
      body: JSON.stringify({ pcmBase64 }),
    }),
  clearVoiceprint: () => req<{ ok: boolean }>("/api/voice-live/voiceprint", { method: "DELETE" }),
  acceptVoiceSuggestion: (suggestionId: string) =>
    req<{ ok: boolean; spokenSummary?: string; error?: string }>(
      `/api/voice-live/suggestion/${encodeURIComponent(suggestionId)}/accept`,
      { method: "POST" }
    ),
  simulateVoiceUtterance: (payload: {
    text: string;
    speaker?: "owner" | "other";
    forceAddressed?: boolean;
  }) =>
    req<Record<string, any>>("/api/voice-live/simulate", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Cockpit Tools Antigravity Account Switcher
  getCockpitAccounts: () => req<CockpitAccountsResponse>("/api/cockpit/accounts"),
  switchCockpitAccount: (payload: {
    accountId: string;
    runtimeTarget?: "antigravity" | "antigravity_ide";
    launchOnSwitch?: boolean;
  }) =>
    req<CockpitAccountsResponse>("/api/cockpit/switch", {
      method: "POST",
      body: JSON.stringify(payload),
      timeoutMs: 30000,
    }),
  launchCockpitApp: () =>
    req<{ ok: boolean; appPath?: string; error?: string }>("/api/cockpit/launch", { method: "POST" }),

  // Milestone 2+: Real-Time Studio 3D Viewport Stream & Director Camera
  getViewportStreamStatus: () => req<Record<string, any>>("/api/viewport-stream/status"),
  updateViewportStreamConfig: (patch: {
    fps?: number;
    quality?: number;
    maxWidth?: number;
    cropMode?: "auto" | "full" | "custom";
    smartThrottle?: boolean;
  }) =>
    req<Record<string, any>>("/api/viewport-stream/config", {
      method: "POST",
      body: JSON.stringify(patch),
    }),
  calibrateViewportStream: () =>
    req<Record<string, any>>("/api/viewport-stream/calibrate", { method: "POST" }),
  locateViewportTarget: (payload: { query?: string; region?: string; candidateIndex?: number }) =>
    req<Record<string, any>>("/api/viewport-stream/locate", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  freezeViewportSnapshot: (
    projectId: string,
    title = "",
    frameOpts?: { frameId?: number; generation?: number; renderedFrameSeq?: number; frameHash?: string },
  ) =>
    req<{ ok: boolean; snapshot?: Snapshot }>("/api/viewport-stream/snapshot-freeze", {
      method: "POST",
      body: JSON.stringify({
        projectId,
        title,
        ...(frameOpts?.frameId != null ? { frameId: frameOpts.frameId } : {}),
        ...(frameOpts?.generation != null ? { generation: frameOpts.generation } : {}),
        ...(frameOpts?.renderedFrameSeq != null ? { renderedFrameSeq: frameOpts.renderedFrameSeq } : {}),
        ...(frameOpts?.frameHash ? { frameHash: frameOpts.frameHash } : {}),
      }),
    }),
  getToolchainStatus: () => req<Record<string, any>>("/api/toolchain/status"),
  confirmIntentOperation: (payload: {
    pendingOperationId: string;
    decision: "confirm" | "preserve" | "cancel";
    sessionId?: string;
    projectId?: string;
  }) =>
    req<{
      ok: boolean;
      cancelled?: boolean;
      error?: string;
      message?: string;
      intentResolution?: Record<string, any> | null;
      operationReceipt?: OperationReceipt | null;
      reply?: string;
      snapshot?: Snapshot | null;
    }>("/api/intent/confirm", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  submitM4CreativeCardDecision: (
    projectId: string,
    body: {
      decision: "keep" | "update" | "branch";
      proposalSummary?: string;
      conflicts?: string[];
      updatedCard?: any;
      branchName?: string;
    }
  ) =>
    req<{
      ok: boolean;
      error?: string;
      decision?: string;
      decisionRecord?: any;
      card?: any;
      branch?: any;
      branchProjectId?: string;
      message?: string;
      note?: string;
    }>(`/api/m4/creative-card/${encodeURIComponent(projectId)}/decision`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // Wave 1.4: Web Game Desktop Preview, Takeover, Build & Export
  getWebState: (projectId?: string) =>
    req<WebPreviewState>(
      `/api/web/state${projectId ? `?projectId=${encodeURIComponent(projectId)}` : ""}`
    ),
  buildWebProject: (projectId?: string) =>
    req<{ ok: boolean; build?: any; state: WebPreviewState }>("/api/web/build", {
      method: "POST",
      body: JSON.stringify(projectId ? { projectId } : {}),
    }),
  startWebPreview: (projectId?: string, opts?: { artifactId?: string; autoBuild?: boolean }) =>
    req<{ ok: boolean; error?: string; preview?: any; state: WebPreviewState }>("/api/web/preview/start", {
      method: "POST",
      body: JSON.stringify({
        ...(projectId ? { projectId } : {}),
        ...(opts?.artifactId ? { artifactId: opts.artifactId } : {}),
        ...(opts?.autoBuild !== undefined ? { autoBuild: opts.autoBuild } : {}),
      }),
    }),
  reloadWebPreview: (projectId?: string) =>
    req<{ ok: boolean; error?: string; preview?: any; state: WebPreviewState }>("/api/web/preview/reload", {
      method: "POST",
      body: JSON.stringify(projectId ? { projectId } : {}),
    }),
  stopWebPreview: (projectId?: string) =>
    req<{ ok: boolean; preview?: any; state: WebPreviewState }>("/api/web/preview/stop", {
      method: "POST",
      body: JSON.stringify(projectId ? { projectId } : {}),
    }),
  takeoverWebPreview: (projectId: string | undefined, owner: "user" | "ai" | "none", expectedEpoch?: number) =>
    req<{ ok: boolean; takeover?: any; state: WebPreviewState }>("/api/web/preview/takeover", {
      method: "POST",
      body: JSON.stringify({
        ...(projectId ? { projectId } : {}),
        owner,
        ...(expectedEpoch !== undefined ? { expectedEpoch } : {}),
      }),
    }),
  setWebPreviewTakeover: (
    projectId: string | undefined,
    takenOver: boolean,
    reason?: string,
    expectedEpoch?: number
  ) =>
    req<{ ok: boolean; takeover?: any; state?: WebPreviewState }>("/api/web/preview/takeover", {
      method: "POST",
      body: JSON.stringify({
        ...(projectId ? { projectId } : {}),
        takenOver,
        owner: takenOver ? "user" : "none",
        ...(reason ? { reason } : {}),
        ...(expectedEpoch !== undefined ? { expectedEpoch } : {}),
      }),
    }),
  openWebPreviewWindow: (projectId?: string) =>
    req<{ ok: boolean; error?: string; window?: any; state: WebPreviewState }>("/api/web/preview/open-window", {
      method: "POST",
      body: JSON.stringify(projectId ? { projectId } : {}),
    }),
  exportWebProject: (projectId?: string, artifactId?: string) =>
    req<{ ok: boolean; export?: any; state: WebPreviewState }>("/api/web/export", {
      method: "POST",
      body: JSON.stringify({
        ...(projectId ? { projectId } : {}),
        ...(artifactId ? { artifactId } : {}),
      }),
    }),
  openWebExportDir: (projectId?: string) =>
    req<{ ok: boolean; path: string }>("/api/web/export/open-dir", {
      method: "POST",
      body: JSON.stringify(projectId ? { projectId } : {}),
    }),
  getWebLogs: (projectId?: string, limit = 50) =>
    req<{ ok: boolean; running: boolean; logs: Array<{ ts: number; level: string; source: string; message: string }> }>(
      `/api/web/logs?limit=${limit}${projectId ? `&projectId=${encodeURIComponent(projectId)}` : ""}`
    ),

  // Phase 2 Track C-07: Project long-term memory management
  listProjectMemories: async (
    projectId: string,
    opts?: { cursor?: string; state?: string; limit?: number }
  ): Promise<ProjectMemoryListResponse> => {
    const qs = new URLSearchParams();
    if (opts?.cursor) qs.set("cursor", opts.cursor);
    if (opts?.state && opts.state !== "all") qs.set("state", opts.state);
    if (typeof opts?.limit === "number") qs.set("limit", String(opts.limit));
    const query = qs.toString();
    const raw = await req<any>(
      `/api/projects/${encodeURIComponent(projectId)}/memory${query ? `?${query}` : ""}`
    );
    const list = Array.isArray(raw?.items)
      ? raw.items
      : Array.isArray(raw?.memories)
        ? raw.memories
        : [];
    const items: ProjectMemoryItem[] = list.map((it: any) => ({
      memoryId: String(it.memoryId ?? it.memory_id ?? ""),
      projectId: String(it.projectId ?? it.project_id ?? projectId),
      engineKind: it.engineKind ?? it.engine_kind,
      category: String(it.category ?? "decision"),
      title: String(it.title ?? ""),
      content: String(it.content ?? ""),
      sourceRevision: it.sourceRevision ?? it.source_revision,
      revision: typeof it.revision === "number" ? it.revision : Number(it.rev ?? 1),
      state: (
        it.state ??
        it.status ??
        (it.forgotten ? "forgotten" : it.stale === true ? "stale" : "unknown")
      ) as ProjectMemoryItem["state"],
      origin: it.origin,
      authority: it.authority,
      visibility: it.visibility,
      subjectRef: it.subjectRef ?? it.subject_ref,
      pinned: Boolean(it.pinned),
      forgotten: Boolean(it.forgotten),
      tags: Array.isArray(it.tags) ? it.tags : [],
      evidenceRefs: Array.isArray(it.evidenceRefs)
        ? it.evidenceRefs
        : Array.isArray(it.evidence_refs)
          ? it.evidence_refs
          : [],
      dependencies: Array.isArray(it.dependencies) ? it.dependencies : [],
      lastValidatedAt: it.lastValidatedAt ?? it.last_validated_at ?? null,
      createdAt: it.createdAt ?? it.created_at,
      updatedAt: it.updatedAt ?? it.updated_at,
      conflictDetail: it.conflictDetail ?? it.conflict_detail,
    }));
    return {
      ok: raw?.ok !== false,
      projectId: raw?.projectId ?? raw?.project_id ?? projectId,
      enabled: typeof raw?.enabled === "boolean" ? raw.enabled : undefined,
      mode:
        raw?.mode === "off" || raw?.mode === "on_demand" || raw?.mode === "auto"
          ? raw.mode
          : undefined,
      memoryEpoch: raw?.memoryEpoch ?? raw?.memory_epoch,
      indexEpoch: raw?.indexEpoch ?? raw?.index_epoch,
      items,
      nextCursor: raw?.nextCursor ?? raw?.next_cursor ?? null,
      total: typeof raw?.total === "number" ? raw.total : items.length,
      error: raw?.error,
    };
  },
  updateProjectMemory: (
    projectId: string,
    memoryId: string,
    payload: ProjectMemoryUpdatePayload
  ) =>
    req<{ ok: boolean; item?: any; memory?: any; error?: string; conflict?: any }>(
      `/api/projects/${encodeURIComponent(projectId)}/memory/${encodeURIComponent(memoryId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    ),
  forgetProjectMemory: (
    projectId: string,
    memoryId: string,
    opts?: { requestId?: string; expectedRevision?: number } | string
  ) => {
    const requestId =
      typeof opts === "string"
        ? opts
        : opts?.requestId || `forget_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    const expectedRevision = typeof opts === "object" ? opts?.expectedRevision : undefined;
    return req<{
      ok: boolean;
      forgotten?: boolean;
      logicalForget?: boolean;
      sourceUntouched?: boolean;
      memoryId?: string;
      error?: string;
    }>(
      `/api/projects/${encodeURIComponent(projectId)}/memory/${encodeURIComponent(memoryId)}/forget`,
      {
        method: "POST",
        body: JSON.stringify({
          requestId,
          ...(typeof expectedRevision === "number" ? { expectedRevision } : {}),
        }),
      }
    );
  },
  rebuildProjectMemoryIndex: (projectId: string) =>
    req<{ ok: boolean; indexedNodes?: number; indexEpoch?: number; error?: string }>(
      `/api/projects/${encodeURIComponent(projectId)}/memory/rebuild-index`,
      { method: "POST", body: JSON.stringify({}) }
    ),
  getProjectMemorySettings: (projectId: string) =>
    req<ProjectMemorySettingsResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/memory/settings`
    ),
  updateProjectMemorySettings: (
    projectId: string,
    patch: { enabled?: boolean; mode?: ProjectMemoryScopeMode }
  ) =>
    req<ProjectMemorySettingsResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/memory/settings`,
      {
        method: "PATCH",
        body: JSON.stringify(patch),
      }
    ),
  getAgentUsageLedger: (opts?: { limit?: number; projectId?: string; sessionId?: string }) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(opts?.limit ?? 50));
    if (opts?.projectId) qs.set("project_id", opts.projectId);
    if (opts?.sessionId) qs.set("session_id", opts.sessionId);
    return req<AgentUsageLedgerResponse>(`/api/agent/usage-ledger?${qs.toString()}`);
  },
};
