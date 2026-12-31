import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ChatPane } from "../ChatPane";
import { ChatQuestionCard } from "../ChatQuestionCard";
import { pickNextCreativeIdea } from "../creativeIdeas";
import { chatResult } from "../../runtimeChat";
import type { ChatMessage, QuestionCard, Session } from "../../types";

function makeSession(overrides?: Partial<Session>): Session {
  return {
    id: "sess_qc_1",
    project_id: "proj_qc_1",
    title: "Creative Session",
    provider: "openai",
    created_at: "2026-12-29T00:00:00Z",
    updated_at: "2026-12-29T00:00:00Z",
    ...overrides,
  };
}

function makeSingleCard(overrides?: Partial<QuestionCard>): QuestionCard {
  return {
    id: "qcard_1",
    step: 1,
    of: 3,
    recap: "已确认做一个快节奏肉鸽小游戏",
    question: "先选哪一种核心视角？",
    details: "不同视角会影响操作手感与关卡制作复杂度。",
    multiSelect: false,
    options: [
      { id: "opt_top", label: "俯视角像素", description: "战斗清晰，适合弹幕与割草", recommended: true },
      { id: "opt_side", label: "横版卷轴", description: "跳跃手感强，关卡节奏紧凑" },
      { id: "opt_iso", label: "等距 2.5D", description: "空间层次丰富，氛围更精致" },
    ],
    ...overrides,
  };
}

function makeMultiCard(overrides?: Partial<QuestionCard>): QuestionCard {
  return {
    id: "qcard_multi_1",
    question: "想加入哪些核心机制？（可多选）",
    multiSelect: true,
    options: [
      { id: "opt_a", label: "随机词条升级", description: "每波三选一构筑流派" },
      { id: "opt_b", label: "宠物随行", description: "自动拾取或辅助攻击" },
      { id: "opt_c", label: "局外天赋树", description: "用金币永久强化" },
    ],
    ...overrides,
  };
}

function renderChatPane(extra?: Partial<React.ComponentProps<typeof ChatPane>>) {
  const onSend = extra?.onSend ?? vi.fn();
  const onToast = extra?.onToast ?? vi.fn();
  const view = render(
    <ChatPane
      projectId="proj_qc_1"
      engineKind="web"
      widthPercent={50}
      activeSession={makeSession()}
      messages={[]}
      modelCatalog={[]}
      provider="openai"
      model="gpt-5.4"
      effort="medium"
      mode="agent"
      speed="auto"
      attachedPicks={[]}
      mentionedFiles={[]}
      sending={false}
      liveText=""
      liveTools={[]}
      onSelectModel={vi.fn()}
      onRefreshCatalog={vi.fn()}
      onManageProviders={vi.fn()}
      onChangeEffort={vi.fn()}
      onChangeMode={vi.fn()}
      onChangeSpeed={vi.fn()}
      onRemovePick={vi.fn()}
      onAddMentionFile={vi.fn()}
      onRemoveMentionFile={vi.fn()}
      onUploadImage={vi.fn()}
      onOpenSnapshot={vi.fn()}
      onQuickAction={vi.fn()}
      onSend={onSend}
      onStop={vi.fn()}
      onToast={onToast}
      {...(extra || {})}
    />
  );
  return { ...view, onSend, onToast };
}

function assistantMsgWithCard(id: string, card: QuestionCard, sessionId = "sess_qc_1"): ChatMessage {
  return {
    id,
    session_id: sessionId,
    role: "assistant",
    content: "我整理了几个方向，你挑一个：",
    created_at: "2026-12-29T00:00:02Z",
    tool_events: [],
    pick_ids: [],
    meta: { questionCard: card },
  };
}

describe("ChatQuestionCard & creative ideas", () => {
  beforeEach(() => {
    if (typeof window.IntersectionObserver === "undefined") {
      class MockIO {
        observe() {}
        unobserve() {}
        disconnect() {}
      }
      (window as any).IntersectionObserver = MockIO;
      (globalThis as any).IntersectionObserver = MockIO;
    }
  });

  afterEach(() => {
    cleanup();
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("1. renders single-select card with recap, step progress dashes, details toggle, and sends on click", async () => {
    const onSend = vi.fn().mockResolvedValue(true);
    const card = makeSingleCard();
    renderChatPane({
      onSend,
      messages: [assistantMsgWithCard("m_q1", card)],
    });

    expect(screen.getByTestId("chat-question-card")).toBeTruthy();
    expect(screen.getByTestId("qcard-step-label").textContent).toBe("第 1 / 3 题");
    expect(screen.getByTestId("qcard-recap").textContent).toBe(card.recap);
    expect(screen.queryByTestId("qcard-details")).toBeNull();

    fireEvent.click(screen.getByTestId("qcard-details-toggle"));
    expect(screen.getByTestId("qcard-details").textContent).toBe(card.details);

    expect(screen.getByTestId("qcard-shortcut-hint")).toBeTruthy();

    fireEvent.click(screen.getByTestId("qcard-option-opt_top"));
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledTimes(1);
      expect(onSend).toHaveBeenCalledWith("俯视角像素");
    });
  });

  it("2. prevents double-clicks while submitting and unlocks cleanly when onSend returns false or rejects", async () => {
    let resolveFirst!: (val: boolean) => void;
    const onSend = vi.fn().mockImplementationOnce(
      () => new Promise<boolean>((resolve) => { resolveFirst = resolve; })
    );
    const onToast = vi.fn();
    renderChatPane({
      onSend,
      onToast,
      messages: [assistantMsgWithCard("m_lock", makeSingleCard())],
    });

    const optTop = screen.getByTestId("qcard-option-opt_top") as HTMLButtonElement;
    const optSide = screen.getByTestId("qcard-option-opt_side") as HTMLButtonElement;

    fireEvent.click(optTop);
    fireEvent.click(optSide);
    expect(onSend).toHaveBeenCalledTimes(1);
    expect(optTop.disabled).toBe(true);
    expect(optSide.disabled).toBe(true);

    // Return false -> unlocks and preserves card
    await act(async () => {
      resolveFirst(false);
    });
    await waitFor(() => {
      expect(optTop.disabled).toBe(false);
      expect(optSide.disabled).toBe(false);
    });
    expect(screen.getByTestId("chat-question-card")).toBeTruthy();

    // Reject -> unlocks and notifies user via toast, card preserved
    onSend.mockRejectedValueOnce(new Error("network down"));
    fireEvent.click(optSide);
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledTimes(2);
      expect(onToast).toHaveBeenCalledWith("发送选项失败，请重试");
      expect(optSide.disabled).toBe(false);
    });
    expect(screen.getByTestId("chat-question-card")).toBeTruthy();
  });

  it("3. supports multi-select toggle, clear, confirm, and merges composer supplement then clears draft", async () => {
    const onSend = vi.fn().mockResolvedValue(true);
    renderChatPane({
      onSend,
      messages: [assistantMsgWithCard("m_multi", makeMultiCard())],
    });

    const confirmBtn = screen.getByTestId("qcard-confirm-btn") as HTMLButtonElement;
    const clearBtn = screen.getByTestId("qcard-clear-btn") as HTMLButtonElement;
    expect(confirmBtn.disabled).toBe(true);
    expect(clearBtn.disabled).toBe(true);
    expect(screen.getByTestId("qcard-selected-count").textContent).toBe("已选 0 项");

    fireEvent.click(screen.getByTestId("qcard-option-opt_a"));
    fireEvent.click(screen.getByTestId("qcard-option-opt_b"));
    expect(screen.getByTestId("qcard-selected-count").textContent).toBe("已选 2 项");
    expect(confirmBtn.disabled).toBe(false);

    // Untoggle one
    fireEvent.click(screen.getByTestId("qcard-option-opt_a"));
    expect(screen.getByTestId("qcard-selected-count").textContent).toBe("已选 1 项");

    // Clear all
    fireEvent.click(clearBtn);
    expect(screen.getByTestId("qcard-selected-count").textContent).toBe("已选 0 项");
    expect(confirmBtn.disabled).toBe(true);

    // Select two + add composer note
    fireEvent.click(screen.getByTestId("qcard-option-opt_a"));
    fireEvent.click(screen.getByTestId("qcard-option-opt_c"));
    const textarea = document.querySelector("textarea.composer-input") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "节奏要轻快" } });
    expect(confirmBtn.textContent).toContain("确认选择并附带补充");

    fireEvent.click(confirmBtn);
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledWith("我选择：随机词条升级、局外天赋树\n补充说明：节奏要轻快");
      expect(textarea.value).toBe("");
    });
  });

  it("4. confirms recommended option on Cmd/Ctrl+Enter only when input is empty and not composing; plain Enter sends free text", async () => {
    const onSend = vi.fn().mockResolvedValue(true);
    renderChatPane({
      onSend,
      messages: [assistantMsgWithCard("m_kbd", makeSingleCard())],
    });

    const textarea = document.querySelector("textarea.composer-input") as HTMLTextAreaElement;

    // IME composing must never trigger shortcut
    fireEvent.keyDown(textarea, { key: "Enter", metaKey: true, isComposing: true });
    expect(onSend).not.toHaveBeenCalled();

    // Empty input + Cmd+Enter confirms recommended option
    fireEvent.keyDown(textarea, { key: "Enter", metaKey: true });
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledTimes(1);
      expect(onSend).toHaveBeenCalledWith("俯视角像素");
    });

    // Empty input + Ctrl+Enter also works
    fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledTimes(2);
      expect(onSend).toHaveBeenCalledWith("俯视角像素");
    });

    // With text typed: Cmd+Enter must NOT pick card option; plain Enter sends free text normally
    fireEvent.change(textarea, { target: { value: "我想要第一人称" } });
    expect(screen.queryByTestId("qcard-shortcut-hint")).toBeNull();
    fireEvent.keyDown(textarea, { key: "Enter", metaKey: true });
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledTimes(3);
      expect(onSend).toHaveBeenLastCalledWith("我想要第一人称");
      expect(onSend).not.toHaveBeenLastCalledWith("俯视角像素");
    });

    fireEvent.change(textarea, { target: { value: "改成横版跳跃" } });
    fireEvent.keyDown(textarea, { key: "Enter" });
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledTimes(4);
      expect(onSend).toHaveBeenLastCalledWith("改成横版跳跃");
    });
  });

  it("5. hides shortcut hint when no option is recommended and displays platform key label", () => {
    const noRecCard = makeSingleCard({
      options: [
        { id: "opt_1", label: "选项一" },
        { id: "opt_2", label: "选项二" },
      ],
    });
    const { rerender } = render(
      <ChatQuestionCard
        card={noRecCard}
        aside={false}
        isMac={true}
        onSelectSingle={vi.fn()}
        onSubmitMulti={vi.fn()}
        onToggleAside={vi.fn()}
      />
    );
    expect(screen.queryByTestId("qcard-shortcut-hint")).toBeNull();

    rerender(
      <ChatQuestionCard
        card={makeSingleCard()}
        aside={false}
        isMac={false}
        onSelectSingle={vi.fn()}
        onSubmitMulti={vi.fn()}
        onToggleAside={vi.fn()}
      />
    );
    expect(screen.getByTestId("qcard-shortcut-hint").textContent).toBe("Ctrl⏎");
  });

  it("6. collapses card into aside pill on Escape while keeping composer draft, and expands back", () => {
    renderChatPane({
      messages: [assistantMsgWithCard("m_esc", makeSingleCard())],
    });
    const textarea = document.querySelector("textarea.composer-input") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "保留这段草稿" } });

    fireEvent.keyDown(textarea, { key: "Escape" });
    expect(screen.queryByTestId("chat-question-card")).toBeNull();
    expect(screen.getByTestId("qcard-aside")).toBeTruthy();
    expect(textarea.value).toBe("保留这段草稿");

    fireEvent.click(screen.getByTestId("qcard-expand-btn"));
    expect(screen.getByTestId("chat-question-card")).toBeTruthy();
    expect(textarea.value).toBe("保留这段草稿");
  });

  it("7. archives answered/inactive cards as read-only history tags and hides active card on session mismatch, no session, or sending=true", () => {
    const card1 = makeSingleCard({ id: "q_old", question: "旧问题？" });
    const card2 = makeSingleCard({ id: "q_latest", question: "新问题？" });
    const messages: ChatMessage[] = [
      assistantMsgWithCard("m1", card1),
      {
        id: "m2",
        session_id: "sess_qc_1",
        role: "user",
        content: "俯视角像素",
        created_at: "2026-12-29T00:00:03Z",
        tool_events: [],
        pick_ids: [],
      },
      assistantMsgWithCard("m3", card2),
    ];

    const { rerender } = renderChatPane({ messages });
    expect(screen.getByTestId("qcard-question").textContent).toBe("新问题？");
    expect(screen.getAllByTestId("qcard-history-tag")).toHaveLength(1);
    expect(screen.getByTestId("qcard-history-tag").textContent).toContain("旧问题？");

    // While sending=true, active card hides and latest card becomes history tag
    rerender(
      <ChatPane
        projectId="proj_qc_1"
        engineKind="web"
        widthPercent={50}
        activeSession={makeSession()}
        messages={messages}
        modelCatalog={[]}
        provider="openai"
        model="gpt-5.4"
        effort="medium"
        mode="agent"
        speed="auto"
        attachedPicks={[]}
        mentionedFiles={[]}
        sending={true}
        liveText=""
        liveTools={[]}
        onSelectModel={vi.fn()}
        onRefreshCatalog={vi.fn()}
        onManageProviders={vi.fn()}
        onChangeEffort={vi.fn()}
        onChangeMode={vi.fn()}
        onChangeSpeed={vi.fn()}
        onRemovePick={vi.fn()}
        onAddMentionFile={vi.fn()}
        onRemoveMentionFile={vi.fn()}
        onUploadImage={vi.fn()}
        onOpenSnapshot={vi.fn()}
        onQuickAction={vi.fn()}
        onSend={vi.fn()}
        onStop={vi.fn()}
        onToast={vi.fn()}
      />
    );
    expect(screen.queryByTestId("chat-question-card")).toBeNull();
    expect(screen.getAllByTestId("qcard-history-tag")).toHaveLength(2);

    // Cross-session message must never activate ghost card
    rerender(
      <ChatPane
        projectId="proj_qc_1"
        engineKind="web"
        widthPercent={50}
        activeSession={makeSession({ id: "sess_other" })}
        messages={messages}
        modelCatalog={[]}
        provider="openai"
        model="gpt-5.4"
        effort="medium"
        mode="agent"
        speed="auto"
        attachedPicks={[]}
        mentionedFiles={[]}
        sending={false}
        liveText=""
        liveTools={[]}
        onSelectModel={vi.fn()}
        onRefreshCatalog={vi.fn()}
        onManageProviders={vi.fn()}
        onChangeEffort={vi.fn()}
        onChangeMode={vi.fn()}
        onChangeSpeed={vi.fn()}
        onRemovePick={vi.fn()}
        onAddMentionFile={vi.fn()}
        onRemoveMentionFile={vi.fn()}
        onUploadImage={vi.fn()}
        onOpenSnapshot={vi.fn()}
        onQuickAction={vi.fn()}
        onSend={vi.fn()}
        onStop={vi.fn()}
        onToast={vi.fn()}
      />
    );
    expect(screen.queryByTestId("chat-question-card")).toBeNull();

    // No activeSession hides card
    rerender(
      <ChatPane
        projectId="proj_qc_1"
        engineKind="web"
        widthPercent={50}
        activeSession={null}
        messages={messages}
        modelCatalog={[]}
        provider="openai"
        model="gpt-5.4"
        effort="medium"
        mode="agent"
        speed="auto"
        attachedPicks={[]}
        mentionedFiles={[]}
        sending={false}
        liveText=""
        liveTools={[]}
        onSelectModel={vi.fn()}
        onRefreshCatalog={vi.fn()}
        onManageProviders={vi.fn()}
        onChangeEffort={vi.fn()}
        onChangeMode={vi.fn()}
        onChangeSpeed={vi.fn()}
        onRemovePick={vi.fn()}
        onAddMentionFile={vi.fn()}
        onRemoveMentionFile={vi.fn()}
        onUploadImage={vi.fn()}
        onOpenSnapshot={vi.fn()}
        onQuickAction={vi.fn()}
        onSend={vi.fn()}
        onStop={vi.fn()}
        onToast={vi.fn()}
      />
    );
    expect(screen.queryByTestId("chat-question-card")).toBeNull();
  });

  it("8. forces question card into aside pill and keeps high-risk IntentResolutionBanner visible", () => {
    renderChatPane({
      messages: [assistantMsgWithCard("m_hr", makeSingleCard())],
      liveIntentResolution: {
        ok: true,
        strategy: "confirm_high_risk",
        riskLevel: "high",
        uncertainty: "clear",
        errorClass: "deterministic_engineering",
        reversible: false,
        undoMechanism: "checkpoint",
        spokenPlan: "将覆盖现有场景脚本，请确认。",
        pendingOperationId: "op_risk_1",
        operationReceipt: {
          projectId: "proj_qc_1",
          sessionId: "sess_qc_1",
          turnId: "turn_1",
          operationId: "op_risk_1",
          status: "awaiting_approval",
          mutated: false,
          mutationStatus: "none",
          goalCoverage: "unlisted",
          undoable: false,
          pendingOperationId: "op_risk_1",
        } as any,
      },
    });

    expect(screen.queryByTestId("chat-question-card")).toBeNull();
    expect(screen.getByTestId("qcard-aside")).toBeTruthy();
    expect(screen.getByText("将覆盖现有场景脚本，请确认。")).toBeTruthy();
  });

  it("9. welcome creative idea button fills input, focuses textarea, never repeats consecutively, and disables on manual edit", () => {
    renderChatPane({
      engineKind: "mini_wx",
      messages: [],
    });

    const ideaBtn = screen.getByTestId("welcome-idea-btn") as HTMLButtonElement;
    const textarea = document.querySelector("textarea.composer-input") as HTMLTextAreaElement;
    expect(ideaBtn.disabled).toBe(false);

    fireEvent.click(ideaBtn);
    const first = textarea.value;
    expect(first.length).toBeGreaterThanOrEqual(15);
    expect(document.activeElement).toBe(textarea);
    expect(ideaBtn.disabled).toBe(false);

    fireEvent.click(ideaBtn);
    const second = textarea.value;
    expect(second).not.toBe(first);
    expect(ideaBtn.disabled).toBe(false);

    // User manually edits text -> button disables to prevent overwrite
    fireEvent.change(textarea, { target: { value: `${second}，加上排行榜` } });
    expect(ideaBtn.disabled).toBe(true);
    expect(ideaBtn.title).toContain("清空当前输入");

    // Clearing input re-enables button
    fireEvent.change(textarea, { target: { value: "" } });
    expect(ideaBtn.disabled).toBe(false);
  });

  it("10. pickNextCreativeIdea handles all engines and never repeats previous", () => {
    for (const kind of ["web", "roblox", "mini_wx", "mini_tt", "unknown"]) {
      let prev = "";
      for (let i = 0; i < 8; i++) {
        const next = pickNextCreativeIdea(kind, prev);
        expect(next.length).toBeGreaterThan(10);
        if (prev) expect(next).not.toBe(prev);
        prev = next;
      }
    }
  });

  it("11. chatResult preserves questionCard from both top-level payload and assistantMessage.meta", () => {
    const card = makeSingleCard({ id: "q_rt_1" });
    const fromTop = chatResult(
      {
        type: "done",
        ok: true,
        status: "waiting_user",
        questionCard: card,
      },
      "sess_1"
    );
    expect(fromTop.message?.meta?.questionCard).toEqual(card);

    const card2 = makeMultiCard({ id: "q_rt_2" });
    const fromMeta = chatResult(
      {
        type: "done",
        ok: true,
        status: "waiting_user",
        assistantMessage: {
          id: "msg_2",
          session_id: "sess_1",
          role: "assistant",
          content: "",
          tool_events: [],
          pick_ids: [],
          created_at: "2026-12-29T00:00:00Z",
          meta: { questionCard: card2 },
        },
      },
      "sess_1"
    );
    expect(fromMeta.message?.meta?.questionCard).toEqual(card2);
  });

  it("12. single-select with composer extra text merges option label and draft, and × button toggles aside", async () => {
    const onSend = vi.fn().mockResolvedValue(true);
    renderChatPane({
      onSend,
      messages: [assistantMsgWithCard("m_merge", makeSingleCard())],
    });
    const textarea = document.querySelector("textarea.composer-input") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "偏暖色调" } });

    fireEvent.click(screen.getByTestId("qcard-option-opt_iso"));
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledWith("等距 2.5D\n偏暖色调");
      expect(textarea.value).toBe("");
    });

    fireEvent.click(screen.getByTestId("qcard-aside-btn"));
    expect(screen.getByTestId("qcard-aside")).toBeTruthy();
    fireEvent.click(screen.getByTestId("qcard-expand-btn"));
    expect(screen.getByTestId("chat-question-card")).toBeTruthy();
  });

  it("13. routes single-select and multi-select clicks to onSendSilentChoice instead of onSend when provided", async () => {
    const onSend = vi.fn().mockResolvedValue(true);
    const onSendSilentChoice = vi.fn().mockResolvedValue(true);
    const { rerender } = renderChatPane({
      onSend,
      onSendSilentChoice,
      messages: [assistantMsgWithCard("m_silent_1", makeSingleCard())],
    });

    fireEvent.click(screen.getByTestId("qcard-option-opt_top"));
    await waitFor(() => {
      expect(onSendSilentChoice).toHaveBeenCalledTimes(1);
      expect(onSendSilentChoice).toHaveBeenCalledWith("俯视角像素");
      expect(onSend).not.toHaveBeenCalled();
    });

    rerender(
      <ChatPane
        projectId="proj_qc_1"
        engineKind="web"
        widthPercent={50}
        activeSession={makeSession()}
        messages={[assistantMsgWithCard("m_silent_2", makeMultiCard())]}
        modelCatalog={[]}
        provider="openai"
        model="gpt-5.4"
        effort="medium"
        mode="agent"
        speed="auto"
        attachedPicks={[]}
        mentionedFiles={[]}
        sending={false}
        liveText=""
        liveTools={[]}
        onSelectModel={vi.fn()}
        onRefreshCatalog={vi.fn()}
        onManageProviders={vi.fn()}
        onChangeEffort={vi.fn()}
        onChangeMode={vi.fn()}
        onChangeSpeed={vi.fn()}
        onRemovePick={vi.fn()}
        onAddMentionFile={vi.fn()}
        onRemoveMentionFile={vi.fn()}
        onUploadImage={vi.fn()}
        onOpenSnapshot={vi.fn()}
        onQuickAction={vi.fn()}
        onSend={onSend}
        onSendSilentChoice={onSendSilentChoice}
        onStop={vi.fn()}
        onToast={vi.fn()}
      />
    );
    fireEvent.click(screen.getByTestId("qcard-option-opt_a"));
    fireEvent.click(screen.getByTestId("qcard-confirm-btn"));
    await waitFor(() => {
      expect(onSendSilentChoice).toHaveBeenCalledTimes(2);
      expect(onSendSilentChoice).toHaveBeenLastCalledWith("我选择：随机词条升级");
      expect(onSend).not.toHaveBeenCalled();
    });
  });

  it("14. hides hiddenInChat choice user bubble while highlighting chosen pill in QuestionCardHistoryTag", () => {
    const messages: ChatMessage[] = [
      assistantMsgWithCard("m_q_hist", makeSingleCard({ id: "q_h1", question: "选择核心视角" })),
      {
        id: "m_u_hidden",
        session_id: "sess_qc_1",
        role: "user",
        content: "俯视角像素",
        created_at: "2026-12-29T00:00:03Z",
        tool_events: [],
        pick_ids: [],
        meta: { hiddenInChat: true },
      },
      {
        id: "m_a_after",
        session_id: "sess_qc_1",
        role: "assistant",
        content: "好的，按俯视角像素继续制作。",
        created_at: "2026-12-29T00:00:04Z",
        tool_events: [],
        pick_ids: [],
      },
    ];

    const { container } = renderChatPane({ messages });
    // Hidden user choice must NOT render a user bubble
    expect(container.querySelectorAll(".msg-row.user").length).toBe(0);
    // Card is now archived as history tag with the chosen option highlighted
    expect(screen.queryByTestId("chat-question-card")).toBeNull();
    const tag = screen.getByTestId("qcard-history-tag");
    const chosenPill = tag.querySelector('[data-chosen="true"]');
    expect(chosenPill).toBeTruthy();
    expect(chosenPill?.textContent).toContain("俯视角像素");
  });

  it("15. DecisionCard uses onSendSilentChoice and marks answered when followed by hiddenInChat user message", async () => {
    const onSend = vi.fn().mockResolvedValue(true);
    const onSendSilentChoice = vi.fn().mockResolvedValue(true);
    const decisionMsg: ChatMessage = {
      id: "m_dec_1",
      session_id: "sess_qc_1",
      role: "assistant",
      content: "请选择以下路径：\n1A. 立即解包并开始实现\n1B. 仅查看策划大纲",
      created_at: "2026-12-29T00:00:02Z",
      tool_events: [],
      pick_ids: [],
      meta: {
        decision: {
          question: "请选择下一步路径",
          options: [
            { id: "1A", label: "1A 立即解包", description: "直接解包构建" },
            { id: "1B", label: "1B 仅看大纲", description: "先审阅文档" },
          ],
        },
      },
    };
    const { container, rerender } = renderChatPane({
      onSend,
      onSendSilentChoice,
      messages: [decisionMsg],
    });
    const optBtn = screen.getByRole("button", { name: /1A 立即解包/ });
    expect((optBtn as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(optBtn);
    await waitFor(() => {
      expect(onSendSilentChoice).toHaveBeenCalledTimes(1);
      expect(onSend).not.toHaveBeenCalled();
    });

    // After backend saves hidden user reply, DecisionCard is answered and no user bubble appears
    rerender(
      <ChatPane
        projectId="proj_qc_1"
        engineKind="web"
        widthPercent={50}
        activeSession={makeSession()}
        messages={[
          decisionMsg,
          {
            id: "m_dec_u",
            session_id: "sess_qc_1",
            role: "user",
            content: "我选择 1A 立即解包：直接解包构建",
            created_at: "2026-12-29T00:00:03Z",
            tool_events: [],
            pick_ids: [],
            meta: { hiddenInChat: true },
          },
        ]}
        modelCatalog={[]}
        provider="openai"
        model="gpt-5.4"
        effort="medium"
        mode="agent"
        speed="auto"
        attachedPicks={[]}
        mentionedFiles={[]}
        sending={false}
        liveText=""
        liveTools={[]}
        onSelectModel={vi.fn()}
        onRefreshCatalog={vi.fn()}
        onManageProviders={vi.fn()}
        onChangeEffort={vi.fn()}
        onChangeMode={vi.fn()}
        onChangeSpeed={vi.fn()}
        onRemovePick={vi.fn()}
        onAddMentionFile={vi.fn()}
        onRemoveMentionFile={vi.fn()}
        onUploadImage={vi.fn()}
        onOpenSnapshot={vi.fn()}
        onQuickAction={vi.fn()}
        onSend={onSend}
        onSendSilentChoice={onSendSilentChoice}
        onStop={vi.fn()}
        onToast={vi.fn()}
      />
    );
    expect(container.querySelectorAll(".msg-row.user").length).toBe(0);
    expect((screen.getByRole("button", { name: /1A 立即解包/ }) as HTMLButtonElement).disabled).toBe(true);
  });
});
