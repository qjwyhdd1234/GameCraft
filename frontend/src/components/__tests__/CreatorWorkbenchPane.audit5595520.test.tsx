/**
 * Behavioral UI regression baseline for GameCraft 5595520 (v0.10.3-fix) re-audit:
 * - P0-01: Switching from Studio lamp -> parametric tree -> lantern demo (or re-pulling lamp)
 *          MUST NOT submit stale `tree-1` draft on any generic action button.
 * - P2-01: Replaces static source-string checks with real React component clicks,
 *          fetch interception, out-of-order async responses, and 0-miswrite assertions.
 */
import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";

// Stub WebGL canvas only; keep all CreatorWorkbenchPane state, handlers, and buttons 100% real.
vi.mock("../RenderStage3D", async () => {
  const actual = await vi.importActual<typeof import("../RenderStage3D")>("../RenderStage3D");
  return {
    ...actual,
    RenderStage3D: (props: any) => {
      React.useEffect(() => {
        if (props.onRendered) props.onRendered(props.parts || []);
      }, [props.parts]);
      return React.createElement("div", { "data-testid": "mock-stage-3d" }, props.title || "stage");
    },
  };
});

import { CreatorWorkbenchPane } from "../CreatorWorkbenchPane";

type CapturedCall = { url: string; method: string; body: any };

function makeFetchMock(captured: CapturedCall[]) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method || "GET").toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    captured.push({ url, method, body });

    const jsonResp = (payload: any, ok = true) =>
      ({
        ok,
        status: ok ? 200 : 400,
        json: async () => payload,
      }) as Response;

    if (url.includes("/api/workbench/studio-mesh-snapshot")) {
      return jsonResp({
        ok: true,
        objectId: "previous-lamp",
        path: "Workspace.Camp.WindLantern",
        name: "WindLantern",
        className: "Model",
        isSingleMesh: false,
        partCount: 2,
        parts: [
          { name: "LampPost", shape: "cylinder", pos: [0, 2, 0], size: [0.4, 4, 0.4], color: "#334155" },
          { name: "LampHead", shape: "block", pos: [0, 4.5, 0], size: [1, 1, 1], color: "#fde047" },
        ],
        sockets: [{ name: "lantern_flame", offset: [0, 4.5, 0] }],
      });
    }
    if (url.includes("/api/workbench/assets/tree/configure")) {
      return jsonResp({
        ok: true,
        draft: { draftId: "tree-1", versionId: "ver_tree_1", name: "ParametricPine", proceduralType: "tree" },
        recipe: { species: "pine", trunkHeight: 9.5, trunkRadius: 0.48, trunkCurve: 0.18, lodLevel: 0, seed: 42 },
        activeLod: { level: 0, label: "LOD0", estimatedTris: 2000, actualPreviewTris: 444, robloxCompliant: true, strategy: "full" },
        parts: [{ name: "Trunk", shape: "cylinder", pos: [0, 4, 0], size: [0.8, 8, 0.8], color: "#5c4033" }],
        sockets: [{ name: "Socket_Canopy", offset: [0, 6, 0] }],
      });
    }
    if (url.includes("/api/workbench/assets/tree/presets")) {
      return jsonResp({ ok: true, presets: [{ id: "pine", label: "古松" }, { id: "maple", label: "红枫" }] });
    }
    if (url.includes("/api/workbench/assets")) {
      if (method === "GET") return jsonResp({ ok: true, drafts: [] });
      return jsonResp({ ok: true, replacementId: "rep_1" });
    }
    if (url.includes("/api/workbench/flow/")) {
      return jsonResp({ ok: true, assetId: "asset_1" });
    }
    return jsonResp({ ok: true, assets: [], presets: [], state: { batches: [] } });
  });
}

describe("CreatorWorkbenchPane 5595520 Re-Audit Behavioral Baseline (P0-01 / P2-01)", () => {
  let captured: CapturedCall[];
  const origFetch = globalThis.fetch;

  beforeEach(() => {
    captured = [];
    globalThis.fetch = makeFetchMock(captured) as any;
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = origFetch;
  });

  it("P0-01: switching lamp -> forest tree -> lantern demo must NEVER submit stale tree-1 on generic buttons", async () => {
    const agentRef = React.createRef<any>();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="project-A"
        session="sess-1"
        pick={null}
        connected={true}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    // 1. Pull Studio selected lamp (previous-lamp)
    fireEvent.click(screen.getByRole("button", { name: "拉取 Studio 选中" }));
    await waitFor(() => expect(captured.some((c) => c.url.includes("studio-mesh-snapshot"))).toBe(true));

    // 2. Create parametric forest tree (tree-1)
    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => expect(captured.some((c) => c.url.includes("/tree/configure"))).toBe(true));

    // 3. Switch back to lantern demo preview
    fireEvent.click(screen.getByRole("button", { name: "风灯" }));

    // Clear log and try clicking all generic action buttons while lantern demo is shown
    captured.length = 0;

    for (const label of ["入库投放地图", "撒播进地图", "写回地图"]) {
      const btn = screen.getByRole("button", { name: label });
      if (!btn.hasAttribute("disabled")) {
        fireEvent.click(btn);
      }
    }

    // Enter lamp ID and try "应用并替换回实机"
    const idInput = screen.getByLabelText("目标物件 ID");
    fireEvent.change(idInput, { target: { value: "previous-lamp" } });
    const applyBtn = screen.getByRole("button", { name: "应用并替换回实机" });
    if (!applyBtn.hasAttribute("disabled")) {
      fireEvent.click(applyBtn);
    }

    // Wait a tick for any async handlers
    await new Promise((r) => setTimeout(r, 30));

    const staleTreeWrites = captured.filter(
      (c) =>
        (c.url.includes("/api/workbench/flow/promote-to-map") ||
          c.url.includes("/api/workbench/flow/writeback") ||
          c.url.includes("/api/workbench/assets/replace-in-place")) &&
        c.body?.draftId === "tree-1"
    );

    expect(
      staleTreeWrites,
      `Stale tree-1 draft was submitted while lantern demo was active: ${JSON.stringify(staleTreeWrites)}`
    ).toHaveLength(0);
  });

  it("P0-01b: re-pulling Studio lamp and selecting '替换选中同类' must NEVER submit stale tree-1", async () => {
    const agentRef = React.createRef<any>();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="project-A"
        session="sess-1"
        pick={null}
        connected={true}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    // 1. Create forest tree (tree-1)
    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => expect(captured.some((c) => c.url.includes("/tree/configure"))).toBe(true));

    // 2. Re-pull Studio lamp (previous-lamp)
    fireEvent.click(screen.getByRole("button", { name: "拉取 Studio 选中" }));
    await waitFor(() => expect(captured.some((c) => c.url.includes("studio-mesh-snapshot"))).toBe(true));

    // 3. Switch scope to selected_references ("替换选中同类") and click apply
    const scopeSelect = screen.getByDisplayValue("仅替换当前物件");
    fireEvent.change(scopeSelect, { target: { value: "selected_references" } });

    captured.length = 0;
    const applyBtn = screen.getByRole("button", { name: "应用并替换回实机" });
    if (!applyBtn.hasAttribute("disabled")) {
      fireEvent.click(applyBtn);
    }
    await new Promise((r) => setTimeout(r, 30));

    const staleWrites = captured.filter(
      (c) => c.url.includes("/api/workbench/assets/replace-in-place") && c.body?.draftId === "tree-1"
    );
    expect(
      staleWrites,
      `Re-pulled lamp submitted stale tree-1 draft on selected_references: ${JSON.stringify(staleWrites)}`
    ).toHaveLength(0);
  });

  it("v0.10.5 P1-08: displays actualPreviewTris instead of inflated estimatedTris", async () => {
    const agentRef = React.createRef<any>();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="project-A"
        session="sess-1"
        pick={null}
        connected={true}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => expect(captured.some((c) => c.url.includes("/tree/configure"))).toBe(true));
    await waitFor(() => expect(screen.getByText(/预览 444 面/)).toBeTruthy());
  });

  it("v0.10.5 P1-05: treeUpdating disables promote/writeback while in-flight and recovers cleanly on error", async () => {
    let rejectTree!: (e: any) => void;
    let firstTree = true;
    const baseMock = makeFetchMock(captured);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/workbench/assets/tree/configure") && !firstTree) {
        return new Promise<Response>((_, rej) => {
          rejectTree = rej;
        });
      }
      if (url.includes("/api/workbench/assets/tree/configure")) {
        firstTree = false;
      }
      return baseMock(input, init);
    }) as any;

    const agentRef = React.createRef<any>();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="project-A"
        session="sess-1"
        pick={null}
        connected={true}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "森林树" }));
    await waitFor(() => expect(screen.getByText(/预览 444 面/)).toBeTruthy());

    // Trigger a second tree update (species switch or LOD) that hangs then fails
    const lodBtn = screen.getByRole("button", { name: "LOD2" });
    fireEvent.click(lodBtn);

    const promoteBtn = screen.getByRole("button", { name: "入库投放地图" });
    await waitFor(() => expect(promoteBtn.hasAttribute("disabled")).toBe(true));

    // Reject the in-flight request -> buttons MUST recover (not stay stuck disabled)
    rejectTree(new Error("network_error"));
    await waitFor(() => expect(promoteBtn.hasAttribute("disabled")).toBe(false));
  });
});
