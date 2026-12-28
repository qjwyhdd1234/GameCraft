import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import { WebGamePreviewPane } from "../WebGamePreviewPane";
import type { WebPreviewState } from "../../types";

const mockApi = vi.hoisted(() => ({
  getWebState: vi.fn(),
  startWebPreview: vi.fn(),
  stopWebPreview: vi.fn(),
  reloadWebPreview: vi.fn(),
  takeoverWebPreview: vi.fn(),
  setWebPreviewTakeover: vi.fn(),
  openWebPreviewWindow: vi.fn(),
  exportWebProject: vi.fn(),
  openWebExportDir: vi.fn(),
}));

vi.mock("../../api", () => ({
  api: mockApi,
}));

const TEST_PREVIEW_URL = ["http:", "", "127.0.0.1:51234", "index.html"].join("/");

const baseRunningState: WebPreviewState = {
  ok: true,
  projectId: "proj_web_1",
  projectName: "星际避航者",
  running: true,
  url: TEST_PREVIEW_URL,
  port: 51234,
  artifactId: "build_001",
  sourceRevision: "abc12345def67890",
  currentSourceRevision: "abc12345def67890",
  stale: false,
  lifecycleGen: 1,
  inputOwner: "none",
  inputEpoch: 0,
  hasIndexHtml: true,
  fileCount: 4,
};

describe("WebGamePreviewPane", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.getWebState.mockResolvedValue(baseRunningState);
  });

  it("renders sandboxed iframe without allow-same-origin and honestly grades blank/static-canvas/DOM-interaction/error states", async () => {
    render(
      <WebGamePreviewPane
        projectId="proj_web_1"
        projectName="星际避航者"
        webState={baseRunningState}
        onStateChange={vi.fn()}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    const iframe = screen.getByTestId("web-preview-iframe") as HTMLIFrameElement;
    expect(iframe).toBeTruthy();
    expect(iframe.getAttribute("sandbox")).toBe("allow-scripts allow-pointer-lock");
    expect(iframe.getAttribute("sandbox")).not.toContain("allow-same-origin");
    expect(iframe.getAttribute("referrerpolicy")).toBe("no-referrer");

    // Async boot: before bridge signals loaded, UI stays in loading state
    expect(screen.getByText("服务已启动 · 加载中")).toBeTruthy();

    // Extract bridge token from iframe src
    const src = iframe.getAttribute("src") || "";
    const tok = new URL(src).searchParams.get("_g") || "";
    expect(tok.length).toBeGreaterThan(0);

    // Forged / untokenized / wrong-token / wrong-source postMessages MUST be ignored
    act(() => {
      // Missing source even with valid token
      window.dispatchEvent(
        new MessageEvent("message", {
          data: { type: "gc_preview_event", token: tok, event: "loaded" },
        })
      );
      // Wrong source (host window) even with valid token
      window.dispatchEvent(
        new MessageEvent("message", {
          source: window,
          data: { type: "gc_preview_event", token: tok, event: "loaded" },
        })
      );
      // Missing token with valid source
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: { type: "gc_preview_event", event: "raf_ready" },
        })
      );
      // Wrong token with valid source
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: { type: "gc_preview_event", token: "wrong_token", event: "raf_ready" },
        })
      );
    });
    expect(screen.getByText("服务已启动 · 加载中")).toBeTruthy();

    // Blank scriptless HTML or static canvas firing loaded + raf_ready MUST NOT claim "游戏运行中"
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: { type: "gc_preview_event", token: tok, event: "loaded", hasCanvas: false, errorCount: 0 },
        })
      );
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: { type: "gc_preview_event", token: tok, event: "raf_ready", hasCanvas: false, errorCount: 0 },
        })
      );
    });
    expect(screen.getByText("页面已加载 · 可尝试操作")).toBeTruthy();
    expect(screen.queryByText("游戏运行中")).toBeNull();
    expect(screen.queryByText("交互已响应")).toBeNull();

    // app_changed BEFORE any real input MUST be ignored even with a valid-shaped object
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: {
            type: "gc_preview_event",
            token: tok,
            event: "app_changed",
            evidence: {
              projectId: "proj_web_1",
              artifactId: "build_001",
              lifecycleGen: 1,
              inputSeq: 1,
              kind: "dom",
              target: "#score",
              before: "0",
              after: "1",
            },
          },
        })
      );
    });
    expect(screen.getByText("页面已加载 · 可尝试操作")).toBeTruthy();

    // Pointer/key events on blank HTML only upgrade to "已接收输入", NEVER "交互已响应"
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: { type: "gc_preview_event", token: tok, event: "key_down", code: "ArrowRight", inputSeq: 1 },
        })
      );
    });
    expect(screen.getByText("已接收输入")).toBeTruthy();
    expect(screen.queryByText("交互已响应")).toBeNull();

    // Missing, empty-object, string-only, wrong-project, wrong-artifact, stale-gen, or unchanged app_changed MUST NOT upgrade
    const invalidEvidences: unknown[] = [
      undefined,
      {},
      "dom:#score",
      { projectId: "other_proj", artifactId: "build_001", lifecycleGen: 1, inputSeq: 1, kind: "dom", target: "#score", before: "0", after: "1" },
      { projectId: "proj_web_1", artifactId: "build_old", lifecycleGen: 1, inputSeq: 1, kind: "dom", target: "#score", before: "0", after: "1" },
      { projectId: "proj_web_1", artifactId: "build_001", lifecycleGen: 99, inputSeq: 1, kind: "dom", target: "#score", before: "0", after: "1" },
      { projectId: "proj_web_1", artifactId: "build_001", lifecycleGen: 1, inputSeq: 1, kind: "dom", target: "#score", before: "1", after: "1" },
    ];
    act(() => {
      for (const bad of invalidEvidences) {
        window.dispatchEvent(
          new MessageEvent("message", {
            source: iframe.contentWindow,
            data: { type: "gc_preview_event", token: tok, event: "app_changed", evidence: bad },
          })
        );
      }
    });
    expect(screen.getByText("已接收输入")).toBeTruthy();

    // app_changed WITH bound project/artifact/lifecycleGen/inputSeq delta evidence upgrades to "观察到应用变化"
    // First, an out-of-range future inputSeq (> 1) MUST be rejected
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: {
            type: "gc_preview_event",
            token: tok,
            event: "app_changed",
            evidence: {
              projectId: "proj_web_1",
              artifactId: "build_001",
              lifecycleGen: 1,
              inputSeq: 99,
              kind: "dom",
              target: "#score",
              before: "0",
              after: "99",
            },
          },
        })
      );
    });
    expect(screen.getByText("已接收输入")).toBeTruthy();

    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: {
            type: "gc_preview_event",
            token: tok,
            event: "app_changed",
            evidence: {
              projectId: "proj_web_1",
              artifactId: "build_001",
              lifecycleGen: 1,
              inputSeq: 1,
              kind: "dom",
              target: "#score",
              before: "0",
              after: "1",
            },
          },
        })
      );
    });
    const badge1 = screen.getByText("观察到应用变化");
    expect(badge1).toBeTruthy();
    expect(badge1.getAttribute("title")).toContain("0 -> 1");

    // Newer inputSeq=2 overwrites older evidence; older out-of-order inputSeq=1 cannot overwrite seq=2
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: { type: "gc_preview_event", token: tok, event: "key_up", code: "ArrowRight", inputSeq: 2 },
        })
      );
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: {
            type: "gc_preview_event",
            token: tok,
            event: "app_changed",
            evidence: {
              projectId: "proj_web_1",
              artifactId: "build_001",
              lifecycleGen: 1,
              inputSeq: 2,
              kind: "dom",
              target: "#score",
              before: "1",
              after: "2",
            },
          },
        })
      );
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: {
            type: "gc_preview_event",
            token: tok,
            event: "app_changed",
            evidence: {
              projectId: "proj_web_1",
              artifactId: "build_001",
              lifecycleGen: 1,
              inputSeq: 1,
              kind: "dom",
              target: "#score",
              before: "0",
              after: "stale",
            },
          },
        })
      );
    });
    expect(screen.getByText("观察到应用变化").getAttribute("title")).toContain("1 -> 2");
    expect(screen.getByText("观察到应用变化").getAttribute("title")).not.toContain("stale");

    // Bridge signals runtime/resource error -> transitions to 加载/运行失败 and displays alert
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: {
            type: "gc_preview_event",
            token: tok,
            event: "resource_error",
            message: "脚本或资源加载失败：./src/ports/browserEntry.js",
          },
        })
      );
    });
    expect(screen.getByText("加载/运行失败")).toBeTruthy();
    expect(screen.getByTestId("web-runtime-error").textContent).toContain("browserEntry.js");
  });

  it("re-checks live /api/web/state on first Export click after external disk edit and opens 2-choice bar immediately", async () => {
    const onStateChange = vi.fn();
    const freshStaleState: WebPreviewState = {
      ...baseRunningState,
      currentSourceRevision: "external_edit_rev_999",
      stale: true,
    };
    mockApi.getWebState.mockResolvedValue(freshStaleState);
    mockApi.exportWebProject.mockResolvedValue({
      ok: true,
      export: { exportZipPath: "/tmp/game.zip", exportDirPath: "/tmp/exports", artifactId: "build_001" },
    });

    // Cached prop still has stale=false (simulating external edit on disk before UI refresh)
    render(
      <WebGamePreviewPane
        projectId="proj_web_1"
        projectName="星际避航者"
        webState={baseRunningState}
        onStateChange={onStateChange}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    // 1st click on 导出 ZIP must fetch live state, detect stale, and open 2-choice bar without exporting
    fireEvent.click(screen.getByText("导出 ZIP"));
    await waitFor(() => {
      expect(mockApi.getWebState).toHaveBeenCalledWith("proj_web_1");
      expect(screen.getByTestId("web-export-choice-bar")).toBeTruthy();
    });
    expect(mockApi.exportWebProject).not.toHaveBeenCalled();

    // Choosing "导出正在试玩的版本" passes artifactId="build_001"
    fireEvent.click(screen.getByText(/导出正在试玩的版本/));
    await waitFor(() => {
      expect(mockApi.exportWebProject).toHaveBeenCalledWith("proj_web_1", "build_001");
    });

    // Window focus also refreshes web state to catch external edits
    mockApi.getWebState.mockClear();
    fireEvent(window, new Event("focus"));
    await waitFor(() => {
      expect(mockApi.getWebState).toHaveBeenCalledWith("proj_web_1");
    });
  });

  it("shows stale badge, build error banner, and explicit 2-choice export bar when stale", async () => {
    const staleState: WebPreviewState = {
      ...baseRunningState,
      stale: true,
      lastBuildError: "SyntaxError in game.js",
    };
    mockApi.getWebState.mockResolvedValue(staleState);
    mockApi.exportWebProject.mockResolvedValue({
      ok: true,
      export: { exportZipPath: "/tmp/game.zip", exportDirPath: "/tmp/exports", artifactId: "build_001" },
    });

    render(
      <WebGamePreviewPane
        projectId="proj_web_1"
        projectName="星际避航者"
        webState={staleState}
        onStateChange={vi.fn()}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    expect(screen.getByText(/有新改动/)).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("SyntaxError in game.js");
    expect(screen.getByTestId("web-preview-iframe")).toBeTruthy();

    fireEvent.click(screen.getByText("导出 ZIP"));
    await waitFor(() => {
      expect(screen.getByTestId("web-export-choice-bar")).toBeTruthy();
    });
    expect(mockApi.exportWebProject).not.toHaveBeenCalled();
  });

  it("releases user control cleanly on bridge escape_pressed message from focused iframe", async () => {
    const onStateChange = vi.fn();
    const onReturnToChat = vi.fn();
    mockApi.setWebPreviewTakeover.mockResolvedValue({
      ok: true,
      state: { ...baseRunningState, inputOwner: "none", inputEpoch: 2, userTakenOver: false },
    });

    render(
      <WebGamePreviewPane
        projectId="proj_web_1"
        projectName="星际避航者"
        webState={{ ...baseRunningState, inputOwner: "user", inputEpoch: 1 }}
        onStateChange={onStateChange}
        onReturnToChat={onReturnToChat}
        onToast={vi.fn()}
      />
    );

    const iframe = screen.getByTestId("web-preview-iframe") as HTMLIFrameElement;
    const tok = new URL(iframe.getAttribute("src") || "").searchParams.get("_g") || "";

    // Missing source escape_pressed MUST be ignored
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          data: { type: "gc_preview_event", token: tok, event: "escape_pressed" },
        })
      );
    });
    expect(mockApi.setWebPreviewTakeover).not.toHaveBeenCalled();

    // Valid source + valid token releases user control
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: { type: "gc_preview_event", token: tok, event: "escape_pressed" },
        })
      );
    });

    await waitFor(() => {
      expect(mockApi.setWebPreviewTakeover).toHaveBeenCalledWith("proj_web_1", false, "escape_or_return_to_chat", 1);
      expect(onReturnToChat).toHaveBeenCalledTimes(1);
    });
  });

  it("displays '当前预览落后一次修改' when local revision diverges from preview revision even if stale flag is false", () => {
    const divergedState: WebPreviewState = {
      ...baseRunningState,
      stale: false,
      sourceRevision: "rev_old_11111111",
      currentSourceRevision: "rev_new_22222222",
      lastBuildError: "Unexpected token in main.js",
    };
    render(
      <WebGamePreviewPane
        projectId="proj_web_1"
        projectName="星际避航者"
        webState={divergedState}
        onStateChange={vi.fn()}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    expect(screen.getByTestId("web-stale-badge").textContent).toContain("当前预览落后一次修改");
    expect(screen.getByTestId("web-build-error-banner").textContent).toContain("当前仍显示旧画面");
    const pane = screen.getByTestId("web-game-preview-pane");
    expect(pane.textContent).not.toMatch(/user_preview|rev_old_|rev_new_|build_001|ACK #/);
  });

  it("toggles takeover and release controls cleanly between none and user", async () => {
    const onStateChange = vi.fn();
    mockApi.setWebPreviewTakeover
      .mockResolvedValueOnce({
        ok: true,
        state: { ...baseRunningState, inputOwner: "user", inputEpoch: 2, userTakenOver: true },
      })
      .mockResolvedValueOnce({
        ok: true,
        state: { ...baseRunningState, inputOwner: "none", inputEpoch: 3, userTakenOver: false },
      });

    const { rerender } = render(
      <WebGamePreviewPane
        projectId="proj_web_1"
        projectName="星际避航者"
        webState={baseRunningState}
        onStateChange={onStateChange}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    const iframe = screen.getByTestId("web-preview-iframe") as HTMLIFrameElement;
    const postMsgSpy = vi.spyOn(iframe.contentWindow!, "postMessage");

    fireEvent.click(screen.getByTestId("web-takeover-btn"));
    await waitFor(() => {
      expect(mockApi.setWebPreviewTakeover).toHaveBeenCalledWith("proj_web_1", true, "user_takeover_button");
      expect(postMsgSpy).toHaveBeenCalledWith(
        { type: "gamecraft:takeover", takenOver: true, reason: "user_takeover_button" },
        "*"
      );
    });

    rerender(
      <WebGamePreviewPane
        projectId="proj_web_1"
        projectName="星际避航者"
        webState={{ ...baseRunningState, inputOwner: "user", inputEpoch: 2, userTakenOver: true }}
        onStateChange={onStateChange}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    expect(screen.getByTestId("web-takeover-btn").textContent).toContain("释放控制");
    fireEvent.click(screen.getByTestId("web-takeover-btn"));
    await waitFor(() => {
      expect(mockApi.setWebPreviewTakeover).toHaveBeenCalledWith("proj_web_1", false, "user_release_button");
    });
  });

  it("P1-02: displays explicit no-client banner when pageConnected=false and surfaces real clientAckSeq from bridge status", () => {
    render(
      <WebGamePreviewPane
        projectId="proj_web_1"
        projectName="星际避航者"
        webState={{ ...baseRunningState, pageConnected: false, frameVisible: false }}
        onStateChange={vi.fn()}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    expect(screen.getByTestId("web-no-client-banner").textContent).toContain("未连接页面");
    expect(screen.getByTestId("web-page-conn-status").textContent).toBe("未连接页面");
    expect(screen.getByTestId("web-runtime-status").textContent).toContain("未连接页面");

    const iframe = screen.getByTestId("web-preview-iframe") as HTMLIFrameElement;
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: iframe.contentWindow,
          data: {
            type: "gamecraft:preview_bridge_status",
            pageConnected: true,
            frameVisible: true,
            focusOwner: "ai",
            userTakenOver: false,
            lastClientAckSeq: 7,
          },
        })
      );
    });

    expect(screen.queryByTestId("web-no-client-banner")).toBeNull();
    expect(screen.getByTestId("web-page-conn-status").textContent).toBe("页面已连接");
    expect(screen.getByTestId("web-game-preview-pane").getAttribute("data-client-ack")).toBe("7");
    expect(screen.queryByText("ACK #7")).toBeNull();
  });
});
