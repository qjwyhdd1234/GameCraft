import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LiveStudioViewport } from "../LiveStudioViewport";
import { api } from "../../api";

class MockWebSocket {
  static OPEN = 1;
  static instances: MockWebSocket[] = [];
  url: string;
  readyState = 1;
  binaryType = "arraybuffer";
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: any }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = 3;
  }
}

describe("LiveStudioViewport Batch 2 V4", () => {
  let resolveBitmap: ((bmp: any) => void) | null = null;
  const drawImageSpy = vi.fn();

  beforeEach(() => {
    MockWebSocket.instances = [];
    resolveBitmap = null;
    drawImageSpy.mockReset();

    vi.stubGlobal("WebSocket", MockWebSocket as any);
    vi.stubGlobal(
      "createImageBitmap",
      vi.fn(
        () =>
          new Promise((resolve) => {
            resolveBitmap = resolve;
          }),
      ),
    );
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
      drawImage: drawImageSpy,
    } as any);
    vi.spyOn(api, "freezeViewportSnapshot").mockResolvedValue({
      ok: true,
      snapshot: { id: "snap_1", title: "Frozen", image_url: "/snap.jpg" } as any,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("commits displayedFrameMeta only after drawImage and forwards frameId/generation on pick and freeze", async () => {
    render(
      <LiveStudioViewport
        projectId="proj_1"
        zenMode={false}
        onToggleZenMode={() => {}}
        onSnapshotFrozen={() => {}}
        onSendPrompt={() => {}}
        onToast={() => {}}
      />,
    );

    const ws = MockWebSocket.instances[0];
    expect(ws).toBeTruthy();

    // Deliver frame 42 + Blob and resolve drawImage -> commits frameId=42, generation=3
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "frame_meta",
          frameId: 42,
          generation: 3,
          sourceSequence: 42,
          imageSizePx: [640, 360],
          capturedAt: 1700000000,
        }),
      });
      ws.onmessage?.({ data: new Blob(["fake-jpg-42"], { type: "image/jpeg" }) });
    });

    const freezeBtn = screen.getByText("定格快照");
    // Before first drawImage resolves, freeze button is disabled so uncommitted frameId=42 cannot be frozen
    expect((freezeBtn as HTMLButtonElement).disabled).toBe(true);

    await act(async () => {
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });
    expect(drawImageSpy).toHaveBeenCalledTimes(1);

    // Now deliver frame 43 + Blob, but do NOT resolve its createImageBitmap yet
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "frame_meta",
          frameId: 43,
          generation: 3,
          sourceSequence: 43,
          imageSizePx: [640, 360],
          capturedAt: 1700000001,
        }),
      });
      ws.onmessage?.({ data: new Blob(["fake-jpg-43"], { type: "image/jpeg" }) });
    });

    // Freeze while frame 43 is still decoding -> MUST still bind to displayed frame 42!
    await act(async () => {
      fireEvent.click(freezeBtn);
    });
    expect(api.freezeViewportSnapshot).toHaveBeenLastCalledWith("proj_1", "", {
      frameId: 42,
      generation: 3,
    });

    // Resolve frame 43 drawImage -> now freeze MUST bind to frame 43!
    await act(async () => {
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });
    expect(drawImageSpy).toHaveBeenCalledTimes(2);
    await act(async () => {
      fireEvent.click(freezeBtn);
    });
    expect(api.freezeViewportSnapshot).toHaveBeenLastCalledWith("proj_1", "", {
      frameId: 43,
      generation: 3,
    });
  });

  it("keeps candidate highlight and ancestor level switching purely local until opt-in sync to Studio, and clears on Escape", async () => {
    render(
      <LiveStudioViewport
        projectId="proj_1"
        zenMode={false}
        onToggleZenMode={() => {}}
        onSnapshotFrozen={() => {}}
        onSendPrompt={() => {}}
        onToast={() => {}}
      />,
    );

    const ws = MockWebSocket.instances[0];
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "pick_ack",
          ok: true,
          frameId: 7,
          generation: 2,
          pick: {
            name: "Tree",
            fullName: "Workspace.Forest.Tree",
            hitPart: "Workspace.Forest.Tree.Trunk",
            nearestModel: "Workspace.Forest.Tree",
            outerModel: "Workspace.Forest",
          },
        }),
      });
    });

    expect(screen.getByTestId("local-highlight-bar")).toBeTruthy();
    expect(screen.getByTestId("local-highlight-target").textContent).toContain("Workspace.Forest");

    // Switch ancestor level locally -> must NOT send any WS message
    const sentBefore = ws.sent.length;
    await act(async () => {
      fireEvent.click(screen.getByText("部件"));
    });
    expect(screen.getByTestId("local-highlight-target").textContent).toContain("Workspace.Forest.Tree.Trunk");
    expect(ws.sent.length).toBe(sentBefore);

    await act(async () => {
      fireEvent.click(screen.getByText("最近模型"));
    });
    expect(screen.getByTestId("local-highlight-target").textContent).toContain("Workspace.Forest.Tree");
    expect(ws.sent.length).toBe(sentBefore);

    // Opt-in sync to Studio -> NOW sends locate message
    await act(async () => {
      fireEvent.click(screen.getByText("同步选择到 Studio"));
    });
    expect(ws.sent.length).toBe(sentBefore + 1);
    expect(JSON.parse(ws.sent[ws.sent.length - 1])).toEqual({
      type: "locate",
      query: "Workspace.Forest.Tree",
    });

    // Press Escape -> clears local highlight without sending WS messages
    await act(async () => {
      fireEvent.keyDown(window, { key: "Escape" });
    });
    expect(screen.queryByTestId("local-highlight-bar")).toBeNull();
  });
});
