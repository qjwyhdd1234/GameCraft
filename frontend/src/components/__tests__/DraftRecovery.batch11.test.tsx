/**
 * Batch 1.1 P1-02 frontend regression tests:
 * - Unified async draft recovery waits for real RenderStage3D confirmation before reporting success.
 * - Version drift and project mismatch fail honestly via onDraftHandled(request, result).
 * - agent.bind_draft keeps its strict payload.revision === revision guard intact.
 */
import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, waitFor, cleanup } from "@testing-library/react";
import type { DraftOpenResult, TurnDeliverable } from "../../types";

let autoConfirmRender = true;

vi.mock("../RenderStage3D", async () => {
  const actual = await vi.importActual<typeof import("../RenderStage3D")>("../RenderStage3D");
  return {
    ...actual,
    RenderStage3D: (props: any) => {
      React.useEffect(() => {
        if (autoConfirmRender && props.onRendered) {
          props.onRendered(props.parts || []);
        }
      }, [props.parts]);
      return React.createElement("div", { "data-testid": "mock-stage-3d" }, props.title || "stage");
    },
  };
});

import { CreatorWorkbenchPane, type StageAgent } from "../CreatorWorkbenchPane";

const SAMPLE_PARTS = [
  { name: "Body", shape: "block", pos: [0, 1, 0], size: [2, 2, 2], color: "#c84b31" },
  { name: "Roof", shape: "cone", pos: [0, 2.75, 0], size: [2.4, 1.5, 2.4], color: "#346751" },
];

function makeDraftFetchMock(draftPayload: Record<string, any>) {
  return vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const jsonResp = (payload: any, ok = true) =>
      ({ ok, status: ok ? 200 : 404, json: async () => payload }) as Response;
    if (url.includes("/api/workbench/assets/") && url.endsWith("/draft")) {
      return jsonResp({ ok: true, draft: draftPayload });
    }
    return jsonResp({ ok: true, drafts: [], assets: [], presets: [], state: { batches: [] } });
  });
}

describe("Batch 1.1 P1-02 Draft Recovery & Canvas Confirmation", () => {
  const origFetch = globalThis.fetch;

  beforeEach(() => {
    autoConfirmRender = true;
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = origFetch;
  });

  it("reports ok=true with verified draftId, versionId and partCount after real canvas render", async () => {
    globalThis.fetch = makeDraftFetchMock({
      draftId: "draft_ok_1",
      versionId: "ver_ok_1",
      projectId: "proj-A",
      name: "红色尖顶屋",
      parts: SAMPLE_PARTS,
    }) as any;

    const handled = vi.fn();
    const req: TurnDeliverable = {
      type: "model_3d",
      name: "红色尖顶屋",
      status: "saved_unbound",
      draftId: "draft_ok_1",
      draftVersionId: "ver_ok_1",
      projectId: "proj-A",
      sessionId: "sess-1",
      draftSaved: true,
      previewBound: false,
    };

    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-A"
        session="sess-1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
        draftRequest={req}
        onDraftHandled={handled}
      />
    );

    await waitFor(() => expect(handled).toHaveBeenCalledTimes(1));
    const [handledReq, result] = handled.mock.calls[0] as [TurnDeliverable, DraftOpenResult];
    expect(handledReq).toBe(req);
    expect(result).toEqual({
      ok: true,
      draftId: "draft_ok_1",
      versionId: "ver_ok_1",
      name: "红色尖顶屋",
      partCount: 2,
    });
  });

  it("reports version_mismatch when server draft version drifted", async () => {
    globalThis.fetch = makeDraftFetchMock({
      draftId: "draft_drift_1",
      versionId: "ver_newer_2",
      projectId: "proj-A",
      name: "红色尖顶屋",
      parts: SAMPLE_PARTS,
    }) as any;

    const handled = vi.fn();
    const req: TurnDeliverable = {
      type: "model_3d",
      name: "红色尖顶屋",
      status: "saved_unbound",
      draftId: "draft_drift_1",
      draftVersionId: "ver_old_1",
      projectId: "proj-A",
      sessionId: "sess-1",
      draftSaved: true,
      previewBound: false,
    };

    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-A"
        session="sess-1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
        draftRequest={req}
        onDraftHandled={handled}
      />
    );

    await waitFor(() => expect(handled).toHaveBeenCalledTimes(1));
    const [, result] = handled.mock.calls[0] as [TurnDeliverable, DraftOpenResult];
    expect(result.ok).toBe(false);
    expect(result.errorCode).toBe("version_mismatch");
  });

  it("reports project_mismatch when draft belongs to another project", async () => {
    globalThis.fetch = makeDraftFetchMock({
      draftId: "draft_proj_b",
      versionId: "ver_1",
      projectId: "proj-B",
      name: "其他工程模型",
      parts: SAMPLE_PARTS,
    }) as any;

    const handled = vi.fn();
    const req: TurnDeliverable = {
      type: "model_3d",
      name: "其他工程模型",
      status: "saved_unbound",
      draftId: "draft_proj_b",
      draftVersionId: "ver_1",
      projectId: "proj-A",
      sessionId: "sess-1",
      draftSaved: true,
      previewBound: false,
    };

    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-A"
        session="sess-1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
        draftRequest={req}
        onDraftHandled={handled}
      />
    );

    await waitFor(() => expect(handled).toHaveBeenCalledTimes(1));
    const [, result] = handled.mock.calls[0] as [TurnDeliverable, DraftOpenResult];
    expect(result.ok).toBe(false);
    expect(result.errorCode).toBe("project_mismatch");
  });

  it("preserves strict payload.revision guard on agent.bind_draft", async () => {
    globalThis.fetch = makeDraftFetchMock({
      draftId: "draft_ok_1",
      versionId: "ver_ok_1",
      projectId: "proj-A",
      name: "红色尖顶屋",
      parts: SAMPLE_PARTS,
    }) as any;

    const agentRef = React.createRef<StageAgent | null>();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-A"
        session="sess-1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    await waitFor(() => expect(agentRef.current).toBeTruthy());
    const res = await agentRef.current!("agent.bind_draft", {
      editor: "workbench",
      jobId: "job_1",
      draftId: "draft_ok_1",
      versionId: "ver_ok_1",
      // intentionally missing revision
    });
    expect(res.ok).toBe(false);
    expect(String(res.error || "")).toContain("画布已修改");
  });
});
