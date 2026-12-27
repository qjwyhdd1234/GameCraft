/**
 * Shared frame contract validation, real visibility ACK builder, and
 * Chinese undo-conflict UX formatter for Group D (C01, C02, D01, D09, D11, D12).
 */

import type { ConflictDiagnostics } from "./types";

export type ModelFrameDeliveryMode = "streaming_incremental" | "batch_display" | "atomic_final";

export interface IncomingModelFrame {
  type?: string;
  frameId?: string;
  contractVersion?: string;
  request_id?: string;
  requestId?: string;
  runId?: string;
  turnId?: string;
  callId?: string;
  projectId?: string;
  sessionId?: string;
  editor?: string;
  target?: string | { draftId?: string; [key: string]: unknown };
  draftId?: string;
  draftVersion?: string;
  draftVersionState?: "assigned" | "unassigned";
  contentDigest?: string;
  baseRevision?: string;
  revision?: string;
  renderRevision?: string;
  batchDigest?: string;
  deliveryMode?: ModelFrameDeliveryMode | string;
  step?: number;
  seq?: number;
  title?: string;
  label?: string;
  editing?: boolean;
  parts?: unknown[];
  materials?: Record<string, unknown>;
  toonProfile?: Record<string, unknown>;
}

export interface ActiveBuildState {
  turnId: string;
  callId?: string;
  revision: string;
  step: number;
  seq?: number;
  draftId?: string;
  contentDigest?: string;
  draftVersion?: string;
  deliveryMode?: string;
}

export interface FrameValidationContext {
  activeProjectId: string;
  activeSessionId: string;
  activeRequestId: string | null;
  liveBuild: ActiveBuildState | null;
  expectedEditor?: string;
}

export type FrameValidationResult =
  | {
      ok: true;
      mode: "init" | "direct_first" | "append";
      turnId: string;
      step: number;
      seq: number;
      reinitializedForNewCall?: boolean;
    }
  | { ok: false; code: string; error: string };

const FRAME_CONTRACT_V2 = "2";

function isNonNegativeInt(val: unknown): val is number {
  return typeof val === "number" && Number.isInteger(val) && val >= 0;
}

export function validateModelFrame(frame: IncomingModelFrame, ctx: FrameValidationContext): FrameValidationResult {
  const isV2 = String(frame.contractVersion || "") === FRAME_CONTRACT_V2;
  const frameId = String(frame.frameId || "").trim();
  if (!frameId) {
    return { ok: false, code: "missing_frame_id", error: "缺少 frameId，已忽略无效画布帧。" };
  }
  const eventRequest = String(frame.request_id || frame.requestId || "").trim();
  if (!ctx.activeRequestId) {
    return { ok: false, code: "no_active_request", error: "当前无执行中任务，已拒绝迟到画布帧。" };
  }
  if (isV2 && !eventRequest) {
    return { ok: false, code: "missing_request", error: "v2 画布帧缺少 requestId，已拒绝。" };
  }
  if (eventRequest && eventRequest !== ctx.activeRequestId) {
    return { ok: false, code: "request_mismatch", error: "画布帧不属于当前请求，已拒绝。" };
  }
  if (!frame.projectId || frame.projectId !== ctx.activeProjectId) {
    return { ok: false, code: "project_mismatch", error: "工程已切换，已拒绝旧工程画布帧。" };
  }
  if (!frame.sessionId || frame.sessionId !== ctx.activeSessionId) {
    return { ok: false, code: "session_mismatch", error: "会话已切换，已拒绝旧会话画布帧。" };
  }
  const expectedEditor = ctx.expectedEditor || "workbench";
  const incomingEditor = typeof frame.editor === "string" ? frame.editor.trim() : "";
  if (isV2) {
    if (!incomingEditor || incomingEditor !== expectedEditor) {
      return { ok: false, code: "wrong_editor", error: `画布帧编辑器不符（期望 ${expectedEditor}，收到 ${incomingEditor || "空"}），已拒绝。` };
    }
  } else if (frame.editor !== undefined && incomingEditor !== expectedEditor) {
    return { ok: false, code: "wrong_editor", error: `画布帧编辑器不符（期望 ${expectedEditor}，收到 ${incomingEditor || "空"}），已拒绝。` };
  }
  const turnId = String(frame.turnId || frame.runId || "").trim();
  if (!turnId) {
    return { ok: false, code: "missing_turn_id", error: "缺少 turnId/runId，已拒绝画布帧。" };
  }
  const rawStep = frame.step ?? 0;
  if (!isNonNegativeInt(rawStep)) {
    return { ok: false, code: "invalid_step", error: "画布帧 step 非法，已拒绝。" };
  }
  const step = rawStep;

  const hasExplicitSeq = frame.seq !== undefined;
  const rawSeq = hasExplicitSeq ? frame.seq : isV2 ? undefined : step;
  if (!isNonNegativeInt(rawSeq)) {
    return { ok: false, code: "seq_invalid", error: "画布帧 seq 非法，必须为非负整数。" };
  }
  const seq = rawSeq;

  const incomingCallId = String(frame.callId || "").trim();
  const incomingDraftId = String(frame.draftId || "").trim();
  const targetDraftId =
    frame.target && typeof frame.target === "object" && typeof frame.target.draftId === "string"
      ? frame.target.draftId.trim()
      : "";
  if (incomingDraftId && targetDraftId && incomingDraftId !== targetDraftId) {
    return { ok: false, code: "draft_mismatch", error: "画布帧 draftId 与 target.draftId 不一致，已拒绝。" };
  }

  const build = ctx.liveBuild;
  if (step === 0) {
    // Allow steer-triggered re-initialization within the same activeRequestId for a brand-new callId (step=0, seq=0).
    const isNewCallReinit =
      Boolean(build) &&
      seq === 0 &&
      Boolean(incomingCallId) &&
      Boolean(build?.callId) &&
      incomingCallId !== build?.callId &&
      Boolean(eventRequest) &&
      eventRequest === ctx.activeRequestId;
    if (isNewCallReinit) {
      return { ok: true, mode: "init", turnId, step, seq, reinitializedForNewCall: true };
    }
    if (build && build.turnId === turnId && build.step > 0) {
      return { ok: false, code: "stale_init_frame", error: "收到过期的初始化画布帧。" };
    }
    if (build && build.turnId !== turnId && build.step > 0) {
      return { ok: false, code: "turn_mismatch", error: "当前画布正在接收其他任务，已拒绝初始化帧。" };
    }
    return { ok: true, mode: "init", turnId, step, seq };
  }

  // Non-empty content frame checks (step >= 1)
  if (isV2) {
    const contentDigest = typeof frame.contentDigest === "string" ? frame.contentDigest.trim() : "";
    if (!contentDigest) {
      return { ok: false, code: "missing_digest", error: "v2 非空内容帧缺少 contentDigest，已拒绝。" };
    }
  }

  // Validate callId consistency when active build is bound to a specific tool call
  const sameCall = !build?.callId || !incomingCallId || build.callId === incomingCallId;
  if (build && build.turnId === turnId && build.callId && incomingCallId && build.callId !== incomingCallId) {
    if (step <= build.step) {
      return { ok: false, code: "stale_call_id", error: "收到旧调用的迟到画布帧，已拒绝。" };
    }
  }

  // Enforce draft binding within the active build & same call
  if (build && build.draftId && sameCall && incomingDraftId !== build.draftId) {
    return { ok: false, code: "draft_mismatch", error: `画布帧草稿不符（期望 ${build.draftId}，收到 ${incomingDraftId || "空"}），已拒绝。` };
  }

  // Direct step === 1 without step === 0 init is forbidden in v2, allowed only for legacy clients.
  if (!build && step === 1) {
    if (isV2) {
      return { ok: false, code: "v2_direct_first", error: "v2 协议要求先接收 step=0 初始化帧，已拒绝首帧直发。" };
    }
    if (!Array.isArray(frame.parts) || frame.parts.length === 0) {
      return { ok: false, code: "empty_parts", error: "首帧缺少有效部件数据。" };
    }
    return { ok: true, mode: "direct_first", turnId, step, seq };
  }

  if (!build || build.turnId !== turnId) {
    return { ok: false, code: "build_not_initialized", error: "建模任务已切换或未初始化。" };
  }
  if (step <= build.step) {
    return { ok: false, code: "duplicate_or_stale_step", error: "收到重复或乱序的画布帧，已忽略。" };
  }
  if (step !== build.step + 1) {
    return { ok: false, code: "step_gap", error: `画布帧跳号（期望 ${build.step + 1}，收到 ${step}），已拒绝。` };
  }
  if (typeof build.seq === "number" && Number.isFinite(build.seq) && sameCall) {
    if (seq <= build.seq) {
      return { ok: false, code: "stale_seq", error: "收到乱序 seq 的画布帧，已忽略。" };
    }
    if (seq !== build.seq + 1) {
      return { ok: false, code: "seq_gap", error: `画布帧 seq 跳号（期望 ${build.seq + 1}，收到 ${seq}），已拒绝。` };
    }
  }
  return { ok: true, mode: "append", turnId, step, seq };
}

export interface CanvasVisibilityInput {
  ok: boolean;
  step: number;
  hasNonEmptyContent: boolean;
  editorActive: boolean;
  documentVisibilityState: string;
  canvasMounted: boolean;
  canvasWidth: number;
  canvasHeight: number;
  rendererRendered: boolean;
  occluded?: boolean;
}

export function computeCanvasVisibility(input: CanvasVisibilityInput): { visible: boolean; reason?: string } {
  if (!input.ok) return { visible: false, reason: "ack_not_ok" };
  if (input.step < 1) return { visible: false, reason: "init_frame_only" };
  if (!input.hasNonEmptyContent) return { visible: false, reason: "empty_content" };
  if (!input.editorActive) return { visible: false, reason: "editor_inactive" };
  if (input.documentVisibilityState !== "visible") return { visible: false, reason: "document_hidden" };
  if (!input.canvasMounted) return { visible: false, reason: "canvas_unmounted" };
  if (!(input.canvasWidth > 0 && input.canvasHeight > 0)) return { visible: false, reason: "zero_size" };
  if (input.occluded === true) return { visible: false, reason: "occluded" };
  if (!input.rendererRendered) return { visible: false, reason: "render_not_confirmed" };
  return { visible: true };
}

export interface ModelFrameAckPayload {
  type: "model_frame_ack";
  contractVersion?: string;
  frameId: string;
  request_id: string;
  requestId: string;
  runId?: string;
  turnId?: string;
  callId?: string;
  projectId?: string;
  sessionId?: string;
  editor?: string;
  step: number;
  seq: number;
  draftId?: string;
  draftVersion?: string;
  draftVersionState?: "assigned" | "unassigned";
  contentDigest?: string;
  renderRevision?: string;
  revision?: string;
  batchDigest?: string;
  deliveryMode?: string;
  ok: boolean;
  visible: boolean;
  visibilityReason?: string;
  error?: string;
  ackedAtMs: number;
}

export function buildModelFrameAck(
  frame: IncomingModelFrame,
  opts: {
    requestId: string;
    turnId?: string;
    renderRevision?: string;
    ok: boolean;
    visible: boolean;
    visibilityReason?: string;
    error?: string;
  }
): ModelFrameAckPayload {
  const isV2 = String(frame.contractVersion || "") === FRAME_CONTRACT_V2;
  const step = Number(frame.step ?? 0);
  const seq = Number(frame.seq ?? step);
  const renderRevision = opts.ok ? (opts.renderRevision || undefined) : undefined;
  const hasDraftVersion = typeof frame.draftVersion === "string" && frame.draftVersion.trim().length > 0;
  const payload: ModelFrameAckPayload = {
    type: "model_frame_ack",
    contractVersion: frame.contractVersion || undefined,
    frameId: String(frame.frameId || ""),
    request_id: opts.requestId,
    requestId: opts.requestId,
    runId: frame.runId || undefined,
    turnId: opts.turnId || frame.turnId || frame.runId || undefined,
    callId: frame.callId || undefined,
    projectId: frame.projectId || undefined,
    sessionId: frame.sessionId || undefined,
    editor: frame.editor || undefined,
    step,
    seq,
    draftId: frame.draftId || undefined,
    draftVersion: hasDraftVersion ? frame.draftVersion : isV2 ? "" : undefined,
    draftVersionState: hasDraftVersion ? "assigned" : "unassigned",
    contentDigest: frame.contentDigest || undefined,
    renderRevision,
    revision: renderRevision,
    batchDigest: frame.batchDigest || undefined,
    deliveryMode: frame.deliveryMode || undefined,
    ok: opts.ok,
    visible: opts.ok ? opts.visible : false,
    ackedAtMs: Date.now(),
  };
  if (opts.ok && !opts.visible && opts.visibilityReason) {
    payload.visibilityReason = opts.visibilityReason;
  }
  if (!opts.ok && opts.error) {
    payload.error = opts.error;
  }
  return payload;
}

export interface FormattedUndoConflict {
  isConflict: boolean;
  message: string;
  diagnostics: ConflictDiagnostics | null;
}

const ENGLISH_CONFLICT_RE = /undo[_\s-]*conflict|file has changed|conflict;?\s*file|version mismatch|base[_\s-]*version/i;

export function formatUndoConflict(input: {
  status?: number;
  code?: string;
  error?: string;
  detail?: string;
  summary?: string;
  conflictDiagnostics?: ConflictDiagnostics | null;
  operationId?: string;
  target?: string;
}): FormattedUndoConflict {
  const rawMsg = String(input.error || input.detail || input.summary || "").trim();
  const rawCode = String(input.code || "").trim().toLowerCase();
  const diag = input.conflictDiagnostics || null;
  const isConflict =
    input.status === 409 ||
    rawCode === "undo_conflict" ||
    rawCode === "conflict" ||
    Boolean(diag) ||
    ENGLISH_CONFLICT_RE.test(rawMsg);

  if (!isConflict) {
    return { isConflict: false, message: rawMsg || "撤回未确认，请核对文件。", diagnostics: null };
  }

  const normalizedDiag: ConflictDiagnostics = diag
    ? { ...diag }
    : {
        operationId: input.operationId || undefined,
        target: input.target || undefined,
        versionMatches: false,
        directUndoAvailable: false,
        partialRecoveryEligible: false,
        reason: "file_changed",
      };

  const eligible = normalizedDiag.partialRecoveryEligible === true && !normalizedDiag.overlapDetected;
  const overlap = normalizedDiag.overlapDetected === true || normalizedDiag.cannotRecoverReason === "overlapping_manual_edit";

  let message: string;
  if (overlap) {
    message = "检测到你在 AI 修改后又手动编辑了该文件的同一位置，为保护你的改动已拒绝直接撤回。";
  } else if (eligible) {
    message = "检测到你在 AI 修改后又手动编辑了该文件，为保护你的改动已拒绝直接撤回；可点击「查看恢复差异」只恢复 AI 改动并保留人工编辑。";
  } else if (normalizedDiag.cannotRecoverReason === "subsequent_ai_write_conflict") {
    message = "该文件后续已有新的 AI 修改，为保护当前版本已拒绝直接撤回，请先核对后续变更。";
  } else {
    message = "检测到你在 AI 修改后又手动编辑了该文件，为保护你的改动已拒绝直接撤回。";
  }

  return { isConflict: true, message, diagnostics: normalizedDiag };
}
