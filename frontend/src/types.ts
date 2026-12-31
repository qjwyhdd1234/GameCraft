export type AgentMode = "agent" | "plan" | "ask";
export type WorkflowSpeed = "auto" | "fast" | "continuous";
export type EffortLevel =
  | "none"
  | "minimal"
  | "low"
  | "medium"
  | "high"
  | "xhigh"
  | "max"
  | "ultra"
  | "persistent";
export type WorkflowDomainId =
  | "auto"
  | "character_outfit"
  | "scene_prop_foliage"
  | "map_level"
  | "gameplay_system"
  | "ui_hud"
  | "animation_vfx"
  | "debug_qa_opt"
  | "design_orchestration";

export interface WorkflowConfig {
  defaultSpeed?: WorkflowSpeed;
  hardFinishGate?: boolean;
  maxGateRetries?: number;
  autoCheckpoint?: boolean;
  visualCritic?: "off" | "auto" | "always";
  criticProvider?: string;
  criticModel?: string;
  autoCompactMessages?: number;
}

export interface WorkflowStage {
  index: number;
  id: string;
  title: string;
  focus: string;
  gateKind: string;
  shouldCritic: boolean;
  status: "pending" | "in_progress" | "done" | "warn" | "needs_you" | "skipped";
}

export interface WorkflowCheckpoint {
  id: string;
  project_id: string;
  session_id: string;
  label: string;
  stage_index: number;
  git_head: string;
  git_stash_ref: string;
  backup_dir: string;
  studio_saved: boolean;
  snapshot_id: string;
  meta: {
    backedFiles?: string[];
    backedFileCount?: number;
    placeBackup?: string;
    isGitRepo?: boolean;
  };
  created_at: string;
}

export interface SessionMemory {
  compactedNow?: boolean;
  session_id: string;
  project_id: string;
  summary_md: string;
  facts: {
    knownCoordinates?: string[];
    touchedAssets?: string[];
    completedStages?: string[];
    userDecisions?: string[];
    openIssues?: string[];
  };
  compacted_count: number;
  updated_at: string;
}

export interface RunJournalEntry {
  id: string;
  session_id: string;
  project_id: string;
  speed: string;
  stage_title: string;
  status: string;
  summary: string;
  gate?: { passed?: boolean; required?: string; detail?: string; defects?: string[] };
  critic?: { skipped?: boolean; score?: number; pass?: boolean; summary?: string; reviewer?: string; defects?: Array<{ severity: string; area: string; issue: string; fix: string }> };
  checkpoint_id?: string;
  created_at: string;
}

export interface SessionWorkflowState {
  sessionId: string;
  memory: SessionMemory | null;
  journal: RunJournalEntry[];
  checkpoints: WorkflowCheckpoint[];
  pendingSteers: Array<{ id: string; text: string; createdAt: string }>;
}

export interface ProjectEntry {
  id: string;
  name: string;
  root: string;
  kind: string;
}

export interface CustomProvider {
  id: string;
  name: string;
  protocol: "openai" | "openai_responses" | "anthropic" | "gemini";
  baseUrl: string;
  apiKey: string;
  models: string[];
  enabled: boolean;
}

export interface CcSwitchProvider {
  id: string;
  providerId: string;
  source: string;
  appType: string;
  name: string;
  rawName: string;
  host: string;
  protocol: "openai" | "openai_responses" | "anthropic" | "gemini";
  baseUrl: string;
  hasKey: boolean;
  keyHint: string;
  models: string[];
  isCurrent: boolean;
  enabled: boolean;
}

export interface CcSwitchStatus {
  ok: boolean;
  found: boolean;
  dbPath: string;
  autoSync: boolean;
  count: number;
  providers: CcSwitchProvider[];
}

export interface KnowledgeBundle {
  ok?: boolean;
  modelingExperience: string;
  scenePropExperience?: string;
  mapExperience: string;
  gameplayExperience?: string;
  uiUxExperience?: string;
  animationVfxExperience?: string;
  debugOptExperience?: string;
  designOrchestrationExperience?: string;
  audioCameraFeelExperience?: string;
  verificationRules?: string;
  userMemory: string;
  modelingPath: string;
  scenePropPath?: string;
  mapPath: string;
  gameplayPath?: string;
  uiUxPath?: string;
  animationVfxPath?: string;
  debugOptPath?: string;
  designOrchestrationPath?: string;
  audioCameraFeelPath?: string;
  verificationPath?: string;
  userMemoryPath: string;
  localSkillsCount: number;
  localSkillNamesSample: string[];
}

export interface ModelEffortOption {
  value: EffortLevel;
  label: string;
  description?: string;
}

export interface ModelCatalogItem {
  id: string;
  label: string;
  vendor?: string;
  vendorLabel?: string;
  supportsEffort?: boolean;
  effortLevels?: ModelEffortOption[];
  defaultEffort?: EffortLevel;
  effortFamilyId?: string;
  familyLabel?: string;
  fixedEffort?: EffortLevel;
  effortModelMap?: Record<string, string>;
}

export interface ModelCatalogGroup {
  provider: string;
  name: string;
  badge: string;
  ready: boolean;
  supportsEffort: boolean;
  models: ModelCatalogItem[];
}

export interface RoleModelSlot {
  provider: string;
  model: string;
  effort?: string;
}

export interface EngineConfig {
  nativeToolsEnabled?: boolean;
  provider: string;
  model?: string;
  effort?: EffortLevel;
  geminiApiKeys: string[];
  geminiModel: string;
  geminiBaseUrl: string;
  openaiBaseUrl: string;
  openaiApiKey: string;
  openaiModel: string;
  agyBin: string;
  codexBin: string;
  geminiCliBin?: string;
  autoSyncCcSwitch?: boolean;
  ccSwitchDbPath?: string;
  autoInjectExperience?: boolean;
  customProviders?: CustomProvider[];
  autoCaptureAfterEdit: boolean;
  autoSaveStudioAfterEdit?: boolean;
  autoDecomposeSnapshot: boolean;
  roleModels?: {
    lead?: RoleModelSlot;
    worker?: RoleModelSlot;
    critic?: RoleModelSlot;
  };
  workflow?: WorkflowConfig;
}

export interface ContentClass {
  kind: "terrain_map" | "modeling" | "concept_art" | "ui_hud" | "other";
  label: string;
  autoDecompose: boolean;
}

export interface MapDirectorState {
  referenceImagePath: string;
  referenceTitle: string;
  referenceUrl?: string;
  referencePalette?: {
    width: number;
    height: number;
    meanLuminance: number;
    meanSaturation: number;
    skyAvgHex: string;
    groundAvgHex: string;
    dominantColors: Array<{ hex: string; rgb: number[]; ratio: number }>;
  } | null;
  referenceCamera?: Record<string, any> | null;
  cameraBookmarks: Array<{ id: string; name: string; camera: Record<string, any>; createdAt?: string }>;
}

export interface UpdaterConfig {
  autoCheck?: boolean;
  repoUrl?: string;
  branch?: string;
  token?: string;
  includePrerelease?: boolean;
  lastCheckedAt?: number;
}

export interface UpdateCheckResult {
  ok: boolean;
  currentVersion: string;
  latestVersion: string;
  hasUpdate: boolean;
  source: string;
  repoUrl: string;
  releaseName: string;
  releaseNotes: string;
  publishedAt: string;
  releaseUrl: string;
  assetName: string;
  assetSize: number;
  downloadUrl: string;
  applyMode: "git_pull" | "windows_zip" | "windows_exe" | "macos_dmg" | "macos_zip" | "browser";
  platform: string;
  isFrozen: boolean;
  checkedAt: number;
  error: string;
}

export interface UpdaterState {
  status: "idle" | "checking" | "available" | "up_to_date" | "downloading" | "applying" | "ready_to_restart" | "restarting" | "error";
  currentVersion: string;
  resolvedRepoUrl: string;
  platform: string;
  isFrozen: boolean;
  isGitRepo: boolean;
  progressPct: number;
  downloadedBytes: number;
  totalBytes: number;
  message: string;
  error: string;
  checkResult: UpdateCheckResult | null;
  downloadedPath: string;
  stagedDir: string;
  canRestart: boolean;
}

export interface NetworkConfig {
  proxyMode?: "system" | "manual" | "direct";
  proxyUrl?: string;
  noProxy?: string;
  clashGroup?: string;
  clashControllerUrl?: string;
  clashSecret?: string;
}

export interface ProxyListenerInfo {
  name?: string;
  type?: string;
  port: number;
  proxy?: string;
  proxyUrl: string;
}

export interface ProxyNodeItem {
  name: string;
  type: string;
  delayMs: number;
  isGroup: boolean;
  isMeta: boolean;
  alive: boolean;
}

export interface ProxyGroupInfo {
  name: string;
  now: string;
  nowDelayMs: number;
  count: number;
  nodes: ProxyNodeItem[];
}

export interface ProxyNodesResponse {
  ok?: boolean;
  connected: boolean;
  transport?: string;
  clientName: string;
  proxyUrl: string;
  running: boolean;
  listeners: ProxyListenerInfo[];
  groups: ProxyGroupInfo[];
  activeGroup: string;
  activeNode: string;
  activeDelayMs: number;
}

export interface NetworkProxyStatus {
  ok?: boolean;
  mode: "system" | "manual" | "direct";
  source: string;
  clientName?: string;
  localClientRunning?: boolean;
  listeners?: ProxyListenerInfo[];
  controllerConnected?: boolean;
  activeGroup?: string;
  activeNode?: string;
  activeDelayMs?: number;
  httpProxy: string;
  httpsProxy: string;
  socksProxy: string;
  activeProxy: string;
  effectiveProxy: string;
  effectiveNoProxy: string;
  socksSupported: boolean;
}

export interface McpGatewayApproval {
  id: string;
  kind: "tool_write" | "oauth_pair" | string;
  title: string;
  detail: string;
  createdAt: number;
}

export interface McpGatewayCallLog {
  id: string;
  tool: string;
  ok: boolean;
  detail: string;
  durationSec?: number;
  summary: string;
  snapshotId?: string;
  at: number;
}

export interface McpGatewayTunnelStatus {
  installed: boolean;
  binary: string;
  running: boolean;
  ready: boolean;
  adopted?: boolean;
  pid?: number;
  mode: "none" | "quick" | "named" | string;
  origin: string;
  metricsPort: number;
  startedAt: number;
  error: string;
}

export interface McpGatewayStatus {
  ok?: boolean;
  running: boolean;
  port: number;
  autoStart?: boolean;
  keepTunnelAlive?: boolean;
  authMode: "secret_url" | "oauth" | string;
  permissionMode: "auto" | "confirm_write" | string;
  tunnelMode: "quick" | "named" | "none" | string;
  namedTunnelOrigin: string;
  hasNamedTunnelToken: boolean;
  autoWatchDownloads: boolean;
  localEndpointUrl: string;
  publicEndpointUrl: string;
  activeEndpointUrl: string;
  tunnel: McpGatewayTunnelStatus;
  pendingApprovals: McpGatewayApproval[];
  recentCalls: McpGatewayCallLog[];
  recentHttp?: Array<{ method: string; path: string; status: number; at: number }>;
  oauthClientsCount?: number;
  oauthTokensCount?: number;
  startedAt: number;
  error: string;
}

export interface SessionHandoffBrief {
  ok: boolean;
  projectId: string;
  projectName: string;
  projectRoot: string;
  sessionId: string;
  sessionTitle: string;
  geminiWebUrl: string;
  handoffText: string;
  primaryImagePath: string;
  referenceRel: string;
  picksCount: number;
  buildsDone: number;
  buildsTotal: number;
  clipboard?: { copiedImage: boolean; copiedText: boolean };
}

export interface GameCraftElectronShell {
  isElectron: boolean;
  platform: string;
  setGeminiBounds: (bounds: { visible: boolean; x: number; y: number; width: number; height: number }) => void;
  navigateGemini: (url: string) => void;
  geminiGoBack: () => void;
  geminiGoForward: () => void;
  geminiReload: () => void;
  sendToGeminiWeb: (payload: { imagePath?: string; text?: string }) => Promise<{ ok: boolean; pastedImage?: boolean; insertedText?: boolean; note?: string }>;
  onGeminiUrlChanged: (cb: (url: string) => void) => () => void;
  onGeminiImageIngested: (cb: (info: { ok: boolean; relPath?: string; error?: string }) => void) => () => void;
}

declare global {
  interface Window {
    gamecraftShell?: GameCraftElectronShell;
  }
}

export interface AppConfig {
  activeProjectId: string;
  projects: ProjectEntry[];
  engine: EngineConfig;
  ui: { theme: string; splitRatio: number };
  updater?: UpdaterConfig;
  network?: NetworkConfig;
  mcpGateway?: {
    autoStart?: boolean;
    port?: number;
    authMode?: "secret_url" | "oauth";
    permissionMode?: "auto" | "confirm_write";
    tunnelMode?: "quick" | "named" | "none";
    namedTunnelToken?: string;
    namedTunnelOrigin?: string;
    autoWatchDownloads?: boolean;
  };
}

export interface SpatialRegion {
  id: string;
  label: string;
  category: string;
  fullName?: string;
  description?: string;
  box: [number, number, number, number];
  polygons?: Array<Array<[number, number]>>;
  centroid?: [number, number];
  contourFitted?: boolean;
  worldPos?: number[];
  worldSize?: number[];
  childCount?: number;
  source?: string;
}

export interface Snapshot {
  id: string;
  project_id: string;
  session_id: string;
  source: "roblox_studio" | "model_3d" | "render_2d" | "isolated_model" | string;
  title: string;
  image_path: string;
  imageUrl: string;
  meta: Record<string, any>;
  regions: SpatialRegion[];
  parent_snapshot_id: string;
  created_at: string;
  contentClass?: ContentClass;
}

export interface ContainedPart {
  name: string;
  fullName?: string;
  className?: string;
  position?: number[];
  size?: number[];
  localCenter?: number[];
  localSize?: number[];
  material?: string;
  materials?: string[];
  color?: string;
  triangles?: number;
}

export interface SpatialPick {
  id: string;
  snapshot_id: string;
  project_id: string;
  kind: string;
  u: number;
  v: number;
  box: [number, number, number, number] | null;
  annotatedUrl: string;
  cropUrl: string;
  anchor: {
    kind?: string;
    modelPath?: string;
    uv?: [number, number];
    box?: [number, number, number, number] | null;
    silhouette?: {
      polygons?: Array<Array<[number, number]>>;
      box?: number[];
      centroid?: [number, number];
      label?: string;
    } | null;
    promptPoints?: Array<{ u: number; v: number; label: 1 | 0 }>;
    isolatedFrom?: string | null;
    primary?: {
      worldPosition?: number[];
      normal?: number[];
      distance?: number;
      material?: string;
      hitInstance?: { name: string; fullName: string; className: string };
      ownerModel?: { name: string; fullName: string; worldPos?: number[]; worldSize?: number[] } | null;
    };
    hitMesh?: {
      name: string;
      localPosition: number[];
      localNormal?: number[] | null;
      bounds?: { min: number[]; max: number[]; size: number[] } | null;
    };
    uniqueTargets?: Array<{ name: string; fullName: string; className: string; hitCount?: number }>;
    containedParts?: ContainedPart[];
    nearbyObjects?: Array<{ name: string; fullName: string; distanceFromHit?: number; worldPos?: number[] }>;
  };
  created_at: string;
}

export interface AttachedPickDraft {
  pick: SpatialPick;
  focusedPartPaths: string[];
}

export interface ViewportFrameMeta {
  frameId: number;
  generation: number;
  sourceSequence?: number;
  renderedFrameSeq?: number;
  frameHash?: string;
  imageSizePx?: [number, number];
  capturedAt?: number;
  cameraCapturedAt?: number | null;
  cameraAgeMs?: number | null;
  alignment?: string;
}

export interface StudioPlacementPreflight {
  compatible: boolean;
  maxParts: number;
  partCount: number;
  exceedsPartLimit: boolean;
  unsupportedShapes: string[];
  warnings?: string[];
  reason?: string;
}

export interface VisualComparisonMeta {
  comparable: boolean;
  validAsVisualProof?: boolean;
  reason?: string;
  comparabilityReason?: string;
  comparabilityReasons?: string[];
  beforeEvidenceId?: string;
  afterEvidenceId?: string;
  beforeImageUrl?: string | null;
  afterImageUrl?: string | null;
  operationId?: string;
  diffScore?: number | null;
  beforeFrameId?: number | null;
  afterFrameId?: number | null;
  beforeGeneration?: number | null;
  afterGeneration?: number | null;
  beforeCameraHash?: string | null;
  afterCameraHash?: string | null;
}

export interface ViewportCandidateHighlight {
  pickId?: string;
  candidateId?: string;
  instanceId?: string;
  instanceHandle?: string;
  name: string;
  fullName: string;
  className?: string;
  box2d?: [number, number, number, number];
  partBox2d?: [number, number, number, number];
  nearestBox2d?: [number, number, number, number];
  outerBox2d?: [number, number, number, number];
  hitPart?: string;
  hitPartId?: string;
  hitPartHandle?: string;
  nearestModel?: string;
  nearestModelId?: string;
  nearestModelHandle?: string;
  outerModel?: string;
  outerModelId?: string;
  outerModelHandle?: string;
  level: "part" | "nearest" | "outer";
  frameId?: number;
  generation?: number;
}

export interface Session {
  id: string;
  project_id: string;
  title: string;
  provider: string;
  cli_conversation_id?: string;
  gemini_web_url?: string;
  created_at: string;
  updated_at: string;
}

export interface ToolEventItem {
  tool: string;
  ok: boolean;
  detail?: string;
  duration_sec?: number | null;
  summary?: string;
  checkpoint_id?: string;
  target?: string;
  effect?: string;
  linesAdded?: number;
  linesRemoved?: number;
  diffStats?: { added?: number; removed?: number };
}

export interface LiveToolItem {
  id?: string;
  tool: string;
  detail?: string;
  status: "running" | "ok" | "err";
  duration_sec?: number | null;
  summary?: string;
  streamOutput?: string;
  startedAt?: number;
  target?: string;
  effect?: string;
  linesAdded?: number;
  linesRemoved?: number;
  diffStats?: { added?: number; removed?: number };
}

export interface TurnMetrics {
  transportStats?: { sentChars: number; reusedChars: number; processReuses: number; httpClientReuses: number; loginReuses: number };
  outerCliCalls?: number | null;
  provider?: string;
  model?: string | null;
  requestedModel?: string | null;
  reportedModel?: string | null;
  requestedEffort?: string | null;
  effectiveEffort?: string | null;
  effort?: string | null;
  attempts?: number | unknown[] | null;
  validResponses?: number | null;
  lane?: "micro_direct" | "micro_fast" | "fast" | "continuous" | string;
  durationSec?: number | null;
  ttftSec?: number | null;
  firstPreviewSec?: number | null;
  milestones?: {
    requestId?: string;
    runId?: string;
    callId?: string | null;
    seq?: number | null;
    acceptedAtMs?: number | null;
    firstPreviewAckSec?: number | null;
    firstVisibleSec?: number | null;
    savedAtSec?: number | null;
    deliveredAtSec?: number | null;
  };
  llmCalls?: number | null;
  uncachedInputTokens?: number | null;
  cacheReadTokens?: number | null;
  cacheWriteTokens?: number | null;
  inputTokens?: number | null;
  outputTokens?: number | null;
  thinkingTokens?: number | null;
  totalTokens?: number | null;
  processedTokens?: number | null;
  reportedTotalTokens?: number | null;
  totalTokensBasis?: string;
  completeTotalTokens?: number | null;
  usageByPurpose?: Partial<Record<"primary" | "compaction", {
    requests: number;
    totalTokens: number | null;
    costUsd?: number | null;
    cacheHitPct?: number | null;
  }>>;
  compaction?: {
    background?: boolean;
    mode?: string;
    foregroundMs?: number;
    modelMs?: number;
    installed?: boolean;
  };
  costStatus?: "estimated" | "rate_unknown" | "usage_incomplete" | "usage_inconsistent";
  cacheReadStatus?: "known" | "partial" | "unknown";
  cacheHitPct?: number | null;
  costUsd?: number | null;
  cacheSavedUsd?: number;
  pricingMatched?: boolean;
  pricingRate?: { model: string; input: number; cache: number; output: number } | null;
}

export interface TurnDeliverable {
  previewBound?: boolean;
  turnId?: string;
  sessionId?: string;
  type: "model_3d" | "vfx" | "scene" | "image" | string;
  name: string;
  status: "ready" | "invalid_model" | "failed" | string;
  primaryAsset?: string;
  primaryAssetAbs?: string;
  sourceAsset?: string;
  previewType?: "interactive_3d" | "image_only" | string;
  previewImage?: string;
  previewImageRel?: string;
  previewImageUrl?: string;
  targetPanel?: string;
  placedInStudio?: boolean;
  meshCount?: number;
  triCount?: number;
  partCount?: number;
  draftId?: string;
  draftVersionId?: string;
  draftSaved?: boolean;
  canvasVisible?: boolean | null;
  bindError?: string | null;
  recoveryAvailable?: boolean;
  projectId?: string;
  taskId?: string;
  operationId?: string;
  autoOpen?: boolean;
  replayed?: boolean;
  studioPlacementPreflight?: StudioPlacementPreflight | null;
  error?: string;
}

export interface DraftOpenResult {
  ok: boolean;
  draftId: string;
  versionId?: string;
  name?: string;
  partCount?: number;
  errorCode?: string;
  error?: string;
}

export interface ModelCommentary {
  step: number;
  text: string;
  afterTools?: number;
}

export interface MessageMeta {
  accessMode?: AgentMode | "preview";
  modelCommentary?: ModelCommentary[];
  operationReceipt?: OperationReceipt | null;
  systemError?: string;
  metrics?: TurnMetrics;
  thinking?: string;
  lane?: string;
  rulesApplied?: string[];
  decision?: DecisionCardData;
  questionCard?: QuestionCard;
  focusedPartPaths?: string[];
  mentionedFiles?: string[];
  hiddenInChat?: boolean;
  source?: string;
  toolCount?: number;
  deliverable?: TurnDeliverable;
  deliveryTarget?: string;
  workflow?: {
    runId?: string;
    status?: string;
    error?: string;
    metrics?: TurnMetrics;
    critic?: { skipped?: boolean; score?: number; pass?: boolean; summary?: string; reason?: string };
    criticDisplayStatus?: "skipped" | "passed" | "warn" | string;
    visualReviewed?: boolean;
    codeWriteVerified?: boolean;
    playtestVerified?: boolean;
    missingEvidenceDetails?: MissingEvidence[];
    hostVerification?: HostVerification;
    hostSummary?: string;
    hostReceipt?: HostReceipt | null;
    mutationStatus?: string;
    goalCoverage?: string;
    conversationStatus?: string;
    undoable?: boolean;
    allGoalsVerified?: boolean;
    verifiedCount?: number;
    verifiedTargets?: string[];
    pendingApproval?: Record<string, unknown> | null;
    operationReceipt?: OperationReceipt | null;
    conflictDiagnostics?: ConflictDiagnostics | null;
    errorCode?: string;
    retryable?: boolean;
    [k: string]: any;
  };
}

export interface DecisionOption {
  id: string;
  label: string;
  description?: string;
  recommended?: boolean;
}

export interface DecisionCardData {
  question: string;
  recap?: string;
  stepLabel?: string;
  allowCustom?: boolean;
  options: DecisionOption[];
}

export interface QuestionCardOption {
  id: string;
  label: string;
  description?: string;
  recommended?: boolean;
}

export interface QuestionCard {
  id: string;
  step?: number;
  of?: number;
  recap?: string;
  question: string;
  details?: string;
  multiSelect?: boolean;
  options: QuestionCardOption[];
}

export interface QaScriptDiag {
  tool: string;
  file: string;
  line: number;
  code: string;
  message: string;
}

export interface QaScriptReport {
  ok: boolean;
  passed: boolean;
  platform: string;
  toolsUsed: string[];
  availableTools?: Record<string, boolean>;
  missingTools: string[];
  checkedCount: number;
  errorCount?: number;
  warningCount?: number;
  errors: QaScriptDiag[];
  warnings: QaScriptDiag[];
  summary: string;
  fixPrompt: string;
}

export interface QaModelIssue {
  severity: "error" | "warning";
  code: string;
  message: string;
  hint?: string;
  path?: string;
}

export interface QaModelReport {
  ok: boolean;
  passed: boolean;
  mode?: "single" | "batch";
  platform: string;
  path?: string;
  totalModels?: number;
  passedCount?: number;
  failedCount?: number;
  errorCount?: number;
  warningCount?: number;
  metrics?: {
    fileSizeKB?: number;
    triangles?: number;
    triangleLimit?: number;
    vertices?: number;
    meshCount?: number;
    materialCount?: number;
    maxMaterialsPerMesh?: number;
    textureCount?: number;
    maxTextureSide?: number;
    textureLimit?: number;
    watertight?: boolean;
    openBoundaryEdges?: number;
    maxBoneWeights?: number;
    originDistance?: number;
  };
  models?: QaModelReport[];
  issues: QaModelIssue[];
  summary: string;
  fixPrompt: string;
}

export interface QaSecurityFinding {
  source: "static" | "live";
  severity: "critical" | "high" | "medium" | "low";
  code: string;
  file?: string;
  line?: number;
  target?: string;
  message: string;
  hint?: string;
}

export interface QaSecurityReport {
  ok: boolean;
  passed: boolean;
  platform: string;
  mode: "live+static" | "static_only" | "unsupported";
  note?: string;
  remoteCount: number;
  highCount?: number;
  mediumCount?: number;
  findings: QaSecurityFinding[];
  consoleErrors?: string[];
  summary: string;
  fixPrompt: string;
}

export interface QaUiFinding {
  source: "static" | "live";
  severity: "critical" | "high" | "medium" | "low";
  code: string;
  device?: string;
  file?: string;
  line?: number;
  target?: string;
  message: string;
  hint?: string;
}

export interface QaUiReport {
  ok: boolean;
  passed: boolean;
  platform: string;
  mode: "live+static" | "static_only" | "unsupported";
  note?: string;
  screenGuiCount?: number;
  devices?: Array<{ id: string; name: string; width: number; height: number; rectCount: number; issueCount: number }>;
  highCount?: number;
  mediumCount?: number;
  findings: QaUiFinding[];
  snapshot?: Snapshot | null;
  summary: string;
  fixPrompt: string;
}

export interface StudioCompanionStatus {
  ok: boolean;
  installed: boolean;
  upToDate: boolean;
  installedVersion: string;
  latestVersion: string;
  pluginPath: string;
  pluginsDir: string;
  message?: string;
  activity?: {
    humanBusy: boolean;
    secondsSinceLastEdit: number;
    lastAction: string;
    studioPlace: string;
    pluginVersion: string;
    yieldEnabled: boolean;
  };
  sourcePreview?: string;
}

export interface WorkerSandboxDiff {
  ok: boolean;
  workerId: string;
  isolated: boolean;
  sandboxState: string;
  totalChanged: number;
  added: string[];
  modified: string[];
  deleted: string[];
  files: Array<{ path: string; status: "added" | "modified" | "deleted"; bytes: number; deltaBytes?: number; diff?: string }>;
  qaPassed?: boolean | null;
  qaSummary?: string;
}

export interface CustomRule {
  id: string;
  title: string;
  scope:
    | "always"
    | "micro_fast"
    | "character_outfit"
    | "scene_prop_foliage"
    | "map_level"
    | "gameplay_system"
    | "ui_hud"
    | "animation_vfx"
    | "debug_qa_opt"
    | "design_orchestration"
    | "modeling"
    | "map"
    | "scripting";
  enabled: boolean;
  priority: number;
  builtin?: boolean;
  content: string;
  updatedAt?: string;
}

export interface DestroyFxItem {
  snapshotId: string;
  label: string;
  target?: string;
  polygons?: Array<Array<[number, number]>>;
  box?: [number, number, number, number];
  centroid?: [number, number];
}

export interface DestroyFxEvent {
  id: string;
  items: DestroyFxItem[];
}

export interface ChatMessage {
  id: string;
  session_id: string;
  role: "user" | "assistant" | "system";
  content: string;
  tool_events: ToolEventItem[];
  meta?: MessageMeta;
  snapshot_id?: string;
  snapshot?: Snapshot | null;
  pick_ids: string[];
  picks?: SpatialPick[];
  created_at: string;
}

export interface ModelInfo {
  name: string;
  path: string;
  group: string;
  bytes: number;
  previewPath: string | null;
}

export interface WorkspaceFile {
  name: string;
  path: string;
  isDir: boolean;
  ext: string;
  bytes: number;
}

export interface SearchFileItem {
  name: string;
  path: string;
  ext: string;
  bytes: number;
}

export interface FileReadResult {
  path: string;
  name: string;
  ext: string;
  bytes: number;
  lines: number;
  truncated: boolean;
  content: string;
}

export interface CanvasCreation {
  kind: "model" | "vfx";
  id: string;
  version: string;
  name: string;
  count: number;
  date?: string;
}

export interface GenexBoardItem {
  creation?: CanvasCreation;
  revision?: string;
  coverRevision?: string;
  path: string;
  name: string;
  group: string;
  ext: string;
  bytes: number;
  mtime?: number;
  previewImage?: string;
  contentClass?: ContentClass;
}

export interface GenexSticky {
  id: string;
  x: number;
  y: number;
  text: string;
  tone?: string;
  told?: boolean;
}

export interface GenexBoardData {
  v: number;
  places: Record<string, { x: number; y: number }>;
  picks: Record<string, { pick: "use" | "cut"; told?: boolean }>;
  asset_picks: Record<string, { pick: "use" | "cut"; told?: boolean }>;
  notes: string[];
  stickies: GenexSticky[];
  choices?: any[];
}

export interface GenexState {
  project: ProjectEntry;
  board: GenexBoardData;
  builds: {
    summary: string;
    updatedAt: string;
    steps: Array<{ id?: string; title: string; status: string; note?: string }>;
  };
  designItems: GenexBoardItem[];
  assetItems: GenexBoardItem[];
  creations?: CanvasCreation[];
  proofs: Array<{ name: string; path: string }>;
}

export type WorkerRole = "modeling" | "scripting" | "map" | "qa";
export type WorkerStatus = "queued" | "working" | "needs_you" | "done" | "error" | "cancelled";

export interface WorkerTask {
  id: string;
  projectId: string;
  sessionId: string;
  role: WorkerRole;
  roleLabel: string;
  badge: string;
  title: string;
  prompt: string;
  provider: string;
  model: string;
  status: WorkerStatus;
  statusText: string;
  question: string;
  summary: string;
  error: string;
  snapshotId: string;
  toolCount: number;
  recentTools: Array<{ tool: string; status: "running" | "ok" | "err" }>;
  isolated?: boolean;
  sandboxState?: "none" | "preparing" | "active" | "ready_to_merge" | "clean" | "merged" | "discarded";
  sandboxChangedCount?: number;
  sandboxQaPassed?: boolean | null;
  sandboxQaSummary?: string;
  createdAt: string;
  updatedAt: string;
}

export interface UsageRow {
  group: string;
  window: string;
  remainingPct: number;
  usedPct: number;
  resetAt: string;
  status: "ok" | "warn" | "critical";
}

export interface UsageSnapshot {
  ok: boolean;
  updatedAt: string;
  warningLevel: "ok" | "warn" | "critical";
  minRemainingPct: number;
  headline: string;
  antigravity: { installed: boolean; ok?: boolean; rows: UsageRow[]; error?: string };
  codex: { installed: boolean; defaultModel?: string };
  claude: { installed: boolean };
  ccSwitchCount: number;
  ccSwitchCurrent: string;
}

export interface DiffLine {
  kind: "ctx" | "add" | "del" | "meta";
  oldLine: number | null;
  newLine: number | null;
  text: string;
}

export interface DiffHunk {
  header: string;
  lines: DiffLine[];
}

export interface DiffFile {
  path: string;
  status: "M" | "A" | "D" | "?";
  additions: number;
  deletions: number;
  isBinary: boolean;
  hunks: DiffHunk[];
}

export interface DiffResponse {
  ok: boolean;
  isGitRepo: boolean;
  branch: string;
  files: DiffFile[];
  totalFiles?: number;
  totalAdditions: number;
  totalDeletions: number;
}

export interface DesktopAppInfo {
  pid: number;
  processName: string;
  title: string;
  hwnd: number;
  rect: [number, number, number, number];
}

export interface TuningParamItem {
  id: string;
  file: string;
  configName: string;
  line: number;
  key: string;
  label: string;
  comment?: string;
  type: "number" | "boolean" | "color";
  isInt?: boolean;
  value: number | boolean | string;
  min?: number;
  max?: number;
  step?: number;
  rgb?: [number, number, number];
  category: "gameplay" | "lighting" | "ui" | "vfx_anim" | "model_scale";
}

export interface TuningConfigFile {
  path: string;
  name: string;
  paramCount: number;
  params: TuningParamItem[];
}

export interface TuningShowcaseMedia {
  id: string;
  kind: "motion_anim" | "multi_angle" | "compare" | "model_studio" | "proof" | "snapshot";
  title: string;
  url: string;
  snapshotId?: string;
  relPath?: string;
  isAnimated?: boolean;
  createdAt?: string;
}

export interface TuningOverviewResponse {
  ok: boolean;
  projectId: string;
  configs: TuningConfigFile[];
  timePresets: Array<{ id: string; label: string; clockTime: number }>;
  showcaseMedia: TuningShowcaseMedia[];
}

export interface StudioLightingState {
  ok: boolean;
  clockTime: number;
  brightness: number;
  exposure: number;
  geographicLatitude: number;
  globalShadows: boolean;
  ambient: string;
  outdoorAmbient: string;
  hasAtmosphere: boolean;
  atmoDensity: number;
  atmoOffset: number;
  atmoHaze: number;
  atmoGlare: number;
  atmoColor: string;
  hasBloom: boolean;
  bloomIntensity: number;
  bloomThreshold: number;
  hasColorCorrection: boolean;
  ccSaturation: number;
  ccContrast: number;
  ccBrightness: number;
}

export interface StudioTunableObject {
  name: string;
  path: string;
  className: string;
  pos: [number, number, number];
  size: [number, number, number];
  rotDeg: [number, number, number];
  scale: number;
  color: string;
  transparency: number;
  material: string;
  partCount: number;
  dist: number;
}

export interface StudioTunableUi {
  name: string;
  path: string;
  enabled: boolean;
  displayOrder: number;
  scale: number;
  bgTransparency: number;
  childCount: number;
}

export interface TuningQuickFrame {
  ok: boolean;
  dataUrl: string;
  width: number;
  height: number;
  capturedAt: number;
}

export interface VisualEvolutionStep {
  index: number;
  phase: "before" | "step" | "final" | string;
  kind: "map" | "model" | "effect" | string;
  label: string;
  imageUrl: string;
  modelPath?: string;
  ts?: number;
}

export interface VisualEvolutionRecord {
  runId: string;
  projectId?: string;
  title: string;
  kind: "map" | "model" | "effect" | string;
  modelPath?: string;
  beforeUrl: string;
  afterUrl: string;
  beforeLabel?: string;
  afterLabel?: string;
  steps: VisualEvolutionStep[];
  inProgress?: boolean;
  comparable?: boolean;
  compareReason?: string;
  comparison?: VisualComparisonMeta | null;
  operationId?: string;
  createdAt?: string;
}

export type VoiceSafetyPolicy = "copilot_safe" | "copilot_auto" | "strict_ask";

export interface VoiceClientInfo {
  id: string;
  name: string;
  transport: "mcp" | "ws" | "http" | "stdio" | string;
  builtin?: boolean;
  connectedAt: number;
  lastSeen: number;
  callCount: number;
  lastTool: string;
  lastLatencyMs: number;
  wsConnected?: boolean;
}

export interface VoiceProposalOption {
  key: string;
  title: string;
  tagline: string;
  category: string;
  swatches: string[];
  deltas?: string[];
  highlights?: string[];
  canLivePreview?: boolean;
  lightingPatch?: Record<string, any> | null;
  specSummary?: string;
  imageUrl?: string;
  estimatedSec?: number;
}

export interface VoiceProposal {
  id: string;
  projectId?: string;
  sessionId?: string;
  utterance: string;
  scope: string;
  domainId: string;
  domainLabel?: string;
  brainMode?: string;
  outcome?: string;
  sourceClient?: string;
  status: "open" | "previewing" | "generating_images" | "committed" | "dismissed" | string;
  selectedKey?: string;
  previewingKey?: string;
  tweaks?: string;
  imagesGenerating?: boolean;
  options: VoiceProposalOption[];
  beforeFrameUrl?: string;
  afterFrameUrl?: string;
  spokenSummary: string;
  jobId?: string;
  createdAt: number;
  updatedAt: number;
}

export interface IntentConstraintItem {
  target: string;
  kind: string;
  raw: string;
}

export interface IntentConflictItem {
  target: string;
  source: string;
  reason: string;
}

export interface HostReceiptItem {
  tool?: string;
  callId?: string;
  summary: string;
}

export interface HostReceipt {
  summary: string;
  items: HostReceiptItem[];
}

export type OperationReceiptStatus =
  | "already_running"
  | "executing"
  | "waiting_user"
  | "awaiting_confirmation"
  | "awaiting_approval"
  | "needs_clarification"
  | "answered"
  | "completed"
  | "verified"
  | "committed"
  | "partial"
  | "unknown"
  | "undone"
  | "cancelled"
  | "blocked"
  | "failed"
  | "no_op";

export interface ReceiptRecoveryItem {
  kind: "undo" | "open_draft" | string;
  operationId?: string;
  tool?: string;
  target?: string;
  undoToken?: string;
  undoable?: boolean;
  undone?: boolean;
  draftId?: string;
  draftVersionId?: string;
  label?: string;
}

export interface ConflictDiagnostics {
  scope?: string;
  operationId?: string;
  target?: string;
  versionMatches?: boolean;
  expectedAfterVersion?: string | null;
  currentVersion?: string | null;
  directUndoAvailable?: boolean;
  hasHistoricalUndoRecord?: boolean;
  trustedDiffAvailable?: boolean;
  partialRecoveryEligible?: boolean;
  overlapDetected?: boolean;
  cannotRecoverReason?: string | null;
  reason?: string;
  needsReread?: boolean;
  requiresUserConfirmation?: boolean;
  proposedDiffPreview?: string;
  preservedManualEdits?: Array<Record<string, unknown>>;
  revertedLineRange?: { start?: number; end?: number } | null;
  recoveryPlanId?: string;
  expiresAt?: number;
  suggestedNextAction?: Record<string, unknown> | null;
  subsequentWriteConflict?: Record<string, unknown> | null;
  userDecision?: "keep_current" | "preview_requested" | "applied";
  notice?: string;
  [key: string]: unknown;
}

export type TurnPhase =
  | "idle"
  | "sending"
  | "accepted"
  | "waiting_model"
  | "tool_running"
  | "rendering"
  | "waiting_user"
  | "stopping";

export interface LiveSteerEntry {
  id: string;
  text: string;
  state: "queued" | "applied";
  queuedAtMs: number;
  appliedAtMs?: number;
}

export interface MissingEvidence {
  missingKinds?: string[];
  errorCode?: string;
  reason?: string;
  target?: string;
}

export interface HostVerification {
  missingEvidenceDetails?: MissingEvidence[];
  unfinishedItems?: MissingEvidence[];
  conflictWithModelReply?: boolean;
  priorTurnFailureCount?: number;
  blockingFailuresCount?: number;
  staleEvidenceCount?: number;
  codeWriteVerified?: boolean;
  playtestVerified?: boolean;
}

export interface OperationReceipt {
  operationId: string;
  turnId: string;
  projectId: string;
  sessionId: string;
  status: OperationReceiptStatus | string;
  mutated: boolean | null;
  summary?: string;
  hostSummary?: string;
  hostReceipt?: HostReceipt | null;
  mutationStatus?: string;
  goalCoverage?: string;
  conversationStatus?: string;
  undoable?: boolean;
  readOnly?: boolean;
  codeWriteVerified?: boolean;
  playtestVerified?: boolean;
  missingEvidenceDetails?: MissingEvidence[];
  hostVerification?: HostVerification;
  allGoalsVerified?: boolean;
  verifiedCount?: number;
  verifiedTargets?: string[];
  pendingApproval?: Record<string, unknown> | null;
  checkpointId?: string | null;
  undoToken?: string | null;
  undoKind?: "runtime" | "checkpoint" | "workbench_undo" | "none" | string;
  pendingOperationId?: string | null;
  draftSaved?: boolean;
  draftId?: string | null;
  draftVersionId?: string | null;
  contentDigest?: string | null;
  draftVersion?: string | null;
  renderRevision?: string | null;
  deliveryMode?: string | null;
  modelId?: string | null;
  placement?: Record<string, unknown> | null;
  previewBound?: boolean;
  canvasVisible?: boolean | null;
  placedInStudio?: boolean;
  bindError?: string | null;
  recoveryAvailable?: boolean;
  recoveries?: ReceiptRecoveryItem[];
  conflictDiagnostics?: ConflictDiagnostics | null;
  recoverySource?: { operationId: string; turnId: string; target: string };
  mixedRecovery?: boolean;
  partialUndo?: boolean;
  remainingCount?: number;
  undoneOperationIds?: string[];
  deliverable?: TurnDeliverable | null;
  visualComparison?: VisualComparisonMeta | null;
  beforeImageUrl?: string | null;
  afterImageUrl?: string | null;
  reason?: string;
  createdAt?: string;
}

export interface IntentResolution {
  ok: boolean;
  strategy:
    | "confirm_constraint_conflict"
    | "confirm_high_risk"
    | "execute_local_preview"
    | "clarify_target"
    | "execute_preview_with_assumption"
    | "execute_with_checkpoint"
    | string;
  riskLevel: "low" | "medium" | "high" | string;
  uncertainty: "clear" | "creative_open" | "target_ambiguous" | string;
  errorClass: "creative_preview" | "deterministic_engineering" | string;
  reversible: boolean;
  undoMechanism: string;
  activeEditor?: string;
  selectedPart?: string;
  targetResolved?: boolean;
  extractedConstraints?: IntentConstraintItem[];
  constraintConflicts?: IntentConflictItem[];
  spokenPlan: string;
  systemHint?: string;
  pendingOperationId?: string | null;
  confirmedByUser?: boolean;
  confirmationDecision?: "confirm" | "preserve" | "cancel" | string | null;
  overriddenTargets?: string[];
  operationReceipt?: OperationReceipt | null;
}

export interface VoiceApprovalItem {
  id: string;
  title: string;
  detail: string;
  domain: string;
  caller: string;
  proposalId?: string;
  allowVoiceConfirm: boolean;
  status: "pending" | "approved" | "rejected" | string;
  createdAt: number;
  intentResolution?: IntentResolution | null;
}

export interface VoiceHumanActionItem {
  id: string;
  kind: string;
  prompt: string;
  targetPane: string;
  caller: string;
  status: "pending" | "completed" | string;
  result?: Record<string, any> | null;
  createdAt: number;
}

export interface VoiceRecentCall {
  id: string;
  tool: string;
  client: string;
  ok: boolean;
  latencyMs: number;
  spokenSummary: string;
  at: number;
}

export interface VoiceAdapterKit {
  mcpRunning: boolean;
  voiceMcpUrl: string;
  wsUrl: string;
  httpApiBase: string;
  httpMcpJson: string;
  stdioMcpJson: string;
  antiClickPrompt: string;
  toolCount: number;
}

export interface VoiceAgentStatus {
  policy: VoiceSafetyPolicy;
  externalVoiceActive: boolean;
  builtinMicSuppressed: boolean;
  clients: VoiceClientInfo[];
  primaryClientName: string;
  activeProposal: VoiceProposal | null;
  pendingApprovals: VoiceApprovalItem[];
  pendingHumanActions: VoiceHumanActionItem[];
  activeJobs: Array<{ id: string; title: string; stage: string; status: string; editor?: string; sessionId?: string; projectId?: string }>;
  recentCalls: VoiceRecentCall[];
  hasUndoBaseline: boolean;
  cursor: number;
  adapterKit?: VoiceAdapterKit;
}

export type VoiceRealtimeEngineKind = "fusion_auto" | "local_hybrid" | "gemini_live";
export type VoiceListenMode = "always_on" | "push_to_talk";

export interface VoiceLiveSuggestion {
  id: string;
  label: string;
  utterance: string;
  route: string;
  choice?: string;
  confidence?: number;
  createdAt: number;
}

export interface VoiceLiveTranscript {
  speaker: "owner" | "other" | string;
  similarity?: number;
  text: string;
  emotion?: string;
  decision?: "execute" | "suggest" | "ignore" | string;
  confidence?: number;
  gateSource?: string;
  reason?: string;
  at: number;
}

export interface VoiceLiveModelsStatus {
  sherpaInstalled: boolean;
  vadReady: boolean;
  senseVoiceReady: boolean;
  speakerModelReady: boolean;
  allReady: boolean;
  downloading: boolean;
  downloadStage: string;
  downloadProgress: number;
  downloadError: string;
}

export interface VoiceTtsPreset {
  id: string;
  label: string;
  edgeVoice: string;
  rate?: string;
  pitch?: string;
  holoDsp: boolean;
  liveVoice?: string;
  description?: string;
}

export interface VoiceLiveSettings {
  engine: VoiceRealtimeEngineKind;
  listenMode: VoiceListenMode;
  liveModel: string;
  ttsVoice: string;
  ttsEnabled: boolean;
  ttsHoloDsp?: boolean;
  useDecisionGate: boolean;
  visionFeedEnabled?: boolean;
  hasGeminiKey: boolean;
  keyCount?: number;
  voiceprintThreshold: number;
  wakeWordEnabled?: boolean;
  wakePreset?: "jarvi" | "steve" | "gamecraft" | "custom";
  wakeWords?: string[];
  wakeChimeEnabled?: boolean;
}

export interface VoiceLiveStatus {
  settings: VoiceLiveSettings;
  models: VoiceLiveModelsStatus;
  voiceprintEnrolled: boolean;
  activeSessions: number;
  listening: boolean;
  speaking: boolean;
  gateState?: "idle" | "guarding" | "hot_duplex" | "yielded" | string;
  hotRemainingSec?: number;
  yieldedToExternal: boolean;
  externalClientName?: string;
  lastTranscript: VoiceLiveTranscript | null;
  activeSuggestion: VoiceLiveSuggestion | null;
  availableLiveModels: string[];
  ttsPresets?: VoiceTtsPreset[];
  keyCount?: number;
  activeKeyIndex?: number;
  activeLiveModel?: string;
  fallbackNotice?: string;
}

export interface CockpitAccount {
  id: string;
  email: string;
  name: string;
  isCurrent: boolean;
  disabled: boolean;
  lastUsed: number;
  subscriptionTier: string;
  tierLabel: string;
}

export interface CockpitAccountsResponse {
  ok: boolean;
  installed: boolean;
  appPath: string;
  running: boolean;
  version: string;
  wsPort: number;
  currentAccountId: string;
  currentEmail: string;
  accounts: CockpitAccount[];
  error?: string;
  switchedAccountId?: string;
  switchedEmail?: string;
  runtimeTarget?: string;
  message?: string;
}

export interface WebPreviewState {
  ok?: boolean;
  projectId: string;
  projectName?: string;
  projectKind?: string;
  projectRoot?: string;
  running: boolean;
  url: string;
  port?: number;
  artifactId: string;
  sourceRevision: string;
  artifactDigest?: string;
  currentSourceRevision?: string;
  stale?: boolean;
  serveDir?: string;
  lifecycleGen?: number;
  uptimeSeconds?: number;
  inputOwner: "user" | "ai" | "none" | string;
  inputEpoch: number;
  buildSeq?: number;
  latestArtifactId?: string;
  latestSourceRevision?: string;
  lastBuildError?: string;
  lastExportZipPath?: string;
  externalWindowOpen?: boolean;
  hasIndexHtml?: boolean;
  fileCount?: number;
  recentBuilds?: string[];
  recentExports?: string[];
  pageConnected?: boolean;
  frameVisible?: boolean;
  focusOwner?: "user" | "ai" | "none" | string;
  userTakenOver?: boolean;
  lastClientAckSeq?: number;
}

// Phase 2 Track A-03: Host-driven delivery lifecycle & staleness contract
export type HostDeliveryPhase =
  | "preparing"
  | "local_modified"
  | "built"
  | "preview_ready"
  | "user_viewed"
  | "input_received"
  | "effect_observed"
  | "goal_verified"
  | "exported"
  | "external_stale"
  | "partial_cancelled";

export interface HostLifecycleSummary {
  phase: HostDeliveryPhase;
  projectId: string;
  sourceRevision?: string;
  builtRevision?: string;
  previewRevision?: string;
  viewedRevision?: string;
  exportedRevision?: string;
  artifactId?: string;
  artifactDigest?: string;
  verifiedTargets: string[];
  pendingTargets: string[];
  previewBehindByEdit: boolean;
  exportIsHistorical: boolean;
  externalStale: boolean;
  inFlightAction?: "build" | "export" | "preview" | null;
  lastEvidenceId?: string;
  lastOperationId?: string;
  lastExportPath?: string;
}

// Phase 2 Track C-07: Project long-term memory panel contracts
export type ProjectMemoryState =
  | "fresh"
  | "stale"
  | "unknown"
  | "superseded"
  | "conflict"
  | "forgotten";

export type ProjectMemoryCategory =
  | "decision"
  | "architecture"
  | "asset"
  | "bug_fix"
  | "preference"
  | "journal"
  | "milestone";

export type ProjectMemoryScopeMode = "off" | "on_demand" | "auto";

export interface ProjectMemoryDependency {
  sourceKind: string;
  sourceRef: string;
  sourceVersion?: string;
  dependencyMode?: "hard" | "soft" | string;
}

export interface ProjectMemoryItem {
  memoryId: string;
  projectId: string;
  engineKind?: string;
  category: ProjectMemoryCategory | string;
  title: string;
  content: string;
  sourceRevision?: string;
  revision: number;
  state: ProjectMemoryState;
  origin?: string;
  authority?: "candidate" | "confirmed" | "verified_fact" | string;
  visibility?: string;
  subjectRef?: string;
  pinned?: boolean;
  forgotten?: boolean;
  tags?: string[];
  evidenceRefs?: string[];
  dependencies?: ProjectMemoryDependency[];
  lastValidatedAt?: string | null;
  createdAt?: string;
  updatedAt?: string;
  conflictDetail?: string;
}

export interface ProjectMemoryListResponse {
  ok: boolean;
  projectId?: string;
  enabled?: boolean;
  mode?: ProjectMemoryScopeMode;
  memoryEpoch?: number;
  indexEpoch?: number;
  items: ProjectMemoryItem[];
  nextCursor?: string | null;
  total?: number;
  error?: string;
}

export interface ProjectMemorySettingsResponse {
  ok: boolean;
  projectId: string;
  enabled: boolean;
  mode: ProjectMemoryScopeMode;
  error?: string;
}

// Phase 3 Track H1/C2/F2: Multi-platform viewport kind & real Toon/Cel material contract
export type GameEngine = "roblox" | "web" | "mini_wx" | "mini_tt" | "godot";
export type ProjectViewportKind = GameEngine | "unsupported";

export interface ActiveRunSnapshot {
  ok: boolean;
  sessionId: string;
  running: boolean;
  requestId: string;
  projectId: string;
  lastSeq: number;
  terminal: boolean;
  events: Array<Record<string, unknown>>;
}

export type StageRenderMode = "shaded" | "toon" | "clay" | "wireframe" | "normals";

export interface ToonOutlineConfig {
  enabled?: boolean;
  width?: number;
  color?: string;
}

export interface ToonMaterialProfile {
  shading?: "pbr" | "toon";
  bands?: number;
  shadowThreshold?: number;
  shadowSoftness?: number;
  shadowTint?: string;
  rimColor?: string;
  rimStrength?: number;
  outline?: ToonOutlineConfig;
  lightAzimuth?: number;
  lightElevation?: number;
  roughness?: number;
  metalness?: number;
}

export interface ProjectMemoryUpdatePayload {
  title?: string;
  content?: string;
  category?: ProjectMemoryCategory | string;
  tags?: string[];
  pinned?: boolean;
  authority?: "confirmed" | "candidate" | string;
  expectedRevision: number;
  requestId: string;
}

// Batch R5-UI: Standard model streaming events & live cancel state machine
export type ModelRuntimeEventType =
  | "model_session_started"
  | "model_turn_started"
  | "model_text_delta"
  | "model_status"
  | "model_tool_call"
  | "model_tool_result"
  | "model_usage"
  | "model_turn_completed"
  | "model_error"
  | "model_cancelled";

export interface ModelRuntimeEvent {
  type: ModelRuntimeEventType;
  turnId?: string;
  sessionId?: string;
  providerId?: string;
  modelId?: string;
  protocol?: string;
  text?: string;
  delta?: string;
  status?: string;
  callId?: string;
  toolName?: string;
  tool?: string;
  progress?: string;
  toolProgress?: string;
  verificationState?: string;
  usage?: Record<string, unknown>;
  errorCategory?: string;
  code?: string;
  error?: string;
  message?: string;
  reason?: string;
  cancelable?: boolean;
  reconnectable?: boolean;
  ts?: number;
  seq?: number;
}

export type ModelConnectionState =
  | "idle"
  | "connecting"
  | "connected"
  | "reconnecting"
  | "disconnected";

export type ModelExecutionState =
  | "idle"
  | "thinking"
  | "streaming"
  | "tool_running"
  | "verifying"
  | "completed"
  | "error"
  | "cancelled";

export type ModelCancelState =
  | "idle"
  | "requested"
  | "stopping"
  | "stopped"
  | "stop_failed";

export interface ModelTurnLiveState {
  answerDraft?: string;
  modelCommentary?: ModelCommentary[];
  turnId: string;
  providerId: string;
  modelId: string;
  protocol: string;
  connectionState: ModelConnectionState;
  modelState: ModelExecutionState;
  currentTool: string | null;
  activeModelTools?: { id: string; name: string }[];
  toolProgress: string;
  firstUsefulAt: number | null;
  cancelable: boolean;
  reconnectable: boolean;
  verificationState: string;
  cancelState: ModelCancelState;
  streamedText: string;
  errorCategory: string | null;
}

// Runtime usage ledger & honest telemetry summary contracts
export interface AgentUsageLedgerModelStat {
  turns: number;
  tokens: number | null;
  costUsd: number | null;
  knownTokens?: number | null;
  knownCostUsd?: number | null;
  knownCacheHitPct?: number | null;
  avgDurationSec?: number | null;
}

export interface AgentUsageLedgerProviderStat {
  turns: number;
  knownTokens?: number | null;
  knownCostUsd?: number | null;
  errorCount?: number;
}

export interface AgentUsageLedgerRow {
  ts?: number;
  sessionId?: string;
  projectId?: string;
  runId?: string;
  provider?: string;
  model?: string;
  protocol?: string;
  toolMode?: string;
  status?: string;
  durationSec?: number | null;
  ttftSec?: number | null;
  firstUserVisibleSec?: number | null;
  inputTokens?: number | null;
  outputTokens?: number | null;
  totalTokens?: number | null;
  knownTokens?: number | null;
  cacheReadTokens?: number | null;
  cacheWriteTokens?: number | null;
  thinkingTokens?: number | null;
  cacheHitPct?: number | null;
  costUsd?: number | null;
  cacheSavedUsd?: number | null;
  toolCalls?: number | null;
  cacheHits?: number | null;
  cacheMisses?: number | null;
  retries?: number | null;
  errorCode?: string;
}

export interface AgentUsageLedgerSummary {
  turnCount: number;
  turnsWithUsage?: number;
  turnsWithCost?: number;
  avgDurationSec?: number | null;
  avgFirstUserVisibleSec?: number | null;
  totalTokens?: number | null;
  avgTokensPerTurn?: number | null;
  knownTotalTokens?: number | null;
  knownAvgTokensPerTurn?: number | null;
  knownInputTokens?: number | null;
  knownOutputTokens?: number | null;
  knownCacheReadTokens?: number | null;
  knownCacheWriteTokens?: number | null;
  knownThinkingTokens?: number | null;
  totalCostUsd?: number | null;
  knownTotalCostUsd?: number | null;
  knownCacheSavedUsd?: number | null;
  modelCacheHitPct?: number | null;
  knownModelCacheHitPct?: number | null;
  toolCacheHitRate?: number | null;
  cacheHitRate?: number | null;
  cacheHits?: number | null;
  cacheMisses?: number | null;
  usageCoveragePct?: number | null;
  costCoveragePct?: number | null;
  compactionTotalTokens?: number | null;
  totalRetries?: number | null;
  errorCount?: number | null;
  byModel?: Record<string, AgentUsageLedgerModelStat>;
  byProvider?: Record<string, AgentUsageLedgerProviderStat>;
}

export interface AgentUsageLedgerResponse {
  ok: boolean;
  summary: AgentUsageLedgerSummary;
  recent: AgentUsageLedgerRow[];
}
