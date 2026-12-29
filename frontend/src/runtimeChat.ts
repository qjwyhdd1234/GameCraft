import type {
  ChatMessage,
  IntentResolution,
  MessageMeta,
  ModelRuntimeEventType,
  ModelTurnLiveState,
  OperationReceipt,
  QuestionCard,
  Snapshot,
  TurnDeliverable,
} from "./types";

export interface ChatResult {
  type?: string;
  ok?: boolean;
  status?: string;
  code?: string;
  retryable?: boolean;
  runId?: string;
  requestId?: string;
  summary?: string;
  message?: ChatMessage | string;
  assistantMessage?: ChatMessage | null;
  systemMessage?: ChatMessage | null;
  reply?: string;
  error?: string;
  detail?: string;
  workflow?: MessageMeta["workflow"];
  operationReceipt?: OperationReceipt | null;
  intentResolution?: IntentResolution | null;
  snapshot?: Snapshot;
  deliverable?: TurnDeliverable;
  questionCard?: QuestionCard;
  mutated?: boolean;
  allGoalsVerified?: boolean;
  verifiedCount?: number;
  verifiedTargets?: string[];
}

export interface StatusLabelOptions {
  goalCoverage?: string | null;
  mutationStatus?: string | null;
  mutated?: boolean | null;
  allGoalsVerified?: boolean | null;
}

const labels: Record<string, string> = {
  queued: "已排队",
  already_running: "同一请求执行中",
  running: "执行中",
  waiting_user: "等待确认",
  awaiting_confirmation: "等待确认",
  awaiting_approval: "待审批",
  needs_clarification: "待补充",
  blocked: "执行受阻",
  answered: "已答复",
  completed: "任务完成",
  partial: "部分完成",
  cancelled: "已取消",
  failed: "未完成",
  unknown: "结果未知，请先核对已发出的修改",
  committed: "已提交",
  verified: "已核对",
  no_op: "无修改",
  undone: "已撤回",
  executing: "执行中",
};

const mutationLabels: Record<string, string> = {
  none: "无变更",
  verified: "已核验",
  partial: "部分已核验",
  unknown: "结果未知",
  undone: "已撤销",
};

const goalCoverageLabels: Record<string, string> = {
  unlisted: "未登记目标清单",
  incomplete: "未完成",
  satisfied: "已登记目标全满足",
  undone: "已撤销",
};

const RUNTIME_UNDOABLE_STATUSES = new Set([
  "committed",
  "completed",
  "verified",
  "partial",
  "cancelled",
  "waiting_user",
  "awaiting_confirmation",
  "awaiting_approval",
  "blocked",
  "failed",
  "needs_clarification",
]);

const NON_UNDOABLE_STATUSES = new Set(["undone", "unknown", "no_op", "executing", "undoing"]);

export function statusLabel(status: string, opts?: StatusLabelOptions) {
  if (
    status === "undone" ||
    opts?.mutationStatus === "undone" ||
    opts?.goalCoverage === "undone"
  ) {
    return labels.undone;
  }
  if (status === "completed") {
    if (opts?.goalCoverage === "satisfied" || opts?.allGoalsVerified === true) {
      return labels.completed;
    }
    if (opts?.goalCoverage === "unlisted" || opts?.allGoalsVerified === false) {
      return opts?.mutated ? "已核验变更" : "已答复";
    }
  }
  return labels[status] || status;
}

// Conversation labels never change the receipt used for approval, undo or diagnostics.
export function executionStatusLabel(status: string, opts: StatusLabelOptions = {}) {
  const { mutationStatus, goalCoverage, mutated, allGoalsVerified } = opts;
  if (status === "undone" || mutationStatus === "undone" || goalCoverage === "undone") return "已撤回";
  if (status === "unknown" || mutationStatus === "unknown") return "修改结果待核对";
  if (status === "cancelled" || status === "interrupted") {
    return status === "cancelled" ? "已停止" : "任务中断";
  }
  if (status === "blocked" || status === "failed") {
    if (mutated === true) return "已保留修改";
    return status === "blocked" ? "暂时无法继续" : "执行失败";
  }
  if (status === "partial") return mutated === true ? "已保留部分修改" : "仍有步骤未完成";
  if (status === "needs_clarification") return "等你补充信息";
  if (status === "waiting_user" || status === "awaiting_confirmation") return "等你确认";
  if (status === "completed" || status === "committed" || status === "verified") {
    if (goalCoverage === "incomplete" || mutationStatus === "partial") return "仍有步骤未完成";
    if (status === "verified") return "已核对";
    if (mutated === true) return "已完成修改";
    if (goalCoverage === "unlisted" || allGoalsVerified === false) return "已答复";
    return status === "committed" ? "已提交" : "已完成";
  }
  return statusLabel(status, opts);
}

export function goalCoverageDisplayLabel(coverage?: string | null) {
  if (!coverage || coverage === "unlisted") return "";
  if (coverage === "satisfied") return "目标已满足";
  if (coverage === "incomplete") return "仍有目标未完成";
  if (coverage === "undone") return "目标已撤回";
  return goalCoverageLabel(coverage);
}

export function mutationStatusLabel(status?: string | null) {
  if (!status) return "";
  return mutationLabels[status] || status;
}

export function goalCoverageLabel(coverage?: string | null) {
  if (!coverage) return "";
  return goalCoverageLabels[coverage] || coverage;
}

export type ReceiptTierKey =
  | "not_executed"
  | "read_only"
  | "draft_saved"
  | "preview_pending"
  | "canvas_confirmed"
  | "studio_written"
  | "playtest_verified"
  | "partial"
  | "waiting_user";

export function receiptTierInfo(
  receipt?: OperationReceipt | null,
  status?: string | null
): { key: ReceiptTierKey; label: string } | null {
  const st = String(status || receipt?.status || "").trim();
  if (st === "undone" || receipt?.mutationStatus === "undone" || receipt?.goalCoverage === "undone") {
    return null;
  }
  if (receipt?.playtestVerified === true) {
    return { key: "playtest_verified", label: "试玩已验证" };
  }
  if (receipt?.placedInStudio === true) {
    return { key: "studio_written", label: "Studio 已写入" };
  }
  if (receipt?.canvasVisible === true) {
    return { key: "canvas_confirmed", label: "画面已确认" };
  }
  if (receipt?.draftSaved === true && receipt?.previewBound === true) {
    return { key: "preview_pending", label: "画布待显示" };
  }
  if (receipt?.draftSaved === true) {
    return { key: "draft_saved", label: "草稿已保存" };
  }
  if (st === "waiting_user" || st === "awaiting_confirmation" || st === "awaiting_approval" || st === "needs_clarification") {
    return { key: "waiting_user", label: "待用户确认" };
  }
  if (st === "partial") {
    return { key: "partial", label: "部分完成" };
  }
  if (receipt?.readOnly === true || st === "answered") {
    return { key: "read_only", label: "只读" };
  }
  if (st === "no_op" || (receipt && receipt.mutated === false && receipt.mutationStatus === "none")) {
    return { key: "not_executed", label: "未执行" };
  }
  return null;
}

export function canUndoReceipt(receipt?: OperationReceipt | null) {
  if (!receipt || receipt.mutated !== true) return false;
  if (receipt.conflictDiagnostics && !receipt.recoveries?.some(item =>
    item.kind === "undo" && item.operationId && item.operationId !== receipt.conflictDiagnostics?.operationId &&
    item.undoable !== false && !item.undone
  )) return false;
  if (receipt.undoable === false) return false;
  if (NON_UNDOABLE_STATUSES.has(receipt.status)) return false;
  if (
    receipt.mutationStatus === "undone" ||
    receipt.mutationStatus === "unknown" ||
    receipt.goalCoverage === "undone"
  ) {
    return false;
  }
  const token = receipt.undoToken?.trim();
  if (receipt.undoKind === "runtime") {
    return Boolean(
      token &&
        receipt.sessionId?.trim() &&
        receipt.projectId?.trim() &&
        RUNTIME_UNDOABLE_STATUSES.has(receipt.status)
    );
  }
  if (receipt.undoKind === "none") return false;
  return receipt.status === "committed" && Boolean(receipt.checkpointId?.trim() || token);
}

// Keep model text strictly separate from host status, receipts, and system errors.
export function chatResult(data: ChatResult, sessionId: string) {
  const objectMsg = typeof data.message === "object" && data.message ? data.message : undefined;
  const assistantSource =
    data.assistantMessage ??
    (objectMsg && objectMsg.role !== "system" ? objectMsg : undefined);
  const systemSource =
    data.systemMessage ??
    (objectMsg && objectMsg.role === "system" ? objectMsg : undefined);
  const source = assistantSource ?? systemSource ?? undefined;
  const meta = source?.meta;
  const workflow: NonNullable<MessageMeta["workflow"]> = { ...meta?.workflow, ...data.workflow };
  const receipt =
    data.operationReceipt ??
    data.intentResolution?.operationReceipt ??
    meta?.operationReceipt ??
    workflow.operationReceipt;
  const terminal = ["partial", "unknown", "cancelled"].includes(data.type || "") ? data.type : undefined;
  workflow.status ||= data.status || terminal || (data.type === "error" || data.ok === false ? "failed" : undefined);
  if (data.summary && !workflow.hostSummary) workflow.hostSummary = data.summary;
  if (data.code && !workflow.errorCode) workflow.errorCode = data.code;
  if (data.retryable !== undefined && workflow.retryable === undefined) workflow.retryable = data.retryable;
  if (data.runId && !workflow.runId) workflow.runId = data.runId;
  if (receipt?.mutationStatus && !workflow.mutationStatus) workflow.mutationStatus = receipt.mutationStatus;
  if (receipt?.goalCoverage && !workflow.goalCoverage) workflow.goalCoverage = receipt.goalCoverage;
  if (receipt?.conversationStatus && !workflow.conversationStatus) {
    workflow.conversationStatus = receipt.conversationStatus;
  }
  if (receipt?.hostSummary && !workflow.hostSummary) workflow.hostSummary = receipt.hostSummary;
  if (receipt?.hostReceipt && !workflow.hostReceipt) workflow.hostReceipt = receipt.hostReceipt;
  if (receipt?.pendingApproval && !workflow.pendingApproval) workflow.pendingApproval = receipt.pendingApproval;
  if (typeof receipt?.undoable === "boolean" && typeof workflow.undoable !== "boolean") {
    workflow.undoable = receipt.undoable;
  }
  if (typeof data.allGoalsVerified === "boolean" && typeof workflow.allGoalsVerified !== "boolean") {
    workflow.allGoalsVerified = data.allGoalsVerified;
  }
  if (typeof receipt?.allGoalsVerified === "boolean" && typeof workflow.allGoalsVerified !== "boolean") {
    workflow.allGoalsVerified = receipt.allGoalsVerified;
  }
  if (typeof data.verifiedCount === "number" && typeof workflow.verifiedCount !== "number") {
    workflow.verifiedCount = data.verifiedCount;
  }
  if (typeof receipt?.verifiedCount === "number" && typeof workflow.verifiedCount !== "number") {
    workflow.verifiedCount = receipt.verifiedCount;
  }
  if (Array.isArray(data.verifiedTargets) && !workflow.verifiedTargets) {
    workflow.verifiedTargets = data.verifiedTargets;
  }
  if (Array.isArray(receipt?.verifiedTargets) && !workflow.verifiedTargets) {
    workflow.verifiedTargets = receipt.verifiedTargets;
  }
  const metrics = workflow.metrics ?? meta?.metrics;
  const deliverable = data.deliverable ?? meta?.deliverable ?? receipt?.deliverable ?? undefined;
  const questionCard = data.questionCard ?? meta?.questionCard;
  const assistantContent = typeof assistantSource?.content === "string" ? assistantSource.content : "";
  const replyContent = typeof data.reply === "string" ? data.reply : "";
  const msgString = typeof data.message === "string" ? data.message : "";
  const isSystemMsg = Boolean(
    (systemSource && !assistantSource && !replyContent && !msgString) ||
      (data.assistantMessage === null && !replyContent && !msgString) ||
      (!assistantSource &&
        !replyContent &&
        !msgString &&
        (Boolean(data.error || data.detail) ||
          ["error", "unknown", "cancelled"].includes(data.type || "") ||
          data.status === "already_running"))
  );
  const content = isSystemMsg ? "" : assistantContent || replyContent || msgString || "";
  const systemError = isSystemMsg
    ? String(
        data.error ||
          data.detail ||
          systemSource?.meta?.systemError ||
          systemSource?.content ||
          workflow.error ||
          (data.status === "already_running" ? "" : data.summary) ||
          ""
      ).trim()
    : String(meta?.systemError || "").trim();
  if (systemError && !workflow.error) workflow.error = systemError;
  const hasStructured = Boolean(
    source ||
      receipt ||
      workflow.status ||
      workflow.hostSummary ||
      workflow.hostReceipt ||
      workflow.mutationStatus ||
      workflow.goalCoverage ||
      workflow.pendingApproval ||
      deliverable ||
      questionCard ||
      data.snapshot ||
      systemError
  );
  const role: ChatMessage["role"] = isSystemMsg
    ? "system"
    : source?.role === "system"
    ? "system"
    : "assistant";
  const message: ChatMessage | undefined =
    content || hasStructured
      ? {
          ...source,
          id: source?.id || crypto.randomUUID(),
          session_id: sessionId,
          role,
          content,
          created_at: source?.created_at || new Date().toISOString(),
          tool_events: source?.tool_events ?? [],
          pick_ids: source?.pick_ids ?? [],
          snapshot: data.snapshot ?? source?.snapshot,
          meta: {
            ...meta,
            workflow,
            metrics,
            deliverable,
            operationReceipt: receipt,
            ...(questionCard ? { questionCard } : {}),
            ...(systemError ? { systemError } : {}),
          },
        }
      : undefined;
  return { message, receipt, deliverable };
}

// =========================================================================
// Batch R5-UI: Standard model_* streaming event & cancel state machine
// =========================================================================

export const MODEL_RUNTIME_EVENT_TYPES = new Set<ModelRuntimeEventType>([
  "model_session_started",
  "model_turn_started",
  "model_text_delta",
  "model_status",
  "model_tool_call",
  "model_tool_result",
  "model_usage",
  "model_turn_completed",
  "model_error",
  "model_cancelled",
]);

export function createInitialModelTurnLiveState(
  overrides?: Partial<ModelTurnLiveState>
): ModelTurnLiveState {
  return {
    turnId: "",
    providerId: "",
    modelId: "",
    protocol: "",
    connectionState: "idle",
    modelState: "idle",
    currentTool: null,
    toolProgress: "",
    firstUsefulAt: null,
    cancelable: false,
    reconnectable: false,
    verificationState: "",
    cancelState: "idle",
    streamedText: "",
    errorCategory: null,
    ...(overrides || {}),
  };
}

/**
 * Strip raw thinking blocks and obvious secret/token strings before exposing
 * streamed model deltas to the UI.
 */
export function sanitizeModelStreamDelta(raw: string): string {
  if (!raw) return "";
  let out = raw
    .replace(/<think>[\s\S]*?<\/think>/gi, "")
    .replace(/<thinking>[\s\S]*?<\/thinking>/gi, "")
    .replace(/<\/?(?:think|thinking)>/gi, "");
  out = out
    .replace(/"undoToken"\s*:\s*"[^"]*"/gi, '"undoToken":"[REDACTED]"')
    .replace(/undoToken\s*[:=]\s*[^\s,;]+/gi, "undoToken=[REDACTED]")
    .replace(/Bearer\s+[A-Za-z0-9._\-+/=]+/g, "Bearer [REDACTED]")
    .replace(/\b(?:sk|AIza)-[A-Za-z0-9_\-]{8,}\b/g, "[REDACTED]");
  return out;
}

export function requestTurnCancel(state: ModelTurnLiveState): ModelTurnLiveState {
  if (state.cancelState === "stopped" || state.modelState === "cancelled") {
    return state;
  }
  const nextCancel: ModelTurnLiveState["cancelState"] =
    state.cancelState === "requested" ? "stopping" : "requested";
  return {
    ...state,
    answerDraft: "",
    cancelState: nextCancel,
    cancelable: true,
    toolProgress: nextCancel === "stopping" ? "正在停止…" : "已请求停止…",
  };
}

export function markCancelStopped(
  state: ModelTurnLiveState,
  ok: boolean,
  errorCategory?: string | null
): ModelTurnLiveState {
  if (ok) {
    return {
      ...state,
      cancelState: "stopped",
      modelState: "cancelled",
      currentTool: null,
      cancelable: false,
      toolProgress: "已停止",
      errorCategory: errorCategory ?? "CANCELLED",
    };
  }
  return {
    ...state,
    cancelState: "stop_failed",
    cancelable: true,
    toolProgress: "停止失败",
    errorCategory: errorCategory ?? state.errorCategory ?? "STOP_FAILED",
  };
}

/** Preserve envelope identity. Never promote model arguments or arbitrary payload keys. */
export function normalizeModelEvent(event: Record<string, unknown>): Record<string, unknown> {
  const body = event.payload;
  if (!body || typeof body !== "object" || Array.isArray(body)) return event;
  const fields = body as Record<string, unknown>;
  const normalized = { ...event };
  for (const key of ["providerId", "modelId", "protocol", "text", "delta", "message", "code",
    "errorCategory", "status", "callId", "toolProgress", "cancelable", "reconnectable", "verificationState"]) {
    if (typeof fields[key] === "string" || typeof fields[key] === "boolean") normalized[key] = fields[key];
  }
  if (typeof fields.name === "string") normalized.toolName = fields.name;
  if (typeof fields.summary === "string") normalized.toolProgress = fields.summary;
  if (typeof event.ts === "number" && event.ts >= 1e9 && event.ts < 1e11) normalized.ts = Math.round(event.ts * 1000);
  return normalized;
}

export function reduceModelRuntimeEvent(
  state: ModelTurnLiveState,
  event: Record<string, unknown>,
  nowMs: number = Date.now()
): ModelTurnLiveState {
  if (!event || typeof event !== "object") return state;
  event = normalizeModelEvent(event);
  const type = String(event.type || "");
  if (!type) return state;

  const isCancelActive =
    state.cancelState === "requested" ||
    state.cancelState === "stopping" ||
    state.cancelState === "stopped" ||
    state.modelState === "cancelled";

  // Legacy event compatibility (non-breaking)
  if (!MODEL_RUNTIME_EVENT_TYPES.has(type as ModelRuntimeEventType)) {
    if (type === "assistant_draft") {
      if (isCancelActive || state.modelState === "completed" || state.modelState === "error" ||
          state.streamedText || event.source !== "model" || typeof event.text !== "string" ||
          event.text.length > 16384 || typeof event.step !== "number" ||
          !Number.isSafeInteger(event.step) || event.step < 1) return state;
      const answerDraft = sanitizeModelStreamDelta(event.text);
      return { ...state, answerDraft, firstUsefulAt: state.firstUsefulAt ?? (answerDraft ? nowMs : null) };
    }
    if (type === "assistant_commentary") {
      if (isCancelActive || state.modelState === "completed" || state.modelState === "error" ||
          event.source !== "model" || typeof event.step !== "number" ||
          !Number.isSafeInteger(event.step) || event.step < 1) return state;
      const step = event.step;
      const notes = state.modelCommentary ?? [];
      const latest = notes.at(-1);
      if (latest && latest.step > step) return state;
      const text = typeof event.text === "string" ? sanitizeModelStreamDelta(event.text).trim() : "";
      if (!text || text.length > 640) return state;
      const extending = latest?.step === step;
      if (extending && (latest.text === text || !text.startsWith(latest.text))) return state;
      const afterTools = typeof event.afterTools === "number" && Number.isSafeInteger(event.afterTools)
        ? Math.max(0, event.afterTools) : 0;
      return {
        ...state,
        firstUsefulAt: state.firstUsefulAt ?? nowMs,
        modelCommentary: [...(extending ? notes.slice(0, -1) : notes), { step, text, afterTools }],
        // A native assistant preface was already streamed before the tool call.
        streamedText: event.promote === true ? "" : state.streamedText,
      };
    }
    if (type === "request_ack") {
      if (isCancelActive) return state;
      return {
        ...state,
        turnId: typeof event.turnId === "string" && event.turnId ? event.turnId : state.turnId,
        connectionState: "connected",
        modelState: state.modelState === "idle" ? "thinking" : state.modelState,
        cancelable: true,
      };
    }
    if (type === "status") {
      if (isCancelActive) return state;
      const msg = typeof event.message === "string" ? event.message : typeof event.status === "string" ? event.status : "";
      return {
        ...state,
        toolProgress: msg || state.toolProgress,
      };
    }
    if (type === "tool_start") {
      if (isCancelActive) return state;
      const toolName = String(event.tool || event.toolName || "").trim();
      return {
        ...state,
        modelState: "tool_running",
        currentTool: toolName || state.currentTool,
        toolProgress: String(event.detail || event.label || toolName || state.toolProgress),
        firstUsefulAt: state.firstUsefulAt ?? nowMs,
      };
    }
    if (type === "tool_end") {
      if (isCancelActive) return state;
      const toolName = String(event.tool || event.toolName || "").trim();
      return {
        ...state,
        modelState: !toolName || toolName === state.currentTool ? "thinking" : state.modelState,
        currentTool: !toolName || state.currentTool === toolName ? null : state.currentTool,
        verificationState: event.verified === true ? "verified" : state.verificationState,
      };
    }
    if (type === "done") {
      if (state.cancelState === "stopped" || state.modelState === "cancelled") return state;
      return {
        ...state,
        answerDraft: "",
        modelState: "completed",
        currentTool: null,
        cancelable: false,
      };
    }
    if (type === "error") {
      if (state.cancelState === "stopped" || state.modelState === "cancelled") return state;
      return {
        ...state,
        answerDraft: "",
        modelState: "error",
        currentTool: null,
        cancelable: false,
        errorCategory: String(event.errorCategory || event.code || "PROVIDER_UNAVAILABLE"),
      };
    }
    return state;
  }

  // Strictly ignore late non-terminal events after cancel has been requested/stopped.
  const isTerminalModelEvent =
    type === "model_cancelled" || type === "model_error" || type === "model_turn_completed";
  if (isCancelActive && !isTerminalModelEvent) {
    return state;
  }

  const ts = typeof event.ts === "number" && Number.isFinite(event.ts) ? event.ts : nowMs;
  const pickStr = (v: unknown) => (typeof v === "string" ? v : "");

  switch (type as ModelRuntimeEventType) {
    case "model_session_started":
      return {
        ...state,
        providerId: pickStr(event.providerId) || state.providerId,
        modelId: pickStr(event.modelId) || state.modelId,
        protocol: pickStr(event.protocol) || state.protocol,
        connectionState: "connected",
        reconnectable: typeof event.reconnectable === "boolean" ? event.reconnectable : state.reconnectable,
      };
    case "model_turn_started":
      return {
        ...state,
        turnId: pickStr(event.turnId) || state.turnId,
        providerId: pickStr(event.providerId) || state.providerId,
        modelId: pickStr(event.modelId) || state.modelId,
        protocol: pickStr(event.protocol) || state.protocol,
        connectionState: "connected",
        modelState: "thinking",
        currentTool: null,
        activeModelTools: [],
        cancelable: typeof event.cancelable === "boolean" ? event.cancelable : true,
        reconnectable: typeof event.reconnectable === "boolean" ? event.reconnectable : state.reconnectable,
        cancelState: "idle",
        errorCategory: null,
      };
    case "model_text_delta": {
      const rawDelta =
        typeof event.delta === "string"
          ? event.delta
          : typeof event.text === "string"
            ? event.text
            : "";
      const safeDelta = sanitizeModelStreamDelta(rawDelta);
      if (!safeDelta) return state;
      return {
        ...state,
        modelState: "streaming",
        answerDraft: "",
        streamedText: state.streamedText + safeDelta,
        firstUsefulAt: state.firstUsefulAt ?? ts,
      };
    }
    case "model_status": {
      const explicitText = pickStr(event.progress) || pickStr(event.toolProgress) || pickStr(event.message);
      const statusText = explicitText || state.toolProgress || pickStr(event.status);
      const rawPhase = pickStr(event.status).toLowerCase();
      const nextModelState: ModelTurnLiveState["modelState"] =
        rawPhase === "verifying"
          ? "verifying"
          : rawPhase === "tool_running"
            ? "tool_running"
            : rawPhase === "streaming"
              ? "streaming"
              : rawPhase === "thinking"
                ? "thinking"
                : state.modelState === "idle"
                  ? "thinking"
                  : state.modelState;
      const nextVer =
        pickStr(event.verificationState) ||
        (rawPhase === "verifying" ? "verifying" : state.verificationState);
      return {
        ...state,
        modelState: nextModelState,
        toolProgress: statusText || state.toolProgress,
        verificationState: nextVer,
        firstUsefulAt: state.firstUsefulAt ?? (statusText ? ts : null),
      };
    }
    case "model_tool_call":
    case "model_tool_result": {
      const toolName = (pickStr(event.toolName) || pickStr(event.tool)).trim();
      const id = pickStr(event.callId);
      const started = type === "model_tool_call";
      const pending = [...(state.activeModelTools ?? [])];
      // Results need not repeat the name. Parallel invocations may share it.
      const index = pending.findIndex(call => id ? call.id === id : !toolName || call.name === toolName);
      if (started) {
        if (!id || index < 0) pending.push({ id, name: toolName });
      } else if (index >= 0) {
        pending.splice(index, 1);
      }
      const verification = pickStr(event.verificationState);
      return {
        ...state,
        activeModelTools: pending,
        currentTool: pending.at(-1)?.name || null,
        modelState: pending.length ? "tool_running" : verification === "verifying" ? "verifying" : "thinking",
        toolProgress: pickStr(event.toolProgress) || pickStr(event.progress) ||
          (started && toolName ? "调用 " + toolName : state.toolProgress),
        verificationState: verification || state.verificationState,
        firstUsefulAt: state.firstUsefulAt ?? (started ? ts : null),
      };
    }
    case "model_usage":
      return {
        ...state,
        providerId: pickStr(event.providerId) || state.providerId,
        modelId: pickStr(event.modelId) || state.modelId,
        protocol: pickStr(event.protocol) || state.protocol,
      };
    case "model_turn_completed":
      if (state.cancelState === "stopped" || state.modelState === "cancelled") {
        return state;
      }
      return {
        ...state,
        answerDraft: "",
        modelState: "completed",
        currentTool: null,
        cancelable: false,
        verificationState: pickStr(event.verificationState) || state.verificationState,
        toolProgress: pickStr(event.toolProgress) || state.toolProgress,
      };
    case "model_error": {
      if (state.cancelState === "stopped" || state.modelState === "cancelled") {
        return state;
      }
      const errCat =
        pickStr(event.errorCategory) ||
        pickStr(event.code) ||
        "PROVIDER_UNAVAILABLE";
      const isConnLoss =
        errCat === "PROVIDER_TIMEOUT" || errCat === "PROVIDER_UNAVAILABLE";
      return {
        ...state,
        answerDraft: "",
        modelState: "error",
        currentTool: null,
        cancelable: false,
        errorCategory: errCat,
        connectionState: isConnLoss ? "disconnected" : state.connectionState,
        toolProgress: pickStr(event.message) || pickStr(event.error) || state.toolProgress,
      };
    }
    case "model_cancelled":
      return {
        ...state,
        answerDraft: "",
        modelState: "cancelled",
        cancelState: "stopped",
        currentTool: null,
        cancelable: false,
        errorCategory: pickStr(event.errorCategory) || "CANCELLED",
        toolProgress: pickStr(event.reason) || "已停止",
      };
    default:
      return state;
  }
}
