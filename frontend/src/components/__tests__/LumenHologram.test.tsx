// @vitest-environment jsdom
import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DynamicIsland } from "../DynamicIsland";
import { JarvisHoloOrb } from "../JarvisHoloOrb";
import type { JarvisMorphState } from "../JarvisMiniMorphOrb";
import { MAX_GROUPS, STRIDE } from "../lumen/geometry";
import { clearLumenModelCache, getLumenModel } from "../lumen/forms";
import { LUMEN_STATE_PROFILES, type LumenFormId } from "../lumen/profiles";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const ALL_FORM_IDS: LumenFormId[] = [
  "core",
  "ignition",
  "galaxy",
  "flux",
  "lattice",
  "antenna",
  "terrain",
  "turbine",
  "reticle",
  "alert",
  "reconnect",
  "bloom",
];

const ALL_MORPH_STATES: JarvisMorphState[] = [
  "idle",
  "thinking",
  "reading",
  "editing",
  "building",
  "verifying",
  "running",
  "listening",
  "speaking",
  "reconnecting",
  "attention",
  "done",
];

describe("Lumen holographic engine & forms", () => {
  it("builds all 12 curated GameCraft forms cleanly at compact, medium, and full LOD with caching", () => {
    clearLumenModelCache();
    for (const lod of ["compact", "medium", "full"] as const) {
      for (const formId of ALL_FORM_IDS) {
        const model = getLumenModel(formId, lod);
        expect(model.formId).toBe(formId);
        expect(model.lines.length).toBeGreaterThan(0);
        expect(model.lines.length % STRIDE).toBe(0);
        expect(model.motions.length).toBeGreaterThanOrEqual(1);
        expect(model.motions.length).toBeLessThanOrEqual(MAX_GROUPS);
        // Spot-check finite coordinates
        for (let i = 0; i < Math.min(model.lines.length, 640); i++) {
          expect(Number.isFinite(model.lines[i])).toBe(true);
        }
        // Cache hit returns identical object reference
        expect(getLumenModel(formId, lod)).toBe(model);
      }
    }
  });

  it("maps every JarvisOrbMode and JarvisMorphState to a valid Lumen profile and form", () => {
    for (const [key, prof] of Object.entries(LUMEN_STATE_PROFILES)) {
      expect(ALL_FORM_IDS).toContain(prof.formId);
      expect(prof.labelZh.length).toBeGreaterThan(0);
      expect(prof.colorLow).toHaveLength(3);
      expect(prof.colorHigh).toHaveLength(3);
      expect(prof.colorHot).toHaveLength(3);
      expect(prof.primaryRgb).toHaveLength(3);
      expect(prof.accentRgb).toHaveLength(3);
      expect(prof.morphSec).toBeGreaterThan(0.2);
      expect(prof.morphSec).toBeLessThanOrEqual(0.9);
      expect(key.length).toBeGreaterThan(0);
    }
  });

  it("renders JarvisHoloOrb across all 12 agent morphState values cleanly", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    const onClick = vi.fn();
    const { rerender } = render(
      <JarvisHoloOrb morphState="idle" size={64} interactive onClick={onClick} />
    );
    const btn = screen.getByTestId("jarvis-holo-orb");
    fireEvent.click(btn);
    expect(onClick).toHaveBeenCalledOnce();

    for (const state of ALL_MORPH_STATES) {
      rerender(<JarvisHoloOrb morphState={state} size={64} interactive onClick={onClick} />);
      expect(screen.getByTestId("jarvis-holo-orb").getAttribute("data-morph-state")).toBe(state);
    }
  });

  it("renders the new Lumen WebGL2 orb directly inside the DynamicIsland capsule bar without an expanded large card", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    const baseProps = {
      onToggle: vi.fn(),
      onClose: vi.fn(),
      sending: false,
      workingCount: 0,
      needsYouCount: 0,
      workersTotal: 0,
      onStopAll: vi.fn(),
      studioConnected: true,
      studioLabel: "Studio 已连接",
      onRefreshStudio: vi.fn(),
      proxyStatus: null,
      onOpenProxy: vi.fn(),
      mcpStatus: null,
      onOpenMcp: vi.fn(),
      previewSnapshot: null,
      onOpenSnapshot: vi.fn(),
      onQuickCapture: vi.fn(),
      onQuickPlaytest: vi.fn(),
      usageSnap: null,
      onOpenUsage: vi.fn(),
      drawerTab: null,
      diffCount: 0,
      builds: { steps: [] },
      onToggleDrawer: vi.fn(),
      onOpenWorkers: vi.fn(),
      onOpenCommandPalette: vi.fn(),
      onOpenSettings: vi.fn(),
      leftViewMode: "unified" as const,
      onToggleWebCompanion: vi.fn(),
      themePref: "dark" as const,
      onChangeTheme: vi.fn(),
      updaterState: null,
      canHideToTray: false,
      onHideToTray: vi.fn(),
    };

    const { rerender } = render(
      <DynamicIsland {...baseProps} open={false} liveActivityState="idle" />
    );
    const capsuleOrb = screen.getByTestId("jarvis-island-orb");
    expect(capsuleOrb.getAttribute("data-morph-state")).toBe("idle");
    expect(capsuleOrb.classList.contains("jarvis-orb-wrap")).toBe(true);
    expect(capsuleOrb.querySelector("svg")).toBeNull();
    expect(screen.queryByTestId("jarvis-island-lumen-orb")).toBeNull();

    rerender(<DynamicIsland {...baseProps} open={true} sending={true} liveActivityState="verifying" />);
    expect(screen.getByTestId("jarvis-island-orb").getAttribute("data-morph-state")).toBe("verifying");
    expect(screen.queryByTestId("jarvis-island-lumen-orb")).toBeNull();

    rerender(<DynamicIsland {...baseProps} open={true} needsYouCount={1} liveActivityState="attention" />);
    expect(screen.getByTestId("jarvis-island-orb").getAttribute("data-morph-state")).toBe("attention");
    expect(screen.queryByTestId("jarvis-island-lumen-orb")).toBeNull();
  });
});
