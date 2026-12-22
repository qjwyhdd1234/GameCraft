import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const stageStats = vi.hoisted(() => ({ mounts: 0, unmounts: 0 }));

vi.mock("../RenderStage3D", async () => {
  const actual = await vi.importActual<typeof import("../RenderStage3D")>("../RenderStage3D");
  return {
    ...actual,
    RenderStage3D: (props: any) => {
      React.useEffect(() => {
        stageStats.mounts += 1;
        return () => {
          stageStats.unmounts += 1;
        };
      }, []);
      React.useEffect(() => {
        if (props.onRendered) props.onRendered(props.parts || []);
      }, [props.parts]);
      return React.createElement(
        "div",
        {
          "data-testid": `mock-stage-${props.mode}`,
          "data-part-count": String((props.parts || []).length),
          "data-part-names": (props.parts || []).map((p: any) => p.name).join(","),
          "data-roof-color": String((props.parts || []).find((p: any) => p.name === "RoofFront")?.color || ""),
        },
        props.title || "stage"
      );
    },
  };
});

import { CreatorWorkbenchPane, buildActionFailureInfo } from "../CreatorWorkbenchPane";

type CallRec = { url: string; method: string; body: any };

function makeR1MockFetch(captured: CallRec[]) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method || "GET").toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    captured.push({ url, method, body });

    const jsonResp = (payload: any, ok = true) =>
      ({ ok, status: ok ? 200 : 400, json: async () => payload }) as Response;

    if (url.includes("/api/workbench/vfx/mounts") && method === "GET") {
      return jsonResp({ ok: true, mounts: [] });
    }
    if (url.includes("/enabled") && method === "POST") {
      return jsonResp({
        ok: true,
        vfxId: "smoke_plume",
        targetObjectId: body?.targetObjectId || "house_a",
        socketName: body?.socketName || "chimney_top",
        enabled: Boolean(body?.enabled),
        playbackState: body?.enabled ? "playing" : "stopped",
        readbackVerified: true,
      });
    }
    if (url.includes("/detach") && method === "POST") {
      return jsonResp({
        ok: true,
        vfxId: "smoke_plume",
        targetObjectId: body?.targetObjectId || "house_a",
        socketName: body?.socketName || "chimney_top",
        removed: true,
        mountStatus: "detached",
        readbackVerified: true,
      });
    }
    if (url.includes("/api/workbench/vfx") && method === "GET" && !url.includes("/catalog")) {
      return jsonResp({
        ok: true,
        presets: [
          { vfxId: "wind_lantern_flame", name: "风灯火焰" },
          { vfxId: "smoke_plume", name: "烟囱轻烟" },
        ],
      });
    }
    if (url.includes("/api/workbench/assets/draft") && method === "POST") {
      return jsonResp({
        ok: true,
        draft: {
          draftId: "draft_house_1",
          versionId: "ver_d2",
          name: body?.name || "House",
          parts: body?.parts || [],
        },
      });
    }
    if (url.includes("/api/workbench/flow/promote-to-map")) {
      return jsonResp({
        ok: true,
        assetId: "wb_draft_house_1",
        assetVersionId: "av_house_v1",
        placedObjectIds: ["house_a"],
        readbackVerified: true,
      });
    }
    if (url.includes("/api/workbench/flow/extract-from-map")) {
      return jsonResp({
        ok: true,
        draft: {
          draftId: "draft_ext_a",
          versionId: "ver_ext_1",
          name: "ExtractedHouseA",
          parts: [
            { name: "CabinBody", shape: "block", pos: [0, 2, 0], size: [6, 3, 5], color: "#7c5338" },
            { name: "RoofFront", shape: "wedge", pos: [0, 4, 0], size: [6.4, 1.8, 3], color: "#2563eb" },
          ],
          vfxSockets: [{ name: "chimney_top", offset: [1, 5, 0] }],
        },
      });
    }
    if (url.includes("/api/workbench/flow/attach-vfx") && method === "POST") {
      const tids = Array.isArray(body?.targetObjectIds) && body.targetObjectIds.length ? body.targetObjectIds : [];
      return jsonResp({
        ok: true,
        scope: body?.scope || "instance_only",
        completedObjectIds: tids,
        remainingObjectIds: [],
        syncedMapObjectIds: tids,
        draftSocketUpdated: Boolean(body?.syncDraftSocket),
        readbackVerified: true,
        playing: true,
      });
    }
    if (url.includes("/manual-overlay")) {
      if (method === "GET") {
        return jsonResp({ ok: true, draftId: "tree-1", overlay: { added: [], overrides: {}, removed: [] }, hasChanges: false });
      }
      return jsonResp({ ok: true, draftId: "tree-1", overlay: body?.overlay || { added: [], overrides: {}, removed: [] }, hasChanges: true });
    }
    if (url.includes("/attach") && method === "POST") {
      return jsonResp({
        ok: true,
        attachedObjectId: body?.targetObjectId || "house_a",
        readbackVerified: true,
        playing: true,
      });
    }
    if (url.includes("/api/workbench/assets/tree/presets")) {
      return jsonResp({ ok: true, presets: [{ id: "pine", label: "古松" }] });
    }
    return jsonResp({ ok: true, assets: [], drafts: [], presets: [], state: { batches: [] } });
  });
}

describe("Foundation Round 1 UI Closure (J05 / J06 / MD04 / MD08 / FX04 / Sec 05)", () => {
  let captured: CallRec[];
  const origFetch = globalThis.fetch;

  beforeEach(() => {
    captured = [];
    stageStats.mounts = 0;
    stageStats.unmounts = 0;
    window.localStorage.clear();
    globalThis.fetch = makeR1MockFetch(captured) as any;
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = origFetch;
    window.localStorage.clear();
  });

  it("MD04/MD08: preserves manual roof color override and added part across same-preset cabin regeneration, and warns on preset switch with undo recovery", () => {
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-r1-md"
        session="s1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    // 1. Generate cabin (8 parts)
    fireEvent.click(screen.getByRole("button", { name: "营地木屋" }));
    expect(screen.getByTestId("mock-stage-modeling").getAttribute("data-part-count")).toBe("8");

    // 2. Manually add part -> 9 parts
    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    expect(screen.getByTestId("mock-stage-modeling").getAttribute("data-part-count")).toBe("9");

    // 3. Manually change RoofFront color to blue (#2563eb)
    fireEvent.click(screen.getByRole("button", { name: /RoofFront/ }));
    fireEvent.change(screen.getByLabelText("部件颜色"), { target: { value: "#2563eb" } });
    expect(screen.getByTestId("mock-stage-modeling").getAttribute("data-roof-color")).toBe("#2563eb");

    // 4. Adjust cabin width slider (same preset regeneration) -> MUST preserve blue roof + manual part!
    fireEvent.change(screen.getByLabelText("营地木屋-屋宽"), { target: { value: "7.2" } });
    const stage = screen.getByTestId("mock-stage-modeling");
    expect(stage.getAttribute("data-part-count")).toBe("9");
    expect(stage.getAttribute("data-roof-color")).toBe("#2563eb");

    // 5. Switch to fence preset -> explicit status warning + Undo recovers cabin with 9 parts & blue roof
    fireEvent.click(screen.getByRole("button", { name: "木栅栏" }));
    expect(screen.getByRole("status").textContent).toContain("上一模型的未保存手工层可通过「撤销」恢复");

    fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    expect(screen.getByTestId("mock-stage-modeling").getAttribute("data-part-count")).toBe("9");
    expect(screen.getByTestId("mock-stage-modeling").getAttribute("data-roof-color")).toBe("#2563eb");
  });

  it("Sec 05.1/05.3 & J05 Step 2/6: distinguishes draft save vs Studio verified apply, shows Ctrl+S hint, and guards duplicate clicks", async () => {
    let resolvePromote!: (res: Response) => void;
    const baseMock = makeR1MockFetch(captured);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/workbench/flow/promote-to-map")) {
        captured.push({ url, method: "POST", body: init?.body ? JSON.parse(String(init.body)) : undefined });
        return new Promise<Response>((resolve) => {
          resolvePromote = resolve;
        });
      }
      return baseMock(input, init);
    }) as any;

    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-r1-honesty"
        session="s2"
        pick={null}
        connected={true}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    // Demo starts in 本地草案 / 已生成
    expect(screen.getByTestId("wb-scope-badge").textContent).toContain("本地草案");
    expect(screen.getByTestId("wb-lifecycle-badge").textContent).toContain("已生成");

    // Save draft -> 素材版本 / 已保存 (explicitly NOT claiming Studio project saved)
    fireEvent.click(screen.getByRole("button", { name: /保存为草稿/ }));
    await waitFor(() => {
      expect(screen.getByTestId("wb-scope-badge").textContent).toContain("素材版本");
      expect(screen.getByTestId("wb-lifecycle-badge").textContent).toContain("已保存");
      expect(screen.getByRole("status").textContent).toContain("仅保存本地草稿版本");
      expect(screen.getByRole("status").textContent).not.toContain("工程已保存");
    });

    // Rapid double-click on "入库投放地图" -> executes at most ONCE while in-flight!
    const promoteBtn = screen.getByRole("button", { name: "入库投放地图" });
    fireEvent.click(promoteBtn);
    fireEvent.click(promoteBtn);
    await waitFor(() => {
      expect(captured.filter((c) => c.url.includes("/api/workbench/flow/promote-to-map"))).toHaveLength(1);
    });

    // Complete promote with readbackVerified: true -> 已验证 + Studio Ctrl+S save hint!
    resolvePromote({
      ok: true,
      status: 200,
      json: async () => ({ ok: true, assetId: "wb_draft_house_1", placedObjectIds: ["house_a"], readbackVerified: true }),
    } as Response);

    await waitFor(() => {
      expect(screen.getByTestId("wb-lifecycle-badge").textContent).toContain("已验证");
      expect(screen.getByTestId("wb-studio-save-hint").textContent).toContain("Ctrl+S");
    });
  });

  it("FX04 / J05 Step 4: attaches VFX strictly to single instance with chosen preset/socket and renders receipt-backed binding list", async () => {
    render(
      <CreatorWorkbenchPane
        tab="vfx"
        project="proj-r1-vfx"
        session="s3"
        pick={null}
        connected={true}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    await waitFor(() => {
      expect(screen.getByLabelText("特效预设").textContent).toContain("烟囱轻烟");
    });

    fireEvent.change(screen.getByLabelText("特效预设"), { target: { value: "smoke_plume" } });
    fireEvent.change(screen.getByLabelText("特效挂点名称"), { target: { value: "chimney_top" } });
    fireEvent.change(screen.getByLabelText("目标物件 ID"), { target: { value: "house_a" } });

    expect(screen.getByTestId("wb-scope-badge").textContent).toContain("单个实例");

    const attachBtn = screen.getByRole("button", { name: "应用并挂载到实机" });
    captured.length = 0;
    fireEvent.click(attachBtn);
    fireEvent.click(attachBtn); // duplicate click must be blocked

    await waitFor(() => {
      expect(screen.getByTestId("vfx-binding-list")).toBeTruthy();
    });
    const attachCalls = captured.filter((c) => c.url.includes("/api/workbench/flow/attach-vfx"));
    expect(attachCalls).toHaveLength(1);
    expect(captured.some((c) => c.url.includes("/smoke_plume/attach"))).toBe(false);
    expect(attachCalls[0].body).toMatchObject({
      vfxId: "smoke_plume",
      targetObjectIds: ["house_a"],
      socketName: "chimney_top",
      scope: "instance_only",
      propagateToMap: true,
      syncDraftSocket: false,
      projectId: "proj-r1-vfx",
    });
    expect(screen.getByTestId("vfx-binding-list").textContent).toContain("house_a · smoke_plume@chimney_top");
    expect(screen.getByTestId("vfx-binding-list").textContent).toContain("已回读");

    // Stop (disable) and then Detach the single-instance VFX binding via real endpoints
    fireEvent.click(screen.getByRole("button", { name: "停用" }));
    await waitFor(() => {
      expect(screen.getByTestId("vfx-binding-list").textContent).toContain("已停用");
    });
    const disableCall = captured.find((c) => c.url.includes("/smoke_plume/enabled"));
    expect(disableCall?.body).toMatchObject({ targetObjectId: "house_a", socketName: "chimney_top", enabled: false });

    fireEvent.click(screen.getByRole("button", { name: "解绑" }));
    await waitFor(() => {
      expect(screen.getByTestId("vfx-binding-list").textContent).toContain("已解绑");
    });
    const detachCall = captured.find((c) => c.url.includes("/smoke_plume/detach"));
    expect(detachCall?.body).toMatchObject({ targetObjectId: "house_a", socketName: "chimney_top" });
  });

  it("Sec 05.5: renders structured actionable failure banner on cross-project mismatch and stale version", () => {
    const mismatch = buildActionFailureInfo("批量挂载特效", {
      error: "halted_studio_mismatch",
      completedObjectIds: ["a1", "a2"],
      remainingObjectIds: ["a3", "a4"],
    });
    expect(mismatch.where).toBe("工程/会话身份校验");
    expect(mismatch.preserved).toContain("2 项");
    expect(mismatch.preserved).toContain("零写入");
    expect(mismatch.notDone).toContain("2 项");
    expect(mismatch.nextAction).toContain("切回原工程");

    const stale = buildActionFailureInfo("入库投放地图", { error: "stale_draft_version" });
    expect(stale.where).toBe("草稿版本校验");
    expect(stale.nextAction).toContain("重新加载");

    // Prefers structured backend recovery object when returned
    const recErr = buildActionFailureInfo("撤销实例修改", {
      error: "cross_restart_undo_unavailable",
      recovery: {
        stage: "实例撤销检查",
        preserved: ["屋顶蓝色", "人工位置"],
        notDone: ["窗户未自动回退"],
        nextActions: ["从版本历史恢复 V1", "手动调回窗色"],
      },
    });
    expect(recErr.where).toBe("实例撤销检查");
    expect(recErr.preserved).toContain("屋顶蓝色");
    expect(recErr.notDone).toContain("窗户未自动回退");
    expect(recErr.nextAction).toContain("从版本历史恢复 V1");
  });

  it("MP13 / J06 & Sec 05.1: extracts map instance to workbench and keeps RenderStage3D mounted across tab switches", async () => {
    const onTabChange = vi.fn();
    const baseProps = {
      project: "proj-r1-j06",
      session: "s4",
      pick: { path: "Workspace.HouseA" },
      connected: true,
      live: false,
      onLive: () => {},
      onTabChange,
      agentRef: React.createRef<any>(),
      onClose: () => {},
    };

    const { rerender } = render(<CreatorWorkbenchPane {...baseProps} tab="map" />);
    fireEvent.click(screen.getByRole("button", { name: "提取精修" }));

    await waitFor(() => {
      expect(captured.some((c) => c.url.includes("/api/workbench/flow/extract-from-map"))).toBe(true);
      expect(onTabChange).toHaveBeenCalledWith("workbench");
    });

    // Render workbench tab -> stage mounts once
    rerender(<CreatorWorkbenchPane {...baseProps} tab="workbench" />);
    const mountsAfterWb = stageStats.mounts;
    const unmountsAfterWb = stageStats.unmounts;
    expect(mountsAfterWb).toBe(1);

    // Switch workbench -> map -> workbench: modeling stage MUST stay mounted (0 unmount, 0 remount)
    rerender(<CreatorWorkbenchPane {...baseProps} tab="map" />);
    rerender(<CreatorWorkbenchPane {...baseProps} tab="workbench" />);
    expect(stageStats.mounts).toBe(mountsAfterWb);
    expect(stageStats.unmounts).toBe(unmountsAfterWb);
  });
});
