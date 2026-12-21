import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CreatorWorkbenchPane } from "../CreatorWorkbenchPane";

const submitM4DecisionMock = vi.fn();

vi.mock("../RenderStage3D", () => ({
  DEMO_TREE_PARTS: [
    { name: "Trunk", shape: "cylinder", pos: [0, 1.5, 0], size: [0.8, 3, 0.8], color: "#6b4423", material: "Wood" },
    { name: "Canopy", shape: "ball", pos: [0, 3.6, 0], size: [2.8, 2.2, 2.8], color: "#2d6a4f", material: "Grass" },
  ],
  DEMO_LANTERN_PARTS: [],
  RenderStage3D: (props: any) => <div data-testid="render-stage" data-mode={props.mode} data-count={props.parts?.length ?? 0} />,
}));

vi.mock("../EntityInspector", () => ({
  EntityInspector: () => <div data-testid="entity-inspector" />,
}));

vi.mock("../../api", () => ({
  getLocalAuthToken: () => "",
  getAuthHeaders: (extra?: Record<string, string>) => ({ ...(extra || {}) }),
  withWsAuthToken: (url: string) => url,
  api: {
    getProjectFiles: vi.fn().mockResolvedValue({ files: [] }),
    submitM4CreativeCardDecision: (...args: any[]) => submitM4DecisionMock(...args),
  },
}));

describe("CreatorWorkbenchPane v0.10.7 Release-Gate fixes", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    submitM4DecisionMock.mockReset();
  });

  it("wires M4 decision buttons to real api.submitM4CreativeCardDecision and surfaces errors honestly", async () => {
    submitM4DecisionMock.mockResolvedValueOnce({
      ok: true,
      decision: "keep",
      message: "已记录保留原设定",
      card: { coreLoop: "林间探索", mustPreserve: ["林间蓝光"] },
    });
    submitM4DecisionMock.mockResolvedValueOnce({
      ok: false,
      error: "decision_persist_failed",
    });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any) => {
      const url = String(input);
      if (url.includes("/api/m4/creative-card/") && url.endsWith("/evaluate")) {
        return new Response(
          JSON.stringify({
            ok: true,
            conflictsWithMustPreserve: ["林间蓝光"],
            impactSummary: "调整光照色温将弱化林间蓝光氛围",
            allowedDecisions: ["keep", "update", "branch"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      if (url.includes("/api/m4/creative-card/")) {
        return new Response(
          JSON.stringify({
            ok: true,
            card: { coreLoop: "林间探索", mustPreserve: ["林间蓝光"] },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
    });

    const agentRef = React.createRef<any>();
    await act(async () => {
      render(
        <CreatorWorkbenchPane
          tab="m4"
          project="demo_proj"
          session="s1"
          pick={null}
          connected={false}
          live={false}
          onLive={() => {}}
          onTabChange={() => {}}
          agentRef={agentRef}
          onClose={() => {}}
        />
      );
    });

    const evalBtn = await screen.findByText("评估扩展影响");
    await act(async () => {
      fireEvent.click(evalBtn);
    });

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/涉及保留项.*林间蓝光/);
    expect(alert.textContent).toContain("调整光照色温将弱化林间蓝光氛围");
    expect(screen.getByText("保留原设定")).toBeTruthy();
    expect(screen.getByText("更新创意卡")).toBeTruthy();
    expect(screen.getByText("创建新分支")).toBeTruthy();

    await act(async () => {
      fireEvent.click(screen.getByText("保留原设定"));
    });
    await waitFor(() => {
      expect(submitM4DecisionMock).toHaveBeenCalledTimes(1);
      expect(submitM4DecisionMock).toHaveBeenCalledWith(
        "demo_proj",
        expect.objectContaining({ decision: "keep", conflicts: ["林间蓝光"] })
      );
      expect(alert.textContent).toContain("已记录保留原设定");
    });

    await act(async () => {
      fireEvent.click(screen.getByText("创建新分支"));
    });
    await waitFor(() => {
      expect(submitM4DecisionMock).toHaveBeenCalledTimes(2);
      expect(submitM4DecisionMock).toHaveBeenLastCalledWith(
        "demo_proj",
        expect.objectContaining({ decision: "branch", branchName: expect.stringContaining("demo_proj_branch_") })
      );
      expect(alert.textContent).toContain("提交决策失败：decision_persist_failed");
      expect(alert.textContent).not.toContain("已选择处理方式：创建新分支");
    });
  });

  it("localizes raw English mustPreserve/uniqueRule message in non-conflict M4 evaluation", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any) => {
      const url = String(input);
      if (url.includes("/api/m4/creative-card/") && url.endsWith("/evaluate")) {
        return new Response(
          JSON.stringify({
            ok: true,
            conflictsWithMustPreserve: [],
            impactSummary: "No direct conflict with mustPreserve items; review against uniqueRule before applying.",
            allowedDecisions: ["keep"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      if (url.includes("/api/m4/creative-card/")) {
        return new Response(
          JSON.stringify({
            ok: true,
            card: { coreLoop: "林间探索", mustPreserve: ["林间蓝光"] },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
    });

    const agentRef = React.createRef<any>();
    await act(async () => {
      render(
        <CreatorWorkbenchPane
          tab="m4"
          project="demo_proj"
          session="s1"
          pick={null}
          connected={false}
          live={false}
          onLive={() => {}}
          onTabChange={() => {}}
          agentRef={agentRef}
          onClose={() => {}}
        />
      );
    });

    const evalBtn = await screen.findByText("评估扩展影响");
    await act(async () => {
      fireEvent.click(evalBtn);
    });

    await waitFor(() => {
      const notice = screen.getByText("未发现与保留项的直接冲突；应用前请对照核心特色规则再确认。");
      const container = notice.closest('[role="status"]');
      expect(container).toBeTruthy();
      expect(container!.textContent).not.toContain("mustPreserve");
      expect(container!.textContent).not.toContain("uniqueRule");
    });
  });

  it("handles rapid consecutive model_add_part without losing parts and reports honest load_studio_target failure", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any) => {
      const url = String(input);
      if (url.includes("/api/workbench/studio-mesh-snapshot")) {
        return new Response(JSON.stringify({ ok: false, error: "target_not_found" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    const agentRef = React.createRef<any>();
    const workbenchActionRef = React.createRef<((action: string, payload: Record<string, any>) => Promise<Record<string, any>>) | null>();

    await act(async () => {
      render(
        <CreatorWorkbenchPane
          tab="workbench"
          project="demo_proj"
          session="s1"
          pick={null}
          connected={false}
          live={false}
          onLive={() => {}}
          onTabChange={() => {}}
          agentRef={agentRef}
          workbenchActionRef={workbenchActionRef}
          onClose={() => {}}
        />
      );
    });

    await waitFor(() => {
      expect(workbenchActionRef.current).toBeTruthy();
    });

    let emptyRes: any;
    await act(async () => {
      emptyRes = await workbenchActionRef.current!("model_mirror_part", {});
    });
    expect(emptyRes.ok).toBe(false);
    expect(emptyRes.mutated).toBe(false);
    expect(emptyRes.needsClarification).toBe(true);
    expect(emptyRes.partCount).toBe(2);

    // Rapid back-to-back model_add_part in the same tick must NOT drop the first part
    let addBlock: any;
    let addBall: any;
    await act(async () => {
      [addBlock, addBall] = await Promise.all([
        workbenchActionRef.current!("model_add_part", { shape: "block" }),
        workbenchActionRef.current!("model_add_part", { shape: "ball" }),
      ]);
    });
    expect(addBlock.ok).toBe(true);
    expect(addBlock.mutated).toBe(true);
    expect(addBlock.partCount).toBe(3);
    expect(addBall.ok).toBe(true);
    expect(addBall.mutated).toBe(true);
    expect(addBall.partCount).toBe(4);

    await waitFor(() => {
      expect(screen.getByTestId("render-stage").getAttribute("data-count")).toBe("4");
    });

    // First ground snap moves stacked Sphere to Y=0.6 (mutated: true); second is a no-op (mutated: false)
    let groundRes1: any;
    let groundRes2: any;
    await act(async () => {
      groundRes1 = await workbenchActionRef.current!("model_ground_snap", {});
      groundRes2 = await workbenchActionRef.current!("model_ground_snap", {});
    });
    expect(groundRes1.ok).toBe(true);
    expect(groundRes1.mutated).toBe(true);
    expect(groundRes2.ok).toBe(false);
    expect(groundRes2.mutated).toBe(false);

    let mirrorRes: any;
    await act(async () => {
      mirrorRes = await workbenchActionRef.current!("model_mirror_part", {});
    });
    expect(mirrorRes.ok).toBe(true);
    expect(mirrorRes.mutated).toBe(true);
    expect(mirrorRes.partCount).toBe(5);

    // load_studio_target must propagate backend failure honestly
    let loadRes: any;
    await act(async () => {
      loadRes = await workbenchActionRef.current!("load_studio_target", {
        objectId: "MISSING",
        path: "Workspace.Missing",
      });
    });
    expect(loadRes.ok).toBe(false);
    expect(loadRes.error).toBe("target_not_found");
    expect(loadRes.action).toBe("load_studio_target");
  });
});
