import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../RenderStage3D", async () => {
  const actual = await vi.importActual<typeof import("../RenderStage3D")>("../RenderStage3D");
  return {
    ...actual,
    RenderStage3D: (props: any) => {
      React.useEffect(() => {
        if (props.onRendered) props.onRendered(props.parts || []);
      }, [props.parts]);
      return React.createElement(
        "div",
        {
          "data-testid": "mock-stage-3d",
          "data-part-count": String((props.parts || []).length),
          "data-part-names": (props.parts || []).map((p: any) => p.name).join(","),
        },
        props.title || "stage"
      );
    },
  };
});

import { CreatorWorkbenchPane } from "../CreatorWorkbenchPane";

type CapturedCall = { url: string; method: string; body: any; rawBody?: string };

function makeTreeFetchMock(captured: CapturedCall[], serverOverlays: Record<string, any> = {}) {
  let versionCounter = 1;
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method || "GET").toUpperCase();
    const rawBody = init?.body ? String(init.body) : undefined;
    const body = rawBody ? JSON.parse(rawBody) : undefined;
    captured.push({ url, method, body, rawBody });

    const jsonResp = (payload: any, ok = true, status = 200) =>
      ({ ok, status: ok ? status : 400, json: async () => payload }) as Response;

    if (url.includes("/manual-overlay")) {
      const did = url.match(/\/assets\/([^/]+)\/manual-overlay/)?.[1] || "tree-1";
      if (method === "GET") {
        const ov = serverOverlays[did] || { added: [], overrides: {}, removed: [] };
        const hasChanges = Boolean(ov.added?.length || ov.removed?.length || Object.keys(ov.overrides || {}).length);
        return jsonResp({ ok: true, draftId: did, overlay: ov, hasChanges });
      }
      if (method === "PUT") {
        const ov = body?.overlay || body || { added: [], overrides: {}, removed: [] };
        serverOverlays[did] = ov;
        return jsonResp({ ok: true, draftId: did, overlay: ov, hasChanges: true });
      }
      if (method === "DELETE") {
        serverOverlays[did] = { added: [], overrides: {}, removed: [] };
        return jsonResp({ ok: true, draftId: did, overlay: serverOverlays[did], hasChanges: false });
      }
    }

    if (url.includes("/api/workbench/assets/tree/configure")) {
      const lod = body?.lodLevel ?? 0;
      return jsonResp({
        ok: true,
        draft: { draftId: "tree-1", versionId: `v1-lod${lod}`, name: "PineTree", proceduralType: "tree" },
        recipe: { species: "pine", trunkHeight: 9.5, trunkRadius: 0.48, trunkCurve: 0.18, lodLevel: lod, seed: 42 },
        activeLod: { level: lod, label: `LOD${lod}`, estimatedTris: 120, actualPreviewTris: 12, robloxCompliant: true, strategy: "base" },
        parts: [{ name: "Bodyblock", shape: "block", pos: [0, 2, 0], size: [1, 4, 1], color: "#5c4033" }],
        sockets: [{ name: "Socket_Canopy", offset: [0, 4, 0] }],
      });
    }
    if (url.includes("/versions/save") && method === "POST") {
      versionCounter += 1;
      const vid = `v${versionCounter}_saved`;
      const did = url.match(/\/assets\/([^/]+)\/versions\/save/)?.[1] || "tree-1";
      return jsonResp({
        ok: true,
        draftId: did,
        versionId: vid,
        version: { versionId: vid, versionNumber: versionCounter, label: body?.label || "autosave" },
        draft: {
          draftId: did,
          versionId: vid,
          name: "PineTree",
          parts: body?.parts || [],
        },
      });
    }
    if (url.includes("/api/workbench/flow/promote-to-map")) {
      return jsonResp({
        ok: true,
        assetId: "wb_tree-1",
        assetVersionId: "av_0123456789ab",
        draftId: body?.draftId,
        draftVersionId: body?.draftVersionId,
      });
    }
    if (url.includes("/api/workbench/flow/writeback")) {
      return jsonResp({
        ok: true,
        updatedObjectIds: ["obj_1"],
        draftId: body?.draftId,
        draftVersionId: body?.draftVersionId,
        assetVersionId: "av_0123456789ab",
      });
    }
    if (url.includes("/api/workbench/assets/") && url.includes("/export")) {
      return jsonResp({ ok: true, bundle: { parts: [] } });
    }
    if (url.includes("/api/workbench/assets/tree/presets")) {
      return jsonResp({ ok: true, presets: [{ id: "pine", label: "古松" }] });
    }
    if (url.includes("/api/map-editor/assets")) {
      return jsonResp({
        ok: true,
        assets: [{ assetId: "wb_tree-1", id: "wb_tree-1", name: "RedMaple", category: "nature", proceduralType: "tree" }],
      });
    }
    if (url.includes("/api/map-editor/scatter/estimate")) {
      const placements = Array.from({ length: 120 }, (_, i) => ({
        objectId: `p_${i}`,
        name: `Maple_${i}`,
        assetId: "wb_tree-1",
        assetVersionId: "av_frozen_maple_1",
        pos: [i % 12, 0, Math.floor(i / 12)],
        parts: Array.from({ length: 31 }, (_, j) => ({
          name: `Leaf_${j}`,
          shape: "block",
          pos: [0, j * 0.1, 0],
          size: [1, 1, 1],
          color: "#b91c1c",
        })),
      }));
      return jsonResp({
        ok: true,
        planId: "plan_frozen_123",
        assetVersions: { "wb_tree-1": "av_frozen_maple_1" },
        estimatedCount: 120,
        placements,
      });
    }
    if (url.includes("/api/map-editor/scatter/apply")) {
      return jsonResp({ ok: true, batchId: "batch_1", placedCount: 120 });
    }
    if (url.includes("/api/workbench/assets") && method === "GET") {
      return jsonResp({ ok: true, drafts: [] });
    }
    return jsonResp({ ok: true, assets: [], presets: [], state: { batches: [] } });
  });
}

describe("CreatorWorkbenchPane v0.10.8 (P1-06 manual overlay/autosave & P2-11 planId scatter)", () => {
  let captured: CapturedCall[];
  const origFetch = globalThis.fetch;

  beforeEach(() => {
    captured = [];
    window.localStorage.clear();
    globalThis.fetch = makeTreeFetchMock(captured) as any;
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = origFetch;
    window.localStorage.clear();
  });

  it("P1-06: auto-persists manually added part via /versions/save (preserving draftId) BEFORE promote-to-map", async () => {
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-p106-a"
        session="sess-1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    // 1. Load 1-part parametric tree draft (tree-1, v1-lod0)
    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => {
      expect(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count")).toBe("1");
    });
    expect(screen.queryByTestId("stage-dirty-indicator")).toBeNull();

    // 2. Manually add a part -> 2 parts, dirty indicator visible
    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    expect(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count")).toBe("2");
    expect(screen.getByTestId("stage-dirty-indicator")).toBeTruthy();

    // 3. Click "入库投放地图" directly without manually saving
    captured.length = 0;
    fireEvent.click(screen.getByRole("button", { name: "入库投放地图" }));

    await waitFor(() => {
      expect(captured.some((c) => c.url.includes("/api/workbench/flow/promote-to-map"))).toBe(true);
    });

    const saveIdx = captured.findIndex((c) => c.url.includes("/api/workbench/assets/tree-1/versions/save"));
    const promoteIdx = captured.findIndex((c) => c.url.includes("/api/workbench/flow/promote-to-map"));

    // Must call versions/save strictly before promote-to-map with BOTH parts & expectedVersionId
    expect(saveIdx).toBeGreaterThanOrEqual(0);
    expect(saveIdx).toBeLessThan(promoteIdx);
    expect(captured[saveIdx].body.expectedVersionId).toBe("v1-lod0");
    expect(captured[saveIdx].body.parts).toHaveLength(2);
    expect(captured[saveIdx].body.parts.map((p: any) => p.name)).toEqual(["Bodyblock", "Block"]);

    // Promote keeps same draftId (tree-1) and uses fresh versionId (v2_saved)
    expect(captured[promoteIdx].body.draftId).toBe("tree-1");
    expect(captured[promoteIdx].body.draftVersionId).toBe("v2_saved");
    expect(screen.queryByTestId("stage-dirty-indicator")).toBeNull();
  });

  it("P1-06: auto-persists dirty manual edits via /versions/save BEFORE writeback, preserving draftId and passing projectId", async () => {
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-p106-wb"
        session="sess-wb"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => expect(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count")).toBe("1"));

    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    captured.length = 0;
    fireEvent.click(screen.getByRole("button", { name: "写回地图" }));

    await waitFor(() => {
      expect(captured.some((c) => c.url.includes("/api/workbench/flow/writeback"))).toBe(true);
    });
    const saveIdx = captured.findIndex((c) => c.url.includes("/api/workbench/assets/tree-1/versions/save"));
    const wbIdx = captured.findIndex((c) => c.url.includes("/api/workbench/flow/writeback"));
    expect(saveIdx).toBeGreaterThanOrEqual(0);
    expect(saveIdx).toBeLessThan(wbIdx);
    expect(captured[wbIdx].body.draftId).toBe("tree-1");
    expect(captured[wbIdx].body.draftVersionId).toBe("v2_saved");
    expect(captured[wbIdx].body.projectId).toBe("proj-p106-wb");
  });

  it("P1-06: aborts promote-to-map when /versions/save rejects with stale_draft_version", async () => {
    const baseMock = makeTreeFetchMock(captured);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/versions/save")) {
        captured.push({ url, method: "POST", body: init?.body ? JSON.parse(String(init.body)) : undefined });
        return { ok: true, status: 200, json: async () => ({ ok: false, error: "stale_draft_version" }) } as Response;
      }
      return baseMock(input, init);
    }) as any;

    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-p106-fail"
        session="sess-2"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => expect(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count")).toBe("1"));

    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    captured.length = 0;
    fireEvent.click(screen.getByRole("button", { name: "入库投放地图" }));

    await waitFor(() => expect(captured.some((c) => c.url.includes("/versions/save"))).toBe(true));
    await new Promise((r) => setTimeout(r, 40));

    expect(captured.some((c) => c.url.includes("/api/workbench/flow/promote-to-map"))).toBe(false);
    expect(screen.getByTestId("stage-dirty-indicator")).toBeTruthy();
  });

  it("P1-06: preserves manual added/edited part overlays across LOD4 regeneration, undo, and component remount (reload)", async () => {
    const first = render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-p106-ov"
        session="sess-3"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => expect(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count")).toBe("1"));

    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    expect(screen.getByTestId("mock-stage-3d").getAttribute("data-part-names")).toBe("Bodyblock,Block");

    fireEvent.click(screen.getByRole("button", { name: /Bodyblock/ }));
    fireEvent.change(screen.getByLabelText("部件材质"), { target: { value: "Neon" } });

    fireEvent.click(screen.getByRole("button", { name: "LOD4" }));
    await waitFor(() => {
      expect(captured.some((c) => c.url.includes("/tree/configure") && c.body?.lodLevel === 4)).toBe(true);
    });
    await waitFor(() => {
      const stage = screen.getByTestId("mock-stage-3d");
      expect(stage.getAttribute("data-part-count")).toBe("2");
      expect(stage.getAttribute("data-part-names")).toBe("Bodyblock,Block");
    });

    // Base part override (Neon) and selection survive LOD4 regeneration
    expect((screen.getByLabelText("部件材质") as HTMLSelectElement).value).toBe("Neon");

    fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    expect(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count")).toBe("2");

    first.unmount();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-p106-ov"
        session="sess-3-reloaded"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => {
      const stage = screen.getByTestId("mock-stage-3d");
      expect(stage.getAttribute("data-part-count")).toBe("2");
      expect(stage.getAttribute("data-part-names")).toBe("Bodyblock,Block");
    });
  });

  it("P1-06: auto-persists dirty edits via /versions/save before export", async () => {
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-p106-exp"
        session="sess-4"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => expect(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count")).toBe("1"));

    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    captured.length = 0;
    fireEvent.click(screen.getByRole("button", { name: "导出往返包" }));

    await waitFor(() => {
      expect(captured.some((c) => c.url.includes("/export"))).toBe(true);
    });
    const saveIdx = captured.findIndex((c) => c.url.includes("/api/workbench/assets/tree-1/versions/save"));
    const exportIdx = captured.findIndex((c) => c.url.includes("/export"));
    expect(saveIdx).toBeGreaterThanOrEqual(0);
    expect(saveIdx).toBeLessThan(exportIdx);
    expect(captured[exportIdx].url).toContain("/api/workbench/assets/tree-1/export");
  });

  it("P2-11: scatter/apply sends lightweight planId + projectId + assetVersions WITHOUT expectedPlacements", async () => {
    render(
      <CreatorWorkbenchPane
        tab="map"
        project="proj-p211"
        session="sess-map"
        pick={null}
        connected={true}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "预览撒点" }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "写入 Studio" }).hasAttribute("disabled")).toBe(false);
    });

    captured.length = 0;
    fireEvent.click(screen.getByRole("button", { name: "写入 Studio" }));

    await waitFor(() => {
      expect(captured.some((c) => c.url.includes("/api/map-editor/scatter/apply"))).toBe(true);
    });

    const applyCall = captured.find((c) => c.url.includes("/api/map-editor/scatter/apply"))!;
    expect(applyCall.body).toEqual({
      planId: "plan_frozen_123",
      projectId: "proj-p211",
      assetVersions: { "wb_tree-1": "av_frozen_maple_1" },
    });
    expect("expectedPlacements" in applyCall.body).toBe(false);
    expect((applyCall.rawBody || "").length).toBeLessThan(512);
  });

  it("Phase 2 AI-Native: loads and persists server-side ManualPartOverlay across remount even when localStorage is EMPTY", async () => {
    const serverOverlays: Record<string, any> = {};
    globalThis.fetch = makeTreeFetchMock(captured, serverOverlays) as any;

    // 1. Mount, load tree, add manual part -> debounced PUT syncs to server
    const first = render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-p2-srv"
        session="sess-srv-1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => expect(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count")).toBe("1"));

    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    await waitFor(() => {
      expect(captured.some((c) => c.url.includes("/api/workbench/assets/tree-1/manual-overlay") && c.method === "PUT")).toBe(true);
    });
    expect(serverOverlays["tree-1"]?.added?.map((p: any) => p.name)).toEqual(["Block"]);

    // 2. Unmount AND WIPE localStorage completely (simulate different machine / cleared browser)
    first.unmount();
    window.localStorage.clear();

    // 3. Remount & reload same tree -> overlay MUST come back from GET /manual-overlay!
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-p2-srv"
        session="sess-srv-2"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );
    captured.length = 0;
    fireEvent.click(screen.getByRole("button", { name: "森林树" }));

    await waitFor(() => {
      expect(captured.some((c) => c.url.includes("/api/workbench/assets/tree-1/manual-overlay") && c.method === "GET")).toBe(true);
      const stage = screen.getByTestId("mock-stage-3d");
      expect(stage.getAttribute("data-part-count")).toBe("2");
      expect(stage.getAttribute("data-part-names")).toBe("Bodyblock,Block");
    });
  });
});
