import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { CreatorWorkbenchPane } from "../CreatorWorkbenchPane";
import { EntityInspector } from "../EntityInspector";

const renderStats = vi.hoisted(() => ({ skipFirstRender: false }));

vi.mock("../RenderStage3D", () => ({
  partBounds: (p: any) => [
    (p.pos?.[0] ?? 0) - (p.size?.[0] ?? 1) / 2,
    (p.pos?.[0] ?? 0) + (p.size?.[0] ?? 1) / 2,
    (p.pos?.[1] ?? 0) - (p.size?.[1] ?? 1) / 2,
    (p.pos?.[1] ?? 0) + (p.size?.[1] ?? 1) / 2,
    (p.pos?.[2] ?? 0) - (p.size?.[2] ?? 1) / 2,
    (p.pos?.[2] ?? 0) + (p.size?.[2] ?? 1) / 2,
  ],
  RenderStage3D: (props: any) => {
    React.useEffect(() => {
      if (!renderStats.skipFirstRender && props.onRendered) {
        props.onRendered(props.parts || []);
      }
    }, [props.parts]);
    return (
      <div
        data-testid="mock-stage"
        data-mode={props.mode}
        data-count={String((props.parts || []).length)}
      />
    );
  },
}));

vi.mock("../../api", () => ({
  getLocalAuthToken: () => "",
  getAuthHeaders: (extra?: Record<string, string>) => ({ ...(extra || {}) }),
  withWsAuthToken: (url: string) => url,
  api: {
    getProjectFiles: vi.fn().mockResolvedValue({ files: [] }),
    submitM4CreativeCardDecision: vi.fn(),
  },
}));

describe("Batch 3.1 Frontend Integration (Preflight / Layer Badges / Field Locks / M4 Cancel)", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    renderStats.skipFirstRender = false;
  });

  it("shows studioPlacementPreflight warning for cone shape and >96 parts without silently truncating", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any) => {
      const url = String(input);
      if (url.includes("/api/workbench/assets/draft_cone/draft")) {
        return Response.json({
          ok: true,
          draft: {
            draftId: "draft_cone",
            versionId: "v1_cone",
            name: "ConeTower",
            parts: Array.from({ length: 97 }, (_, idx) => ({
              name: `Part_${idx}`,
              shape: idx === 0 ? "cone" : "block",
              pos: [0, idx, 0],
              size: [1, 1, 1],
              color: "#60a5fa",
            })),
            studioPlacementPreflight: {
              compatible: false,
              maxParts: 96,
              partCount: 97,
              exceedsPartLimit: true,
              unsupportedShapes: ["cone"],
              reason: "超过 96 件上限且含圆锥形状",
            },
          },
        });
      }
      if (url.includes("/manual-overlay")) {
        return Response.json({ ok: true, overlay: { added: [], overrides: {}, removed: [] } });
      }
      return Response.json({ ok: true, assets: [], drafts: [], presets: [], state: { batches: [] } });
    });

    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj_b31"
        session="sess_b31"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
        draftRequest={{ draftId: "draft_cone", draftVersionId: "v1_cone", type: "model_3d", name: "ConeTower", status: "ready" }}
      />
    );

    const alert = await screen.findByTestId("wb-placement-preflight-alert");
    expect(alert.textContent).toContain("97/96");
    expect(alert.textContent).toContain("cone");
    expect(alert.textContent).toContain("不会静默截断或替换");
    expect(screen.getByTestId("mock-stage").getAttribute("data-count")).toBe("97");
    const layers = screen.getByTestId("wb-layer-badges").textContent || "";
    expect(layers).toContain("本地草稿已保存");
    expect(layers).toContain("3D 预览已渲染");
    expect(layers).toContain("未入场 Studio");
  });

  it("blocks opening a newer draft when versionId mismatches and shows retry button when 3D render times out", async () => {
    renderStats.skipFirstRender = true;
    const onHandled = vi.fn();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any) => {
      const url = String(input);
      if (url.includes("/api/workbench/assets/draft_v/draft")) {
        return Response.json({
          ok: true,
          draft: {
            draftId: "draft_v",
            versionId: "v2_new",
            name: "Lamp",
            parts: [{ name: "Base", shape: "block", pos: [0, 0, 0], size: [1, 1, 1], color: "#fff" }],
          },
        });
      }
      return Response.json({ ok: true, assets: [], drafts: [], presets: [], state: { batches: [] } });
    });

    const { rerender } = render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj_b31"
        session="sess_b31"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onDraftHandled={onHandled}
        onClose={() => {}}
        draftRequest={{ draftId: "draft_v", draftVersionId: "v1_old", type: "model_3d", name: "Lamp", status: "ready" }}
      />
    );

    await waitFor(() => {
      expect(onHandled).toHaveBeenCalledWith(
        expect.objectContaining({ draftId: "draft_v", draftVersionId: "v1_old" }),
        expect.objectContaining({ ok: false, errorCode: "version_mismatch" })
      );
    });
    expect(screen.getByTestId("mock-stage").getAttribute("data-count")).toBe("0");

    // Now request exact matching version while skipping render -> shows retry bar
    rerender(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj_b31"
        session="sess_b31"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onDraftHandled={onHandled}
        onClose={() => {}}
        draftRequest={{ draftId: "draft_v", draftVersionId: "v2_new", type: "model_3d", name: "Lamp", status: "ready" }}
      />
    );

    const retryBtn = await screen.findByTestId("wb-btn-retry-preview", {}, { timeout: 4000 });
    renderStats.skipFirstRender = false;
    fireEvent.click(retryBtn);
    await waitFor(() => {
      expect(screen.queryByTestId("wb-preview-retry-bar")).toBeNull();
    });
  });

  it("respects locked fields in EntityInspector and never includes them in apply payload", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any, init?: RequestInit) => {
      const url = String(input);
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      if (url.includes("/api/workbench/entities")) {
        if (body.op === "inspect") {
          return Response.json({
            ok: true,
            token: "tok_ent_1",
            canUndo: false,
            entity: {
              path: "Workspace.Guard",
              name: "Guard",
              id: "id_guard_1",
              objectId: "oid_guard_1",
              className: "Model",
              character: true,
              fields: {
                WalkSpeed: { label: "移动速度", value: 16, min: 0, max: 500, locked: true },
                JumpPower: { label: "跳跃力度", value: 50, min: 0, max: 500, locked: false },
              },
            },
          });
        }
        return Response.json({ ok: true });
      }
      return Response.json({ ok: true });
    });

    render(
      <EntityInspector
        project="proj_b31"
        pick={{ path: "Workspace.Guard" }}
        connected={true}
        onTarget={() => {}}
      />
    );

    await screen.findByText(/已锁定（只读保护）/);
    const inputs = screen.getAllByRole("spinbutton") as HTMLInputElement[];
    expect(inputs.some((el) => el.disabled)).toBe(true);
    const editable = inputs.find((el) => !el.disabled)!;
    fireEvent.change(editable, { target: { value: "65" } });
    fireEvent.click(screen.getByRole("button", { name: /应用到选中对象/ }));

    await waitFor(() => {
      const applyCall = fetchSpy.mock.calls.find(
        ([u, i]) => String(u).includes("/api/workbench/entities") && JSON.parse(String(i?.body || "{}")).op === "apply"
      );
      expect(applyCall).toBeTruthy();
      const body = JSON.parse(String(applyCall![1]!.body));
      expect(body.changes).toEqual({ JumpPower: 65 });
      expect(body.changes.WalkSpeed).toBeUndefined();
    });
  });

  it("cancels M4 creative card evaluation without triggering write API calls", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any) => {
      const url = String(input);
      if (url.includes("/api/m4/creative-card/") && url.endsWith("/evaluate")) {
        return Response.json({
          ok: true,
          conflictsWithMustPreserve: ["雨夜暖光"],
          allowedDecisions: ["keep", "update", "branch"],
        });
      }
      if (url.includes("/api/m4/creative-card/")) {
        return Response.json({ ok: true, card: { coreLoop: "雨夜营地", mustPreserve: ["雨夜暖光"] } });
      }
      return Response.json({ ok: true });
    });

    render(
      <CreatorWorkbenchPane
        tab="m4"
        project="proj_b31"
        session="sess_b31"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef()}
        onClose={() => {}}
      />
    );

    fireEvent.click(await screen.findByText("评估扩展影响"));
    const cancelBtn = await screen.findByTestId("m4-btn-cancel-eval");
    const callsBefore = fetchSpy.mock.calls.length;
    fireEvent.click(cancelBtn);
    expect(screen.queryByTestId("m4-btn-cancel-eval")).toBeNull();
    expect(fetchSpy.mock.calls.length).toBe(callsBefore);
    expect(screen.getByText(/已取消本次创意卡冲突处理/)).toBeTruthy();
  });
});
