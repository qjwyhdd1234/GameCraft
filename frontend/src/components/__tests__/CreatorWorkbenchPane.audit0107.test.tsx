import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CreatorWorkbenchPane } from "../CreatorWorkbenchPane";

const submitM4DecisionMock = vi.fn();

vi.mock("../RenderStage3D", () => ({
  RenderStage3D: (props: any) => <div data-testid="render-stage" data-mode={props.mode} data-count={props.parts?.length ?? 0} />,
}));

vi.mock("../EntityInspector", () => ({
  EntityInspector: () => <div data-testid="entity-inspector" />,
}));

vi.mock("../../api", () => ({
  getLocalAuthToken: () => "",
  getAuthHeaders: (extra?: Record<string, string>) => ({ ...(extra || {}) }),
  apiFetch: (input: string, init?: RequestInit) => fetch(input, init),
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

  it("rejects legacy voice write and load_studio_target actions via workbenchActionRef with zero side effects", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } })
    );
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

    const writeCallsBefore = fetchSpy.mock.calls.filter(([u]) => !String(u).includes("/api/workbench/context") && !String(u).includes("/api/workbench/assets") && !String(u).includes("/api/workbench/vfx")).length;
    const blocked: Array<[string, Record<string, any>]> = [
      ["model_add_part", { shape: "block" }],
      ["model_add_socket", {}],
      ["model_mirror_part", {}],
      ["model_duplicate_part", {}],
      ["model_ground_snap", {}],
      ["model_prop_preset", { preset: "cabin" }],
      ["model_palette", { palette: "cyber_neon" }],
      ["model_undo", {}],
      ["model_redo", {}],
      ["load_studio_target", { objectId: "MISSING", path: "Workspace.Missing" }],
    ];
    for (const [action, payload] of blocked) {
      let res: any;
      await act(async () => {
        res = await workbenchActionRef.current!(action, payload);
      });
      expect(res.ok).toBe(false);
      expect(res.error).toBe("不支持的工作台动作。");
    }

    expect(screen.getByTestId("render-stage").getAttribute("data-count")).toBe("0");
    expect(screen.getByText(/挂点 \(0\)/)).toBeTruthy();
    const writeCallsAfter = fetchSpy.mock.calls.filter(([u]) => !String(u).includes("/api/workbench/context") && !String(u).includes("/api/workbench/assets") && !String(u).includes("/api/workbench/vfx")).length;
    expect(writeCallsAfter).toBe(writeCallsBefore);
  });

  it("handles rapid consecutive manual additions without losing parts, repeated ground-snap, mirror, and clears stale Studio target on honest failure", async () => {
    let snapshotCall = 0;
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any) => {
      const url = String(input);
      if (url.includes("/api/workbench/studio-mesh-snapshot")) {
        snapshotCall += 1;
        if (snapshotCall === 1) {
          return new Response(
            JSON.stringify({
              ok: true,
              objectId: "OLD_LAMP",
              name: "OldLamp",
              className: "Model",
              path: "Workspace.OldLamp",
              parts: [{ name: "Pole", shape: "cylinder", pos: [0, 2, 0], size: [0.4, 4, 0.4], color: "#475569" }],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          );
        }
        return new Response(JSON.stringify({ ok: false, error: "target_not_found" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    const agentRef = React.createRef<any>();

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
          onClose={() => {}}
        />
      );
    });

    const addBtn = screen.getByRole("button", { name: "+ 部件" });
    const shapeSelect = screen.getByLabelText("新增部件形状");
    const mirrorBtn = screen.getByRole("button", { name: "X镜像" });
    const groundBtn = screen.getByRole("button", { name: "贴地" });

    // Empty stage: mirror is disabled and ground-snap reports honest no-op
    expect(mirrorBtn.hasAttribute("disabled")).toBe(true);
    await act(async () => {
      fireEvent.click(groundBtn);
    });
    expect(screen.getByRole("status").textContent).toContain("当前舞台没有可贴地的部件。");
    expect(screen.getByTestId("render-stage").getAttribute("data-count")).toBe("0");

    // Rapid back-to-back manual "+ 部件" clicks in the same tick must NOT drop the first part
    await act(async () => {
      fireEvent.change(shapeSelect, { target: { value: "block" } });
      fireEvent.click(addBtn);
      fireEvent.change(shapeSelect, { target: { value: "ball" } });
      fireEvent.click(addBtn);
    });
    await waitFor(() => {
      expect(screen.getByTestId("render-stage").getAttribute("data-count")).toBe("2");
    });
    expect(screen.getByRole("button", { name: /Block/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Sphere/ })).toBeTruthy();

    // First ground snap moves stacked Sphere to Y=0.6; second click is an honest no-op
    await act(async () => {
      fireEvent.click(groundBtn);
    });
    expect((screen.getByLabelText("部件位置Y") as HTMLInputElement).value).toBe("0.6");
    expect(screen.getByRole("status").textContent).toContain("贴地对齐");

    await act(async () => {
      fireEvent.click(groundBtn);
    });
    expect((screen.getByLabelText("部件位置Y") as HTMLInputElement).value).toBe("0.6");
    expect(screen.getByRole("status").textContent).toContain("已经贴地，无需调整。");

    // Mirror selected part via real UI button -> 3 parts
    await act(async () => {
      fireEvent.click(mirrorBtn);
    });
    expect(screen.getByTestId("render-stage").getAttribute("data-count")).toBe("3");

    // "拉取 Studio 选中": first load valid OLD_LAMP target, then fail with target_not_found
    const pullBtn = screen.getByRole("button", { name: "拉取 Studio 选中" });
    await act(async () => {
      fireEvent.click(pullBtn);
    });
    await waitFor(() => {
      expect(screen.getByText(/多部件 Model（OldLamp · 1 部件）/)).toBeTruthy();
    });

    await act(async () => {
      fireEvent.click(pullBtn);
    });
    await waitFor(() => {
      expect(screen.getByText("target_not_found")).toBeTruthy();
      expect(screen.queryByText(/OldLamp/)).toBeNull();
    });
    const ctxCalls = fetchSpy.mock.calls.filter(([u]) => String(u).includes("/api/workbench/context"));
    const lastCtx = JSON.parse(String(ctxCalls[ctxCalls.length - 1][1]?.body || "{}"));
    expect(lastCtx.editingSource).toBe("demo");
    expect(fetchSpy.mock.calls.some(([u]) => String(u).includes("writeback") || String(u).includes("/promote"))).toBe(false);
  });
});
