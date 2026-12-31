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
    window.localStorage.clear();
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

  it("preserves plain-text paste even when clipboard also carries an image preview", () => {
    const onUploadImage = vi.fn();
    const view = render(buildPane({ sending: false, onUploadImage }));
    const textarea = view.container.querySelector(".composer-input") as HTMLTextAreaElement;
    expect(textarea).toBeTruthy();

    const fakeImg = new File(["png"], "preview.png", { type: "image/png" });
    const pasteEvent = new Event("paste", { bubbles: true, cancelable: true }) as unknown as ClipboardEvent;
    Object.defineProperty(pasteEvent, "clipboardData", {
      value: {
        getData: (mime: string) => (mime === "text/plain" ? "从微信复制的文本" : ""),
        items: [{ kind: "file", type: "image/png", getAsFile: () => fakeImg }],
        files: [fakeImg],
      },
    });
    const notCanceled = textarea.dispatchEvent(pasteEvent);
    expect(notCanceled).toBe(true);
    expect(pasteEvent.defaultPrevented).toBe(false);
    expect(onUploadImage).not.toHaveBeenCalled();
  });

  it("routes dropped project files to @mention chips and external files to composer path insertion via WebView2 bridge", () => {
    const onAddMentionFile = vi.fn();
    const onToast = vi.fn();
    const postWithObjects = vi.fn((token: string) => {
      expect(token).toBe("GameCraftFilesDropped");
      window.dispatchEvent(
        new CustomEvent("gamecraft:native-files-dropped", {
          detail: {
            paths: [
              "E:\\wb\\demo-proj\\src\\player.lua",
              "F:\\docs\\design_spec.md",
            ],
          },
        })
      );
    });
    (window as any).chrome = { webview: { postMessageWithAdditionalObjects: postWithObjects } };

    try {
      const view = render(
        buildPane({
          sending: false,
          projectRoot: "E:\\wb\\demo-proj",
          onAddMentionFile,
          onToast,
        })
      );
      const section = view.container.querySelector(".chat-pane") as HTMLElement;
      const textarea = view.container.querySelector(".composer-input") as HTMLTextAreaElement;
      const f1 = new File(["print(1)"], "player.lua", { type: "" });
      const f2 = new File(["# spec"], "design_spec.md", { type: "text/markdown" });

      fireEvent.drop(section, {
        dataTransfer: {
          types: ["Files"],
          files: [f1, f2],
          getData: () => "",
        },
      });

      expect(postWithObjects).toHaveBeenCalledTimes(1);
      expect(onAddMentionFile).toHaveBeenCalledWith("src/player.lua");
      expect(textarea.value).toContain("F:\\docs\\design_spec.md");
      expect(onToast).toHaveBeenCalled();
    } finally {
      delete (window as any).chrome;
    }
  });

  it("does not intercept plain-text dragover/drop onto the composer", () => {
    const view = render(buildPane({ sending: false }));
    const section = view.container.querySelector(".chat-pane") as HTMLElement;

    const dragOverEv = new Event("dragover", { bubbles: true, cancelable: true });
    Object.defineProperty(dragOverEv, "dataTransfer", {
      value: { types: ["text/plain"], files: [], getData: () => "hello" },
    });
    section.dispatchEvent(dragOverEv);
    expect(dragOverEv.defaultPrevented).toBe(false);
    expect(view.container.querySelector(".chat-drop-overlay")).toBeNull();
  });

  it("pastes copied Explorer files via pywebview clipboard bridge when clipboard has no text", async () => {
    const onAddMentionFile = vi.fn();
    const onToast = vi.fn();
    (window as any).pywebview = {
      api: {
        read_clipboard_files: vi.fn().mockResolvedValue(["E:\\wb\\demo-proj\\README.md", "D:\\refs\\notes.txt"]),
      },
    };
    try {
      const view = render(
        buildPane({
          sending: false,
          projectRoot: "E:\\wb\\demo-proj",
          onAddMentionFile,
          onToast,
        })
      );
      const textarea = view.container.querySelector(".composer-input") as HTMLTextAreaElement;
      const pasteEvent = new Event("paste", { bubbles: true, cancelable: true }) as unknown as ClipboardEvent;
      Object.defineProperty(pasteEvent, "clipboardData", {
        value: {
          getData: () => "",
          items: [],
          files: [],
        },
      });
      textarea.dispatchEvent(pasteEvent);
      await new Promise((r) => setTimeout(r, 20));
      expect(onAddMentionFile).toHaveBeenCalledWith("README.md");
      expect(textarea.value).toContain("D:\\refs\\notes.txt");
    } finally {
      delete (window as any).pywebview;
    }
  });

  it("tracks inner feed content expansion via ResizeObserver and keeps latest output anchored on session open/switch", () => {
    const observed: Element[] = [];
    const roCallbacks: ResizeObserverCallback[] = [];
    const origRO = (globalThis as any).ResizeObserver;
    class FakeResizeObserver {
      constructor(cb: ResizeObserverCallback) {
        roCallbacks.push(cb);
      }
      observe(target: Element) {
        observed.push(target);
      }
      unobserve() {}
      disconnect() {}
    }
    (globalThis as any).ResizeObserver = FakeResizeObserver;

    const rafCallbacks: FrameRequestCallback[] = [];
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return rafCallbacks.length;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});

    try {
      const view = render(buildPane({ sending: false }));
      const feed = view.container.querySelector(".chat-feed") as HTMLDivElement;
      const inner = view.container.querySelector(".chat-feed-inner") as HTMLDivElement;
      expect(observed).toContain(feed);
      expect(observed).toContain(inner);

      let scrollTopValue = 0;
      let scrollHeightValue = 2400;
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
        get: () => 500,
      });

      // Async image/card expansion grows .chat-feed-inner height well after initial render
      scrollHeightValue = 6800;
      roCallbacks.forEach((cb) => cb([], {} as ResizeObserver));
      while (rafCallbacks.length) rafCallbacks.shift()?.(performance.now());
      expect(scrollTopValue).toBe(6800);

      // Switching from a tall session to another session must not lose bottom lock even if scrollTop resets to 0
      scrollTopValue = 0;
      scrollHeightValue = 3200;
      view.rerender(
        buildPane({
          sending: false,
          activeSession: {
            id: "sess_next",
            project_id: "proj_sel",
            title: "Next Session",
            provider: "openai",
            created_at: "2026-12-31T00:00:00Z",
            updated_at: "2026-12-31T00:00:00Z",
          },
          messages: [
            {
              id: "m_next",
              role: "assistant",
              session_id: "sess_next",
              content: "新会话最新回复",
              created_at: "2026-12-31T00:00:01Z",
              tool_events: [],
              pick_ids: [],
            },
          ],
        })
      );
      while (rafCallbacks.length) rafCallbacks.shift()?.(performance.now());
      expect(scrollTopValue).toBe(3200);

      // User scrolling up immediately unlocks auto-follow so inner resize no longer forces scroll down
      fireEvent.wheel(feed, { deltaY: -120 });
      scrollTopValue = 1200;
      scrollHeightValue = 4500;
      roCallbacks.forEach((cb) => cb([], {} as ResizeObserver));
      while (rafCallbacks.length) rafCallbacks.shift()?.(performance.now());
      expect(scrollTopValue).toBe(1200);
    } finally {
      (globalThis as any).ResizeObserver = origRO;
    }
  });

  it("uploads dropped and picked archive (.zip) files as attachment chips instead of dumping raw text into composer", () => {
    const onUploadAttachment = vi.fn().mockResolvedValue("attachments/assets_pack.zip");
    const view = render(
      buildPane({
        sending: false,
        projectRoot: "E:\\wb\\demo-proj",
        mentionedFiles: ["attachments/assets_pack.zip"],
        onUploadAttachment,
      })
    );
    const section = view.container.querySelector(".chat-pane") as HTMLElement;
    const textarea = view.container.querySelector(".composer-input") as HTMLTextAreaElement;
    const fileInput = view.container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).toBeTruthy();
    expect(fileInput.getAttribute("accept")).toBeNull();

    // Archive chip renders with distinct .is-archive styling
    const chip = view.container.querySelector(".ctx-chip.file.is-archive");
    expect(chip).toBeTruthy();
    expect(chip?.textContent).toContain("@assets_pack.zip");

    // Dragging an external .zip triggers onUploadAttachment and keeps textarea clean
    const zipFile = new File([new Uint8Array([80, 75, 3, 4])], "assets_pack.zip", {
      type: "application/x-zip-compressed",
    });
    fireEvent.drop(section, {
      dataTransfer: {
        types: ["Files"],
        files: [zipFile],
        getData: () => "",
      },
    });
    expect(onUploadAttachment).toHaveBeenCalledTimes(1);
    expect(onUploadAttachment).toHaveBeenCalledWith(zipFile);
    expect(textarea.value).toBe("");

    // Picking a .zip via the composer attachment button also routes to onUploadAttachment
    const zipFile2 = new File([new Uint8Array([80, 75, 3, 4])], "levels.zip", {
      type: "application/zip",
    });
    fireEvent.change(fileInput, { target: { files: [zipFile2] } });
    expect(onUploadAttachment).toHaveBeenCalledTimes(2);
    expect(onUploadAttachment).toHaveBeenLastCalledWith(zipFile2);
  });
});
