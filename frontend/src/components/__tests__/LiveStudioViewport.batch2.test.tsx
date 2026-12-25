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

describe("LiveStudioViewport Batch 2 / 2.1", () => {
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

  it("commits displayedFrameMeta only after drawImage and forwards frameId/generation on freeze and read-only pick", async () => {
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
    expect((freezeBtn as HTMLButtonElement).disabled).toBe(true);

    await act(async () => {
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });
    expect(drawImageSpy).toHaveBeenCalledTimes(1);

    // Deliver frame 43 + Blob, but do NOT resolve its createImageBitmap yet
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

    await act(async () => {
      fireEvent.click(freezeBtn);
    });
    expect(api.freezeViewportSnapshot).toHaveBeenLastCalledWith("proj_1", "", {
      frameId: 42,
      generation: 3,
      renderedFrameSeq: 1,
    });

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
      renderedFrameSeq: 2,
    });
  });

  it("renders local highlight box, propagates read-only set_highlight on level/candidate change, and syncs via sync_selection without locate", async () => {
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
        data: JSON.stringify({ type: "frame_meta", frameId: 7, generation: 2, sourceSequence: 7, imageSizePx: [640, 360] }),
      });
      ws.onmessage?.({ data: new Blob([new Uint8Array([1, 2, 3])], { type: "image/jpeg" }) });
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });
    const canvas = document.querySelector("canvas")!;
    canvas.getBoundingClientRect = () => ({
      left: 0, top: 0, right: 640, bottom: 360, width: 640, height: 360, x: 0, y: 0, toJSON: () => ({}),
    });
    await act(async () => {
      fireEvent.mouseDown(canvas, { button: 0, clientX: 320, clientY: 180 });
      fireEvent.mouseUp(canvas, { button: 0, clientX: 320, clientY: 180 });
    });
    const pickSent = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(pickSent.type).toBe("pick");
    expect(typeof pickSent.requestSeq).toBe("number");
    // Production pick_at_uv payload shape with 3-tier IDs and 2D box
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "pick_ack",
          ok: true,
          requestSeq: pickSent.requestSeq,
          selectionSynced: false,
          frameId: 7,
          generation: 2,
          pick: {
            pickId: "pick_2_1",
            name: "雨夜松树_10",
            partName: "Trunk",
            className: "Model",
            fullName: "Workspace.Forest.雨夜松树_10",
            instanceId: "gc_pine_v2_010",
            instanceHandle: "debug:forest_root",
            hitPart: "Workspace.Forest.雨夜松树_10.Trunk",
            hitPartId: "gc_trunk_010",
            hitPartHandle: "debug:trunk_010",
            nearestModel: "Workspace.Forest.雨夜松树_10",
            nearestModelId: "gc_pine_v2_010",
            nearestModelHandle: "debug:pine_010",
            outerModel: "Workspace.Forest",
            outerModelId: "gc_forest_root",
            outerModelHandle: "debug:forest_root",
            partBox: { u1: 0.28, v1: 0.42, u2: 0.34, v2: 0.62 },
            nearestBox: { u1: 0.22, v1: 0.30, u2: 0.42, v2: 0.64 },
            outerBox: { u1: 0.2, v1: 0.25, u2: 0.45, v2: 0.65 },
            box: { u1: 0.2, v1: 0.25, u2: 0.45, v2: 0.65 },
          },
        }),
      });
    });

    expect(screen.getByTestId("local-highlight-bar")).toBeTruthy();
    expect(screen.getByTestId("local-highlight-box")).toBeTruthy();
    expect(screen.getByTestId("local-highlight-box").style.left).toBe("20%");
    expect(screen.getByTestId("local-highlight-target").textContent).toContain("Workspace.Forest");

    // Switch to part level -> updates rendered box to partBox and sends read-only set_highlight
    await act(async () => {
      fireEvent.click(screen.getByText("部件"));
    });
    expect(screen.getByTestId("local-highlight-target").textContent).toContain("Workspace.Forest.雨夜松树_10.Trunk");
    expect(screen.getByTestId("local-highlight-box").style.left).toBe("28%");
    const lastPartMsg = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(lastPartMsg.type).toBe("set_highlight");
    expect(lastPartMsg.highlight.level).toBe("part");
    expect(lastPartMsg.highlight.pickId).toBe("pick_2_1");
    expect(lastPartMsg.highlight.instanceId).toBe("gc_trunk_010");
    expect(lastPartMsg.highlight.instanceHandle).toBe("debug:trunk_010");
    expect(lastPartMsg.highlight.hitPartHandle).toBe("debug:trunk_010");
    expect(lastPartMsg.highlight.nearestModelHandle).toBe("debug:pine_010");
    expect(lastPartMsg.highlight.outerModelHandle).toBe("debug:forest_root");
    expect(lastPartMsg.highlight.box2d).toEqual([0.28, 0.42, 0.34, 0.62]);

    // Switch to nearest model -> updates rendered box to nearestBox and sends read-only set_highlight
    await act(async () => {
      fireEvent.click(screen.getByText("最近模型"));
    });
    expect(screen.getByTestId("local-highlight-target").textContent).toContain("Workspace.Forest.雨夜松树_10");
    expect(screen.getByTestId("local-highlight-box").style.left).toBe("22%");
    const lastNearestMsg = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(lastNearestMsg.type).toBe("set_highlight");
    expect(lastNearestMsg.highlight.level).toBe("nearest");
    expect(lastNearestMsg.highlight.pickId).toBe("pick_2_1");
    expect(lastNearestMsg.highlight.instanceId).toBe("gc_pine_v2_010");
    expect(lastNearestMsg.highlight.instanceHandle).toBe("debug:pine_010");
    expect(lastNearestMsg.highlight.box2d).toEqual([0.22, 0.3, 0.42, 0.64]);

    // Opt-in sync to Studio -> sends sync_selection with instanceId (NOT locate)
    await act(async () => {
      fireEvent.click(screen.getByText("同步选择到 Studio"));
    });
    const syncMsg = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(syncMsg).toEqual({
      type: "sync_selection",
      fullName: "Workspace.Forest.雨夜松树_10",
      instanceId: "gc_pine_v2_010",
    });

    // Press Escape -> clears local highlight bar & box and notifies backend
    await act(async () => {
      fireEvent.keyDown(window, { key: "Escape" });
    });
    expect(screen.queryByTestId("local-highlight-bar")).toBeNull();
    expect(screen.queryByTestId("local-highlight-box")).toBeNull();
    const escMsg = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(escMsg).toEqual({ type: "set_highlight", highlight: null });
  });

  it("disambiguates same-name sibling candidates by instanceId without mutating Studio selection", async () => {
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
          type: "status",
          running: true,
          backend: "sck",
          studioFound: true,
          studioMinimized: false,
          windowTitle: "GameCraft-QA",
          targetFps: 15,
          measuredFps: 15,
          captureMs: 8,
          throttled: false,
          frameWidth: 872,
          frameHeight: 440,
          cropMode: "auto",
          cropRect: { x: 0, y: 0, w: 1, h: 1 },
          turntableActive: false,
          activeFocus: {
            name: "雨夜松树_10",
            fullName: "Workspace.foliage.雨夜松树_10",
            candidates: [
              {
                index: 1,
                name: "雨夜松树_10",
                fullName: "Workspace.foliage.雨夜松树_10",
                instanceId: "gc_map_162858608_010",
                box2d: [0.1, 0.2, 0.25, 0.5],
              },
              {
                index: 2,
                name: "雨夜松树_10",
                fullName: "Workspace.foliage.雨夜松树_10",
                instanceId: "gc_pine_v2_010",
                box2d: [0.6, 0.2, 0.78, 0.55],
              },
            ],
          },
        }),
      });
    });

    const btn2 = screen.getByText(/2\. 雨夜松树_10/);
    await act(async () => {
      fireEvent.click(btn2);
    });
    const lastMsg = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(lastMsg.type).toBe("set_highlight");
    expect(lastMsg.highlight.candidateId).toBe("02");
    expect(lastMsg.highlight.instanceId).toBe("gc_pine_v2_010");
    expect(screen.getByTestId("local-highlight-box")).toBeTruthy();

    // No locate or sync_selection was emitted during candidate switch
    const types = ws.sent.map((s) => JSON.parse(s).type);
    expect(types).not.toContain("locate");
    expect(types).not.toContain("sync_selection");
  });

  it("clears localHighlight and emits set_highlight null when stream stops or capture is unavailable", async () => {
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
        data: JSON.stringify({ type: "frame_meta", frameId: 9, generation: 2, sourceSequence: 9, imageSizePx: [640, 360] }),
      });
      ws.onmessage?.({ data: new Blob([new Uint8Array([4, 5, 6])], { type: "image/jpeg" }) });
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });
    const canvas = document.querySelector("canvas")!;
    canvas.getBoundingClientRect = () => ({
      left: 0, top: 0, right: 640, bottom: 360, width: 640, height: 360, x: 0, y: 0, toJSON: () => ({}),
    });
    await act(async () => {
      fireEvent.mouseDown(canvas, { button: 0, clientX: 200, clientY: 180 });
      fireEvent.mouseUp(canvas, { button: 0, clientX: 200, clientY: 180 });
    });
    const pickSent = JSON.parse(ws.sent[ws.sent.length - 1]);
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "pick_ack",
          ok: true,
          requestSeq: pickSent.requestSeq,
          selectionSynced: false,
          frameId: 9,
          generation: 2,
          pick: {
            name: "Pine_A",
            fullName: "Workspace.Forest.Pine_A",
            instanceId: "gc_pine_a",
            box: { u1: 0.2, v1: 0.2, u2: 0.4, v2: 0.5 },
          },
        }),
      });
    });
    expect(screen.getByTestId("local-highlight-bar")).toBeTruthy();
    expect(screen.getByTestId("local-highlight-box")).toBeTruthy();

    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "status",
          running: false,
          backend: "macos_capture_unavailable",
          studioFound: true,
          studioMinimized: false,
          windowTitle: "GameCraft-QA",
          targetFps: 15,
          measuredFps: 0,
          captureMs: 0,
          throttled: false,
          frameWidth: 0,
          frameHeight: 0,
          cropMode: "auto",
          cropRect: { x: 0, y: 0, w: 1, h: 1 },
          turntableActive: false,
        }),
      });
    });
    expect(screen.queryByTestId("local-highlight-bar")).toBeNull();
    expect(screen.queryByTestId("local-highlight-box")).toBeNull();
    const clearMsg = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(clearMsg).toEqual({ type: "set_highlight", highlight: null });
  });

  it("Batch 2.3.1: empty status/Escape is idempotent and stale pick_ack after Escape or stop is ignored", async () => {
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
    // Repeated waiting_studio status and Escape when no highlight and no in-flight pick -> zero set_highlight messages
    await act(async () => {
      for (let i = 0; i < 3; i += 1) {
        ws.onmessage?.({
          data: JSON.stringify({
            type: "status",
            running: false,
            backend: "waiting_studio",
            studioFound: false,
            studioMinimized: false,
            windowTitle: "",
            targetFps: 15,
            measuredFps: 0,
            captureMs: 0,
            throttled: false,
            frameWidth: 0,
            frameHeight: 0,
            cropMode: "auto",
            cropRect: { x: 0, y: 0, w: 1, h: 1 },
            turntableActive: false,
          }),
        });
      }
      fireEvent.keyDown(window, { key: "Escape" });
    });
    const clearCallsWhenEmpty = ws.sent.map((s) => JSON.parse(s)).filter((m) => m.type === "set_highlight");
    expect(clearCallsWhenEmpty.length).toBe(0);

    // Deliver frame, start pick #1, then press Escape before pick_ack #1 arrives
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({ type: "frame_meta", frameId: 12, generation: 4, sourceSequence: 12, imageSizePx: [640, 360] }),
      });
      ws.onmessage?.({ data: new Blob([new Uint8Array([7, 8, 9])], { type: "image/jpeg" }) });
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });
    const canvas = document.querySelector("canvas")!;
    canvas.getBoundingClientRect = () => ({
      left: 0, top: 0, right: 640, bottom: 360, width: 640, height: 360, x: 0, y: 0, toJSON: () => ({}),
    });
    await act(async () => {
      fireEvent.mouseDown(canvas, { button: 0, clientX: 300, clientY: 180 });
      fireEvent.mouseUp(canvas, { button: 0, clientX: 300, clientY: 180 });
    });
    const pick1 = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(pick1.type).toBe("pick");

    // Escape cancels the in-flight pick and notifies backend once
    await act(async () => {
      fireEvent.keyDown(window, { key: "Escape" });
    });
    expect(JSON.parse(ws.sent[ws.sent.length - 1])).toEqual({ type: "set_highlight", highlight: null });

    // Late pick_ack #1 arrives -> MUST be ignored and not resurrect local-highlight-bar
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "pick_ack",
          ok: true,
          requestSeq: pick1.requestSeq,
          frameId: 12,
          generation: 4,
          pick: {
            name: "OldTree",
            fullName: "Workspace.Forest.OldTree",
            instanceId: "gc_old_tree",
            box: { u1: 0.1, v1: 0.1, u2: 0.3, v2: 0.4 },
          },
        }),
      });
    });
    expect(screen.queryByTestId("local-highlight-bar")).toBeNull();
    expect(screen.queryByTestId("local-highlight-box")).toBeNull();
  });

  it("B2-01 (frame-race): accepts same-generation pick_ack after newer frame/seq/hash renders", async () => {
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
          type: "frame_meta",
          frameId: 7,
          generation: 2,
          sourceSequence: 7,
          frameHash: "hash_7",
          imageSizePx: [640, 360],
        }),
      });
      ws.onmessage?.({ data: new Blob([new Uint8Array([1, 2, 3])], { type: "image/jpeg" }) });
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });

    const canvas = document.querySelector("canvas")!;
    canvas.getBoundingClientRect = () => ({
      left: 0, top: 0, right: 640, bottom: 360, width: 640, height: 360, x: 0, y: 0, toJSON: () => ({}),
    });
    await act(async () => {
      fireEvent.mouseDown(canvas, { button: 0, clientX: 320, clientY: 180 });
      fireEvent.mouseUp(canvas, { button: 0, clientX: 320, clientY: 180 });
    });
    const pickSent = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(pickSent.type).toBe("pick");

    // Same generation frame 8 arrives and renders before frame 7 pick_ack returns (frame-race.patch scenario).
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "frame_meta",
          frameId: 8,
          generation: 2,
          sourceSequence: 8,
          frameHash: "hash_8",
          imageSizePx: [640, 360],
        }),
      });
      ws.onmessage?.({ data: new Blob([new Uint8Array([4, 5, 6])], { type: "image/jpeg" }) });
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });

    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "pick_ack",
          ok: true,
          requestSeq: pickSent.requestSeq,
          selectionSynced: false,
          frameId: 7,
          renderedFrameSeq: 1,
          frameHash: "hash_7",
          generation: 2,
          pick: {
            pickId: "pick_2_race",
            name: "雨夜松树_10",
            fullName: "Workspace.Forest.雨夜松树_10",
            outerModel: "Workspace.Forest",
            outerBox: { u1: 0.2, v1: 0.25, u2: 0.45, v2: 0.65 },
            box: { u1: 0.2, v1: 0.25, u2: 0.45, v2: 0.65 },
          },
        }),
      });
    });

    expect(screen.getByTestId("local-highlight-bar")).toBeTruthy();
    expect(screen.getByTestId("local-highlight-box")).toBeTruthy();
    expect(screen.getByTestId("local-highlight-box").style.left).toBe("20%");
    expect(screen.getByTestId("local-highlight-target").textContent).toContain("Workspace.Forest");
  });

  it("B2-01: rapid multi-click keeps only latest requestSeq, cross-generation clears, and server reject clears", async () => {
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
        data: JSON.stringify({ type: "frame_meta", frameId: 20, generation: 5, sourceSequence: 20, imageSizePx: [640, 360] }),
      });
      ws.onmessage?.({ data: new Blob([new Uint8Array([1])], { type: "image/jpeg" }) });
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });

    const canvas = document.querySelector("canvas")!;
    canvas.getBoundingClientRect = () => ({
      left: 0, top: 0, right: 640, bottom: 360, width: 640, height: 360, x: 0, y: 0, toJSON: () => ({}),
    });

    // Rapid click #1 then click #2
    await act(async () => {
      fireEvent.mouseDown(canvas, { button: 0, clientX: 100, clientY: 180 });
      fireEvent.mouseUp(canvas, { button: 0, clientX: 100, clientY: 180 });
    });
    const pick1 = JSON.parse(ws.sent[ws.sent.length - 1]);

    await act(async () => {
      fireEvent.mouseDown(canvas, { button: 0, clientX: 400, clientY: 180 });
      fireEvent.mouseUp(canvas, { button: 0, clientX: 400, clientY: 180 });
    });
    const pick2 = JSON.parse(ws.sent[ws.sent.length - 1]);
    expect(pick2.requestSeq).toBeGreaterThan(pick1.requestSeq);

    // Late ack for click #1 MUST be ignored without cancelling click #2
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "pick_ack",
          ok: true,
          requestSeq: pick1.requestSeq,
          frameId: 20,
          generation: 5,
          pick: { name: "First", fullName: "Workspace.First", box: { u1: 0.1, v1: 0.1, u2: 0.2, v2: 0.2 } },
        }),
      });
    });
    expect(screen.queryByTestId("local-highlight-bar")).toBeNull();

    // Ack for click #2 wins
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "pick_ack",
          ok: true,
          requestSeq: pick2.requestSeq,
          frameId: 20,
          generation: 5,
          pick: { name: "Second", fullName: "Workspace.Second", box: { u1: 0.5, v1: 0.2, u2: 0.7, v2: 0.6 } },
        }),
      });
    });
    expect(screen.getByTestId("local-highlight-target").textContent).toContain("Workspace.Second");

    // Server rejection on a new click clears existing highlight
    await act(async () => {
      fireEvent.mouseDown(canvas, { button: 0, clientX: 500, clientY: 180 });
      fireEvent.mouseUp(canvas, { button: 0, clientX: 500, clientY: 180 });
    });
    const pick3 = JSON.parse(ws.sent[ws.sent.length - 1]);
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "pick_ack",
          ok: false,
          requestSeq: pick3.requestSeq,
          frameId: 20,
          generation: 5,
          error: "TARGET_LOST",
        }),
      });
    });
    expect(screen.queryByTestId("local-highlight-bar")).toBeNull();
    expect(JSON.parse(ws.sent[ws.sent.length - 1])).toEqual({ type: "set_highlight", highlight: null });

    // Start click #4 in generation 5, then generation 6 frame arrives -> cancels click #4 & ignores late gen-5 ack
    await act(async () => {
      fireEvent.mouseDown(canvas, { button: 0, clientX: 300, clientY: 180 });
      fireEvent.mouseUp(canvas, { button: 0, clientX: 300, clientY: 180 });
    });
    const pick4 = JSON.parse(ws.sent[ws.sent.length - 1]);
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({ type: "frame_meta", frameId: 1, generation: 6, sourceSequence: 1, imageSizePx: [640, 360] }),
      });
      ws.onmessage?.({ data: new Blob([new Uint8Array([2])], { type: "image/jpeg" }) });
      resolveBitmap?.({ width: 640, height: 360, close: vi.fn() });
      await Promise.resolve();
    });
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: "pick_ack",
          ok: true,
          requestSeq: pick4.requestSeq,
          frameId: 20,
          generation: 5,
          pick: { name: "CrossGen", fullName: "Workspace.CrossGen", box: { u1: 0.2, v1: 0.2, u2: 0.4, v2: 0.4 } },
        }),
      });
    });
    expect(screen.queryByTestId("local-highlight-bar")).toBeNull();
  });
});
