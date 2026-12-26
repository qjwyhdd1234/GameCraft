import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MiniGameViewportPanel, resolvePlatformViewportMeta } from "../../App";
import {
  buildToonGradientData,
  computeKeyLightPosition,
  normalizeToonProfile,
} from "../RenderStage3D";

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
});
