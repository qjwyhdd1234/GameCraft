import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MiniGameViewportPanel, resolvePlatformViewportMeta } from "../../App";
import { CreatorWorkbenchPane, resolveDraftRenderInput } from "../CreatorWorkbenchPane";
import {
  buildToonGradientData,
  computeKeyLightPosition,
  normalizeToonProfile,
} from "../RenderStage3D";

const capturedStageProps = vi.hoisted(() => ({ last: null as any }));

vi.mock("../RenderStage3D", async () => {
  const real = await vi.importActual<typeof import("../RenderStage3D")>("../RenderStage3D");
  return {
    ...real,
    RenderStage3D: (p: any) => {
      capturedStageProps.last = p;
      React.useEffect(() => {
        p.onRendered?.(p.parts || []);
      }, [p.parts]);
      return React.createElement("div", { "data-testid": "mock-stage-cel" }, p.title || "stage");
    },
  };
});

describe("Phase 3 Track H1: Four-platform workbench & Mini-game viewport branching", () => {
  afterEach(() => {
    cleanup();
  });

  it("enables local workbench across all 4 platforms and never falls back unknown kind to Roblox", () => {
    const roblox = resolvePlatformViewportMeta("roblox");
    const web = resolvePlatformViewportMeta("web");
    const wx = resolvePlatformViewportMeta("mini_wx");
    const tt = resolvePlatformViewportMeta("mini_tt");
    const unknown = resolvePlatformViewportMeta("unregistered_test_only");

    expect(roblox.supportsLocalWorkbench).toBe(true);
    expect(roblox.supportsLiveStudio).toBe(true);
    expect(roblox.isRoblox).toBe(true);
    expect(roblox.spatialTabLabel).toBe("实机");

    expect(web.supportsLocalWorkbench).toBe(true);
    expect(web.supportsLiveStudio).toBe(false);
    expect(web.isRoblox).toBe(false);
    expect(web.spatialTabLabel).toBe("试玩");
    expect(web.defaultCreatorTab).toBe("workbench");

    expect(wx.supportsLocalWorkbench).toBe(true);
    expect(wx.isMiniGame).toBe(true);
    expect(wx.supportsLiveStudio).toBe(false);
    expect(wx.devToolsName).toBe("微信开发者工具");
    expect(wx.defaultCreatorTab).toBe("workbench");

    expect(tt.supportsLocalWorkbench).toBe(true);
    expect(tt.isMiniGame).toBe(true);
    expect(tt.supportsLiveStudio).toBe(false);
    expect(tt.devToolsName).toBe("抖音开发者工具");

    expect(unknown.kind).toBe("unsupported");
    expect(unknown.isRoblox).toBe(false);
    expect(unknown.supportsLiveStudio).toBe(false);
    expect(unknown.supportsLocalWorkbench).toBe(true);
  });

  it("renders WeChat and Douyin mini-game viewport panels without prompting for Roblox Studio", () => {
    const onOpenWorkbench = vi.fn();
    const onOpenLocalPreview = vi.fn();
    const onReturnToChat = vi.fn();

    const { rerender } = render(
      <MiniGameViewportPanel
        platform={resolvePlatformViewportMeta("mini_wx")}
        projectId="proj_wx"
        projectName="森林跳跃"
        onOpenWorkbench={onOpenWorkbench}
        onOpenLocalPreview={onOpenLocalPreview}
        onReturnToChat={onReturnToChat}
      />
    );

    const panel = screen.getByTestId("minigame-viewport-panel");
    expect(panel.getAttribute("data-platform")).toBe("mini_wx");
    expect(panel.textContent).toContain("微信小游戏");
    expect(panel.textContent).toContain("微信开发者工具");
    expect(panel.textContent).toContain("未验证真机");
    expect(panel.textContent).not.toContain("Roblox Studio");

    fireEvent.click(screen.getByTestId("mini-open-workbench"));
    fireEvent.click(screen.getByTestId("mini-open-local-preview"));
    expect(onOpenWorkbench).toHaveBeenCalledTimes(1);
    expect(onOpenLocalPreview).toHaveBeenCalledTimes(1);

    rerender(
      <MiniGameViewportPanel
        platform={resolvePlatformViewportMeta("mini_tt")}
        projectId="proj_tt"
        projectName="音律冲刺"
        onOpenWorkbench={onOpenWorkbench}
        onReturnToChat={onReturnToChat}
      />
    );
    expect(screen.getByTestId("minigame-viewport-panel").textContent).toContain("抖音小游戏");
    expect(screen.getByTestId("minigame-viewport-panel").textContent).toContain("抖音开发者工具");
    expect(screen.getByTestId("minigame-viewport-panel").textContent).not.toContain("Roblox Studio");
  });
});

describe("Phase 3 Track C2/F2: Real Toon/Cel gradient ramp, outline config & directional light math", () => {
  it("clamps Toon material profile and defaults safely on invalid inputs", () => {
    const def = normalizeToonProfile(undefined);
    expect(def.shading).toBe("pbr");
    expect(def.bands).toBe(3);
    expect(def.outline.enabled).toBe(false);

    const clamped = normalizeToonProfile({
      shading: "toon",
      bands: 99,
      shadowThreshold: -1,
      shadowSoftness: 5,
      lightAzimuth: 999,
      lightElevation: 1,
      outline: { enabled: true, width: 5, color: "#111111" },
    });
    expect(clamped.shading).toBe("toon");
    expect(clamped.bands).toBe(5);
    expect(clamped.shadowThreshold).toBe(0.05);
    expect(clamped.shadowSoftness).toBe(0.5);
    expect(clamped.lightAzimuth).toBe(180);
    expect(clamped.lightElevation).toBe(5);
    expect(clamped.outline).toEqual({ enabled: true, width: 0.25, color: "#111111" });

    const nanSafe = normalizeToonProfile({ bands: Number.NaN, shadowThreshold: Number.NaN });
    expect(nanSafe.bands).toBe(3);
    expect(nanSafe.shadowThreshold).toBe(0.45);
  });

  it("generates distinct quantized RGBA gradient ramps for Toon bands (non-flat)", () => {
    const data2 = buildToonGradientData(2, 0.5, 0);
    const data4 = buildToonGradientData(4, 0.5, 0);
    expect(data2.length).toBe(64 * 4);
    expect(data4.length).toBe(64 * 4);

    const uniqueLevels = (arr: Uint8Array) => {
      const set = new Set<number>();
      for (let i = 0; i < 64; i++) {
        expect(arr[i * 4 + 3]).toBe(255); // alpha always opaque
        set.add(arr[i * 4]);
      }
      return Array.from(set).sort((a, b) => a - b);
    };

    const levels2 = uniqueLevels(data2);
    const levels4 = uniqueLevels(data4);
    expect(levels2.length).toBe(2);
    expect(levels4.length).toBe(4);
    expect(levels4[3]).toBeGreaterThan(levels4[0]);

    // Softness introduces intermediate blended steps
    const dataSoft = buildToonGradientData(3, 0.5, 0.35);
    expect(uniqueLevels(dataSoft).length).toBeGreaterThan(3);
  });

  it("rotates directional key light vector while preserving radius", () => {
    const [x1, y1, z1] = computeKeyLightPosition(0, 45, 16);
    const [x2, y2, z2] = computeKeyLightPosition(90, 45, 16);
    expect(Math.hypot(x1, y1, z1)).toBeCloseTo(16, 4);
    expect(Math.hypot(x2, y2, z2)).toBeCloseTo(16, 4);
    expect(x1).toBeCloseTo(0, 4);
    expect(z1).toBeGreaterThan(10);
    expect(x2).toBeGreaterThan(10);
    expect(z2).toBeCloseTo(0, 4);
  });

  it("P1-04: enforces part -> material slot -> draft toonProfile precedence", () => {
    const resolved = resolveDraftRenderInput({
      draftId: "d_prec",
      toonProfile: { shading: "toon", bands: 3, outline: { enabled: true, width: 0.04, color: "#111111" } },
      materials: {
        metal: { shading: "toon", bands: 4, roughness: 0.25, metalness: 0.9, outline: { width: 0.02 } },
      },
      parts: [
        { name: "p_global", shape: "block", pos: [0, 0, 0], size: [1, 1, 1], color: "#aaa" },
        { name: "p_slot", shape: "block", material: "metal", pos: [1, 0, 0], size: [1, 1, 1], color: "#bbb" },
        {
          name: "p_override",
          shape: "block",
          material: "metal",
          toonProfile: { bands: 5, outline: { color: "#ff0055" } },
          pos: [2, 0, 0],
          size: [1, 1, 1],
          color: "#ccc",
        },
      ],
    });

    expect(resolved.parts[0].toonProfile?.bands).toBe(3);
    expect(resolved.parts[0].toonProfile?.outline?.width).toBe(0.04);

    expect(resolved.parts[1].toonProfile?.bands).toBe(4);
    expect(resolved.parts[1].toonProfile?.outline?.width).toBe(0.02);
    expect(resolved.parts[1].toonProfile?.outline?.color).toBe("#111111");
    expect(resolved.parts[1].roughness).toBe(0.25);
    expect(resolved.parts[1].metalness).toBe(0.9);

    expect(resolved.parts[2].toonProfile?.bands).toBe(5);
    expect(resolved.parts[2].toonProfile?.outline?.width).toBe(0.02);
    expect(resolved.parts[2].toonProfile?.outline?.color).toBe("#ff0055");
  });

  it("P1-04 (AgentMaterial audit parity): delivers 5 bands on reopen and updates 3 -> 5 bands live", async () => {
    capturedStageProps.last = null;
    const draftV1 = {
      draftId: "a",
      projectId: "proj-r1-md",
      versionId: "v1",
      name: "QABox",
      toonProfile: { shading: "toon", bands: 3, outline: { enabled: true, width: 0.02, color: "#331122" } },
      materials: { metal: { shading: "toon", bands: 3 } },
      parts: [{ name: "grip", shape: "block", material: "metal", pos: [0, 0.5, 0], size: [1, 1, 1], color: "#336699" }],
    };
    const draftV2 = {
      ...draftV1,
      versionId: "v2",
      toonProfile: { shading: "toon", bands: 5, outline: { enabled: true, width: 0.02, color: "#331122" } },
      materials: { metal: { shading: "toon", bands: 5 } },
    };
    let currentDraft = draftV1;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).includes("/assets/a/draft")) {
          return Response.json({ ok: true, draft: currentDraft });
        }
        return Response.json({ ok: true, drafts: [], presets: [], overlay: { added: [], overrides: {}, removed: [] } });
      })
    );

    const { rerender } = render(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-r1-md"
        session="s1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef() as any}
        onClose={() => {}}
        draftRequest={{ draftId: "a", draftVersionId: "v1" } as any}
      />
    );

    await waitFor(() => expect(capturedStageProps.last?.parts?.[0]?.name).toBe("grip"));
    expect(capturedStageProps.last.parts[0].toonProfile?.bands).toBe(3);
    expect(capturedStageProps.last.toonProfile?.bands).toBe(3);
    expect(capturedStageProps.last.materials?.metal?.bands).toBe(3);

    currentDraft = draftV2;
    rerender(
      <CreatorWorkbenchPane
        tab="workbench"
        project="proj-r1-md"
        session="s1"
        pick={null}
        connected={false}
        live={false}
        onLive={() => {}}
        onTabChange={() => {}}
        agentRef={React.createRef() as any}
        onClose={() => {}}
        draftRequest={{ draftId: "a", draftVersionId: "v2" } as any}
      />
    );

    await waitFor(() => {
      const p = capturedStageProps.last;
      const bands = p?.parts?.[0]?.toonProfile?.bands ?? p?.toonProfile?.bands ?? p?.materials?.metal?.bands ?? null;
      expect(bands).toBe(5);
    });
    expect(capturedStageProps.last.toonProfile?.bands).toBe(5);
    expect(capturedStageProps.last.materials?.metal?.bands).toBe(5);
    vi.unstubAllGlobals();
  });
});
