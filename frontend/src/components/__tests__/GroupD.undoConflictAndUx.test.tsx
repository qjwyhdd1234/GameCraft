import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { formatUndoConflict } from "../../frameContract";
import { receiptTierInfo } from "../../runtimeChat";
import { ChatPane } from "../ChatPane";
import type { ChatMessage, OperationReceipt } from "../../types";

describe("Group D: Undo conflict Chinese UX, receipt tiers, IME & light theme (D09, D10)", () => {
  afterEach(() => {
    cleanup();
  });

  it("translates 409 English 'Undo conflict; file has changed' into Chinese protection message with fallback diagnostics", () => {
    const res = formatUndoConflict({
      status: 409,
      error: "Undo conflict; file has changed",
      operationId: "op-1",
      target: "src/game.js",
    });
    expect(res.isConflict).toBe(true);
    expect(res.message).toContain("检测到你在 AI 修改后又手动编辑了该文件");
    expect(res.message).not.toContain("Undo conflict");
    expect(res.diagnostics).toMatchObject({
      operationId: "op-1",
      target: "src/game.js",
      directUndoAvailable: false,
      partialRecoveryEligible: false,
    });
  });

  it("shows partial recovery hint when partialRecoveryEligible === true and disables conflicting undo button", () => {
    const res = formatUndoConflict({
      status: 409,
      conflictDiagnostics: {
        operationId: "op-2",
        target: "src/game.js",
        partialRecoveryEligible: true,
        overlapDetected: false,
      },
    });
    expect(res.isConflict).toBe(true);
    expect(res.message).toContain("查看恢复差异");

    const receipt: OperationReceipt = {
      operationId: "op-2",
      turnId: "t-2",
      projectId: "p1",
      sessionId: "s1",
      status: "completed",
      mutated: true,
      undoable: false,
      undoKind: "runtime",
      undoToken: "run_tok",
      conflictDiagnostics: res.diagnostics,
    };
    const msg: ChatMessage = {
      id: "m-conflict",
      session_id: "s1",
      role: "assistant",
      content: "已完成修改",
      created_at: "2026-12-27T08:00:00Z",
      tool_events: [],
      pick_ids: [],
      meta: { operationReceipt: receipt },
    };

    render(
      <ChatPane
        projectId="p1"
        widthPercent={50}
        activeSession={{ id: "s1", project_id: "p1", title: "S1", provider: "cli_agy", created_at: "", updated_at: "" }}
        messages={[msg]}
        modelCatalog={[]}
        provider="cli_agy"
        model="gemini-helium-high"
        effort="high"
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
        onUndoLatestIntent={vi.fn()}
        onRecoverConflict={vi.fn()}
        onToast={vi.fn()}
      />
    );

    expect(screen.getByTestId("conflict-recovery-card").textContent).toContain("只恢复 AI 改动并保留人工编辑");
    expect(screen.queryByTestId("receipt-btn-undo")).toBeNull();
    expect(screen.getByTestId("conflict-btn-preview")).toBeTruthy();
  });

  it("distinguishes all 9 receipt tiers cleanly", () => {
    const base: OperationReceipt = {
      operationId: "op",
      turnId: "t",
      projectId: "p",
      sessionId: "s",
      status: "completed",
      mutated: true,
    };
    expect(receiptTierInfo({ ...base, status: "no_op", mutated: false, mutationStatus: "none" })?.label).toBe("未执行");
    expect(receiptTierInfo({ ...base, readOnly: true, mutated: false })?.label).toBe("只读");
    expect(receiptTierInfo({ ...base, draftSaved: true, previewBound: false })?.label).toBe("草稿已保存");
    expect(receiptTierInfo({ ...base, draftSaved: true, previewBound: true, canvasVisible: false })?.label).toBe("画布待显示");
    expect(receiptTierInfo({ ...base, draftSaved: true, previewBound: true, canvasVisible: true })?.label).toBe("画面已确认");
    expect(receiptTierInfo({ ...base, placedInStudio: true })?.label).toBe("Studio 已写入");
    expect(receiptTierInfo({ ...base, playtestVerified: true })?.label).toBe("试玩已验证");
    expect(receiptTierInfo({ ...base, status: "partial" })?.label).toBe("部分完成");
    expect(receiptTierInfo({ ...base, status: "waiting_user" })?.label).toBe("待用户确认");
  });

  it("ignores Enter during Chinese IME composition (isComposing and keyCode=229) and prevents double-click duplicate send", () => {
    const onSend = vi.fn();
    render(
      <ChatPane
        projectId="p1"
        widthPercent={50}
        activeSession={{ id: "s1", project_id: "p1", title: "S1", provider: "cli_agy", created_at: "", updated_at: "" }}
        messages={[]}
        modelCatalog={[]}
        provider="cli_agy"
        model="gemini-helium-high"
        effort="high"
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
        onSend={onSend}
        onStop={vi.fn()}
        onToast={vi.fn()}
      />
    );

    const textarea = screen.getByPlaceholderText(/发消息/) as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "把速度改到720" } });
    fireEvent.keyDown(textarea, { key: "Enter", keyCode: 229 });
    expect(onSend).not.toHaveBeenCalled();

    const sendBtn = screen.getByRole("button", { name: "发送消息" });
    fireEvent.click(sendBtn);
    fireEvent.click(sendBtn);
    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith("把速度改到720");

    // Subsequent distinct request still sends cleanly
    fireEvent.change(textarea, { target: { value: "再改一下标题" } });
    fireEvent.click(screen.getByRole("button", { name: "发送消息" }));
    expect(onSend).toHaveBeenCalledTimes(2);
    expect(onSend).toHaveBeenLastCalledWith("再改一下标题");
  });
});
