import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render } from "@testing-library/react";
import { ChatPane } from "../ChatPane";
import type { ChatMessage, OperationReceipt } from "../../types";

if (typeof (globalThis as any).IntersectionObserver === "undefined") {
  (globalThis as any).IntersectionObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}

function renderChatPane(
  messages: ChatMessage[],
  onUndoLatestIntent?: (
    receipt?: OperationReceipt,
    opts?: { scope?: "turn" | "operation"; operationId?: string }
  ) => void
) {
  return render(
    <ChatPane
      projectId="proj_1"
      widthPercent={50}
      activeSession={{
        id: "sess_1",
        project_id: "proj_1",
        title: "Test",
        provider: "openai_compat",
        created_at: "2026-12-23T00:00:00Z",
        updated_at: "2026-12-23T00:00:00Z",
      }}
      messages={messages}
      modelCatalog={[]}
      provider="openai_compat"
      model="test-model"
      effort="medium"
      mode="agent"
      speed="auto"
      workflowDomain="auto"
      attachedPicks={[]}
      mentionedFiles={[]}
      sending={false}
      liveStatus=""
      liveText=""
      liveTools={[]}
      onSelectModel={vi.fn()}
      onRefreshCatalog={vi.fn()}
      onManageProviders={vi.fn()}
      onChangeEffort={vi.fn()}
      onChangeMode={vi.fn()}
      onChangeSpeed={vi.fn()}
      onChangeWorkflowDomain={vi.fn()}
      onRemovePick={vi.fn()}
      onAddMentionFile={vi.fn()}
      onRemoveMentionFile={vi.fn()}
      onUploadImage={vi.fn()}
      onOpenSnapshot={vi.fn()}
      onQuickAction={vi.fn()}
      onSend={vi.fn()}
      onStop={vi.fn()}
      onUndoLatestIntent={onUndoLatestIntent}
      onToast={vi.fn()}
    />
  );
}

describe("Batch C.1 P1-01 Selective Single-Operation Undo", () => {
  afterEach(() => {
    cleanup();
  });

  it("renders per-operation undo buttons and passes scope='operation' + operationId", () => {
    const onUndo = vi.fn();
    const receipt: OperationReceipt = {
      operationId: "op_turn_1",
      turnId: "run_1",
      projectId: "proj_1",
      sessionId: "sess_1",
      status: "partial",
      mutated: true,
      undoable: true,
      undoKind: "runtime",
      undoToken: "run_1",
      hostSummary: "草稿已保存，2 项文件写入可选择性撤回",
      recoveries: [
        {
          kind: "undo",
          operationId: "op_file_a",
          tool: "project.create",
          target: "a.luau",
          undoToken: "run_1",
          undoable: true,
        },
        {
          kind: "undo",
          operationId: "op_file_b",
          tool: "project.create",
          target: "b.luau",
          undoToken: "run_1",
          undoable: true,
        },
      ],
    };

    const messages: ChatMessage[] = [
      { id: "u1", session_id: "sess_1", role: "user", content: "创建两个脚本", created_at: "2026-12-23T00:00:00Z", tool_events: [], pick_ids: [] },
      {
        id: "a1",
        session_id: "sess_1",
        role: "assistant",
        content: "已创建",
        created_at: "2026-12-23T00:00:01Z",
        tool_events: [],
        pick_ids: [],
        meta: { operationReceipt: receipt },
      },
    ];

    const { getByTestId } = renderChatPane(messages, onUndo);

    const opBtnA = getByTestId("receipt-btn-undo-op-op_file_a");
    fireEvent.click(opBtnA);
    expect(onUndo).toHaveBeenCalledTimes(1);
    expect(onUndo).toHaveBeenCalledWith(receipt, {
      scope: "operation",
      operationId: "op_file_a",
    });

    const turnBtn = getByTestId("receipt-btn-undo");
    fireEvent.click(turnBtn);
    expect(onUndo).toHaveBeenCalledTimes(2);
    expect(onUndo).toHaveBeenLastCalledWith(receipt);
  });

  it("hides undone recovery item while keeping remaining undoable item active", () => {
    const receipt: OperationReceipt = {
      operationId: "op_turn_1",
      turnId: "run_1",
      projectId: "proj_1",
      sessionId: "sess_1",
      status: "partial",
      mutated: true,
      undoable: true,
      undoKind: "runtime",
      undoToken: "run_1",
      partialUndo: true,
      remainingCount: 1,
      undoneOperationIds: ["op_file_a"],
      recoveries: [
        {
          kind: "undo",
          operationId: "op_file_a",
          tool: "project.create",
          target: "a.luau",
          undoToken: "run_1",
          undoable: false,
          undone: true,
        },
        {
          kind: "undo",
          operationId: "op_file_b",
          tool: "project.create",
          target: "b.luau",
          undoToken: "run_1",
          undoable: true,
        },
      ],
    };

    const messages: ChatMessage[] = [
      {
        id: "a1",
        session_id: "sess_1",
        role: "assistant",
        content: "已部分撤回",
        created_at: "2026-12-23T00:00:02Z",
        tool_events: [],
        pick_ids: [],
        meta: { operationReceipt: receipt },
      },
    ];

    const { queryByTestId, getByTestId } = renderChatPane(messages, vi.fn());

    expect(queryByTestId("receipt-btn-undo-op-op_file_a")).toBeNull();
    expect(getByTestId("receipt-btn-undo-op-op_file_b")).toBeTruthy();
    expect(getByTestId("receipt-btn-undo")).toBeTruthy();
  });

  it("renders per-operation undo buttons for ordinary committed multi-file turns (Batch 1 P1-01)", () => {
    const onUndo = vi.fn();
    const receipt: OperationReceipt = {
      operationId: "op_turn_committed",
      turnId: "run_committed",
      projectId: "proj_1",
      sessionId: "sess_1",
      status: "committed",
      mutated: true,
      undoable: true,
      undoKind: "runtime",
      undoToken: "run_committed",
      hostSummary: "已核验 2 项修改：a.txt（create）、b.txt（create）。",
      recoveries: [
        {
          kind: "undo",
          operationId: "call_a",
          tool: "project.create",
          target: "a.txt",
          undoToken: "run_committed",
          undoable: true,
          undone: false,
        },
        {
          kind: "undo",
          operationId: "call_b",
          tool: "project.create",
          target: "b.txt",
          undoToken: "run_committed",
          undoable: true,
          undone: false,
        },
      ],
    };

    const messages: ChatMessage[] = [
      { id: "u_ord", session_id: "sess_1", role: "user", content: "创建 a.txt 和 b.txt", created_at: "2026-12-23T00:00:00Z", tool_events: [], pick_ids: [] },
      {
        id: "a_ord",
        session_id: "sess_1",
        role: "assistant",
        content: "已创建两个文件",
        created_at: "2026-12-23T00:00:01Z",
        tool_events: [],
        pick_ids: [],
        meta: { operationReceipt: receipt },
      },
    ];

    const { getByTestId } = renderChatPane(messages, onUndo);
    const btnB = getByTestId("receipt-btn-undo-op-call_b");
    fireEvent.click(btnB);
    expect(onUndo).toHaveBeenCalledTimes(1);
    expect(onUndo).toHaveBeenCalledWith(receipt, {
      scope: "operation",
      operationId: "call_b",
    });
    expect(getByTestId("receipt-btn-undo-op-call_a")).toBeTruthy();
    expect(getByTestId("receipt-btn-undo")).toBeTruthy();
  });
});
