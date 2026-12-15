import type {
  AppConfig,
  CcSwitchStatus,
  ChatMessage,
  ContentClass,
  DesktopAppInfo,
  DiffResponse,
  FileReadResult,
  GenexBoardData,
  GenexState,
  KnowledgeBundle,
  MapDirectorState,
  ModelCatalogGroup,
  ModelInfo,
  NetworkProxyStatus,
  ProxyNodesResponse,
  SearchFileItem,
  Session,
  SessionMemory,
  SessionWorkflowState,
  Snapshot,
  SpatialPick,
  UpdaterState,
  UsageSnapshot,
  WorkflowCheckpoint,
  WorkerRole,
  WorkerTask,
  WorkspaceFile,
} from "./types";

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      detail = err?.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

export const api = {
  getConfig: () => req<AppConfig>("/api/config"),
  patchConfig: (patch: Record<string, any>) =>
    req<AppConfig>("/api/config", { method: "PATCH", body: JSON.stringify(patch) }),
  addProject: (root: string, name?: string, kind = "roblox") =>
    req<AppConfig>("/api/projects", { method: "POST", body: JSON.stringify({ root, name, kind }) }),

  getModelsCatalog: (refresh = false) =>
    req<{ groups: ModelCatalogGroup[] }>(`/api/models/catalog${refresh ? "?refresh=true" : ""}`),
  probeProvider: (payload: { protocol: string; base_url: string; api_key: string }) =>
    req<{ ok: boolean; latencyMs: number; error?: string; models: Array<{ id: string; label: string }> }>(
      "/api/providers/probe",
      { method: "POST", body: JSON.stringify(payload) }
    ),
  getCcSwitchStatus: () => req<CcSwitchStatus>("/api/cc-switch/status"),
  probeCcSwitch: (ccId: string) =>
    req<{ ok: boolean; latencyMs: number; error?: string; models: Array<{ id: string; label: string }> }>(
      "/api/cc-switch/probe",
      { method: "POST", body: JSON.stringify({ cc_id: ccId }) }
    ),
  importCcSwitch: () =>
    req<{ ok: boolean; imported: number; config: AppConfig }>("/api/cc-switch/import", { method: "POST" }),
  getKnowledge: () => req<KnowledgeBundle>("/api/knowledge"),
  saveKnowledge: (payload: {
    modelingExperience?: string;
    mapExperience?: string;
    verificationRules?: string;
    userMemory?: string;
  }) => req<KnowledgeBundle>("/api/knowledge", { method: "PUT", body: JSON.stringify(payload) }),

  getStudioStatus: () => req<{ ok: boolean; connected: boolean; studios: any[]; error?: string }>("/api/studio/status"),

  listSessions: (projectId?: string) =>
    req<{ sessions: Session[] }>(`/api/sessions${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  createSession: (projectId: string, title = "新对话", provider?: string) =>
    req<Session>("/api/sessions", { method: "POST", body: JSON.stringify({ project_id: projectId, title, provider }) }),
  updateSession: (sessionId: string, patch: { title?: string; provider?: string }) =>
    req<Session>(`/api/sessions/${sessionId}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteSession: (sessionId: string) => req<{ ok: boolean }>(`/api/sessions/${sessionId}`, { method: "DELETE" }),
  listMessages: (sessionId: string) => req<{ messages: ChatMessage[] }>(`/api/sessions/${sessionId}/messages`),

  listSnapshots: (projectId?: string) =>
    req<{ snapshots: Snapshot[] }>(`/api/snapshots${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  getSnapshot: (snapshotId: string) =>
    req<{ snapshot: Snapshot; picks: SpatialPick[]; parentSnapshot: Snapshot | null }>(`/api/snapshots/${snapshotId}`),
  captureStudio: (payload: {
    project_id?: string;
    session_id?: string;
    title?: string;
    parent_snapshot_id?: string;
    restore_parent_camera?: boolean;
    camera_preset?: string;
    target_path?: string;
    auto_decompose?: boolean;
  }) => req<{ ok: boolean; snapshot: Snapshot }>("/api/snapshots/capture-studio", { method: "POST", body: JSON.stringify(payload) }),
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
  auditLiveScene: (projectId?: string) =>
    req<{ ok: boolean; audit: any }>(`/api/map-director/audit${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`, {
      method: "POST",
    }),
  isolateRenderModel: (payload: {
    project_id?: string;
    target_path?: string;
    query?: string;
    source_snapshot_id?: string;
    pick_id?: string;
  }) =>
    req<{ ok: boolean; sheet: Snapshot; views: Snapshot[]; isolation: Record<string, any> }>("/api/studio/isolate-render", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  captureMotion: (payload: {
    project_id?: string;
    target_path?: string;
    query?: string;
    step_luau?: string;
    frame_count?: number;
    interval_sec?: number;
    in_playtest?: boolean;
    title?: string;
  }) =>
    req<{ ok: boolean; anim: Snapshot; sheet: Snapshot; motion: Record<string, any> }>("/api/studio/capture-motion", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  verifyGameplay: (payload: {
    project_id?: string;
    test_goal?: string;
    navigate_to?: string;
    key_actions?: Array<Record<string, any>>;
    client_test_luau?: string;
    server_test_luau?: string;
    capture_motion?: boolean;
    stop_after?: boolean;
  }) =>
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
    }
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
    }>(`/api/snapshots/${snapshotId}/segment-refine`, { method: "POST", body: JSON.stringify(payload) }),
  decomposeSnapshot: (snapshotId: string, mode: "auto" | "sam_local" | "vlm_semantic" = "auto") =>
    req<{ ok: boolean; vlmCount: number; engine?: string; snapshot: Snapshot }>(
      `/api/snapshots/${snapshotId}/decompose?mode=${encodeURIComponent(mode)}`,
      { method: "POST" }
    ),
  pickSnapshot: (snapshotId: string, payload: { u: number; v: number; box?: number[] | null; radius?: number }) =>
    req<{ ok: boolean; pick: SpatialPick }>(`/api/snapshots/${snapshotId}/pick`, { method: "POST", body: JSON.stringify(payload) }),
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
  pickModel3D: (payload: Record<string, any>) =>
    req<{ ok: boolean; snapshot: Snapshot; pick: SpatialPick }>("/api/models/pick", {
      method: "POST",
      body: JSON.stringify(payload),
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
  planFeatureBuild: (payload: {
    project_id?: string;
    goal: string;
    summary?: string;
    mode?: "append" | "replace_pending";
  }) =>
    req<{ ok: boolean; addedSteps: any[]; builds: GenexState["builds"]; stats: Record<string, number> }>("/api/builds/plan", {
      method: "POST",
      body: JSON.stringify(payload),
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
  }) => req<{ ok: boolean; worker: WorkerTask }>("/api/workers", { method: "POST", body: JSON.stringify(payload) }),
  replyWorker: (workerId: string, answer: string) =>
    req<{ ok: boolean; worker: WorkerTask }>(`/api/workers/${encodeURIComponent(workerId)}/reply`, {
      method: "POST",
      body: JSON.stringify({ answer }),
    }),
  cancelWorker: (workerId: string) =>
    req<{ ok: boolean; worker: WorkerTask }>(`/api/workers/${encodeURIComponent(workerId)}/cancel`, { method: "POST" }),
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
  steerSession: (sessionId: string, message: string) =>
    req<{ ok: boolean; note: { id: string; text: string; createdAt: string }; pendingCount: number }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/steer`,
      { method: "POST", body: JSON.stringify({ message }) }
    ),
  compactSession: (sessionId: string) =>
    req<{ ok: boolean; memory: SessionMemory }>(`/api/sessions/${encodeURIComponent(sessionId)}/compact`, {
      method: "POST",
    }),
  getSessionWorkflow: (sessionId: string) =>
    req<SessionWorkflowState>(`/api/sessions/${encodeURIComponent(sessionId)}/workflow`),
  createCheckpoint: (payload: { project_id?: string; session_id?: string; label?: string; save_studio?: boolean }) =>
    req<{ ok: boolean; checkpoint: WorkflowCheckpoint }>("/api/checkpoints", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  restoreCheckpoint: (checkpointId: string, payload: { project_id?: string; restore_place?: boolean } = {}) =>
    req<{ ok: boolean; checkpoint: WorkflowCheckpoint; restoredFiles: string[]; notes: string[] }>(
      `/api/checkpoints/${encodeURIComponent(checkpointId)}/restore`,
      { method: "POST", body: JSON.stringify(payload) }
    ),
  runVisualCritic: (payload: { project_id?: string; snapshot_id: string; goal?: string }) =>
    req<{ ok: boolean; critic: Record<string, any> }>("/api/workflow/critic", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // GitCode Auto-Updater & Network Proxy / Clash Node APIs
  getNetworkProxy: () => req<NetworkProxyStatus>("/api/network/proxy"),
  getProxyNodes: () => req<ProxyNodesResponse>("/api/network/proxy/nodes"),
  selectProxyNode: (group: string, node: string) =>
    req<{ ok: boolean; group: string; node: string; error?: string }>("/api/network/proxy/select", {
      method: "POST",
      body: JSON.stringify({ group, node }),
    }),
  testProxyDelays: (group: string, nodes?: string[]) =>
    req<{ ok: boolean; group: string; delays: Record<string, number>; error?: string }>("/api/network/proxy/test-delay", {
      method: "POST",
      body: JSON.stringify({ group, nodes }),
    }),
  getUpdaterStatus: () => req<UpdaterState>("/api/updater/status"),
  checkUpdates: (payload?: { repo_url?: string; token?: string; branch?: string; include_prerelease?: boolean }) =>
    req<UpdaterState>("/api/updater/check", {
      method: "POST",
      body: JSON.stringify(payload || {}),
    }),
  applyUpdate: () => req<UpdaterState>("/api/updater/apply", { method: "POST" }),
  restartForUpdate: () => req<{ ok: boolean; restarting?: boolean; message?: string; error?: string }>("/api/updater/restart", { method: "POST" }),
};
