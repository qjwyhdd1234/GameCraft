import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { CreatorWorkbenchPane } from "../CreatorWorkbenchPane";

vi.mock("../RenderStage3D", () => ({
  RenderStage3D: () => <div data-testid="mock-stage-3d" />,
}));

describe("CreatorWorkbenchPane Batch 3.3.1 single-item undo", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders per-object undo buttons and calls /api/map-editor/undo-batch-item", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/map-editor/state")) {
        return new Response(
          JSON.stringify({
            ok: true,
            state: {
              batches: [
                {
                  batchId: "maptx_single_1",
                  label: "放置火盆",
                  status: "committed",
                  meta: { projectId: "proj_a" },
                  objectIds: ["gc_obj_1", "gc_obj_2"],
                  removedIds: ["gc_obj_2"],
                  instanceRefs: [
                    { objectId: "gc_obj_1", name: "Brazier_A" },
                    { objectId: "gc_obj_2", name: "Brazier_B" },
                  ],
                },
              ],
              terrainHistory: [],
            },
            assets: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/map-editor/undo-batch-item")) {
        return new Response(
          JSON.stringify({ ok: true, status: "undone", objectId: "gc_obj_1" }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ ok: true, drafts: [], presets: [], entities: [], subcategories: [] }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <CreatorWorkbenchPane
        project="proj_a"
        pick={null}
        connected={true}
        live={false}
        onLive={() => {}}
        onClose={() => {}}
        tab="map"
        onTabChange={() => {}}
        agentRef={{ current: null }}
      />,
    );

    const btnA = (await screen.findByRole("button", { name: "单独撤销 Brazier_A" })) as HTMLButtonElement;
    const btnB = screen.getByRole("button", { name: "单独撤销 Brazier_B" }) as HTMLButtonElement;
    expect(btnA.disabled).toBe(false);
    expect(btnB.disabled).toBe(true);

    fireEvent.click(btnA);

    await waitFor(() => {
      const undoCall = fetchMock.mock.calls.find(([u]) => String(u).includes("/api/map-editor/undo-batch-item"));
      expect(undoCall).toBeTruthy();
      const body = JSON.parse(String(undoCall?.[1]?.body || "{}"));
      expect(body).toEqual({
        batchId: "maptx_single_1",
        objectId: "gc_obj_1",
        projectId: "proj_a",
      });
    });
  });
});
