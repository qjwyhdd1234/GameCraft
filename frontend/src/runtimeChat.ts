import type { ChatMessage, IntentResolution, MessageMeta, OperationReceipt, Snapshot, TurnDeliverable } from "./types";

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
            ...(systemError ? { systemError } : {}),
          },
        }
      : undefined;
  return { message, receipt, deliverable };
}
