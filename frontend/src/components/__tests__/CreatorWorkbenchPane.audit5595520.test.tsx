/**
 * Behavioral UI regression baseline for GameCraft 5595520 (v0.10.3-fix) re-audit:
 * - P0-01: Switching from Studio lamp -> saved tree -> saved lantern (or re-pulling lamp)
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
    if (url.endsWith("/assets/tree-1/draft") || url.endsWith("/assets/lamp-1/draft")) {
      const tree = url.includes("tree-1");
      return jsonResp({ok:true, draft:{
        draftId:tree ? "tree-1" : "lamp-1", versionId:"ver_1", name:tree ? "SavedTree" : "SavedLamp",
        parts:[{name:tree ? "Trunk" : "Post",shape:"cylinder",pos:[0,4,0],size:[0.8,8,0.8],color:"#5c4033"}]
      }});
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

  const pane = (id?: string) => <CreatorWorkbenchPane tab="workbench" project="project-A" session="sess-1"
    pick={null} connected={true} live={false} onLive={()=>{}} onTabChange={()=>{}}
    agentRef={React.createRef()} onClose={()=>{}} draftRequest={id ? {draftId:id} as any : null} />;

  it("opens local drafts outside Roblox without presenting Studio write or pull controls", async () => {
    const leaveGuardRef = React.createRef<() => string>();
    render(React.cloneElement(pane("tree-1"), { studioEnabled: false, leaveGuardRef }));
    await screen.findByText("SavedTree");
    expect(screen.getByTestId("wb-draft-ref").getAttribute("data-draft-id")).toBe("tree-1");
    expect(screen.getByTestId("wb-draft-ref").textContent).toBe("本地草稿已保存");
    expect(screen.getByRole("button", { name: "保存为草稿" })).toBeTruthy();
    expect(leaveGuardRef.current?.()).toBe("");
    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    expect(leaveGuardRef.current?.()).toContain("未保存");
    fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    expect(leaveGuardRef.current?.()).toBe("");
    for (const name of ["拉取 Studio 选中", "实机对比", "入库并前往地图", "入库投放地图", "撒播进地图", "写回地图"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it("switches between saved models without submitting a stale tree draft", async () => {
    const {rerender} = render(pane("tree-1"));
    await screen.findByText("SavedTree");
    rerender(pane("lamp-1"));
    await screen.findByText("SavedLamp");

    // Clear log and try clicking all generic action buttons while saved lantern is shown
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
      `Stale tree-1 draft was submitted while saved lantern was active: ${JSON.stringify(staleTreeWrites)}`
    ).toHaveLength(0);
  });

  it("re-pulling a Studio lamp never submits stale tree-1", async () => {
    render(pane("tree-1"));
    await screen.findByText("SavedTree");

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

  it("does not fetch preset catalogs or preload an example", async () => {
    render(pane());
    await screen.findByText("空白画布");
    expect(captured.some(c=>c.url.includes("/tree/") || c.url.includes("parametric-prop"))).toBe(false);
    expect(screen.queryByLabelText("PBR材质预设")).toBeNull();
  });

  it("blocks map writeback until a pending draft switch resolves and recovers on failure", async () => {
    let rejectLoad!: (e: Error) => void;
    const base = makeFetchMock(captured);
    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/assets/lamp-1/draft")) return new Promise<Response>((_,reject)=>{rejectLoad=reject;});
      return base(input,init);
    }) as any;
    const {rerender} = render(pane("tree-1"));
    await screen.findByText("SavedTree");
    const promote = screen.getByRole("button",{name:"入库投放地图"});
    expect(promote.hasAttribute("disabled")).toBe(false);
    rerender(pane("lamp-1"));
    await waitFor(()=>expect(promote.hasAttribute("disabled")).toBe(true));
    rejectLoad(new Error("network_error"));
    await waitFor(()=>expect(promote.hasAttribute("disabled")).toBe(false));
    expect(screen.getByText("SavedTree")).toBeTruthy();
  });
});
