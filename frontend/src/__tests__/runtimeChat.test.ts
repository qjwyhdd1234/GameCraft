import { describe, expect, it } from "vitest";
import {
  canUndoReceipt,
  chatResult,
  goalCoverageLabel,
  mutationStatusLabel,
  statusLabel,
} from "../runtimeChat";
import type { OperationReceipt } from "../types";

const runtimeBase: OperationReceipt = {
  operationId: "op_rt_1",
  turnId: "run_1",
  projectId: "proj_1",
  sessionId: "sess_1",
  status: "committed",
  mutated: true,
  undoKind: "runtime",
  undoToken: "run_1",
  checkpointId: null,
};

describe("runtimeChat", () => {
  it("keeps an in-flight duplicate request as an execution status", () => {
    const { message } = chatResult({
      ok: false,
      status: "already_running",
      code: "REQUEST_IN_FLIGHT",
      retryable: true,
      runId: "run_1",
      summary: "同一请求正在执行，未重复启动模型或写入工程。",
    }, "sess_1");
    expect(statusLabel(message?.meta?.workflow?.status || "")).toBe("同一请求执行中");
    expect(message?.meta?.workflow?.errorCode).toBe("REQUEST_IN_FLIGHT");
    expect(message?.meta?.workflow?.retryable).toBe(true);
  });
  it("provides clear labels for waiting/approval and dimension statuses", () => {
    expect(statusLabel("awaiting_approval")).toBe("待审批");
    expect(statusLabel("awaiting_confirmation")).toBe("等待确认");
    expect(statusLabel("waiting_user")).toBe("等待确认");
    expect(statusLabel("needs_clarification")).toBe("待补充");
    expect(mutationStatusLabel("verified")).toBe("已核验");
    expect(mutationStatusLabel("partial")).toBe("部分已核验");
    expect(mutationStatusLabel("unknown")).toBe("结果未知");
    expect(mutationStatusLabel("undone")).toBe("已撤销");
    expect(mutationStatusLabel("none")).toBe("无变更");
    expect(goalCoverageLabel("satisfied")).toBe("已登记目标全满足");
    expect(goalCoverageLabel("incomplete")).toBe("未完成");
    expect(goalCoverageLabel("unlisted")).toBe("未登记目标清单");
    expect(goalCoverageLabel("undone")).toBe("已撤销");
    // Single-arg compatibility for view.mjs
    expect(statusLabel("completed")).toBe("任务完成");
    // P1-01: unlisted/unverified goals never claim whole-task completion
    expect(statusLabel("completed", { goalCoverage: "unlisted", mutated: true })).toBe("已核验变更");
    expect(statusLabel("completed", { allGoalsVerified: false, mutated: true })).toBe("已核验变更");
    expect(statusLabel("completed", { goalCoverage: "satisfied", mutated: true })).toBe("任务完成");
    // P1-05: undone state overrides completion/commit labels
    expect(statusLabel("committed", { goalCoverage: "undone" })).toBe("已撤回");
    expect(statusLabel("committed", { mutationStatus: "undone" })).toBe("已撤回");
  });

  it("allows undo independently for mutated runtime receipts across waiting and terminal states", () => {
    const allowedStatuses = [
      "committed",
      "completed",
      "verified",
      "partial",
      "cancelled",
      "waiting_user",
      "awaiting_confirmation",
      "awaiting_approval",
      "blocked",
    ];
    for (const status of allowedStatuses) {
      expect(canUndoReceipt({ ...runtimeBase, status })).toBe(true);
    }
  });

  it("forbids undo when not mutated, undone, unknown, undoable=false, or missing token/scope", () => {
    const cases: Array<OperationReceipt | null | undefined> = [
      null,
      undefined,
      { ...runtimeBase, status: "waiting_user", mutated: false },
      { ...runtimeBase, status: "awaiting_confirmation", mutated: false },
      { ...runtimeBase, status: "awaiting_approval", mutated: false },
      { ...runtimeBase, status: "committed", mutated: false },
      { ...runtimeBase, status: "committed", mutated: null },
      { ...runtimeBase, status: "undone", mutated: true },
      { ...runtimeBase, status: "unknown", mutated: true },
      { ...runtimeBase, status: "no_op", mutated: true },
      { ...runtimeBase, status: "executing", mutated: true },
      { ...runtimeBase, status: "committed", mutationStatus: "undone" },
      { ...runtimeBase, status: "committed", mutationStatus: "unknown" },
      { ...runtimeBase, status: "committed", goalCoverage: "undone" },
      { ...runtimeBase, status: "committed", undoable: false },
      { ...runtimeBase, status: "committed", undoToken: "" },
      { ...runtimeBase, status: "committed", undoToken: null },
      { ...runtimeBase, status: "committed", sessionId: "" },
      { ...runtimeBase, status: "committed", projectId: "" },
      { ...runtimeBase, status: "committed", undoKind: "none" },
    ];
    for (const receipt of cases) {
      expect(canUndoReceipt(receipt)).toBe(false);
    }
  });

  it("never fabricates assistant content from statusLabel or hostSummary when model text is empty", () => {
    const { message, receipt } = chatResult(
      {
        type: "done",
        ok: true,
        reply: "",
        assistantMessage: {
          id: "msg_empty_1",
          session_id: "sess_1",
          role: "assistant",
          content: "",
          tool_events: [],
          pick_ids: [],
          created_at: "2026-12-23T00:00:00Z",
        },
        workflow: {
          runId: "run_1",
          status: "completed",
          hostSummary: "已回读核对项目文件 a.txt。",
          hostReceipt: {
            summary: "已回读核对项目文件 a.txt。",
            items: [{ tool: "project.create", callId: "c1", summary: "已写入 a.txt" }],
          },
          mutationStatus: "verified",
          goalCoverage: "unlisted",
          undoable: true,
        },
        operationReceipt: {
          ...runtimeBase,
          hostSummary: "已回读核对项目文件 a.txt。",
          mutationStatus: "verified",
          goalCoverage: "unlisted",
          undoable: true,
        },
      },
      "sess_1"
    );

    expect(message).toBeDefined();
    expect(message?.content).toBe("");
    expect(message?.meta?.workflow?.hostSummary).toBe("已回读核对项目文件 a.txt。");
    expect(message?.meta?.workflow?.hostReceipt?.items).toHaveLength(1);
    expect(message?.meta?.workflow?.mutationStatus).toBe("verified");
    expect(message?.meta?.workflow?.goalCoverage).toBe("unlisted");
    expect(receipt?.undoable).toBe(true);
    expect(canUndoReceipt(receipt)).toBe(true);
  });

  it("returns role=system when assistantMessage is null and systemMessage/error exists", () => {
    const { message } = chatResult(
      {
        type: "error",
        ok: false,
        assistantMessage: null,
        systemMessage: {
          id: "sys_offline_1",
          session_id: "sess_err",
          role: "system",
          content: "offline-test",
          tool_events: [],
          pick_ids: [],
          created_at: "2026-12-23T00:00:00Z",
          meta: { systemError: "offline-test" },
        },
        error: "offline-test",
      },
      "sess_err"
    );

    expect(message).toBeDefined();
    expect(message?.role).toBe("system");
    expect(message?.content).toBe("");
    expect(message?.meta?.systemError).toBe("offline-test");
    expect(message?.meta?.workflow?.error).toBe("offline-test");
    expect(message?.meta?.workflow?.status).toBe("failed");
  });

  it("propagates allGoalsVerified, verifiedCount, and verifiedTargets metadata", () => {
    const { message } = chatResult(
      {
        type: "done",
        ok: true,
        allGoalsVerified: false,
        verifiedCount: 1,
        verifiedTargets: ["a.txt"],
        workflow: {
          status: "completed",
          goalCoverage: "unlisted",
          mutated: true,
        },
        operationReceipt: {
          ...runtimeBase,
          status: "completed",
          goalCoverage: "unlisted",
          allGoalsVerified: false,
          verifiedCount: 1,
          verifiedTargets: ["a.txt"],
        },
      },
      "sess_meta"
    );

    expect(message?.role).toBe("assistant");
    expect(message?.content).toBe("");
    expect(message?.meta?.workflow?.allGoalsVerified).toBe(false);
    expect(message?.meta?.workflow?.verifiedCount).toBe(1);
    expect(message?.meta?.workflow?.verifiedTargets).toEqual(["a.txt"]);
  });

  it("keeps system error/detail out of message.content when no assistant message exists", () => {
    const { message } = chatResult(
      {
        type: "error",
        ok: false,
        error: "Provider connection refused",
      },
      "sess_err"
    );

    expect(message).toBeDefined();
    expect(message?.role).toBe("system");
    expect(message?.content).toBe("");
    expect(message?.meta?.systemError).toBe("Provider connection refused");
    expect(message?.meta?.workflow?.error).toBe("Provider connection refused");
    expect(message?.meta?.workflow?.status).toBe("failed");
  });

  it("preserves genuine model text verbatim", () => {
    const { message } = chatResult(
      {
        type: "done",
        ok: true,
        reply: "欢迎来到云上镇。",
        workflow: { status: "answered" },
      },
      "sess_ok"
    );

    expect(message?.content).toBe("欢迎来到云上镇。");
    expect(message?.meta?.systemError).toBeUndefined();
  });
});
