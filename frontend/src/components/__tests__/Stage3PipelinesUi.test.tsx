// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { SpritePostProcessModal } from "../SpritePostProcessModal";
import {
  MinigamePreflightPanel,
  type MinigameAuditResponse,
} from "../MinigamePreflightPanel";
import { FileExplorerPane } from "../FileExplorerPane";
import { WorkflowRunDrawer } from "../WorkflowRunDrawer";
import { api } from "../../api";
import { stage2Api } from "../../apiStage2";
import type { SessionWorkflowState } from "../../types";

const AUDIT_OK_WX: MinigameAuditResponse = {
  ok: true,
  platform: "mini_wx",
  platformLabel: "微信小游戏",
  auditSource: "exported_bundle",
  bundleRelPath: "dist/mini_wx",
  budget: {
    mainBytes: 1800 * 1024,
    mainLimitBytes: 4 * 1024 * 1024,
    mainUsagePct: 43.9,
    totalBytes: 6 * 1024 * 1024,
    totalLimitBytes: 20 * 1024 * 1024,
    totalUsagePct: 30.0,
    status: "ok",
  },
  categories: {
    scripts: 420 * 1024,
    images: 980 * 1024,
    audio: 300 * 1024,
    data: 80 * 1024,
    other: 20 * 1024,
  },
  fileCount: 18,
  topFiles: [
    {
      path: "assets/bg_castle.png",
      bytes: 620 * 1024,
      kb: 620.0,
      category: "images",
      suggestion: "建议压缩为 WebP 或移入分包",
    },
  ],
  compatibility: {
    portable: true,
    blockerCount: 0,
    blockers: [],
  },
  devtools: {
    installed: true,
    version: "1.06.2409140",
    layoutOk: true,
    missingFiles: [],
  },
  recommendations: ["首包体积健康，可直接提审预览"],
};

const AUDIT_WARNING_TT: MinigameAuditResponse = {
  ok: true,
  platform: "mini_tt",
  platformLabel: "抖音小游戏",
  auditSource: "source_estimate",
  budget: {
    mainBytes: 3.5 * 1024 * 1024,
    mainLimitBytes: 4 * 1024 * 1024,
    mainUsagePct: 87.5,
    totalBytes: 11 * 1024 * 1024,
    totalLimitBytes: 20 * 1024 * 1024,
    totalUsagePct: 55.0,
    status: "warning",
  },
  categories: {
    scripts: 500 * 1024,
    images: 2200 * 1024,
    audio: 600 * 1024,
    data: 200 * 1024,
    other: 84 * 1024,
  },
  fileCount: 29,
  topFiles: [
    {
      path: "assets/hero_atlas.png",
      bytes: 1200 * 1024,
      kb: 1200.0,
      category: "images",
      suggestion: "量化为 64 色或启用远程资源",
    },
  ],
  compatibility: {
    portable: true,
    blockerCount: 0,
    blockers: [],
  },
  devtools: {
    installed: false,
    layoutOk: false,
    missingFiles: ["project.tt.json"],
  },
};

const AUDIT_OVER_BUDGET_WX: MinigameAuditResponse = {
  ok: true,
  platform: "mini_wx",
  platformLabel: "微信小游戏",
  auditSource: "exported_bundle",
  budget: {
    mainBytes: 4.8 * 1024 * 1024,
    mainLimitBytes: 4 * 1024 * 1024,
    mainUsagePct: 120.0,
    totalBytes: 14 * 1024 * 1024,
    totalLimitBytes: 20 * 1024 * 1024,
    totalUsagePct: 70.0,
    status: "over_budget",
  },
  categories: {
    scripts: 900 * 1024,
    images: 2500 * 1024,
    audio: 1300 * 1024,
    data: 150 * 1024,
    other: 65 * 1024,
  },
  fileCount: 41,
  topFiles: [
    {
      path: "audio/bgm_boss.mp3",
      bytes: 1280 * 1024,
      kb: 1280.0,
      category: "audio",
      suggestion: "降低码率至 64kbps 或改用流式加载",
    },
  ],
  compatibility: {
    portable: false,
    blockerCount: 1,
    blockers: [
      {
        code: "DOM_EVAL",
        message: "微信小游戏不支持 eval()",
        file: "src/loader.js",
        line: 42,
      },
    ],
  },
  devtools: {
    installed: true,
    version: "1.06.2409140",
    layoutOk: true,
    missingFiles: [],
  },
};

const baseWorkflowState: SessionWorkflowState = {
  sessionId: "sess_s3",
  memory: {
    session_id: "sess_s3",
    project_id: "proj_s3",
    summary_md: "Stage 3 联调中",
    facts: {},
    compacted_count: 1,
    updated_at: "2026-12-29T11:30:00Z",
  },
  journal: [],
  checkpoints: [],
  pendingSteers: [],
};

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn());
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Stage 3A SpritePostProcessModal", () => {
  it("renders defaults and submits modified grid/quantization/bg/anchor/fps options", async () => {
    const fetchMock = vi.mocked(fetch).mockResolvedValue({
      ok: true,
      json: async () => ({
        ok: true,
        assetId: "spr_ext_01",
        revision: 1,
        frameCount: 8,
        previewPath: "assets/sprites/hero/preview.png",
        atlasPath: "assets/sprites/hero/atlas.png",
        animationJsonPath: "assets/sprites/hero/animation.json",
        qa: { passed: true, warnings: [] },
      }),
    } as Response);
    const onProcessed = vi.fn();
    const onToast = vi.fn();

    render(
      <SpritePostProcessModal
        projectId="proj_s3"
        sourcePath="raw/hero_sheet.png"
        onClose={vi.fn()}
        onProcessed={onProcessed}
        onToast={onToast}
      />
    );

    expect((screen.getByLabelText("切帧列数 cols") as HTMLInputElement).value).toBe("1");
    expect((screen.getByLabelText("切帧行数 rows") as HTMLInputElement).value).toBe("1");
    expect((screen.getByLabelText("去背容差") as HTMLInputElement).value).toBe("28");
    expect((screen.getByLabelText("调色板量化") as HTMLSelectElement).value).toBe("0");
    expect((screen.getByLabelText("统一锚点") as HTMLSelectElement).value).toBe("bottom_center");
    expect((screen.getByLabelText("动画帧率 fps") as HTMLInputElement).value).toBe("8");
    expect((screen.getByLabelText("自动去背") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("导出 aseprite.json") as HTMLInputElement).checked).toBe(true);

    fireEvent.change(screen.getByLabelText("资产标题（可选）"), { target: { value: "主角奔跑" } });
    fireEvent.change(screen.getByLabelText("切帧列数 cols"), { target: { value: "4" } });
    fireEvent.change(screen.getByLabelText("切帧行数 rows"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("去背容差"), { target: { value: "40" } });
    fireEvent.change(screen.getByLabelText("调色板量化"), { target: { value: "32" } });
    fireEvent.change(screen.getByLabelText("统一锚点"), { target: { value: "center" } });
    fireEvent.change(screen.getByLabelText("动画帧率 fps"), { target: { value: "12" } });
    fireEvent.click(screen.getByLabelText("导出 aseprite.json"));

    fireEvent.click(screen.getByTestId("sprite-process-submit"));

    await waitFor(() => {
      expect(onProcessed).toHaveBeenCalledTimes(1);
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/stage2/sprite/process-external",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({ "Content-Type": "application/json" }),
      })
    );
    const body = JSON.parse(String(fetchMock.mock.calls[0][1]?.body));
    expect(body).toEqual({
      project_id: "proj_s3",
      sourcePath: "raw/hero_sheet.png",
      title: "主角奔跑",
      cols: 4,
      rows: 2,
      removeBackground: true,
      bgTolerance: 40,
      maxColors: 32,
      anchor: "center",
      fps: 12,
      exportAseprite: false,
    });
    expect(screen.getByTestId("sprite-process-success").textContent).toContain("8 帧");
    expect(onToast).toHaveBeenCalledWith(expect.stringContaining("8 帧"));
  });

  it("shows jump buttons for previewPath and atlasPath and triggers onOpenResultPath", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      json: async () => ({
        ok: true,
        assetId: "spr_ext_02",
        revision: 2,
        frameCount: 4,
        previewPath: "assets/sprites/hero/preview.png",
        atlasPath: "assets/sprites/hero/atlas.png",
        qa: { passed: false, warnings: ["边缘存在半透明噪点"] },
      }),
    } as Response);
    const onOpenResultPath = vi.fn();

    render(
      <SpritePostProcessModal
        projectId="proj_s3"
        sourcePath="raw/hero.png"
        onClose={vi.fn()}
        onProcessed={vi.fn()}
        onOpenResultPath={onOpenResultPath}
        onToast={vi.fn()}
      />
    );

    fireEvent.click(screen.getByTestId("sprite-process-submit"));
    await waitFor(() => {
      expect(screen.getByTestId("sprite-jump-preview")).toBeTruthy();
      expect(screen.getByTestId("sprite-jump-atlas")).toBeTruthy();
    });
    expect(screen.getByTestId("sprite-process-success").textContent).toContain("边缘存在半透明噪点");

    fireEvent.click(screen.getByTestId("sprite-jump-preview"));
    expect(onOpenResultPath).toHaveBeenLastCalledWith("assets/sprites/hero/preview.png");

    fireEvent.click(screen.getByTestId("sprite-jump-atlas"));
    expect(onOpenResultPath).toHaveBeenLastCalledWith("assets/sprites/hero/atlas.png");
  });

  it("displays error message without losing form inputs when backend fails", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({ ok: false, detail: "图片尺寸无法被 3×2 网格整除" }),
    } as Response);

    render(
      <SpritePostProcessModal
        projectId="proj_s3"
        sourcePath="raw/bad.png"
        onClose={vi.fn()}
        onProcessed={vi.fn()}
        onToast={vi.fn()}
      />
    );

    fireEvent.change(screen.getByLabelText("切帧列数 cols"), { target: { value: "3" } });
    fireEvent.change(screen.getByLabelText("切帧行数 rows"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("调色板量化"), { target: { value: "16" } });
    fireEvent.click(screen.getByTestId("sprite-process-submit"));

    await waitFor(() => {
      expect(screen.getByTestId("sprite-process-error").textContent).toContain("图片尺寸无法被 3×2 网格整除");
    });

    expect((screen.getByLabelText("切帧列数 cols") as HTMLInputElement).value).toBe("3");
    expect((screen.getByLabelText("切帧行数 rows") as HTMLInputElement).value).toBe("2");
    expect((screen.getByLabelText("调色板量化") as HTMLSelectElement).value).toBe("16");
  });
});

describe("Stage 3A FileExplorerPane integration", () => {
  it("shows 去背 / 切帧打包 button for PNG, opens inline panel, and refreshes directory after processing", async () => {
    const listSpy = vi.spyOn(api, "listFiles").mockResolvedValue({
      cwd: "raw",
      items: [
        { name: "hero.png", path: "raw/hero.png", isDir: false, bytes: 4096, ext: ".png" },
      ],
    });

    const fetchMock = vi.mocked(fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage2/assets")) {
        return {
          ok: true,
          json: async () => ({ ok: true, sprites: [], sfx: [] }),
        } as Response;
      }
      if (url.includes("/api/stage2/sprite/process-external")) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            assetId: "spr_from_pane",
            frameCount: 2,
            previewPath: "assets/sprites/hero/preview.png",
            atlasPath: "assets/sprites/hero/atlas.png",
          }),
        } as Response;
      }
      return { ok: false, status: 404 } as Response;
    });

    render(
      <FileExplorerPane
        projectId="proj_s3"
        onMentionFile={vi.fn()}
        onImportImage={vi.fn()}
        onOpenModelPath={vi.fn()}
        onToast={vi.fn()}
      />
    );

    await waitFor(() => expect(screen.getByText("hero.png")).toBeTruthy());
    const initialListCalls = listSpy.mock.calls.length;

    fireEvent.click(screen.getByText("hero.png"));
    expect(screen.getByTestId("sprite-post-process-toggle")).toBeTruthy();

    fireEvent.click(screen.getByTestId("sprite-post-process-toggle"));
    expect(screen.getByTestId("sprite-post-process-modal")).toBeTruthy();

    fireEvent.click(screen.getByTestId("sprite-process-submit"));
    await waitFor(() => {
      expect(screen.getByTestId("sprite-process-success")).toBeTruthy();
      expect(listSpy.mock.calls.length).toBeGreaterThan(initialListCalls);
    });

    const assetsCalls = fetchMock.mock.calls.filter(([u]) => String(u).includes("/api/stage2/assets"));
    expect(assetsCalls.length).toBeGreaterThanOrEqual(2);
  });

  it("jumps directly to previewPath inside FileExplorerPane when clicking 查看预览图", async () => {
    const listSpy = vi.spyOn(api, "listFiles").mockResolvedValue({
      cwd: "raw",
      items: [
        { name: "hero.png", path: "raw/hero.png", isDir: false, bytes: 4096, ext: ".png" },
      ],
    });
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage2/assets")) {
        return { ok: true, json: async () => ({ ok: true, sprites: [], sfx: [] }) } as Response;
      }
      if (url.includes("/api/stage2/sprite/process-external")) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            frameCount: 1,
            previewPath: "assets/sprites/hero/preview.png",
          }),
        } as Response;
      }
      return { ok: false, status: 404 } as Response;
    });

    render(
      <FileExplorerPane
        projectId="proj_s3"
        onMentionFile={vi.fn()}
        onImportImage={vi.fn()}
        onOpenModelPath={vi.fn()}
        onToast={vi.fn()}
      />
    );

    await waitFor(() => expect(screen.getByText("hero.png")).toBeTruthy());
    fireEvent.click(screen.getByText("hero.png"));
    fireEvent.click(screen.getByTestId("sprite-post-process-toggle"));
    fireEvent.click(screen.getByTestId("sprite-process-submit"));

    await waitFor(() => expect(screen.getByTestId("sprite-jump-preview")).toBeTruthy());
    fireEvent.click(screen.getByTestId("sprite-jump-preview"));

    await waitFor(() => {
      expect(screen.getByAltText("preview.png")).toBeTruthy();
      expect(listSpy).toHaveBeenCalledWith("assets/sprites/hero", "proj_s3");
    });
  });
});

describe("Stage 3B MinigamePreflightPanel", () => {
  it("stays collapsed by default and does NOT fetch audit API automatically", () => {
    const fetchMock = vi.mocked(fetch);

    render(
      <MinigamePreflightPanel
        projectId="proj_s3"
        refreshTick={0}
        onToast={vi.fn()}
      />
    );

    expect(screen.getByText("小游戏发版体检（微信 / 抖音 4MB 首包）")).toBeTruthy();
    expect(screen.getByTestId("minigame-toggle-btn").getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByTestId("minigame-preflight-body")).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("expands on click, fetches audit, and renders ok 4MB bar, exported_bundle badge, categories, and devtools", async () => {
    const fetchMock = vi.mocked(fetch).mockResolvedValue({
      ok: true,
      json: async () => AUDIT_OK_WX,
    } as Response);

    render(
      <MinigamePreflightPanel
        projectId="proj_s3"
        refreshTick={0}
        onToast={vi.fn()}
      />
    );

    fireEvent.click(screen.getByTestId("minigame-toggle-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("minigame-budget-fill")).toBeTruthy();
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/stage3/minigame/audit?project_id=proj_s3&platform=mini_wx",
      expect.anything()
    );
    expect(screen.getByTestId("minigame-budget-fill").getAttribute("data-status")).toBe("ok");
    expect(screen.getByTestId("minigame-audit-source").textContent).toBe("已导出包体");
    expect(screen.getByTestId("minigame-categories").textContent).toContain("脚本");
    expect(screen.getByTestId("minigame-categories").textContent).toContain("图片");
    expect(screen.getByTestId("minigame-categories").textContent).toContain("音频");
    expect(screen.getByTestId("minigame-devtools").textContent).toContain("1.06.2409140");
    expect(screen.getByTestId("minigame-compat-badge").textContent).toBe("无阻塞");
  });

  it("switches between mini_wx and mini_tt and renders warning state with source_estimate badge", async () => {
    const fetchMock = vi.mocked(fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("platform=mini_tt")) {
        return { ok: true, json: async () => AUDIT_WARNING_TT } as Response;
      }
      return { ok: true, json: async () => AUDIT_OK_WX } as Response;
    });

    render(
      <MinigamePreflightPanel
        projectId="proj_s3"
        refreshTick={0}
        onToast={vi.fn()}
      />
    );

    fireEvent.click(screen.getByTestId("minigame-toggle-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("minigame-budget-fill").getAttribute("data-status")).toBe("ok");
    });

    fireEvent.click(screen.getByTestId("minigame-platform-mini_tt"));
    await waitFor(() => {
      expect(screen.getByTestId("minigame-budget-fill").getAttribute("data-status")).toBe("warning");
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/stage3/minigame/audit?project_id=proj_s3&platform=mini_tt",
      expect.anything()
    );
    expect(screen.getByTestId("minigame-audit-source").textContent).toBe("源码预估");
    expect(screen.getByTestId("minigame-devtools").textContent).toContain("未检测到");
    expect(screen.getByTestId("minigame-devtools").textContent).toContain("project.tt.json");
  });

  it("renders over_budget state, top files suggestions, and compatibility blockers", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      json: async () => AUDIT_OVER_BUDGET_WX,
    } as Response);

    render(
      <MinigamePreflightPanel
        projectId="proj_s3"
        refreshTick={0}
        onToast={vi.fn()}
      />
    );

    fireEvent.click(screen.getByTestId("minigame-toggle-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("minigame-budget-fill").getAttribute("data-status")).toBe("over_budget");
    });

    expect(screen.getByTestId("minigame-top-files").textContent).toContain("audio/bgm_boss.mp3");
    expect(screen.getByTestId("minigame-top-files").textContent).toContain("64kbps");
    expect(screen.getByTestId("minigame-compat-badge").textContent).toContain("1 个阻塞项");
    expect(screen.getByTestId("minigame-blockers").textContent).toContain("DOM_EVAL");
    expect(screen.getByTestId("minigame-blockers").textContent).toContain("src/loader.js:42");
  });

  it("calls POST /api/stage3/minigame/export on 导出并体检 and updates UI from returned audit", async () => {
    const fetchMock = vi.mocked(fetch).mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/api/stage3/minigame/export") && init?.method === "POST") {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            export: { bundleDir: "dist/mini_wx" },
            audit: AUDIT_OK_WX,
          }),
        } as Response;
      }
      return { ok: true, json: async () => AUDIT_OVER_BUDGET_WX } as Response;
    });
    const onToast = vi.fn();

    render(
      <MinigamePreflightPanel
        projectId="proj_s3"
        refreshTick={0}
        onToast={onToast}
      />
    );

    fireEvent.click(screen.getByTestId("minigame-toggle-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("minigame-budget-fill").getAttribute("data-status")).toBe("over_budget");
    });

    fireEvent.click(screen.getByTestId("minigame-export-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("minigame-budget-fill").getAttribute("data-status")).toBe("ok");
    });

    const exportCall = fetchMock.mock.calls.find(([u]) => String(u).includes("/api/stage3/minigame/export"));
    expect(exportCall).toBeTruthy();
    expect(JSON.parse(String(exportCall![1]?.body))).toEqual({
      project_id: "proj_s3",
      platform: "mini_wx",
    });
    expect(onToast).toHaveBeenCalledWith(expect.stringContaining("导出并刷新体检"));
  });

  it("triggers onSendPrompt with budget and blocker summary when clicking 让 AI 瘦身 / 修复阻塞", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      json: async () => AUDIT_OVER_BUDGET_WX,
    } as Response);
    const onSendPrompt = vi.fn();

    render(
      <MinigamePreflightPanel
        projectId="proj_s3"
        refreshTick={0}
        onToast={vi.fn()}
        onSendPrompt={onSendPrompt}
      />
    );

    fireEvent.click(screen.getByTestId("minigame-toggle-btn"));
    await waitFor(() => expect(screen.getByTestId("minigame-ai-fix-btn")).toBeTruthy());

    fireEvent.click(screen.getByTestId("minigame-ai-fix-btn"));
    expect(onSendPrompt).toHaveBeenCalledTimes(1);
    const prompt = onSendPrompt.mock.calls[0][0];
    expect(prompt).toContain("微信小游戏");
    expect(prompt).toContain("120.0%");
    expect(prompt).toContain("audio/bgm_boss.mp3");
    expect(prompt).toContain("DOM_EVAL");
    expect(prompt).toContain("src/loader.js:42");
  });
});

describe("WorkflowRunDrawer Stage 3B coexistence", () => {
  it("renders collapsed MinigamePreflightPanel at the bottom without firing any audit request", async () => {
    vi.spyOn(api, "getSessionWorkflow").mockResolvedValue(baseWorkflowState);
    vi.spyOn(api, "getAgentUsageLedger").mockResolvedValue({
      ok: true,
      summary: { turnCount: 0 },
      recent: [],
    } as any);
    vi.spyOn(stage2Api, "getProgress").mockResolvedValue({
      ok: true,
      projectId: "proj_s3",
      goal: "",
      counts: { total: 0, verified: 0, in_progress: 0, pending: 0, blocked: 0, dropped: 0 },
      nextReadyFeatureIds: [],
      features: [],
    });
    const fetchMock = vi.mocked(fetch);

    render(
      <WorkflowRunDrawer
        projectId="proj_s3"
        sessionId="sess_s3"
        refreshTick={0}
        onToast={vi.fn()}
        onSendPrompt={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByText("Stage 3 联调中")).toBeTruthy();
      expect(screen.getByTestId("minigame-preflight-panel")).toBeTruthy();
    });
    expect(screen.getByTestId("minigame-toggle-btn").getAttribute("aria-expanded")).toBe("false");
    expect(fetchMock).not.toHaveBeenCalledWith(
      expect.stringContaining("/api/stage3/minigame"),
      expect.anything()
    );
  });
});
