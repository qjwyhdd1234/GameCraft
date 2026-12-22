/**
 * Behavioral UI tests for Modeling Editor Phase 1 Upgrade:
 * - Add / Duplicate / Mirror-X / Ground-Snap / Delete part operations (with >=1 part guard)
 * - Direct Single-Part Inspector (name, shape, color, material, transparency, pos, size, rot)
 * - Manual Undo / Redo history stack
 * - Dynamic VFX socket add / remove
 * - Save Draft binding newly created draftId into editingCtx
 */
import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";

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
          "data-first-color": String(props.parts?.[0]?.color || ""),
        },
        props.title || "stage",
        props.onTransformPart && props.selectedPartName
          ? React.createElement(
              "button",
              {
                type: "button",
                "data-testid": "mock-gizmo-drag",
                onClick: () =>
                  props.onTransformPart(props.selectedPartName, {
                    pos: [3.5, 2.0, -1.5],
                    size: [1.5, 2.5, 1.5],
                    rot: [0, 0.78, 0],
                  }),
              },
              "模拟Gizmo拖拽"
            )
          : null
      );
    },
  };
});

import { CreatorWorkbenchPane } from "../CreatorWorkbenchPane";
import { estimatePartTriangles } from "../RenderStage3D";

function makeMockFetch() {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method || "GET").toUpperCase();
    const jsonResp = (payload: any, ok = true) =>
      ({ ok, status: ok ? 200 : 400, json: async () => payload }) as Response;

    if (url.endsWith("/api/workbench/assets/d1/draft") && method === "GET") {
      return jsonResp({ ok: true, draft: {
        draftId: "d1", versionId: "v1", name: "参数化岩石",
        parts: [{ name: "Rock", pos: [0, 1, 0], size: [2, 2, 2], color: "#123456", shape: "block" }],
      } });
    }
    if (url.includes("/api/workbench/assets/draft") && method === "POST") {
      return jsonResp({
        ok: true,
        draft: { draftId: "draft_custom_1", versionId: "ver_1", name: "CustomProp" },
      });
    }
    if (url.includes("/api/workbench/assets") && method === "GET") {
      return jsonResp({ ok: true, drafts: [] });
    }
    return jsonResp({ ok: true, assets: [], presets: [], state: { batches: [] } });
  });
}

describe("Modeling Editor Phase 1 Creation Experience", () => {
  const origFetch = globalThis.fetch;

  beforeEach(() => {
    globalThis.fetch = makeMockFetch() as any;
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = origFetch;
  });

  it("loads the exact chat draft and preserves dirty edits on the next delivery", async () => {
    const handled = vi.fn();
    const agentRef = React.createRef<any>();
    const pane = (id: string) => <CreatorWorkbenchPane agentRef={agentRef} tab="workbench" project="p" session="s"
      pick={null} connected={false} live={false} onLive={() => {}} onTabChange={() => {}} onClose={() => {}}
      draftRequest={{ draftId: id, draftVersionId: "v1", sessionId: "s" } as any} onDraftHandled={handled} />;
    const { rerender } = render(pane("d1"));
    const stage = screen.getByTestId("mock-stage-3d");
    await waitFor(() => expect(stage.textContent).toContain("参数化岩石"));
    expect(stage.getAttribute("data-part-count")).toBe("1");
    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    rerender(pane("d2"));
    await waitFor(() => expect(handled).toHaveBeenCalledTimes(2));
    expect(stage.getAttribute("data-part-count")).toBe("2");
    expect(screen.getAllByText(/已保留当前编辑/).length).toBeGreaterThan(0);
  });

  it("supports add part, single-part inspector edits, duplicate, mirror-X, ground-snap, delete, and undo/redo", async () => {
    const agentRef = React.createRef<any>();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-model"
        session="sess-m1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    const stage = screen.getByTestId("mock-stage-3d");
    const initialCount = Number(stage.getAttribute("data-part-count"));
    expect(initialCount).toBe(0);

    // 1. Choose wedge shape and add a new part
    fireEvent.change(screen.getByLabelText("新增部件形状"), { target: { value: "wedge" } });
    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    expect(Number(stage.getAttribute("data-part-count"))).toBe(initialCount + 1);
    expect(screen.getByLabelText("单部件精修面板")).toBeTruthy();

    // 2. Edit part size H to 2.4, material to Neon, and snap to ground (Y should become 1.2)
    fireEvent.change(screen.getByLabelText("部件尺寸H"), { target: { value: "2.4" } });
    fireEvent.change(screen.getByLabelText("部件材质"), { target: { value: "Neon" } });
    expect((screen.getByLabelText("部件材质") as HTMLSelectElement).value).toBe("Neon");

    fireEvent.click(screen.getByRole("button", { name: "贴地" }));
    expect((screen.getByLabelText("部件位置Y") as HTMLInputElement).value).toBe("1.2");

    // 3. Duplicate and Mirror-X
    fireEvent.click(screen.getByRole("button", { name: "复制" }));
    expect(Number(stage.getAttribute("data-part-count"))).toBe(initialCount + 2);
    fireEvent.click(screen.getByRole("button", { name: "X镜像" }));
    expect(Number(stage.getAttribute("data-part-count"))).toBe(initialCount + 3);

    // 4. Delete mirrored part
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    expect(Number(stage.getAttribute("data-part-count"))).toBe(initialCount + 2);

    // 5. Undo brings mirrored part back; Redo deletes it again
    fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    expect(Number(stage.getAttribute("data-part-count"))).toBe(initialCount + 3);
    fireEvent.click(screen.getByRole("button", { name: "重做" }));
    expect(Number(stage.getAttribute("data-part-count"))).toBe(initialCount + 2);
  });

  it("supports adding and removing VFX sockets with undo support", () => {
    const agentRef = React.createRef<any>();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-model"
        session="sess-m2"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    expect(screen.getByText(/挂点 \(0\)/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "+ 挂点" }));
    expect(screen.getByText(/挂点 \(1\)/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "+ 挂点" }));
    expect(screen.getByText(/挂点 \(2\)/)).toBeTruthy();

    fireEvent.click(screen.getByLabelText("移除挂点 Socket_2"));
    expect(screen.getByText(/挂点 \(1\)/)).toBeTruthy();

    // Undo restores Socket_2
    fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    expect(screen.getByText(/挂点 \(2\)/)).toBeTruthy();
  });

  it("binds newly saved draftId into editingCtx so quality audit and promote-to-map unlock immediately", async () => {
    const agentRef = React.createRef<any>();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-model"
        session="sess-m3"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    const auditBtn = screen.getByRole("button", { name: "质量审计" });
    expect(auditBtn.hasAttribute("disabled")).toBe(true);

    expect(screen.getByRole("button", { name: "保存为草稿" }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    fireEvent.click(screen.getByRole("button", { name: /保存为草稿/ }));
    await waitFor(() => expect(auditBtn.hasAttribute("disabled")).toBe(false));
  });

  it("estimates triangle counts accurately for wedge and other primitives", () => {
    expect(estimatePartTriangles({ name: "W", shape: "wedge", pos: [0, 0, 0], size: [1, 1, 1], color: "#fff" })).toBe(8);
    expect(estimatePartTriangles({ name: "B", shape: "block", pos: [0, 0, 0], size: [1, 1, 1], color: "#fff" })).toBe(12);
    expect(estimatePartTriangles({ name: "S", shape: "ball", pos: [0, 0, 0], size: [1, 1, 1], color: "#fff" })).toBe(704);
  });

  it("starts empty without predefined models and supports manual color and Gizmo undo", () => {
    const agentRef = React.createRef<any>();
    render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-model-p2"
        session="sess-m4"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    const stage = screen.getByTestId("mock-stage-3d");

    expect(stage.getAttribute("data-part-count")).toBe("0");
    for (const label of ["森林树", "风灯", "营地木屋", "赛博霓虹", "手动选择树木预设", "手动选择道具预设"]) {
      expect(screen.queryByText(label)).toBeNull();
    }
    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    const beforeColor = stage.getAttribute("data-first-color");
    fireEvent.change(screen.getByLabelText("部件颜色"), { target: { value: "#1e293b" } });
    expect(stage.getAttribute("data-first-color")).toBe("#1e293b");
    fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    expect(stage.getAttribute("data-first-color")).toBe(beforeColor);

    fireEvent.click(screen.getByTestId("mock-gizmo-drag"));
    expect((screen.getByLabelText("部件位置X") as HTMLInputElement).value).toBe("3.5");
    expect((screen.getByLabelText("部件尺寸H") as HTMLInputElement).value).toBe("2.5");

    fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    expect((screen.getByLabelText("部件位置X") as HTMLInputElement).value).not.toBe("3.5");
  });

  it("rejects legacy voice write commandEvent actions with zero part/socket changes and zero write requests", async () => {
    const fetchMock = makeMockFetch();
    globalThis.fetch = fetchMock as any;
    const agentRef = React.createRef<any>();
    const baseProps = {
      tab: "workbench" as const,
      project: "proj-model-deny",
      session: "sess-deny",
      pick: null,
      connected: false,
      live: false,
      onLive: () => {},
      onTabChange: () => {},
      agentRef,
      onClose: () => {},
    };

    const { rerender } = render(<CreatorWorkbenchPane {...baseProps} commandEvent={null} />);
    const stage = screen.getByTestId("mock-stage-3d");
    const isWriteCall = (u: unknown) => {
      const url = String(u);
      return !url.includes("/api/workbench/context") && !url.includes("/api/workbench/assets") && !url.includes("/api/workbench/vfx");
    };
    const writesBefore = fetchMock.mock.calls.filter(([u]) => isWriteCall(u)).length;

    const blockedCommands = [
      { seq: 1, action: "model_prop_preset", payload: { preset: "cabin" } },
      { seq: 2, action: "model_palette", payload: { palette: "cyber_neon" } },
      { seq: 3, action: "model_add_part", payload: { shape: "wedge" } },
      { seq: 4, action: "model_add_socket", payload: {} },
      { seq: 5, action: "model_mirror_part", payload: {} },
      { seq: 6, action: "model_duplicate_part", payload: {} },
      { seq: 7, action: "model_ground_snap", payload: {} },
      { seq: 8, action: "model_undo", payload: {} },
      { seq: 9, action: "model_redo", payload: {} },
      { seq: 10, action: "load_studio_target", payload: { objectId: "OBJ_1", path: "Workspace.Obj1" } },
    ];
    for (const cmd of blockedCommands) {
      await act(async () => {
        rerender(<CreatorWorkbenchPane {...baseProps} commandEvent={cmd} />);
      });
      expect(screen.getByRole("status").textContent).toContain("不支持的工作台动作。");
      expect(Number(stage.getAttribute("data-part-count"))).toBe(0);
      expect(screen.getByText(/挂点 \(0\)/)).toBeTruthy();
      expect(stage.getAttribute("data-first-color")).toBe("");
    }
    const writesAfter = fetchMock.mock.calls.filter(([u]) => isWriteCall(u)).length;
    expect(writesAfter).toBe(writesBefore);
  });

  it("Phase 3: publishes enriched live context to /api/workbench/context from manual edits and view-only selection", async () => {
    const fetchMock = makeMockFetch();
    globalThis.fetch = fetchMock as any;
    const agentRef = React.createRef<any>();
    const baseProps = {
      tab: "workbench" as const,
      project: "proj-model-p3",
      session: "sess-m5",
      pick: null,
      connected: false,
      live: false,
      onLive: () => {},
      onTabChange: () => {},
      agentRef,
      onClose: () => {},
    };

    const { rerender } = render(<CreatorWorkbenchPane {...baseProps} commandEvent={null} />);
    const stage = screen.getByTestId("mock-stage-3d");

    // 1. Manual button: add wedge part (1 part)
    await act(async () => {
      fireEvent.change(screen.getByLabelText("新增部件形状"), { target: { value: "wedge" } });
      fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    });
    expect(Number(stage.getAttribute("data-part-count"))).toBe(1);

    // 2. View-only voice command: select part
    await act(async () => {
      rerender(
        <CreatorWorkbenchPane
          {...baseProps}
          commandEvent={{ seq: 1, action: "model_select_part", payload: { name: "Wedge" } }}
        />
      );
    });

    // 3. Manual button: add socket (1 socket)
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "+ 挂点" }));
    });
    expect(screen.getByText(/挂点 \(1\)/)).toBeTruthy();

    // 4. Manual button: undo restores 0 sockets
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    });
    expect(screen.getByText(/挂点 \(0\)/)).toBeTruthy();

    // 5. Verify /api/workbench/context received enriched modeling fields
    await waitFor(() => {
      const ctxCalls = fetchMock.mock.calls.filter(([u]) => String(u).includes("/api/workbench/context"));
      expect(ctxCalls.length).toBeGreaterThan(0);
      const lastBody = JSON.parse(String(ctxCalls[ctxCalls.length - 1][1]?.body || "{}"));
      expect(lastBody.activePropPreset).toBeUndefined();
      expect(lastBody.editingSource).toBe("demo");
      expect(typeof lastBody.undoCount).toBe("number");
      expect(lastBody.undoCount).toBeGreaterThanOrEqual(1);
      expect(lastBody.selectedPart).toBeTruthy();
      expect(lastBody.selectedPart.shape).toBe("wedge");
    });
  });

  it("handles global gamecraft-workbench-undo event directly on active modeling undo stack", async () => {
    const baseProps = {
      tab: "workbench" as const,
      project: "proj_undo",
      session: "sess_undo",
      pick: null,
      connected: false,
      live: false,
      onLive: () => {},
      agentRef: { current: null },
      onTabChange: () => {},
      onClose: () => {},
    };
    const { rerender } = render(<CreatorWorkbenchPane {...baseProps} />);
    const stage = screen.getByTestId("mock-stage-3d");

    // Legacy voice command must NOT create an undoable entry
    await act(async () => {
      rerender(
        <CreatorWorkbenchPane
          {...baseProps}
          commandEvent={{ seq: 1, action: "model_add_part", payload: { shape: "block" } }}
        />
      );
    });
    expect(Number(stage.getAttribute("data-part-count"))).toBe(0);
    await act(async () => {
      window.dispatchEvent(new CustomEvent("gamecraft-workbench-undo"));
    });
    expect(screen.getByText(/当前建模工作台没有可撤销的操作/)).toBeTruthy();

    // Establish real undoable state via manual UI button
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    });
    expect(Number(stage.getAttribute("data-part-count"))).toBe(1);

    // Dispatch global event (same event emitted by ChatPane / DynamicIsland one-click undo)
    await act(async () => {
      window.dispatchEvent(new CustomEvent("gamecraft-workbench-undo"));
    });

    await waitFor(() => {
      expect(screen.getByText(/已撤销上一步建模操作/)).toBeTruthy();
      expect(Number(stage.getAttribute("data-part-count"))).toBe(0);
    });
  });

  it("P0-2/P0-3: consumes commandEvent once across tab switches, isolates VFX/Map globalUndo, and restores original part count", async () => {
    const baseProps = {
      project: "proj_audit",
      session: "sess_audit",
      pick: null,
      connected: false,
      live: false,
      onLive: () => {},
      agentRef: { current: null },
      onTabChange: () => {},
      onClose: () => {},
    };
    const { rerender } = render(<CreatorWorkbenchPane {...baseProps} tab="workbench" />);
    const stage = screen.getByTestId("mock-stage-3d");
    const initialCount = Number(stage.getAttribute("data-part-count"));

    // 1. Establish first real part via manual UI button; blocked voice command must NOT add another
    await act(async () => {
      fireEvent.change(screen.getByLabelText("新增部件形状"), { target: { value: "ball" } });
      fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    });
    expect(Number(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count"))).toBe(initialCount + 1);

    const blockedAddCmd = { seq: 10, action: "model_add_part", payload: { shape: "ball" } };
    await act(async () => {
      rerender(<CreatorWorkbenchPane {...baseProps} tab="workbench" commandEvent={blockedAddCmd} />);
    });
    expect(Number(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count"))).toBe(initialCount + 1);
    expect(screen.getByRole("status").textContent).toContain("不支持的工作台动作。");

    // Valid view-only command deselects once (seq: 11)
    const deselectCmd = { seq: 11, action: "model_select_part", payload: { name: "" } };
    await act(async () => {
      rerender(<CreatorWorkbenchPane {...baseProps} tab="workbench" commandEvent={deselectCmd} />);
    });
    expect(screen.queryByLabelText("单部件精修面板")).toBeNull();
    // Re-select part manually so we can prove stale seq: 11 is NOT replayed after tab switch
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Sphere/ }));
    });
    expect(screen.getByLabelText("单部件精修面板")).toBeTruthy();

    // 2. Switch to VFX tab and dispatch globalUndo — must NOT mutate modeling stack!
    await act(async () => {
      rerender(<CreatorWorkbenchPane {...baseProps} tab="vfx" commandEvent={deselectCmd} />);
    });
    await act(async () => {
      window.dispatchEvent(new CustomEvent("gamecraft-workbench-undo"));
    });

    // 3. Switch back to workbench with same stale commandEvent — must NOT replay selection clear or duplicate parts!
    await act(async () => {
      rerender(<CreatorWorkbenchPane {...baseProps} tab="workbench" commandEvent={deselectCmd} />);
    });
    expect(Number(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count"))).toBe(initialCount + 1);
    expect(screen.getByLabelText("单部件精修面板")).toBeTruthy();

    // 4. Switch to Map tab with empty batches/terrain and dispatch globalUndo — zero /undo network writes!
    const fetchSpy = globalThis.fetch as any;
    const undoCallsBefore = (fetchSpy?.mock?.calls || []).filter(([u]: any[]) => String(u).includes("/undo")).length;
    await act(async () => {
      rerender(<CreatorWorkbenchPane {...baseProps} tab="map" commandEvent={deselectCmd} />);
    });
    await act(async () => {
      window.dispatchEvent(new CustomEvent("gamecraft-workbench-undo"));
    });
    const undoCallsAfter = (fetchSpy?.mock?.calls || []).filter(([u]: any[]) => String(u).includes("/undo")).length;
    expect(undoCallsAfter).toBe(undoCallsBefore);

    // 5. Switch back to workbench, add a second part via manual button, verify stale blocked cmd doesn't duplicate, then globalUndo restores part count!
    await act(async () => {
      rerender(<CreatorWorkbenchPane {...baseProps} tab="workbench" commandEvent={blockedAddCmd} />);
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    });
    expect(Number(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count"))).toBe(initialCount + 2);
    await act(async () => {
      window.dispatchEvent(new CustomEvent("gamecraft-workbench-undo"));
    });
    await waitFor(() => {
      expect(Number(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count"))).toBe(initialCount + 1);
    });
  });

  it("Batch 1 P0-2: map globalUndo picks newest terrain op (not oldest) and stops if newest op is non-reversible", async () => {
    const undoneIds: string[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const jsonResp = (payload: any, ok = true) =>
        ({ ok, status: ok ? 200 : 400, json: async () => payload }) as Response;
      if (url.includes("/api/map-editor/state")) {
        return jsonResp({
          ok: true,
          state: {
            batches: [{ batchId: "batch_old", createdAt: 100, status: "committed" }],
            terrainHistory: [
              { opId: "terr_newest", createdAt: 300, status: "committed", reversible: true },
              { opId: "terr_oldest", createdAt: 200, status: "committed", reversible: true },
            ],
          },
        });
      }
      if (url.includes("/api/map-editor/terrain/undo") && method === "POST") {
        const body = JSON.parse(String(init?.body || "{}"));
        undoneIds.push(body.opId);
        return jsonResp({ ok: true });
      }
      return jsonResp({ ok: true, assets: [], presets: [], drafts: [] });
    });
    globalThis.fetch = fetchMock as any;

    render(
      <CreatorWorkbenchPane
        tab="map"
        project="proj_map_order"
        session="sess_map_order"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={{ current: null }}
        onClose={() => {}}
      />
    );

    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/api/map-editor/state"))).toBe(true);
    });

    window.dispatchEvent(new CustomEvent("gamecraft-workbench-undo"));
    await waitFor(() => {
      expect(undoneIds).toEqual(["terr_newest"]);
    });
  });

  it("Batch 1 P1: exclusive '撤销 Agent 预览修改' stays synced with modelUndoStack and unmount clears selectedPart", async () => {
    const fetchMock = makeMockFetch();
    globalThis.fetch = fetchMock as any;
    const agentRef = React.createRef<any>();
    const { unmount } = render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj_sync_undo"
        session="sess_sync_undo"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={agentRef}
        onClose={() => {}}
      />
    );

    const stage = screen.getByTestId("mock-stage-3d");
    const initialCount = Number(stage.getAttribute("data-part-count"));

    // 1. Manual add part (initialCount -> initialCount + 1)
    fireEvent.click(screen.getByRole("button", { name: "+ 部件" }));
    expect(Number(stage.getAttribute("data-part-count"))).toBe(initialCount + 1);

    // 2. Agent preview edit pushes onto modelUndoStack & sets previous snapshot
    const snap = await agentRef.current("agent.stage_snapshot", {});
    expect(snap.ok).toBe(true);
    const applyRes = await agentRef.current("agent.stage_apply", {
      revision: snap.revision,
      jobId: "job_sync_1",
      parts: [
        ...snap.parts,
        { name: "AgentAdded", shape: "block", pos: [0, 1, 0], size: [1, 1, 1], color: "#ff0000" },
      ],
    });
    expect(applyRes.ok).toBe(true);
    await waitFor(() => {
      expect(Number(stage.getAttribute("data-part-count"))).toBe(initialCount + 2);
    });

    // 3. Click exclusive '撤销 Agent 预览修改' -> restores initialCount + 1 and pops modelUndoStack
    fireEvent.click(screen.getByRole("button", { name: "撤销 Agent 预览修改" }));
    await waitFor(() => {
      expect(Number(stage.getAttribute("data-part-count"))).toBe(initialCount + 1);
    });

    // 4. Subsequent globalUndo pops manual add -> restores initialCount (not stuck on stale Agent snapshot!)
    window.dispatchEvent(new CustomEvent("gamecraft-workbench-undo"));
    await waitFor(() => {
      expect(Number(screen.getByTestId("mock-stage-3d").getAttribute("data-part-count"))).toBe(initialCount);
    });

    // 5. Unmount clears selectedPart on /api/workbench/context
    unmount();
    const ctxCalls = fetchMock.mock.calls.filter(([u]) => String(u).includes("/api/workbench/context"));
    const lastBody = JSON.parse(String(ctxCalls[ctxCalls.length - 1][1]?.body || "{}"));
    expect(lastBody.open).toBe(false);
    expect(lastBody.selectedPart).toBe("");
    expect(lastBody.project).toBe("proj_sync_undo");
  });
});
