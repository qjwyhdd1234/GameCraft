import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ChatPane } from "../ChatPane";
import { IntentResolutionBanner } from "../IntentResolutionBanner";
import type { ChatMessage, OperationReceipt, TurnDeliverable } from "../../types";

function renderChatPane(
  messages: ChatMessage[],
  overrides?: {
    onSend?: (input: string) => void;
    onRecoverConflict?: React.ComponentProps<typeof ChatPane>["onRecoverConflict"];
    onUndoLatestIntent?: (
      receipt?: OperationReceipt,
      opts?: { scope?: "turn" | "operation"; operationId?: string }
    ) => void;
    onOpenSavedDraft?: (d: TurnDeliverable) => void;
    onRetryDeliverableDisplay?: (d: TurnDeliverable) => void;
    onConfirmPendingIntent?: (
      pendingOperationId: string,
      decision: "confirm" | "preserve" | "cancel",
      targets: string[]
    ) => void;
  }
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
      onSend={overrides?.onSend ?? vi.fn()}
      onStop={vi.fn()}
      onRecoverConflict={overrides?.onRecoverConflict}
      onUndoLatestIntent={overrides?.onUndoLatestIntent}
      onOpenSavedDraft={overrides?.onOpenSavedDraft}
      onRetryDeliverableDisplay={overrides?.onRetryDeliverableDisplay}
      onConfirmPendingIntent={overrides?.onConfirmPendingIntent}
      onToast={vi.fn()}
    />
  );
}

describe("ChatPane message & receipt separation", () => {
  afterEach(() => {
    cleanup();
  });

  it("consumes one draft once even when send fires twice before the next render", () => {
    const onSend = vi.fn();
    const { container } = renderChatPane([], { onSend });
    const input = container.querySelector("textarea.composer-input")!;
    const send = screen.getByRole("button", { name: "发送消息" });
    const text = "把玩家移动速度调快到 760";
    fireEvent.change(input, { target: { value: text } });
    act(() => { send.click(); send.click(); });
    expect(onSend).toHaveBeenCalledTimes(1);
    // An intentional second draft is valid, even if its content is identical.
    fireEvent.change(input, { target: { value: text } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSend.mock.calls).toEqual([[text], [text]]);
  });

  const turn = (fields: Partial<OperationReceipt>, content = "模型的原文。"): ChatMessage => ({
    id: "m", session_id: "sess_1", role: "assistant", content,
    created_at: "2026-12-23T00:00:00Z", pick_ids: [], tool_events: [],
    meta: { operationReceipt: {
      operationId: "op", turnId: "run", projectId: "proj_1", sessionId: "sess_1",
      status: "committed", mutated: true, mutationStatus: "verified", ...fields,
    } },
  });

  it.each([
    ["cancelled", "verified", "已停止", "已保留修改"],
    ["interrupted", "verified", "任务中断", "已保留修改"],
    ["failed", "verified", "已保留修改", "执行失败"],
    ["cancelled", "unknown", "修改结果待核对", "已停止"],
    ["blocked", "unknown", "修改结果待核对", "后续步骤受阻"],
  ])("distinguishes %s from the %s write outcome", (status, mutationStatus, label, detail) => {
    renderChatPane([turn({status, mutationStatus})]);
    expect(screen.getByTestId("receipt-status-badge").textContent).toBe(label);
    expect(screen.getByTestId("execution-summary").textContent).toContain(detail);
    expect(screen.getByTestId("execution-summary").textContent).not.toContain("已完成");
    expect(screen.getByTestId("receipt-status-badge").closest("[data-receipt-status]")?.getAttribute("data-receipt-status")).toBe(status);
  });

  it("distinguishes verified writes from missing playtest evidence without parsing the reply", () => {
    const msg = turn({status: "partial", codeWriteVerified: true, playtestVerified: false,
      hostVerification: { conflictWithModelReply: true }, missingEvidenceDetails: [{ missingKinds: ["playtest"] }]},
      "我已经全部完成了。");
    renderChatPane([msg]);
    expect(screen.getByTestId("assistant-model-reply").textContent).toBe(msg.content);
    const summary = screen.getByTestId("execution-summary");
    expect(summary.textContent).toContain("写入已核验");
    expect(summary.textContent).toContain("试玩待验证");
    expect(summary.textContent).toContain("回复与核验结果不一致");
    expect(summary.querySelector("details")?.open).toBe(false);
    expect(screen.getByTestId("receipt-status-badge").closest("summary")).toBeTruthy();
  });

  it("does not invent a playtest requirement or repeat a raw workflow status", () => {
    const msg = turn({codeWriteVerified: true, playtestVerified: false, hostSummary: "仅改了标题。"});
    msg.meta!.workflow = {status:"completed"};
    renderChatPane([msg]);
    expect(screen.queryByText(/试玩待验证|任务完成/)).toBeNull();
    expect(screen.getAllByText("已完成修改")).toHaveLength(1);
    const details = screen.getByTestId("receipt-host-summary").closest("details")!;
    expect(details.open).toBe(false);
    fireEvent.click(details.querySelector("summary")!);
    expect(details.open).toBe(true);
    expect(details.closest("[data-workflow-status]")?.getAttribute("data-workflow-status")).toBe("completed");
  });

  it("keeps ordinary Q&A clean even when the reply discusses execution errors", () => {
    renderChatPane([turn({status:"answered", readOnly:true, mutated:false, mutationStatus:"none",
      goalCoverage:"unlisted", hostSummary:"只读问答"}, "执行出错是什么意思？")]);
    expect(screen.queryByTestId("execution-summary")).toBeNull();
    expect(screen.queryByText("检查代理 / 切换模型")).toBeNull();
  });

  it("keeps a verified playtest distinct from a write and hides obsolete evidence after undo", () => {
    const msg = turn({playtestVerified:true, codeWriteVerified:true});
    renderChatPane([msg]);
    expect(screen.getByTestId("execution-summary").textContent).toContain("试玩已验证");
    cleanup();
    renderChatPane([turn({status:"undone", mutationStatus:"undone", playtestVerified:true, codeWriteVerified:true})]);
    expect(screen.queryByText("试玩已验证")).toBeNull();
    expect(screen.queryByText("写入已核验")).toBeNull();
  });

  it("does not echo a truncated reason already in the reply, even in older messages", () => {
    const reason = "预览窗口没有启动";
    const msg = turn({status:"blocked", mutated:false, mutationStatus:"none", goalCoverage:"incomplete", reason},
      "这次" + reason + "，请确认窗口可用。");
    renderChatPane([msg]);
    expect(screen.queryByTestId("receipt-reason")).toBeNull();
    expect(screen.getByTestId("receipt-status-badge").textContent).toBe("暂时无法继续");
  });

  it("does not merge an earlier failure into this turn's verified write", () => {
    renderChatPane([turn({status:"partial", codeWriteVerified:true, hostVerification:{priorTurnFailureCount:1}})]);
    const summary = screen.getByTestId("execution-summary");
    expect(summary.querySelector("summary")?.textContent).toBe("写入已核验前序问题待处理");
    expect(summary.closest("[data-receipt-status]")?.getAttribute("data-receipt-status")).toBe("partial");
  });

  const conflictMessage = (diag: NonNullable<OperationReceipt["conflictDiagnostics"]>): ChatMessage => ({
    id: "conflict", session_id: "sess_1", role: "assistant", content: "已提交两项修改。",
    created_at: "2026-12-23T00:00:00Z", pick_ids: [], tool_events: [],
    meta: { operationReceipt: {
      operationId: "op_1", turnId: "run_1", projectId: "proj_1", sessionId: "sess_1",
      status: "committed", mutated: true, undoable: true, undoKind: "runtime", undoToken: "run_1",
      recoveries: ["a","b"].map(operationId => ({ kind: "undo", operationId, undoable: true })),
      conflictDiagnostics: { operationId: "a", target: "src/game.js", ...diag },
    } },
  });

  it("requires a preview before applying and keeps independent changes undoable", () => {
    const act = vi.fn(), undo = vi.fn();
    renderChatPane([conflictMessage({partialRecoveryEligible:true, recoveryPlanId:"stale"})],
      { onRecoverConflict:act, onUndoLatestIntent:undo });
    expect(screen.queryByTestId("conflict-btn-apply")).toBeNull();
    expect(screen.queryByTestId("receipt-btn-undo")).toBeNull();
    expect(screen.queryByTestId("receipt-btn-undo-op-a")).toBeNull();
    fireEvent.click(screen.getByTestId("receipt-btn-undo-op-b"));
    expect(undo.mock.calls[0][1]).toEqual({ scope:"operation", operationId:"b" });
    fireEvent.click(screen.getByTestId("conflict-btn-preview"));
    expect(act.mock.calls[0][1]).toBe("preview");
  });

  it("shows the actual diff before explicit confirmation in a system receipt", () => {
    const act = vi.fn();
    const msg = conflictMessage({ partialRecoveryEligible:true, userDecision:"preview_requested",
      recoveryPlanId:"plan", proposedDiffPreview:"-760\n+660", preservedManualEdits:[{lineStart:1,lineEnd:1,preview:["// 手改"]}] });
    renderChatPane([{...msg,role:"system"}], {onRecoverConflict:act});
    expect(screen.getByTestId("conflict-diff").textContent).toContain("+660");
    expect(screen.getByText("// 手改")).toBeTruthy();
    expect(act).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("conflict-btn-apply"));
    expect(act.mock.calls[0][1]).toBe("apply");
  });

  it("protects overlapping edits and lets the user keep the manual version", () => {
    const act = vi.fn();
    renderChatPane([conflictMessage({ overlapDetected:true, cannotRecoverReason:"overlapping_manual_edit" })],
      {onRecoverConflict:act});
    expect(screen.getByText(/人工修改与原改动重叠/)).toBeTruthy();
    expect(screen.queryByTestId("conflict-btn-preview")).toBeNull();
    expect(screen.queryByTestId("conflict-btn-apply")).toBeNull();
    fireEvent.click(screen.getByTestId("conflict-btn-keep"));
    expect(act.mock.calls[0][1]).toBe("keep");
  });

  it.each(["keep_current", "applied"] as const)("dismisses a resolved conflict (%s)", (userDecision) => {
    renderChatPane([conflictMessage({userDecision, partialRecoveryEligible:true})], {onRecoverConflict:vi.fn()});
    expect(screen.queryByTestId("conflict-recovery-card")).toBeNull();
    expect(screen.queryByTestId("conflict-btn-apply")).toBeNull();
  });

  it.each(["same", "other-project", "other-session", "other-turn", "other-operation"])(
    "displays undone compensation only on the exact source receipt (%s)", scope => {
      const original = conflictMessage({userDecision: "applied"});
      const linked: OperationReceipt = {
        operationId: "recovery-op", turnId: "recovery-turn",
        projectId: scope === "other-project" ? "p2" : "proj_1",
        sessionId: scope === "other-session" ? "s2" : "sess_1",
        status: "undone", undoable: false, mutated: false, mutationStatus: "undone",
        recoverySource: {operationId: scope === "other-operation" ? "b2" : "a",
          turnId: scope === "other-turn" ? "t2" : "run_1", target: "src/game.js"},
      };
      const compensation: ChatMessage = {
        ...original, id: "compensation", role: "system", session_id: linked.sessionId,
        content: "已局部恢复，可撤回本次恢复。", meta: {operationReceipt:linked},
      };
      renderChatPane([original, compensation], {onUndoLatestIntent:vi.fn()});
      expect(screen.queryByText(/可撤回本次恢复/)).toBeNull();
      if (scope === "same") {
        expect(screen.getByText(/局部恢复已撤回/)).toBeTruthy();
        expect(screen.queryByText(/已局部恢复/)).toBeNull();
      } else {
        expect(screen.queryByText(/局部恢复已撤回/)).toBeNull();
        expect(screen.getAllByText(/已局部恢复/).length).toBeGreaterThan(0);
      }
    },
  );

  it.each(["chat", "island"] as const)("warns without offering whole-turn undo in the %s banner", variant => {
    const msg = conflictMessage({ partialRecoveryEligible: true });
    render(<IntentResolutionBanner variant={variant} resolution={{operationReceipt: msg.meta!.operationReceipt}}
      onUndo={vi.fn()} />);
    expect(screen.getByText("撤回遇到冲突")).toBeTruthy();
    expect(screen.queryByText("已提交")).toBeNull();
    expect(screen.queryByRole("button", {name: /撤回/})).toBeNull();
  });

  it("renders model reply and system receipt card separately", () => {
    const onUndo = vi.fn();
    const receipt: OperationReceipt = {
      operationId: "op_1",
      turnId: "run_1",
      projectId: "proj_1",
      sessionId: "sess_1",
      status: "committed",
      mutated: true,
      undoKind: "runtime",
      undoToken: "run_1",
      hostSummary: "已回读核对项目文件 welcome.txt。",
      mutationStatus: "verified",
      goalCoverage: "satisfied",
    };
    const msg: ChatMessage = {
      id: "m_split",
      session_id: "sess_1",
      role: "assistant",
      content: "已把欢迎语保存到 welcome.txt。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        operationReceipt: receipt,
        workflow: {
          runId: "run_1",
          status: "completed",
          hostSummary: "已回读核对项目文件 welcome.txt。",
          hostReceipt: {
            summary: "已回读核对项目文件 welcome.txt。",
            items: [{ tool: "project.create", callId: "c1", summary: "创建 welcome.txt" }],
          },
          mutationStatus: "verified",
          goalCoverage: "satisfied",
        },
      },
    };

    renderChatPane([msg], { onUndoLatestIntent: onUndo });

    expect(screen.getByTestId("assistant-model-reply").textContent).toContain("已把欢迎语保存到 welcome.txt。");
    expect(screen.getByTestId("message-receipt-card")).toBeTruthy();
    expect(screen.getByTestId("receipt-host-summary").textContent).toContain("已回读核对项目文件 welcome.txt。");
    expect(screen.getByTestId("receipt-mutation-badge").textContent).toBe("已核验");
    expect(screen.getByTestId("receipt-coverage-badge").textContent).toBe("目标已满足");

    fireEvent.click(screen.getByTestId("receipt-btn-undo"));
    expect(onUndo).toHaveBeenCalledTimes(1);
    expect(onUndo).toHaveBeenCalledWith(receipt);
  });

  it("omits empty model reply block when content is empty and shows only real receipt card", () => {
    const receipt: OperationReceipt = {
      operationId: "op_2",
      turnId: "run_2",
      projectId: "proj_1",
      sessionId: "sess_1",
      status: "committed",
      mutated: true,
      undoKind: "runtime",
      undoToken: "run_2",
      hostSummary: "已回读核对项目文件 a.txt。",
    };
    const msg: ChatMessage = {
      id: "m_no_text",
      session_id: "sess_1",
      role: "assistant",
      content: "",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        operationReceipt: receipt,
        workflow: { status: "completed", hostSummary: "已回读核对项目文件 a.txt。" },
      },
    };

    renderChatPane([msg], { onUndoLatestIntent: vi.fn() });

    expect(screen.queryByTestId("assistant-model-reply")).toBeNull();
    expect(screen.getByTestId("message-receipt-card")).toBeTruthy();
    expect(screen.getByTestId("receipt-host-summary").textContent).toContain("a.txt");
    expect(screen.getByTestId("receipt-btn-undo")).toBeTruthy();
  });

  it("shows undo for waiting_user with mutation and hides undo when unmutated", () => {
    const mutatedWaiting: ChatMessage = {
      id: "m_wait_mut",
      session_id: "sess_1",
      role: "assistant",
      content: "已写入 a.txt，第二份文件要什么颜色？",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        operationReceipt: {
          operationId: "op_w1",
          turnId: "run_w1",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "awaiting_confirmation",
          mutated: true,
          undoKind: "runtime",
          undoToken: "run_w1",
          hostSummary: "已回读核对项目文件 a.txt。",
          mutationStatus: "partial",
        },
        workflow: { status: "waiting_user" },
      },
    };

    const unmutatedWaiting: ChatMessage = {
      id: "m_wait_nomut",
      session_id: "sess_1",
      role: "assistant",
      content: "你想保存成什么文件名？",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:01Z",
      meta: {
        operationReceipt: {
          operationId: "op_w2",
          turnId: "run_w2",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "awaiting_confirmation",
          mutated: false,
          undoKind: "none",
          undoToken: null,
        },
        workflow: { status: "waiting_user" },
      },
    };

    renderChatPane([mutatedWaiting, unmutatedWaiting], { onUndoLatestIntent: vi.fn() });

    const undoButtons = screen.getAllByTestId("receipt-btn-undo");
    expect(undoButtons).toHaveLength(1);
  });

  it("wires approval buttons only for concrete active pending approval records", () => {
    const onConfirm = vi.fn();
    const pendingMsg: ChatMessage = {
      id: "m_approval",
      session_id: "sess_1",
      role: "assistant",
      content: "准备删除临时文件，请确认。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        operationReceipt: {
          operationId: "op_ap",
          turnId: "run_ap",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "awaiting_approval",
          mutated: false,
          undoKind: "none",
          pendingOperationId: "pend_ap_1",
          pendingApproval: { id: "pend_ap_1", state: "pending" },
        },
        workflow: { status: "awaiting_approval" },
      },
    };
    const settledMsg: ChatMessage = {
      id: "m_settled",
      session_id: "sess_1",
      role: "assistant",
      content: "已完成。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:02Z",
      meta: {
        operationReceipt: {
          operationId: "op_done",
          turnId: "run_done",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "committed",
          mutated: false,
          undoKind: "none",
          pendingOperationId: "pend_old",
          pendingApproval: { id: "pend_old", state: "pending" },
        },
        workflow: { status: "completed" },
      },
    };

    renderChatPane([pendingMsg, settledMsg], { onConfirmPendingIntent: onConfirm });

    expect(screen.getAllByTestId("receipt-btn-approve")).toHaveLength(1);
    fireEvent.click(screen.getByTestId("receipt-btn-approve"));
    expect(onConfirm).toHaveBeenCalledWith("pend_ap_1", "confirm", []);
    fireEvent.click(screen.getByTestId("receipt-btn-reject"));
    expect(onConfirm).toHaveBeenCalledWith("pend_ap_1", "cancel", []);
  });

  it("shows a compact change summary and hides the internal unlisted-goals field", () => {
    const msg: ChatMessage = {
      id: "m_unlisted",
      session_id: "sess_1",
      role: "assistant",
      content: "已创建 a.txt。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        operationReceipt: {
          operationId: "op_ul",
          turnId: "run_ul",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "completed",
          mutated: true,
          undoKind: "runtime",
          undoToken: "run_ul",
          goalCoverage: "unlisted",
          allGoalsVerified: false,
          verifiedCount: 1,
          verifiedTargets: ["a.txt"],
        },
        workflow: {
          status: "completed",
          goalCoverage: "unlisted",
          allGoalsVerified: false,
          mutated: true,
          verifiedCount: 1,
          verifiedTargets: ["a.txt"],
        },
      },
    };

    renderChatPane([msg], { onUndoLatestIntent: vi.fn() });

    expect(screen.getByTestId("receipt-status-badge").textContent).toBe("已完成修改");
    expect(screen.queryByTestId("receipt-coverage-badge")).toBeNull();
    expect(screen.getByTestId("receipt-host-summary").textContent).toContain("已核验 1 项修改：a.txt");
  });

  it("keeps the completed change visible when a later step is blocked", () => {
    const msg: ChatMessage = {
      id: "m_partial_preserved",
      session_id: "sess_1",
      role: "assistant",
      content: "第一步修改已写入，后续试玩未启动。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        operationReceipt: {
          operationId: "op_partial_preserved",
          turnId: "run_partial_preserved",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "blocked",
          mutated: true,
          mutationStatus: "partial",
          undoKind: "runtime",
          undoToken: "run_partial_preserved",
          hostSummary: "已写入第一步修改。",
          reason: "试玩环境未就绪",
        },
        workflow: { status: "blocked", mutated: true },
      },
    };

    renderChatPane([msg], { onUndoLatestIntent: vi.fn() });

    expect(screen.getByTestId("receipt-status-badge").textContent).toBe("已保留修改");
    expect(screen.getByTestId("receipt-host-summary").textContent).toContain("第一步修改");
    expect(screen.getByTestId("receipt-reason").textContent).toContain("试玩环境未就绪");
  });

  it("P1-04: renders role=system message as system notification card instead of assistant bubble", () => {
    const onUndo = vi.fn();
    const sysMsg: ChatMessage = {
      id: "sys_1",
      session_id: "sess_1",
      role: "system",
      content: "",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        systemError: "offline-test",
        operationReceipt: {
          operationId: "op_sys",
          turnId: "run_sys",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "failed",
          mutated: false,
          undoKind: "none",
          reason: "offline-test",
        },
        workflow: { status: "failed", error: "offline-test" },
      },
    };

    renderChatPane([sysMsg], { onUndoLatestIntent: onUndo });

    expect(screen.getByTestId("system-message-card")).toBeTruthy();
    expect(screen.getByTestId("system-message-detail").textContent).toContain("offline-test");
    expect(screen.queryByTestId("assistant-model-reply")).toBeNull();
    expect(screen.queryByTestId("receipt-btn-undo")).toBeNull();
  });

  it("P1-05: renders undone receipt consistently without undo button or verified badge", () => {
    const undoneMsg: ChatMessage = {
      id: "m_undone",
      session_id: "sess_1",
      role: "assistant",
      content: "已写入 a.txt。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        operationReceipt: {
          operationId: "op_u",
          turnId: "run_u",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "undone",
          mutated: false,
          mutationStatus: "undone",
          goalCoverage: "undone",
          allGoalsVerified: false,
          undoable: false,
          undoKind: "none",
          undoToken: null,
          hostSummary: "已核对撤回本轮改动。",
        },
        workflow: {
          status: "undone",
          mutationStatus: "undone",
          goalCoverage: "undone",
          allGoalsVerified: false,
          undoable: false,
        },
      },
    };

    renderChatPane([undoneMsg], { onUndoLatestIntent: vi.fn() });

    expect(screen.getByTestId("receipt-status-badge").textContent).toBe("已撤回");
    expect(screen.getByTestId("receipt-mutation-badge").textContent).toBe("已撤销");
    expect(screen.getByTestId("receipt-coverage-badge").textContent).toBe("目标已撤回");
    expect(screen.getByTestId("receipt-host-summary").textContent).toContain("已核对撤回本轮改动。");
    expect(screen.queryByTestId("receipt-btn-undo")).toBeNull();
  });

  it("Batch1: renders saved_unbound deliverable recovery buttons without altering model reply and forwards exact draftId/versionId", () => {
    const onOpenSavedDraft = vi.fn();
    const onRetryDeliverableDisplay = vi.fn();
    const savedDeliv: TurnDeliverable = {
      type: "model_3d",
      name: "红色尖顶屋",
      status: "saved_unbound",
      draftId: "draft_saved_001",
      draftVersionId: "ver_001",
      draftSaved: true,
      previewBound: false,
      canvasVisible: null,
      placedInStudio: false,
      bindError: "画布通道断开",
      recoveryAvailable: true,
      targetPanel: "modeling_editor",
      partCount: 6,
    };
    const msg: ChatMessage = {
      id: "m_saved_unbound",
      session_id: "sess_1",
      role: "assistant",
      content: "我已经把红色尖顶屋建好并保存到本地草稿。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        deliverable: savedDeliv,
        operationReceipt: {
          operationId: "op_su1",
          turnId: "run_su1",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "partial",
          mutated: true,
          undoable: false,
          undoKind: "none",
          undoToken: null,
          draftSaved: true,
          draftId: "draft_saved_001",
          draftVersionId: "ver_001",
          previewBound: false,
          canvasVisible: null,
          placedInStudio: false,
          bindError: "画布通道断开",
          recoveryAvailable: true,
          hostSummary: "草稿已保存，画布连接失败：画布通道断开",
        },
        workflow: { status: "partial", hostSummary: "草稿已保存，画布连接失败：画布通道断开" },
      },
    };

    renderChatPane([msg], {
      onUndoLatestIntent: vi.fn(),
      onOpenSavedDraft,
      onRetryDeliverableDisplay,
    });

    expect(screen.getByTestId("assistant-model-reply").textContent).toBe("我已经把红色尖顶屋建好并保存到本地草稿。");
    expect(screen.getByTestId("deliverable-saved-unbound-badge").textContent).toBe("草稿已保存，画布连接失败");
    expect(screen.queryByTestId("receipt-btn-undo")).toBeNull();

    fireEvent.click(screen.getByTestId("receipt-btn-open-draft"));
    expect(onOpenSavedDraft).toHaveBeenCalledTimes(1);
    expect(onOpenSavedDraft).toHaveBeenCalledWith(expect.objectContaining({
      draftId: "draft_saved_001",
      draftVersionId: "ver_001",
    }));

    fireEvent.click(screen.getByTestId("receipt-btn-retry-display"));
    expect(onRetryDeliverableDisplay).toHaveBeenCalledTimes(1);
    expect(onRetryDeliverableDisplay).toHaveBeenCalledWith(expect.objectContaining({
      draftId: "draft_saved_001",
      draftVersionId: "ver_001",
    }));
  });

  it("Batch1: renders saved_unbound recovery actions inside receipt card when deliverable is only on receipt", () => {
    const onOpenSavedDraft = vi.fn();
    const onRetryDeliverableDisplay = vi.fn();
    const msg: ChatMessage = {
      id: "m_receipt_only_unbound",
      session_id: "sess_1",
      role: "assistant",
      content: "模型正文保留。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-23T00:00:00Z",
      meta: {
        operationReceipt: {
          operationId: "op_su2",
          turnId: "run_su2",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "partial",
          mutated: true,
          undoable: false,
          undoKind: "none",
          undoToken: null,
          draftSaved: true,
          draftId: "draft_receipt_002",
          draftVersionId: "ver_002",
          previewBound: false,
          bindError: "socket closed",
          recoveryAvailable: true,
        },
        workflow: { status: "partial" },
      },
    };

    renderChatPane([msg], {
      onUndoLatestIntent: vi.fn(),
      onOpenSavedDraft,
      onRetryDeliverableDisplay,
    });

    expect(screen.getByTestId("assistant-model-reply").textContent).toBe("模型正文保留。");
    expect(screen.getByTestId("receipt-saved-unbound-badge").textContent).toBe("草稿已保存，画布连接失败");
    expect(screen.queryByTestId("receipt-btn-undo")).toBeNull();

    fireEvent.click(screen.getByTestId("receipt-btn-open-draft"));
    expect(onOpenSavedDraft).toHaveBeenCalledWith(expect.objectContaining({
      draftId: "draft_receipt_002",
      draftVersionId: "ver_002",
    }));
    fireEvent.click(screen.getByTestId("receipt-btn-retry-display"));
    expect(onRetryDeliverableDisplay).toHaveBeenCalledWith(expect.objectContaining({
      draftId: "draft_receipt_002",
      draftVersionId: "ver_002",
    }));
  });

  it("B3: renders before/after comparison only when comparable=true and shows accept/continue/undo actions", () => {
    const onUndo = vi.fn();
    const comparableMsg: ChatMessage = {
      id: "m_cmp_ok",
      session_id: "sess_1",
      role: "assistant",
      content: "已调整灯光。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-25T00:00:00Z",
      meta: {
        operationReceipt: {
          operationId: "op_cmp_1",
          turnId: "run_cmp_1",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "committed",
          mutated: true,
          undoKind: "runtime",
          undoToken: "run_cmp_1",
          beforeImageUrl: "/files/before.png",
          afterImageUrl: "/files/after.png",
          visualComparison: { comparable: true, beforeFrameId: 10, afterFrameId: 12 },
        },
        workflow: { status: "completed", goalCoverage: "satisfied" },
      },
    };
    const blockedMsg: ChatMessage = {
      id: "m_cmp_bad",
      session_id: "sess_1",
      role: "assistant",
      content: "视角已移动。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-25T00:00:01Z",
      meta: {
        operationReceipt: {
          operationId: "op_cmp_2",
          turnId: "run_cmp_2",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "committed",
          mutated: true,
          undoKind: "runtime",
          undoToken: "run_cmp_2",
          beforeImageUrl: "/files/before2.png",
          afterImageUrl: "/files/after2.png",
          visualComparison: { comparable: false, reason: "机位已变更" },
        },
        workflow: { status: "completed", goalCoverage: "satisfied" },
      },
    };

    renderChatPane([comparableMsg, blockedMsg], { onUndoLatestIntent: onUndo });

    expect(screen.getAllByTestId("receipt-visual-compare")).toHaveLength(1);
    expect(screen.getByTestId("receipt-visual-compare-blocked").textContent).toContain("机位已变更");
    fireEvent.click(screen.getByTestId("receipt-compare-undo"));
    expect(onUndo).toHaveBeenCalledWith(
      comparableMsg.meta!.operationReceipt,
      { scope: "operation", operationId: "op_cmp_1" }
    );
  });

  it("B3-01: consumes delivery.py visualComparison nested fields and blocks mismatched operationId", () => {
    const nestedMsg: ChatMessage = {
      id: "m_cmp_nested",
      session_id: "sess_1",
      role: "assistant",
      content: "真实后端对比回执。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-25T00:00:02Z",
      meta: {
        operationReceipt: {
          operationId: "op_real_1",
          turnId: "run_real_1",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "committed",
          mutated: true,
          undoKind: "runtime",
          undoToken: "run_real_1",
          visualComparison: {
            comparable: true,
            validAsVisualProof: true,
            comparabilityReason: "",
            comparabilityReasons: [],
            beforeEvidenceId: "ev_1",
            afterEvidenceId: "ev_2",
            beforeImageUrl: "/api/evidence/ev_1/image",
            afterImageUrl: "/api/evidence/ev_2/image",
            operationId: "op_real_1",
            diffScore: 0.18,
          },
        },
        workflow: { status: "completed", goalCoverage: "satisfied" },
      },
    };
    const mismatchMsg: ChatMessage = {
      id: "m_cmp_mismatch",
      session_id: "sess_1",
      role: "assistant",
      content: "旧轮次证据。",
      tool_events: [],
      pick_ids: [],
      created_at: "2026-12-25T00:00:03Z",
      meta: {
        operationReceipt: {
          operationId: "op_real_2",
          turnId: "run_real_2",
          projectId: "proj_1",
          sessionId: "sess_1",
          status: "committed",
          mutated: true,
          undoKind: "runtime",
          undoToken: "run_real_2",
          visualComparison: {
            comparable: true,
            beforeImageUrl: "/api/evidence/ev_old_1/image",
            afterImageUrl: "/api/evidence/ev_old_2/image",
            operationId: "op_other_99",
          },
        },
        workflow: { status: "completed", goalCoverage: "satisfied" },
      },
    };

    renderChatPane([nestedMsg, mismatchMsg]);

    const compareCards = screen.getAllByTestId("receipt-visual-compare");
    expect(compareCards).toHaveLength(1);
    const imgs = compareCards[0].querySelectorAll("img");
    expect(imgs[0].getAttribute("src")).toBe("/api/evidence/ev_1/image");
    expect(imgs[1].getAttribute("src")).toBe("/api/evidence/ev_2/image");
    expect(screen.getByTestId("receipt-visual-compare-blocked").textContent).toContain("操作编号不一致");
  });
});
