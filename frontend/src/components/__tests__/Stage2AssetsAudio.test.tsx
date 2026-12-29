// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AudioWaveformPreview } from "../AudioWaveformPreview";
import {
  SpriteAssetMetaBar,
  matchSfxAsset,
  matchSpriteAsset,
  type Stage2SfxAsset,
  type Stage2SpriteAsset,
} from "../SpriteAssetMetaBar";
import { FileExplorerPane } from "../FileExplorerPane";
import { api } from "../../api";

const SAMPLE_SPRITE: Stage2SpriteAsset = {
  assetId: "spr_knight_01",
  title: "圣骑主角",
  kind: "character",
  versionId: "v2_abc123",
  revision: 2,
  updatedAt: "2026-12-29T10:15:00Z",
  exportDir: "assets/sprites/knight",
  previewPath: "assets/sprites/knight/sheet.png",
  outputPaths: ["assets/sprites/knight/sheet.png", "assets/sprites/knight/idle.png"],
  qa: { ok: true, warnings: [] },
  versions: [
    { versionId: "v1_init", revision: 1, savedAt: "2026-12-29T09:00:00Z", label: "初版立绘" },
    { versionId: "v2_abc123", revision: 2, savedAt: "2026-12-29T10:15:00Z", label: "精修铠甲高光" },
  ],
};

const SAMPLE_SFX: Stage2SfxAsset = {
  assetId: "sfx_sword_hit",
  title: "重剑命中音效",
  versionId: "sv2_9911",
  revision: 2,
  updatedAt: "2026-12-29T11:00:00Z",
  exportDir: "assets/sfx/combat",
  wavPaths: ["assets/sfx/combat/sword_hit.wav"],
  qaSummary: { status: "warn", warnings: ["峰值接近 -0.3 dBFS"] },
  versions: [
    { versionId: "sv1_0010", revision: 1, createdAt: "2026-12-29T09:30:00Z" },
    { versionId: "sv2_9911", revision: 2, createdAt: "2026-12-29T11:00:00Z" },
  ],
};

const SAMPLE_WAVEFORM = {
  ok: true,
  path: "assets/sfx/combat/sword_hit.wav",
  durationSec: 1.5,
  sampleRate: 44100,
  channels: 2,
  sampleWidth: 2,
  frameCount: 66150,
  fileSize: 264644,
  peaks: Array.from({ length: 64 }, (_, i) => Number((0.15 + 0.8 * Math.abs(Math.sin(i * 0.2))).toFixed(3))),
};

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn());
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Stage2 path matching helpers", () => {
  it("matches sprite and sfx assets by exact path and directory prefix without false prefix overlap", () => {
    expect(matchSpriteAsset([SAMPLE_SPRITE], "./assets/sprites/knight/sheet.png")?.assetId).toBe("spr_knight_01");
    expect(matchSpriteAsset([SAMPLE_SPRITE], "assets/sprites/knight/extra/walk.png")?.assetId).toBe("spr_knight_01");
    expect(matchSpriteAsset([SAMPLE_SPRITE], "assets/sprites/knight2/sheet.png")).toBeNull();
    expect(matchSfxAsset([SAMPLE_SFX], "assets/sfx/combat/sword_hit.wav")?.assetId).toBe("sfx_sword_hit");
    expect(matchSfxAsset([SAMPLE_SFX], "assets/sfx/combat_extra/hit.wav")).toBeNull();
  });
});

describe("AudioWaveformPreview", () => {
  it("renders PCM waveform bars, audio metadata, and play/loop toggles for wav files", async () => {
    const fetchMock = vi.mocked(fetch).mockResolvedValue({
      ok: true,
      json: async () => SAMPLE_WAVEFORM,
    } as Response);

    render(
      <AudioWaveformPreview
        projectId="proj_1"
        audioPath="assets/sfx/combat/sword_hit.wav"
        fileBytes={264644}
      />
    );

    await waitFor(() => {
      expect(screen.getAllByTestId("audio-waveform-bar")).toHaveLength(64);
    });

    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/api/stage2/sfx/waveform?project_id=proj_1&path=assets%2Fsfx%2Fcombat%2Fsword_hit.wav&bars=64"),
      expect.anything()
    );
    expect(screen.getByTestId("audio-filename").textContent).toBe("sword_hit.wav");
    expect(screen.getByTestId("audio-duration-meta").textContent).toBe("1.50s");
    expect(screen.getByTestId("audio-samplerate-meta").textContent).toBe("44.1 kHz");
    expect(screen.getByTestId("audio-channels-meta").textContent).toBe("立体声");

    const audioEl = screen.getByTestId("audio-native-element") as HTMLAudioElement;
    expect(audioEl.getAttribute("src")).toBe(api.rawFileUrl("assets/sfx/combat/sword_hit.wav", "proj_1"));

    // Loop toggle
    const loopBtn = screen.getByTestId("audio-loop-toggle");
    expect(loopBtn.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(loopBtn);
    expect(loopBtn.getAttribute("aria-pressed")).toBe("true");
    expect(audioEl.loop).toBe(true);

    // Play button handles jsdom play rejection gracefully
    const playSpy = vi.spyOn(audioEl, "play").mockRejectedValue(new Error("jsdom unsupported"));
    fireEvent.click(screen.getByTestId("audio-play-toggle"));
    await waitFor(() => {
      expect(playSpy).toHaveBeenCalledTimes(1);
    });
  });

  it("seeks playback position and highlights played bars when clicking the waveform", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      json: async () => SAMPLE_WAVEFORM,
    } as Response);

    render(
      <AudioWaveformPreview
        projectId="proj_1"
        audioPath="assets/sfx/combat/sword_hit.wav"
      />
    );

    const scrubber = await screen.findByTestId("audio-waveform-scrubber");
    vi.spyOn(scrubber, "getBoundingClientRect").mockReturnValue({
      left: 100,
      top: 0,
      right: 300,
      bottom: 80,
      width: 200,
      height: 80,
      x: 100,
      y: 0,
      toJSON: () => {},
    });

    fireEvent.click(scrubber, { clientX: 200 }); // 50%

    await waitFor(() => {
      expect(screen.getByTestId("audio-time-readout").textContent).toContain("0:00.8 / 0:01.5");
    });

    const bars = screen.getAllByTestId("audio-waveform-bar");
    const playedCount = bars.filter((b) => b.getAttribute("data-played") === "true").length;
    expect(playedCount).toBeGreaterThan(28);
    expect(playedCount).toBeLessThan(36);
  });

  it("gracefully degrades to native player when waveform API fails", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 500,
    } as Response);

    render(
      <AudioWaveformPreview
        projectId="proj_1"
        audioPath="assets/sfx/combat/broken.wav"
        fileBytes={4096}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId("audio-waveform-fallback").textContent).toContain("波形暂不可用");
    });
    expect(screen.getByTestId("audio-native-element")).toBeTruthy();
    expect(screen.getByTestId("audio-size-meta").textContent).toBe("4.0 KB");
  });

  it("skips waveform API fetch for non-WAV formats (.mp3) and uses native player", async () => {
    const fetchMock = vi.mocked(fetch);

    render(
      <AudioWaveformPreview
        projectId="proj_1"
        audioPath="assets/bgm/theme.mp3"
      />
    );

    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByTestId("audio-waveform-fallback").textContent).toContain(".mp3");
    expect(screen.getByTestId("audio-native-element")).toBeTruthy();
  });

  it("renders SFX asset metadata, toggles version history, and triggers onSendPrompt for adjust/revert", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      json: async () => SAMPLE_WAVEFORM,
    } as Response);
    const onSendPrompt = vi.fn();

    render(
      <AudioWaveformPreview
        projectId="proj_1"
        audioPath="assets/sfx/combat/sword_hit.wav"
        sfxAsset={SAMPLE_SFX}
        onSendPrompt={onSendPrompt}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId("sfx-asset-meta-bar")).toBeTruthy();
    });
    expect(screen.getByTestId("sfx-version-badge").textContent).toBe("v2");
    expect(screen.getByTestId("sfx-qa-badge").textContent).toContain("QA 警告");
    expect(screen.queryByTestId("sfx-history-list")).toBeNull();

    fireEvent.click(screen.getByTestId("sfx-history-toggle"));
    const historyList = screen.getByTestId("sfx-history-list");
    expect(historyList.textContent).toContain("sv1_0010");
    expect(historyList.textContent).toContain("sv2_9911");

    fireEvent.click(screen.getByTestId("sfx-adjust-btn"));
    expect(onSendPrompt).toHaveBeenLastCalledWith(expect.stringContaining("sfx_sword_hit"));
    expect(onSendPrompt).toHaveBeenLastCalledWith(expect.stringContaining("assets/sfx/combat/sword_hit.wav"));

    fireEvent.click(screen.getByTestId("sfx-revert-btn"));
    expect(onSendPrompt).toHaveBeenLastCalledWith(expect.stringContaining("撤回"));
    expect(onSendPrompt).toHaveBeenLastCalledWith(expect.stringContaining("sfx_sword_hit"));
  });
});

describe("SpriteAssetMetaBar", () => {
  it("displays title, kind, revision, QA badge, expands version history, and triggers refine/revert prompts", () => {
    const onSendPrompt = vi.fn();
    render(
      <SpriteAssetMetaBar
        asset={SAMPLE_SPRITE}
        filePath="assets/sprites/knight/sheet.png"
        onSendPrompt={onSendPrompt}
      />
    );

    expect(screen.getByText("圣骑主角")).toBeTruthy();
    expect(screen.getByTestId("sprite-kind-badge").textContent).toBe("character");
    expect(screen.getByTestId("sprite-version-badge").textContent).toBe("v2");
    expect(screen.getByTestId("sprite-qa-badge").textContent).toBe("QA 通过");

    fireEvent.click(screen.getByTestId("sprite-history-toggle"));
    const history = screen.getByTestId("sprite-history-list");
    expect(history.textContent).toContain("初版立绘");
    expect(history.textContent).toContain("精修铠甲高光");
    expect(history.textContent).toContain("v1_init");

    fireEvent.click(screen.getByTestId("sprite-refine-btn"));
    expect(onSendPrompt).toHaveBeenLastCalledWith(expect.stringContaining("spr_knight_01"));
    expect(onSendPrompt).toHaveBeenLastCalledWith(expect.stringContaining("assets/sprites/knight/sheet.png"));

    fireEvent.click(screen.getByTestId("sprite-revert-btn"));
    expect(onSendPrompt).toHaveBeenLastCalledWith(expect.stringContaining("撤回"));
    expect(onSendPrompt).toHaveBeenLastCalledWith(expect.stringContaining("spr_knight_01"));
  });
});

describe("FileExplorerPane Stage 2B integration", () => {
  it("opens AudioWaveformPreview when clicking a .wav file and SpriteAssetMetaBar above ImagePreviewStage for matched .png", async () => {
    vi.spyOn(api, "listFiles").mockResolvedValue({
      cwd: ".",
      items: [
        { name: "sheet.png", path: "assets/sprites/knight/sheet.png", isDir: false, bytes: 2048, ext: ".png" },
        { name: "sword_hit.wav", path: "assets/sfx/combat/sword_hit.wav", isDir: false, bytes: 264644, ext: ".wav" },
      ],
    });

    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage2/assets")) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            projectId: "proj_1",
            sprites: [SAMPLE_SPRITE],
            sfx: [SAMPLE_SFX],
          }),
        } as Response;
      }
      if (url.includes("/api/stage2/sfx/waveform")) {
        return {
          ok: true,
          json: async () => SAMPLE_WAVEFORM,
        } as Response;
      }
      return { ok: false, status: 404 } as Response;
    });

    const onSendPrompt = vi.fn();
    render(
      <FileExplorerPane
        projectId="proj_1"
        onMentionFile={vi.fn()}
        onImportImage={vi.fn()}
        onOpenModelPath={vi.fn()}
        onToast={vi.fn()}
        onSendPrompt={onSendPrompt}
      />
    );

    // Wait for directory and Stage 2 assets metadata
    await waitFor(() => {
      expect(screen.getByText("sheet.png")).toBeTruthy();
      expect(vi.mocked(fetch)).toHaveBeenCalledWith(
        expect.stringContaining("/api/stage2/assets?project_id=proj_1"),
        expect.anything()
      );
    });

    // Click matched PNG -> SpriteAssetMetaBar + ImagePreviewStage
    fireEvent.click(screen.getByText("sheet.png"));
    await waitFor(() => {
      expect(screen.getByTestId("sprite-asset-meta-bar")).toBeTruthy();
    });
    expect(screen.getByAltText("sheet.png")).toBeTruthy();
    fireEvent.click(screen.getByTestId("sprite-refine-btn"));
    expect(onSendPrompt).toHaveBeenLastCalledWith(expect.stringContaining("spr_knight_01"));

    // Click matched WAV -> AudioWaveformPreview + waveform + SFX metadata
    fireEvent.click(screen.getByText("sword_hit.wav"));
    await waitFor(() => {
      expect(screen.getByTestId("audio-waveform-preview")).toBeTruthy();
      expect(screen.getAllByTestId("audio-waveform-bar")).toHaveLength(64);
    });
    expect(screen.getByTestId("sfx-asset-meta-bar")).toBeTruthy();
  });

  it("keeps normal file browsing working when /api/stage2/assets fails", async () => {
    vi.spyOn(api, "listFiles").mockResolvedValue({
      cwd: ".",
      items: [
        { name: "main.luau", path: "src/main.luau", isDir: false, bytes: 120, ext: ".luau" },
      ],
    });
    vi.spyOn(api, "readFile").mockResolvedValue({
      path: "src/main.luau",
      name: "main.luau",
      ext: ".luau",
      content: "print('hello stage2')",
      lines: 1,
      bytes: 21,
      truncated: false,
    });
    vi.mocked(fetch).mockRejectedValue(new Error("network offline"));

    render(
      <FileExplorerPane
        projectId="proj_offline"
        onMentionFile={vi.fn()}
        onImportImage={vi.fn()}
        onOpenModelPath={vi.fn()}
        onToast={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByText("main.luau")).toBeTruthy();
    });

    fireEvent.click(screen.getByText("main.luau"));
    await waitFor(() => {
      expect(screen.getByText("print('hello stage2')")).toBeTruthy();
    });
  });
});
