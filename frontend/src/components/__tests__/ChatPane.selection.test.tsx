import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render } from "@testing-library/react";
import { ChatPane } from "../ChatPane";
import { createInitialModelTurnLiveState, reduceModelRuntimeEvent } from "../../runtimeChat";

function buildPane(extra?: Partial<React.ComponentProps<typeof ChatPane>>) {
  return (
    <ChatPane
      projectId="proj_sel"
      widthPercent={50}
      activeSession={{
        id: "sess_sel",
        project_id: "proj_sel",
        title: "Selection Test",
        provider: "openai",
        created_at: "2026-12-28T00:00:00Z",
        updated_at: "2026-12-28T00:00:00Z",
      }}
      messages={[
        {
          id: "m1",
          role: "assistant",
          session_id: "sess_sel",
          content: "这是一段可供用户划选复制的对话内容。",
          created_at: "2026-12-28T00:00:01Z",
          tool_events: [],
          pick_ids: [],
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
      sending={true}
      liveStatus="处理中"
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
      {...(extra || {})}
    />
  );
}

describe("ChatPane text selection and copy protection", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("pauses streaming auto-scroll while user has an active text selection inside chat-feed", () => {
    const rafCallbacks: FrameRequestCallback[] = [];
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return rafCallbacks.length;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});

    const state0 = createInitialModelTurnLiveState();
    const view = render(buildPane({ streamRequestId: "req1", modelRuntimeState: state0 }));
    const feed = view.container.querySelector(".chat-feed") as HTMLDivElement;
    expect(feed).toBeTruthy();

    let scrollTopValue = 120;
    let scrollHeightValue = 800;
    Object.defineProperty(feed, "scrollTop", {
      configurable: true,
      get: () => scrollTopValue,
      set: (v: number) => {
        scrollTopValue = v;
      },
    });
    Object.defineProperty(feed, "scrollHeight", {
      configurable: true,
      get: () => scrollHeightValue,
    });
    Object.defineProperty(feed, "clientHeight", {
      configurable: true,
      get: () => 400,
    });

    // Simulate non-collapsed text selection anchored inside the assistant message
    const msgNode = feed.querySelector(".md-body") || feed;
    const fakeSelection = {
      isCollapsed: false,
      rangeCount: 1,
      anchorNode: msgNode.firstChild || msgNode,
      focusNode: msgNode.firstChild || msgNode,
      getRangeAt: () => ({ intersectsNode: (node: Node) => node === feed }),
    } as unknown as Selection;
    vi.spyOn(window, "getSelection").mockReturnValue(fakeSelection);

    // Incoming streaming chunk arrives while user is selecting text
    scrollHeightValue = 1200;
    const state1 = reduceModelRuntimeEvent(state0, {
      type: "assistant_text_delta",
      source: "model",
      step: 1,
      delta: "继续输出新的内容...",
    });
    view.rerender(buildPane({ streamRequestId: "req1", modelRuntimeState: state1, liveText: "继续输出新的内容..." }));
    while (rafCallbacks.length) rafCallbacks.shift()?.(performance.now());

    // Auto-scroll MUST stay paused so the user's selection is not wiped
    expect(scrollTopValue).toBe(120);

    // Once the user clears selection, subsequent streaming resumes auto-scroll to bottom
    vi.spyOn(window, "getSelection").mockReturnValue({
      isCollapsed: true,
      rangeCount: 0,
      anchorNode: null,
      focusNode: null,
    } as unknown as Selection);
    scrollHeightValue = 1500;
    const state2 = reduceModelRuntimeEvent(state1, {
      type: "assistant_text_delta",
      source: "model",
      step: 1,
      delta: "更多流式文本",
    });
    view.rerender(
      buildPane({
        streamRequestId: "req1",
        modelRuntimeState: state2,
        liveText: "继续输出新的内容...更多流式文本",
      })
    );
    while (rafCallbacks.length) rafCallbacks.shift()?.(performance.now());
    expect(scrollTopValue).toBe(1500);
  });

  it("pauses streaming auto-scroll while pointer dragging text inside chat-feed", () => {
    const rafCallbacks: FrameRequestCallback[] = [];
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return rafCallbacks.length;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});

    const state0 = createInitialModelTurnLiveState();
    const view = render(buildPane({ streamRequestId: "req2", modelRuntimeState: state0 }));
    const feed = view.container.querySelector(".chat-feed") as HTMLDivElement;
    expect(feed).toBeTruthy();

    let scrollTopValue = 90;
    let scrollHeightValue = 700;
    Object.defineProperty(feed, "scrollTop", {
      configurable: true,
      get: () => scrollTopValue,
      set: (v: number) => {
        scrollTopValue = v;
      },
    });
    Object.defineProperty(feed, "scrollHeight", {
      configurable: true,
      get: () => scrollHeightValue,
    });

    // User presses primary mouse button on message text to start selecting
    const mdBody = feed.querySelector(".md-body") as HTMLElement;
    fireEvent.mouseDown(mdBody || feed, { button: 0 });

    scrollHeightValue = 1100;
    const state1 = reduceModelRuntimeEvent(state0, {
      type: "assistant_text_delta",
      source: "model",
      step: 1,
      delta: "拖动划词期间流式到达",
    });
    view.rerender(buildPane({ streamRequestId: "req2", modelRuntimeState: state1, liveText: "拖动划词期间流式到达" }));
    while (rafCallbacks.length) rafCallbacks.shift()?.(performance.now());
    expect(scrollTopValue).toBe(90);

    // Releasing pointer without an active selection allows subsequent streaming to resume scrolling
    fireEvent.mouseUp(window);
    scrollHeightValue = 1350;
    const state2 = reduceModelRuntimeEvent(state1, {
      type: "assistant_text_delta",
      source: "model",
      step: 1,
      delta: "继续滚动",
    });
    view.rerender(
      buildPane({
        streamRequestId: "req2",
        modelRuntimeState: state2,
        liveText: "拖动划词期间流式到达继续滚动",
      })
    );
    while (rafCallbacks.length) rafCallbacks.shift()?.(performance.now());
    expect(scrollTopValue).toBe(1350);
  });
});
