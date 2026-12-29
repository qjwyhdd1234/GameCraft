import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { ChatPane } from "../ChatPane";
import { createInitialModelTurnLiveState, reduceModelRuntimeEvent } from "../../runtimeChat";
import type { ChatMessage, LiveToolItem, OperationReceipt, TurnDeliverable } from "../../types";

function makeReceipt(overrides: Partial<OperationReceipt>): OperationReceipt {
  return {
    operationId: "op_test",
    turnId: "turn_test",
    projectId: "proj_redesign",
    sessionId: "sess_redesign",
    status: "completed",
    mutated: false,
    ...overrides,
  };
}

function makeMsg(overrides: Partial<ChatMessage> & Pick<ChatMessage, "id" | "role" | "content">): ChatMessage {
  return {
    session_id: "sess_redesign",
    created_at: "2026-12-29T10:00:00Z",
    tool_events: [],
    pick_ids: [],
    ...overrides,
  };
}

function renderChatPane(
  messages: ChatMessage[],
  extra?: Partial<React.ComponentProps<typeof ChatPane>>
) {
  return render(
    <ChatPane
      projectId="proj_redesign"
      widthPercent={55}
      activeSession={{
        id: "sess_redesign",
        project_id: "proj_redesign",
        title: "Output Redesign",
        provider: "openai_compat",
        created_at: "2026-12-29T00:00:00Z",
        updated_at: "2026-12-29T00:00:00Z",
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
      onToast={vi.fn()}
      {...extra}
    />
  );
}

describe("ChatPane 3-layer agent output redesign", () => {
  afterEach(() => {
    cleanup();
  });

  it("renders markdown inside live modelCommentary without raw asterisks or backticks", () => {
    const onOpenFilePath = vi.fn();
    let state = createInitialModelTurnLiveState();
    state = reduceModelRuntimeEvent(state, {
      type: "assistant_commentary",
      source: "model",
      step: 1,
      text: "先检查 **玩家移动逻辑**，再调整 `src/game.js`。",
    });
    const liveTools: LiveToolItem[] = [
      { id: "t1", tool: "read_file", detail: "src/game.js", status: "ok" },
    ];

    renderChatPane([], {
      sending: true,
      streamRequestId: "req_md",
      modelRuntimeState: state,
      liveTools,
      onOpenFilePath,
    });

    const updates = screen.getByTestId("model-updates");
    expect(updates.textContent).not.toContain("**");
    expect(updates.textContent).not.toContain("`");
    const strong = updates.querySelector("strong");
    expect(strong?.textContent).toBe("玩家移动逻辑");
    const chip = updates.querySelector(".md-file-chip");
    expect(chip).toBeTruthy();
    if (chip) {
      fireEvent.click(chip);
      expect(onOpenFilePath).toHaveBeenCalledWith("src/game.js");
    }
  });

  it("deduplicates trailing modelCommentary when it matches streamed liveText", () => {
    let state = createInitialModelTurnLiveState();
    state = reduceModelRuntimeEvent(state, {
      type: "assistant_commentary",
      source: "model",
      step: 1,
      text: "先扫描目录结构。",
    });
    state = reduceModelRuntimeEvent(state, {
      type: "assistant_commentary",
      source: "model",
      step: 2,
      text: "已完成跳跃参数调整。",
    });

    renderChatPane([], {
      sending: true,
      streamRequestId: "req_dedup",
      modelRuntimeState: state,
      liveText: "已完成跳跃参数调整。",
    });

    const streamed = screen.getByTestId("model-streamed-text");
    expect(streamed.textContent).toContain("已完成跳跃参数调整。");
    const updates = screen.getByTestId("model-updates");
    expect(updates.textContent).toContain("先扫描目录结构。");
    expect(updates.textContent).not.toContain("已完成跳跃参数调整。");
  });

  it("uses unified AgentTurnHistory collapse and omits the redundant bottom feedback bar", () => {
    const receipt = makeReceipt({
      status: "completed",
      mutationStatus: "verified",
      goalCoverage: "complete",
      mutated: true,
      undoable: true,
      operationId: "op_1",
      hostSummary: "已更新 src/player.js 并完成验证。",
    });
    const msg = makeMsg({
      id: "a_1",
      role: "assistant",
      content: "已经提高跳跃高度并保留手感曲线。",
      tool_events: [
        { tool: "read_file", ok: true, detail: "src/player.js", duration_sec: 0.4 },
        { tool: "edit_file", ok: true, detail: "src/player.js", duration_sec: 0.8, checkpoint_id: "cp_1" },
      ],
      meta: {
        modelCommentary: [{ step: 1, text: "读取后定位到跳跃速度常量。", afterTools: 1 }],
        operationReceipt: receipt,
        metrics: { durationSec: 2.1, totalTokens: 640 },
      },
    });

    const { container } = renderChatPane([msg], {
      onUndoLatestIntent: vi.fn(),
      onUndoCheckpoint: vi.fn(),
    });

    expect(container.querySelector(".msg-decision-bar")).toBeNull();
    expect(screen.queryByRole("button", { name: /满意/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /继续微调/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /一键撤回/ })).toBeNull();
    expect(screen.getByTestId("assistant-model-reply").textContent).toContain("已经提高跳跃高度");
    const assistantBlock = container.querySelector(".msg-block.assistant.ag-assistant-msg");
    expect(assistantBlock).toBeTruthy();
    expect(assistantBlock?.textContent).toContain("2");
  });

  it("aggregates linesAdded and linesRemoved across tool events in the files changed card", () => {
    const msg = makeMsg({
      id: "a_diff",
      role: "assistant",
      content: "已重构渲染与输入逻辑。",
      created_at: "2026-12-29T10:05:00Z",
      tool_events: [
        { tool: "edit_file", ok: true, detail: "src/player.js", linesAdded: 14, linesRemoved: 3 },
        { tool: "write_file", ok: true, detail: "src/input.js", linesAdded: 22, linesRemoved: 0 },
        { tool: "read_file", ok: true, detail: "src/config.json", linesAdded: 0, linesRemoved: 0 },
      ],
    });

    renderChatPane([msg], { onOpenDiff: vi.fn() });

    const diffPill = screen.getByTestId("files-diff-stats");
    expect(diffPill.textContent).toContain("+36");
    expect(diffPill.textContent).toContain("-3");
    expect(screen.getByText("2 个文件已更改")).toBeTruthy();
  });

  it("supports diffStats object shape on tool events and omits badge when zero", () => {
    const withDiffStats = makeMsg({
      id: "a_diff2",
      role: "assistant",
      content: "已修改关卡参数。",
      created_at: "2026-12-29T10:06:00Z",
      tool_events: [
        { tool: "edit_file", ok: true, detail: "src/level.js", diffStats: { added: 7, removed: 5 } },
      ],
    });
    const withoutDiffStats = makeMsg({
      id: "a_nodiff",
      role: "assistant",
      content: "已写入占位文件。",
      created_at: "2026-12-29T10:07:00Z",
      tool_events: [
        { tool: "write_file", ok: true, detail: "src/empty.js" },
      ],
    });

    const { unmount } = renderChatPane([withDiffStats]);
    expect(screen.getByTestId("files-diff-stats").textContent).toContain("+7");
    expect(screen.getByTestId("files-diff-stats").textContent).toContain("-5");
    unmount();

    renderChatPane([withoutDiffStats]);
    expect(screen.queryByTestId("files-diff-stats")).toBeNull();
  });

  it("renders dc-deliverable-card with semantic classes, no inline blue box styles, and preserves all badges/actions", () => {
    const onOpenSavedDraft = vi.fn();
    const onRetryDeliverableDisplay = vi.fn();
    const deliverable: TurnDeliverable = {
      type: "model_3d",
      name: "月光剑",
      status: "saved_unbound",
      draftId: "draft_sword_1",
      draftSaved: true,
      previewBound: false,
      bindError: "画布尚未初始化",
      previewImageUrl: "https://example.com/sword.png",
      meshCount: 3,
      triCount: 1240,
      partCount: 4,
    };
    const msg = makeMsg({
      id: "a_deliv",
      role: "assistant",
      content: "剑体草稿已保存。",
      created_at: "2026-12-29T10:10:00Z",
      meta: {
        deliverable,
        workflow: {
          critic: { skipped: true },
        },
      },
    });

    renderChatPane([msg], { onOpenSavedDraft, onRetryDeliverableDisplay });

    const card = screen.getByTestId("deliverable-card");
    expect(card.classList.contains("dc-deliverable-card")).toBe(true);
    expect(card.classList.contains("is-saved-unbound")).toBe(true);
    expect(card.getAttribute("style")).toBeNull();
    expect(card.querySelector(".dc-deliverable-head")).toBeTruthy();
    expect(card.querySelector(".dc-deliverable-thumb")).toBeTruthy();
    expect(card.querySelector(".dc-deliverable-body")).toBeTruthy();
    expect(card.querySelector(".dc-deliverable-title-row")).toBeTruthy();
    expect(card.querySelector(".dc-deliverable-stats")?.textContent).toContain("3 网格");
    expect(card.querySelector(".dc-deliverable-actions")).toBeTruthy();

    expect(screen.getByTestId("deliverable-saved-unbound-badge")).toBeTruthy();
    expect(screen.getByTestId("critic-skipped-badge")).toBeTruthy();

    fireEvent.click(screen.getByTestId("receipt-btn-open-draft"));
    expect(onOpenSavedDraft).toHaveBeenCalledWith(deliverable);
    fireEvent.click(screen.getByTestId("receipt-btn-retry-display"));
    expect(onRetryDeliverableDisplay).toHaveBeenCalledWith(deliverable);
  });

  it("keeps plain Q&A replies minimal without outcome dock or receipt cards", () => {
    const msg = makeMsg({
      id: "a_plain",
      role: "assistant",
      content: "可以用 **Coyote Time** 改善平台跳跃手感。",
      created_at: "2026-12-29T10:12:00Z",
      meta: {
        operationReceipt: makeReceipt({
          status: "answered",
          readOnly: true,
        }),
      },
    });

    renderChatPane([msg]);

    expect(screen.getByTestId("assistant-model-reply").textContent).toContain("Coyote Time");
    expect(screen.queryByTestId("outcome-dock")).toBeNull();
    expect(screen.queryByTestId("message-receipt-card")).toBeNull();
    expect(screen.queryByTestId("execution-summary")).toBeNull();
    expect(screen.queryByTestId("deliverable-card")).toBeNull();
  });

  it("groups receipt card and files changed card inside outcome-dock with all critical testids intact", () => {
    const onUndoLatestIntent = vi.fn();
    const receipt = makeReceipt({
      status: "committed",
      mutationStatus: "verified",
      goalCoverage: "complete",
      mutated: true,
      undoable: true,
      undoToken: "tok_dock_1",
      operationId: "op_dock",
      hostSummary: "已核验 1 项写入。",
      hostReceipt: {
        summary: "已核验 1 项写入。",
        items: [{ callId: "c1", summary: "写入 src/enemy.js" }],
      },
    });
    const msg = makeMsg({
      id: "a_dock",
      role: "assistant",
      content: "已完成敌人 AI 巡逻状态机。",
      created_at: "2026-12-29T10:15:00Z",
      tool_events: [
        { tool: "edit_file", ok: true, detail: "src/enemy.js", linesAdded: 18, linesRemoved: 4 },
      ],
      meta: { operationReceipt: receipt },
    });

    renderChatPane([msg], { onUndoLatestIntent, onOpenDiff: vi.fn() });

    const dock = screen.getByTestId("outcome-dock");
    expect(within(dock).getByTestId("execution-summary")).toBeTruthy();
    expect(within(dock).getByTestId("receipt-status-badge")).toBeTruthy();
    expect(within(dock).getByTestId("message-receipt-card")).toBeTruthy();
    expect(within(dock).getByTestId("receipt-host-summary").textContent).toContain("已核验 1 项写入。");
    expect(within(dock).getByTestId("receipt-mutation-badge")).toBeTruthy();
    expect(within(dock).getByTestId("receipt-coverage-badge")).toBeTruthy();
    expect(within(dock).getByTestId("files-diff-stats").textContent).toContain("+18");
    expect(dock.querySelector(".dc-files-changed-card")).toBeTruthy();

    fireEvent.click(within(dock).getByTestId("receipt-btn-undo"));
    expect(onUndoLatestIntent).toHaveBeenCalledWith(receipt);
  });

  it("integrates quiet checkpoint undo button into footer when canUndoReceipt is false", async () => {
    const onUndoCheckpoint = vi.fn().mockResolvedValue(undefined);
    const msg = makeMsg({
      id: "a_cp",
      role: "assistant",
      content: "已完成调整。",
      created_at: "2026-12-29T10:20:00Z",
      tool_events: [
        { tool: "edit_file", ok: true, detail: "src/hud.js", checkpoint_id: "cp_hud_99" },
      ],
      meta: {
        workflow: {
          status: "completed",
          mutationStatus: "verified",
        },
      },
    });

    const { container } = renderChatPane([msg], { onUndoCheckpoint });

    expect(container.querySelector(".msg-decision-bar")).toBeNull();
    const footerBtn = screen.getByTestId("footer-btn-undo-checkpoint");
    expect(footerBtn.closest(".ag-msg-footer-actions")).toBeTruthy();
    await act(async () => {
      fireEvent.click(footerBtn);
    });
    expect(onUndoCheckpoint).toHaveBeenCalledWith("cp_hud_99");
  });

  it("renders system messages with unified AgentTurnHistory and preserves system receipt testids", () => {
    const msg = makeMsg({
      id: "sys_1",
      role: "system",
      content: "自动检查完成。",
      created_at: "2026-12-29T10:25:00Z",
      tool_events: [
        { tool: "read_file", ok: true, detail: "project.godot", duration_sec: 0.2 },
      ],
      meta: {
        operationReceipt: makeReceipt({
          status: "completed",
          mutationStatus: "none",
          hostSummary: "宿主检查通过。",
        }),
      },
    });

    renderChatPane([msg]);

    expect(screen.getByTestId("system-message-card")).toBeTruthy();
    expect(screen.getByTestId("system-execution-summary")).toBeTruthy();
    expect(screen.getByTestId("system-status-badge")).toBeTruthy();
  });
});
