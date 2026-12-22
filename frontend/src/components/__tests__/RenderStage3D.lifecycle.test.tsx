import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

const stats = vi.hoisted(() => ({
  rendererCreated: 0,
  rendererDisposed: 0,
  controlsCreated: 0,
  controlsDisposed: 0,
  transformCreated: 0,
  transformDisposed: 0,
  transformAttach: [] as string[],
  transformDetachCount: 0,
  transformModes: [] as string[],
  geomDisposed: 0,
  matDisposed: 0,
  lastCamera: null as any,
  lastControls: null as any,
  lastScene: null as any,
  rafCallbacks: [] as FrameRequestCallback[],
}));

vi.mock("three", async () => {
  const actual = await vi.importActual<typeof import("three")>("three");

  class MockWebGLRenderer {
    domElement: HTMLCanvasElement;
    constructor() {
      stats.rendererCreated += 1;
      this.domElement = document.createElement("canvas");
      this.domElement.toDataURL = () => "";
    }
    setPixelRatio() {}
    setSize() {}
    render(scene: any, camera: any) {
      stats.lastScene = scene;
      stats.lastCamera = camera;
    }
    getContext() {
      return { isContextLost: () => false };
    }
    dispose() {
      stats.rendererDisposed += 1;
    }
  }

  const origGeomDispose = actual.BufferGeometry.prototype.dispose;
  actual.BufferGeometry.prototype.dispose = function () {
    stats.geomDisposed += 1;
    return origGeomDispose.call(this);
  };

  const origMatDispose = actual.Material.prototype.dispose;
  actual.Material.prototype.dispose = function () {
    stats.matDisposed += 1;
    return origMatDispose.call(this);
  };

  return {
    ...actual,
    WebGLRenderer: MockWebGLRenderer,
  };
});

vi.mock("three/examples/jsm/controls/OrbitControls.js", () => ({
  OrbitControls: class MockOrbitControls {
    enableDamping = false;
    enabled = true;
    target = {
      x: 0,
      y: 0,
      z: 0,
      set(x: number, y: number, z: number) {
        this.x = x;
        this.y = y;
        this.z = z;
        return this;
      },
      copy(v: any) {
        this.x = v.x;
        this.y = v.y;
        this.z = v.z;
        return this;
      },
    };
    constructor(camera: any, _dom: any) {
      stats.controlsCreated += 1;
      stats.lastCamera = camera;
      stats.lastControls = this;
    }
    update() {}
    dispose() {
      stats.controlsDisposed += 1;
    }
  },
}));

vi.mock("three/examples/jsm/controls/TransformControls.js", async () => {
  const THREE = await vi.importActual<typeof import("three")>("three");
  return {
    TransformControls: class MockTransformControls {
      dragging = false;
      axis: string | null = null;
      object: any = null;
      helper: any;
      constructor(_camera: any, _dom: any) {
        stats.transformCreated += 1;
        this.helper = new THREE.Object3D();
      }
      setSize() {}
      setMode(mode: string) {
        stats.transformModes.push(mode);
      }
      getHelper() {
        return this.helper;
      }
      attach(obj: any) {
        this.object = obj;
        stats.transformAttach.push(String(obj?.name || ""));
      }
      detach() {
        this.object = null;
        stats.transformDetachCount += 1;
      }
      addEventListener() {}
      dispose() {
        stats.transformDisposed += 1;
      }
    },
  };
});

import { RenderStage3D, type StagePart } from "../RenderStage3D";

const TWO_PARTS: StagePart[] = [
  { name: "Trunk", shape: "cylinder", pos: [0, 2, 0], size: [1, 4, 1], color: "#5c4033" },
  { name: "Canopy", shape: "ball", pos: [0, 5, 0], size: [3, 3, 3], color: "#2d6a4f" },
];

const THREE_PARTS: StagePart[] = [
  ...TWO_PARTS,
  { name: "AddedBlock", shape: "block", pos: [1, 1, 0], size: [1, 1, 1], color: "#60a5fa" },
];

describe("RenderStage3D 4-layer lifecycle (P1-08)", () => {
  beforeEach(() => {
    stats.rendererCreated = 0;
    stats.rendererDisposed = 0;
    stats.controlsCreated = 0;
    stats.controlsDisposed = 0;
    stats.transformCreated = 0;
    stats.transformDisposed = 0;
    stats.transformAttach = [];
    stats.transformDetachCount = 0;
    stats.transformModes = [];
    stats.geomDisposed = 0;
    stats.matDisposed = 0;
    stats.lastCamera = null;
    stats.lastControls = null;
    stats.lastScene = null;
    stats.rafCallbacks = [];

    if (typeof globalThis.ResizeObserver === "undefined") {
      (globalThis as any).ResizeObserver = class {
        observe() {}
        disconnect() {}
      };
    }
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      stats.rafCallbacks.push(cb);
      return stats.rafCallbacks.length;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("toggling selectedPartName 100 times creates 0 new WebGLRenderer/contexts, disposes 0 geometries, and preserves camera", () => {
    const { rerender, unmount } = render(
      <RenderStage3D mode="modeling" parts={TWO_PARTS} selectedPartName="" />
    );

    expect(stats.rendererCreated).toBe(1);
    expect(stats.controlsCreated).toBe(1);
    expect(stats.lastCamera).toBeTruthy();
    expect(stats.lastControls).toBeTruthy();

    // Simulate user orbiting camera to a custom viewpoint
    stats.lastCamera.position.set(12.3, 7.4, -5.6);
    stats.lastControls.target.set(1.5, 2.2, -0.8);

    const geomDisposedBefore = stats.geomDisposed;
    const matDisposedBefore = stats.matDisposed;

    // Toggle selectedPartName 100 times
    const names = ["Trunk", "Canopy", ""];
    for (let i = 0; i < 100; i++) {
      rerender(
        <RenderStage3D
          mode="modeling"
          parts={TWO_PARTS}
          selectedPartName={names[i % names.length]}
        />
      );
    }

    // Zero new renderers, zero new OrbitControls, zero geometry/material rebuilds
    expect(stats.rendererCreated).toBe(1);
    expect(stats.rendererDisposed).toBe(0);
    expect(stats.controlsCreated).toBe(1);
    expect(stats.geomDisposed).toBe(geomDisposedBefore);
    expect(stats.matDisposed).toBe(matDisposedBefore);

    // TransformControls created once and reused across selections
    expect(stats.transformCreated).toBe(1);
    expect(stats.transformDisposed).toBe(0);
    expect(stats.transformAttach.length).toBeGreaterThan(50);

    // Camera position & OrbitControls target preserved identically
    expect(stats.lastCamera.position.x).toBeCloseTo(12.3);
    expect(stats.lastCamera.position.y).toBeCloseTo(7.4);
    expect(stats.lastCamera.position.z).toBeCloseTo(-5.6);
    expect(stats.lastControls.target.x).toBeCloseTo(1.5);
    expect(stats.lastControls.target.y).toBeCloseTo(2.2);
    expect(stats.lastControls.target.z).toBeCloseTo(-0.8);

    // Toggle wireframe, sockets, gizmoMode in-place
    fireEvent.click(screen.getByRole("button", { name: "线框" }));
    fireEvent.click(screen.getByRole("button", { name: "挂点" }));
    fireEvent.click(screen.getByRole("button", { name: "旋转" }));
    fireEvent.click(screen.getByRole("button", { name: "缩放" }));
    expect(stats.rendererCreated).toBe(1);
    expect(stats.geomDisposed).toBe(geomDisposedBefore);
    expect(stats.matDisposed).toBe(matDisposedBefore);

    // Run one animation frame so renderer.render populates lastScene
    const pendingCb = stats.rafCallbacks.pop();
    if (pendingCb) pendingCb(performance.now() + 16);

    // Verify emissive highlight updated in-place on final selected part ("Trunk" since 99 % 3 === 0)
    const meshes: any[] = [];
    stats.lastScene.traverse((o: any) => {
      if (o.isMesh && (o.name === "Trunk" || o.name === "Canopy")) meshes.push(o);
    });
    const trunk = meshes.find((m) => m.name === "Trunk");
    const canopy = meshes.find((m) => m.name === "Canopy");
    expect(trunk.material.emissiveIntensity).toBeCloseTo(0.35);
    expect(trunk.material.wireframe).toBe(true);
    expect(canopy.material.emissiveIntensity).toBe(0);

    // Unmount disposes renderer, OrbitControls, TransformControls, and all geometries/materials
    unmount();
    expect(stats.rendererDisposed).toBe(1);
    expect(stats.controlsDisposed).toBe(1);
    expect(stats.transformDisposed).toBe(1);
    expect(stats.geomDisposed).toBeGreaterThan(geomDisposedBefore);
    expect(stats.matDisposed).toBeGreaterThan(matDisposedBefore);
  });

  it("rebuilds and disposes old geometries/materials on parts change without recreating renderer or resetting camera", () => {
    const { rerender, unmount } = render(
      <RenderStage3D mode="modeling" parts={TWO_PARTS} selectedPartName="Trunk" />
    );

    stats.lastCamera.position.set(4.2, 8.1, 15.0);
    stats.lastControls.target.set(0.5, 1.5, 0.5);

    const geomDisposedBefore = stats.geomDisposed;
    const matDisposedBefore = stats.matDisposed;

    rerender(
      <RenderStage3D mode="modeling" parts={THREE_PARTS} selectedPartName="Trunk" />
    );

    // Old 2 meshes disposed, renderer NOT recreated, camera preserved
    expect(stats.rendererCreated).toBe(1);
    expect(stats.rendererDisposed).toBe(0);
    expect(stats.geomDisposed).toBe(geomDisposedBefore + 2);
    expect(stats.matDisposed).toBe(matDisposedBefore + 2);
    expect(stats.lastCamera.position.x).toBeCloseTo(4.2);
    expect(stats.lastCamera.position.y).toBeCloseTo(8.1);
    expect(stats.lastCamera.position.z).toBeCloseTo(15.0);
    expect(stats.lastControls.target.x).toBeCloseTo(0.5);
    expect(stats.lastControls.target.y).toBeCloseTo(1.5);
    expect(stats.lastControls.target.z).toBeCloseTo(0.5);

    // TransformControls re-attached to the newly built Trunk mesh
    expect(stats.transformAttach[stats.transformAttach.length - 1]).toBe("Trunk");

    unmount();
    expect(stats.rendererDisposed).toBe(1);
  });

  it("toggling VFX playing/backdrop and entity walkTest creates 0 new renderers", () => {
    const baseVfx = {
      playing: true,
      speed: 1,
      backdrop: "night" as const,
      showProp: true,
      layers: {
        core: { enabled: true, intensity: 1, color: "#ff9e2c" },
        sparks: { enabled: true, rate: 20, color: "#fde047" },
        smoke: { enabled: true, opacity: 0.4, color: "#94a3b8" },
        light: { enabled: true, range: 12, color: "#fbbf24" },
      },
    };
    const { rerender, unmount } = render(<RenderStage3D mode="vfx" vfx={baseVfx} />);
    expect(stats.rendererCreated).toBe(1);

    const gBefore = stats.geomDisposed;
    rerender(<RenderStage3D mode="vfx" vfx={{ ...baseVfx, playing: false, speed: 2, backdrop: "dusk" }} />);
    rerender(<RenderStage3D mode="vfx" vfx={{ ...baseVfx, playing: true, speed: 0.5, backdrop: "day" }} />);
    expect(stats.rendererCreated).toBe(1);
    expect(stats.geomDisposed).toBe(gBefore);

    // Switching to entity mode & toggling walkTest still keeps 1 renderer
    const entity = {
      name: "Hero",
      walkSpeed: 16,
      jumpPower: 50,
      jumpHeight: 7,
      health: 100,
      maxHealth: 100,
      transparency: 0,
      lightRange: 0,
      autoRotate: true,
    };
    rerender(<RenderStage3D mode="entity" entity={entity} />);
    fireEvent.click(screen.getByRole("button", { name: "暂停步伐" }));
    fireEvent.click(screen.getByRole("button", { name: "步伐试测" }));
    expect(stats.rendererCreated).toBe(1);

    unmount();
    expect(stats.rendererDisposed).toBe(1);
  });
});
