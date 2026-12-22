import type { ChatMessage, IntentResolution, MessageMeta, OperationReceipt, Snapshot, TurnDeliverable } from "./types";

export interface ChatResult {
  type?: string;
  ok?: boolean;
  message?: ChatMessage | string;
  assistantMessage?: ChatMessage;
  reply?: string;
  error?: string;
  detail?: string;
  workflow?: MessageMeta["workflow"];
  operationReceipt?: OperationReceipt | null;
  intentResolution?: IntentResolution | null;
  snapshot?: Snapshot;
  deliverable?: TurnDeliverable;
}

const labels: Record<string, string> = {
  queued: "已排队", running: "执行中", waiting_user: "等待确认", blocked: "执行受阻",
  answered: "已答复", completed: "任务完成", partial: "部分完成", cancelled: "已取消", failed: "未完成",
  unknown: "结果未知，请先核对已发出的修改", committed: "已提交", verified: "已核对",
  no_op: "无修改", undone: "已撤回", executing: "执行中",
};

export function statusLabel(status: string) {
  return labels[status] || status;
}

export function canUndoReceipt(receipt?: OperationReceipt | null) {
  if (!receipt || receipt.mutated !== true) return false;
  const token = receipt.undoToken?.trim();
  if (receipt.undoKind === "runtime") {
    return Boolean(token && receipt.sessionId && receipt.projectId &&
      ["committed", "completed", "verified", "partial", "cancelled"].includes(receipt.status));
  }
  return receipt.status === "committed" && Boolean(receipt.checkpointId?.trim() || token);
}

// HTTP and WS may return a useful assistant response even when the task failed.
export function chatResult(data: ChatResult, sessionId: string) {
  const source = data.assistantMessage ?? (typeof data.message === "object" ? data.message : undefined);
  const meta = source?.meta;
  const receipt = data.operationReceipt ?? data.intentResolution?.operationReceipt ?? meta?.operationReceipt;
  const workflow = { ...meta?.workflow, ...data.workflow };
  const terminal = ["partial", "unknown", "cancelled"].includes(data.type || "") ? data.type : undefined;
  workflow.status ||= terminal || (data.type === "error" || data.ok === false ? "failed" : undefined);
  const metrics = workflow.metrics ?? meta?.metrics;
  const deliverable = data.deliverable ?? meta?.deliverable;
  const content = source?.content || data.reply || (typeof data.message === "string" && data.message)
    || data.error || data.detail || (workflow.status && statusLabel(workflow.status));
  const message: ChatMessage | undefined = content || source ? {
    ...source,
    id: source?.id || crypto.randomUUID(),
    session_id: sessionId,
    role: "assistant",
    content: String(content || ""),
    created_at: source?.created_at || new Date().toISOString(),
    tool_events: source?.tool_events ?? [],
    pick_ids: source?.pick_ids ?? [],
    snapshot: data.snapshot ?? source?.snapshot,
    meta: { ...meta, workflow, metrics, deliverable, operationReceipt: receipt },
  } : undefined;
  return { message, receipt, deliverable };
}
