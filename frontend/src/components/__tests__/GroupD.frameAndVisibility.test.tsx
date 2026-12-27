import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import {
  buildModelFrameAck,
  computeCanvasVisibility,
  validateModelFrame,
  type IncomingModelFrame,
} from "../../frameContract";
import { WebGamePreviewPane } from "../WebGamePreviewPane";
import type { WebPreviewState } from "../../types";

vi.mock("../../api", () => ({
  api: {
    getWebState: vi.fn().mockResolvedValue(null),
    startWebPreview: vi.fn().mockResolvedValue({ ok: true }),
    stopWebPreview: vi.fn().mockResolvedValue({ ok: true }),
    reloadWebPreview: vi.fn().mockResolvedValue({ ok: true }),
    setWebPreviewTakeover: vi.fn().mockResolvedValue({ ok: true }),
    takeoverWebPreview: vi.fn().mockResolvedValue({ ok: true }),
    openWebPreviewWindow: vi.fn().mockResolvedValue({ ok: true }),
    exportWebProject: vi.fn().mockResolvedValue({ ok: true }),
    openWebExportDir: vi.fn().mockResolvedValue({ ok: true }),
  },
}));

describe("Group D: Frame contract validation & real visibility ACK (C01, C02, D01, D11, D12)", () => {
  it("accepts step=0 init frame and direct step=1 frame (mesh.py compatibility)", () => {
    const baseFrame: IncomingModelFrame = {
      frameId: "f0",
      requestId: "req-1",
      runId: "run-1",
      turnId: "turn-1",
      callId: "call-1",
      projectId: "proj-1",
      sessionId: "sess-1",
      step: 0,
      seq: 0,
      parts: [],
    };
    const initRes = validateModelFrame(baseFrame, {
      activeProjectId: "proj-1",
      activeSessionId: "sess-1",
      activeRequestId: "req-1",
      liveBuild: null,
    });
    expect(initRes).toMatchObject({ ok: true, mode: "init", step: 0, turnId: "turn-1" });

    const directFirst = validateModelFrame(
      { ...baseFrame, frameId: "f1", step: 1, seq: 1, parts: [{ name: "Body" }] },
      {
        activeProjectId: "proj-1",
        activeSessionId: "sess-1",
        activeRequestId: "req-1",
        liveBuild: null,
      }
    );
    expect(directFirst).toMatchObject({ ok: true, mode: "direct_first", step: 1, turnId: "turn-1" });
  });

  it("rejects stale project, session, request, callId, duplicate step, and step gap", () => {
    const ctx = {
      activeProjectId: "proj-1",
      activeSessionId: "sess-1",
      activeRequestId: "req-1",
      liveBuild: { turnId: "turn-1", callId: "call-2", revision: "rev-1", step: 2, seq: 2 },
    };

    const base: IncomingModelFrame = {
      frameId: "fx",
      requestId: "req-1",
      runId: "run-1",
      turnId: "turn-1",
      callId: "call-2",
      projectId: "proj-1",
      sessionId: "sess-1",
      step: 3,
      seq: 3,
      parts: [{ name: "Roof" }],
    };

    expect(validateModelFrame({ ...base, projectId: "proj-old" }, ctx)).toMatchObject({ ok: false, code: "project_mismatch" });
    expect(validateModelFrame({ ...base, sessionId: "sess-old" }, ctx)).toMatchObject({ ok: false, code: "session_mismatch" });
    expect(validateModelFrame({ ...base, requestId: "req-old" }, ctx)).toMatchObject({ ok: false, code: "request_mismatch" });
    expect(validateModelFrame({ ...base, callId: "call-old", step: 1, seq: 1 }, ctx)).toMatchObject({ ok: false, code: "stale_call_id" });
    expect(validateModelFrame({ ...base, step: 2, seq: 2 }, ctx)).toMatchObject({ ok: false, code: "duplicate_or_stale_step" });
    expect(validateModelFrame({ ...base, step: 4, seq: 4 }, ctx)).toMatchObject({ ok: false, code: "step_gap" });
    expect(validateModelFrame({ ...base, frameId: "" }, ctx)).toMatchObject({ ok: false, code: "missing_frame_id" });
    expect(validateModelFrame({ ...base, step: 3, seq: 3 }, ctx)).toMatchObject({ ok: true, mode: "append", step: 3 });
  });

  it("never fakes visible=true for hidden, zero-size, inactive, occluded, or empty canvas", () => {
    const good = {
      ok: true,
      step: 1,
      hasNonEmptyContent: true,
      editorActive: true,
      documentVisibilityState: "visible",
      canvasMounted: true,
      canvasWidth: 640,
      canvasHeight: 480,
      rendererRendered: true,
      occluded: false,
    };
    expect(computeCanvasVisibility(good)).toEqual({ visible: true });
    expect(computeCanvasVisibility({ ...good, documentVisibilityState: "hidden" })).toEqual({
      visible: false,
      reason: "document_hidden",
    });
    expect(computeCanvasVisibility({ ...good, canvasWidth: 0 })).toEqual({
      visible: false,
      reason: "zero_size",
    });
    expect(computeCanvasVisibility({ ...good, editorActive: false })).toEqual({
      visible: false,
      reason: "editor_inactive",
    });
    expect(computeCanvasVisibility({ ...good, occluded: true })).toEqual({
      visible: false,
      reason: "occluded",
    });
    expect(computeCanvasVisibility({ ...good, hasNonEmptyContent: false })).toEqual({
      visible: false,
      reason: "empty_content",
    });
    expect(computeCanvasVisibility({ ...good, rendererRendered: false })).toEqual({
      visible: false,
      reason: "render_not_confirmed",
    });
  });

  it("builds model_frame_ack with complete identity and separated version fields", () => {
    const ack = buildModelFrameAck(
      {
        contractVersion: "2",
        frameId: "f1",
        requestId: "req-1",
        runId: "run-1",
        turnId: "turn-1",
        callId: "call-1",
        projectId: "proj-1",
        sessionId: "sess-1",
        draftId: "draft-1",
        draftVersion: "dv-2",
        contentDigest: "sha256:abc",
        batchDigest: "batch:01",
        deliveryMode: "streaming_incremental",
        step: 1,
        seq: 1,
      },
      {
        requestId: "req-1",
        turnId: "turn-1",
        renderRevision: "rev-render-9",
        ok: true,
        visible: true,
      }
    );
    expect(ack).toMatchObject({
      type: "model_frame_ack",
      contractVersion: "2",
      frameId: "f1",
      callId: "call-1",
      projectId: "proj-1",
      sessionId: "sess-1",
      draftId: "draft-1",
      draftVersion: "dv-2",
      draftVersionState: "assigned",
      contentDigest: "sha256:abc",
      renderRevision: "rev-render-9",
      revision: "rev-render-9",
      batchDigest: "batch:01",
      deliveryMode: "streaming_incremental",
      ok: true,
      visible: true,
    });
  });

  it("enforces strict v2 checks and supports steer re-init on a new callId at step=0 seq=0", () => {
    const ctx = {
      activeProjectId: "p",
      activeSessionId: "s",
      activeRequestId: "r",
      liveBuild: { turnId: "t", callId: "c1", step: 1, seq: 1, draftId: "d1", revision: "r1" },
    };
    const base: IncomingModelFrame = {
      type: "model_frame",
      contractVersion: "2",
      frameId: "f2",
      requestId: "r",
      projectId: "p",
      sessionId: "s",
      editor: "workbench",
      turnId: "t",
      runId: "t",
      callId: "c1",
      target: { draftId: "d1" },
      draftId: "d1",
      baseRevision: "r1",
      contentDigest: "h2",
      step: 2,
      seq: 2,
      parts: [{ name: "next" }],
    };

    expect(validateModelFrame(base, ctx)).toMatchObject({ ok: true, mode: "append", step: 2, seq: 2 });
    expect(validateModelFrame({ ...base, seq: 9 }, ctx)).toMatchObject({ ok: false, code: "seq_gap" });
    expect(validateModelFrame({ ...base, seq: "bad" as unknown as number }, ctx)).toMatchObject({ ok: false, code: "seq_invalid" });
    expect(validateModelFrame({ ...base, draftId: "wrong" }, ctx)).toMatchObject({ ok: false, code: "draft_mismatch" });
    expect(validateModelFrame({ ...base, requestId: undefined }, ctx)).toMatchObject({ ok: false, code: "missing_request" });
    expect(validateModelFrame({ ...base, editor: "vfx" }, ctx)).toMatchObject({ ok: false, code: "wrong_editor" });
    expect(validateModelFrame({ ...base, contentDigest: undefined }, ctx)).toMatchObject({ ok: false, code: "missing_digest" });
    expect(validateModelFrame({ ...base, step: 1, seq: 1 }, { ...ctx, liveBuild: null })).toMatchObject({
      ok: false,
      code: "v2_direct_first",
    });

    // Steer-triggered new callId in same activeRequestId may re-init cleanly from step=0, seq=0
    expect(
      validateModelFrame(
        { ...base, frameId: "f0-new", callId: "c2", draftId: "d2", target: { draftId: "d2" }, step: 0, seq: 0, parts: [] },
        ctx
      )
    ).toMatchObject({ ok: true, mode: "init", step: 0, seq: 0, reinitializedForNewCall: true });

    // Unsaved draft ACK explicitly carries draftVersionState="unassigned" and editor
    const unassignedAck = buildModelFrameAck(
      { ...base, draftVersion: "", editor: "workbench" },
      { requestId: "r", turnId: "t", renderRevision: "r2", ok: true, visible: true }
    );
    expect(unassignedAck).toMatchObject({
      editor: "workbench",
      draftVersion: "",
      draftVersionState: "unassigned",
    });
  });
});

describe("Group D: Web preview takeover non-interruption & build failure preservation (D07)", () => {
  afterEach(() => {
    cleanup();
  });

  it("does not force-reload iframe during user takeover and shows 新版本可用（点击刷新）", () => {
    const state1: WebPreviewState = {
      projectId: "proj-web",
      running: true,
      url: "http://127.0.0.1:48123/",
      lifecycleGen: 1,
      artifactId: "art-v1",
      sourceRevision: "rev-1111",
      currentSourceRevision: "rev-1111",
      inputOwner: "user",
      inputEpoch: 2,
      stale: false,
      pageConnected: true,
    };

    const { rerender } = render(
      <WebGamePreviewPane
        projectId="proj-web"
        webState={state1}
        onStateChange={vi.fn()}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    const iframeBefore = screen.getByTestId("web-preview-iframe") as HTMLIFrameElement;
    const initialSrc = iframeBefore.src;

    // Background rebuild finishes with new lifecycleGen and artifact while user is playing
    const state2: WebPreviewState = {
      ...state1,
      lifecycleGen: 2,
      artifactId: "art-v2",
      sourceRevision: "rev-2222",
      currentSourceRevision: "rev-2222",
      stale: false,
    };
    rerender(
      <WebGamePreviewPane
        projectId="proj-web"
        webState={state2}
        onStateChange={vi.fn()}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    const iframeAfter = screen.getByTestId("web-preview-iframe") as HTMLIFrameElement;
    expect(iframeAfter.src).toBe(initialSrc);
    expect(screen.getByTestId("web-new-version-badge").textContent).toContain("新版本可用（点击刷新）");

    // Clicking the badge switches explicitly to the new build
    fireEvent.click(screen.getByTestId("web-new-version-badge"));
    expect((screen.getByTestId("web-preview-iframe") as HTMLIFrameElement).src).not.toBe(initialSrc);
  });

  it("keeps playable preview alive when lastBuildError occurs and releases takeover on Escape", async () => {
    const onReturnToChat = vi.fn();
    const state: WebPreviewState = {
      projectId: "proj-web",
      running: true,
      url: "http://127.0.0.1:48123/",
      lifecycleGen: 1,
      artifactId: "art-v1",
      sourceRevision: "rev-1111",
      currentSourceRevision: "rev-2222",
      inputOwner: "user",
      inputEpoch: 3,
      stale: true,
      lastBuildError: "SyntaxError: unexpected token",
    };

    render(
      <WebGamePreviewPane
        projectId="proj-web"
        webState={state}
        onStateChange={vi.fn()}
        onReturnToChat={onReturnToChat}
        onToast={vi.fn()}
      />
    );

    expect(screen.getByTestId("web-build-error-banner").textContent).toContain("已保留上一版可运行预览");
    expect(screen.getByTestId("web-preview-iframe")).toBeTruthy();

    await act(async () => {
      fireEvent.keyDown(window, { key: "Escape" });
    });
    expect(onReturnToChat).toHaveBeenCalledTimes(1);
  });

  it("shows 新版本可用（点击刷新） when backend reports newBuildAvailable=true during takeover", () => {
    const state = {
      projectId: "proj-web",
      running: true,
      url: "http://127.0.0.1:48123/",
      lifecycleGen: 1,
      artifactId: "art-v1",
      sourceRevision: "rev-1111",
      currentSourceRevision: "rev-1111",
      inputOwner: "user",
      inputEpoch: 4,
      stale: true,
      newBuildAvailable: true,
    } as WebPreviewState;

    render(
      <WebGamePreviewPane
        projectId="proj-web"
        webState={state}
        onStateChange={vi.fn()}
        onReturnToChat={vi.fn()}
        onToast={vi.fn()}
      />
    );

    expect(screen.getByTestId("web-new-version-badge").textContent).toContain("新版本可用（点击刷新）");
    expect(screen.getByTestId("web-preview-iframe")).toBeTruthy();
  });
});
