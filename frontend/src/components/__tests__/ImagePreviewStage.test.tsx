// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ImagePreviewStage } from "../ImagePreviewStage";
import { autoPixelZoom, parseSpriteAnimationMeta } from "../../utils/spritePreview";
import { api } from "../../api";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const SAMPLE_GAMECRAFT_ANIM = {
  schemaVersion: "gamecraft.sprite_animation.v1",
  title: "Knight",
  image: "sheet.png",
  size: { w: 64, h: 32 },
  fps: 8,
  loop: true,
  anchor: { name: "bottom_center", u: 0.5, v: 1.0 },
  frames: [
    { name: "idle_0", frame: { x: 0, y: 0, w: 32, h: 32 }, durationMs: 125 },
    { name: "walk_1", frame: { x: 32, y: 0, w: 32, h: 32 }, durationMs: 125 },
  ],
};

const SAMPLE_ASEPRITE = {
  frames: {
    "slime_0.png": { frame: { x: 0, y: 0, w: 16, h: 16 }, duration: 100 },
    "slime_1.png": { frame: { x: 16, y: 0, w: 16, h: 16 }, duration: 100 },
  },
  meta: {
    image: "slime_sheet.png",
    size: { w: 32, h: 16 },
  },
};

describe("spritePreview pure helpers", () => {
  it("parses GameCraft animation.json and Aseprite JSON while rejecting mismatched image basenames", () => {
    const gc = parseSpriteAnimationMeta(SAMPLE_GAMECRAFT_ANIM, "sheet.png");
    expect(gc).not.toBeNull();
    expect(gc?.schema).toBe("gamecraft");
    expect(gc?.frames).toHaveLength(2);
    expect(gc?.anchor).toEqual({ name: "bottom_center", u: 0.5, v: 1.0 });

    // Sibling preview.png must NOT be sliced as sheet.png
    expect(parseSpriteAnimationMeta(SAMPLE_GAMECRAFT_ANIM, "preview.png")).toBeNull();

    const ase = parseSpriteAnimationMeta(SAMPLE_ASEPRITE, "slime_sheet.png");
    expect(ase).not.toBeNull();
    expect(ase?.schema).toBe("aseprite");
    expect(ase?.fps).toBe(10);
    expect(ase?.frames.map((f) => f.name)).toEqual(["slime_0.png", "slime_1.png"]);

    expect(parseSpriteAnimationMeta(SAMPLE_ASEPRITE, "other.png")).toBeNull();
    expect(parseSpriteAnimationMeta({ frames: [] }, "sheet.png")).toBeNull();
  });

  it("enables crisp auto pixel zoom for small sprites and leaves large images in smooth fit mode", () => {
    expect(autoPixelZoom(32, 32)).toEqual({ pixelated: true, zoom: 4 });
    expect(autoPixelZoom(128, 64)).toEqual({ pixelated: true, zoom: 2 });
    expect(autoPixelZoom(1024, 768)).toEqual({ pixelated: false, zoom: "fit" });
  });
});

describe("ImagePreviewStage component", () => {
  it("renders normal image with pixel/checkerboard toggles and zero extra reads when no animation.json exists", async () => {
    const listSpy = vi.spyOn(api, "listFiles");
    const readSpy = vi.spyOn(api, "readFile");

    render(
      <ImagePreviewStage
        imagePath="assets/concept/hero.png"
        imageUrl="/raw/hero.png"
        projectId="proj_1"
        alt="hero.png"
        siblingFiles={["hero.png", "notes.md"]}
      />
    );

    expect(listSpy).not.toHaveBeenCalled();
    expect(readSpy).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /播动画/ })).toBeNull();

    const img = screen.getByAltText("hero.png") as HTMLImageElement;
    expect(img.style.imageRendering).toBe("auto");

    const pixelBtn = screen.getByRole("button", { name: /像素锐利/ });
    fireEvent.click(pixelBtn);
    expect(pixelBtn.getAttribute("aria-pressed")).toBe("true");
    expect(img.style.imageRendering).toBe("pixelated");

    const checkerBtn = screen.getByRole("button", { name: /棋盘格/ });
    fireEvent.click(checkerBtn);
    expect(checkerBtn.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("img-preview-viewport").className).toContain("checkerboard");
  });

  it("auto-detects sibling animation.json for sheet.png, supports frame stepping, anchor crosshair, and sheet view switch", async () => {
    vi.spyOn(api, "readFile").mockResolvedValue({
      path: "assets/sprites/knight/animation.json",
      name: "animation.json",
      ext: ".json",
      content: JSON.stringify(SAMPLE_GAMECRAFT_ANIM),
      lines: 20,
      bytes: 400,
      truncated: false,
    });

    render(
      <ImagePreviewStage
        imagePath="assets/sprites/knight/sheet.png"
        imageUrl="/raw/knight/sheet.png"
        projectId="proj_1"
        alt="sheet.png"
        siblingFiles={["sheet.png", "animation.json"]}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId("sprite-anim-controls")).toBeTruthy();
    });

    expect(screen.getByTestId("sprite-frame-label").textContent).toContain("1/2 · idle_0");
    expect(screen.getByTestId("sprite-anim-canvas")).toBeTruthy();

    // Step to next frame
    fireEvent.click(screen.getByRole("button", { name: "下一帧" }));
    expect(screen.getByTestId("sprite-frame-label").textContent).toContain("2/2 · walk_1");

    // Toggle anchor crosshair
    expect(screen.queryByTestId("sprite-anchor-overlay")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /锚点/ }));
    expect(screen.getByTestId("sprite-anchor-overlay")).toBeTruthy();

    // Switch back to full sprite sheet view
    fireEvent.click(screen.getByRole("button", { name: /整张图/ }));
    expect(screen.queryByTestId("sprite-anim-canvas")).toBeNull();
    expect(screen.getByAltText("sheet.png").style.imageRendering).toBe("pixelated");
  });

  it("ignores stale async animation.json responses when switching images quickly", async () => {
    let resolveSlow!: (v: any) => void;
    const slowPromise = new Promise((resolve) => {
      resolveSlow = resolve;
    });
    vi.spyOn(api, "listFiles").mockImplementation(async (dir = ".") => {
      if (dir === "assets/sprites/slow") {
        return {
          cwd: dir,
          items: [
            { name: "sheet.png", path: `${dir}/sheet.png`, isDir: false, bytes: 100, ext: ".png" },
            { name: "animation.json", path: `${dir}/animation.json`, isDir: false, bytes: 100, ext: ".json" },
          ],
        };
      }
      return {
        cwd: dir,
        items: [{ name: "plain.png", path: `${dir}/plain.png`, isDir: false, bytes: 100, ext: ".png" }],
      };
    });
    vi.spyOn(api, "readFile").mockReturnValue(slowPromise as any);

    const { rerender } = render(
      <ImagePreviewStage
        imagePath="assets/sprites/slow/sheet.png"
        imageUrl="/raw/slow/sheet.png"
        projectId="proj_1"
        alt="sheet.png"
      />
    );

    // Switch immediately to plain image before slow readFile resolves
    rerender(
      <ImagePreviewStage
        imagePath="assets/other/plain.png"
        imageUrl="/raw/other/plain.png"
        projectId="proj_1"
        alt="plain.png"
      />
    );

    resolveSlow({
      path: "assets/sprites/slow/animation.json",
      content: JSON.stringify(SAMPLE_GAMECRAFT_ANIM),
      lines: 20,
      bytes: 400,
      truncated: false,
    });

    await waitFor(() => {
      expect(screen.queryByTestId("sprite-anim-controls")).toBeNull();
    });
    expect(screen.queryByRole("button", { name: /播动画/ })).toBeNull();
  });
});
