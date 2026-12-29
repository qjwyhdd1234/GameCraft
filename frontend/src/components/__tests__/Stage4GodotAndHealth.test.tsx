// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
  EnvironmentHealthPanel,
  type EnvironmentHealthResponse,
  type GodotInspectResponse,
  type GodotVerifyResponse,
} from "../EnvironmentHealthPanel";
import { McpGatewayPopover } from "../McpGatewayPopover";
import { WorkflowRunDrawer } from "../WorkflowRunDrawer";
import { api } from "../../api";
import { stage2Api } from "../../apiStage2";
import type { AgentUsageLedgerResponse, McpGatewayStatus, SessionWorkflowState } from "../../types";

const HEALTH_SAMPLE: EnvironmentHealthResponse = {
  ok: true,
  generatedAt: "2026-12-29T11:45:00Z",
  platform: "darwin-arm64",
  readinessPct: 75,
  summary: {
    ok: 2,
    warn: 1,
    missing: 1,
    total: 4,
  },
  checks: [
    {
      id: "python",
      category: "runtime",
      label: "Python 3.11+",
      status: "ok",
      summary: "已检测到 Python 3.12.4",
    },
    {
      id: "node",
      category: "runtime",
      label: "Node.js",
      status: "ok",
      summary: "已检测到 Node v20.18.0",
    },
    {
      id: "godot",
      category: "engine",
      label: "Godot 4 CLI",
      status: "warn",
      summary: "未检测到本机 Godot 4 可执行文件",
      fixHint: "安装 Godot 4.3+ 或使用顶栏「外部 MCP」预设桥接编辑器",
    },
    {
      id: "blender",
      category: "dcc",
      label: "Blender",
      status: "missing",
      summary: "未检测到 Blender 命令行工具",
      fixHint: "从 blender.org 安装后加入 PATH",
    },
  ],
};

const GODOT_PROJECT_INSPECT: GodotInspectResponse = {
  ok: true,
  projectId: "proj_godot",
  isGodotProject: true,
  project: {
    name: "Starlight Platformer",
    mainScene: "res://scenes/main.tscn",
    features: ["4.3", "Forward Plus"],
    autoloads: { GameState: "res://scripts/game_state.gd" },
    inputActions: ["move_left", "move_right", "jump"],
  },
  scenes: ["res://scenes/main.tscn", "res://scenes/hud.tscn"],
  scripts: ["res://scripts/player.gd", "res://scripts/game_state.gd"],
  cli: {
    installed: true,
    version: "4.3.stable",
    major: 4,
    isGodot4: true,
    binaryName: "godot4",
  },
  mcpBridge: {
    configured: true,
    servers: [{ serverId: "godot-mcp", enabled: true }],
  },
};

const GODOT_NO_CLI_NO_BRIDGE: GodotInspectResponse = {
  ok: true,
  projectId: "proj_godot",
  isGodotProject: true,
  project: {
    name: "Minimal Godot Demo",
    mainScene: "res://main.tscn",
    features: ["4.2"],
  },
  scenes: ["res://main.tscn"],
  scripts: ["res://player.gd"],
  cli: {
    installed: false,
    version: null,
    major: null,
    isGodot4: false,
    binaryName: null,
  },
  mcpBridge: {
    configured: false,
    servers: [],
  },
};

const GODOT_NON_PROJECT: GodotInspectResponse = {
  ok: true,
  projectId: "proj_web",
  isGodotProject: false,
  scenes: [],
  scripts: [],
  cli: {
    installed: false,
    version: null,
    major: null,
    isGodot4: false,
  },
  mcpBridge: {
    configured: false,
    servers: [],
  },
};

const VERIFY_WITH_STATIC_ERRORS: GodotVerifyResponse = {
  ok: false,
  cliAvailable: false,
  cliRan: false,
  staticLint: {
    ok: false,
    errors: [
      {
        code: "RES_NOT_FOUND",
        file: "scenes/main.tscn",
        line: 14,
        message: "引用的资源 res://sprites/hero_missing.png 不存在",
      },
    ],
    warnings: [
      {
        code: "UNUSED_INPUT",
        file: "project.godot",
        message: "未使用的输入动作 dash",
      },
    ],
  },
  diagnostics: ["已跳过引擎 CLI 实跑"],
  note: "请修复断链后再重新校验",
};

const VERIFY_CLEAN_WITH_CLI: GodotVerifyResponse = {
  ok: true,
  cliAvailable: true,
  cliRan: true,
  staticLint: {
    ok: true,
    errors: [],
    warnings: [],
  },
  diagnostics: [],
  note: "godot4 --headless --check-only 通过",
};

const SAMPLE_GATEWAY_STATUS: McpGatewayStatus = {
  running: false,
  port: 47891,
  authMode: "secret_url",
  permissionMode: "auto",
  tunnelMode: "quick",
  keepTunnelAlive: true,
  autoStart: false,
  autoWatchDownloads: false,
  localEndpointUrl: "http://127.0.0.1:47891/mcp",
  publicEndpointUrl: "",
  activeEndpointUrl: "http://127.0.0.1:47891/mcp",
  tunnel: {
    installed: false,
    binary: "",
    running: false,
    ready: false,
    origin: "",
    mode: "quick",
    metricsPort: 0,
    startedAt: 0,
    error: "",
  },
  pendingApprovals: [],
  recentCalls: [],
  recentHttp: [],
  oauthTokensCount: 0,
  hasNamedTunnelToken: false,
  namedTunnelOrigin: "",
  startedAt: 0,
  error: "",
};

const BASE_WORKFLOW_STATE: SessionWorkflowState = {
  sessionId: "sess_s4",
  memory: {
    session_id: "sess_s4",
    project_id: "proj_s4",
    summary_md: "Stage 4 测试记忆摘要",
    facts: {},
    compacted_count: 1,
    updated_at: "2026-12-29T11:00:00Z",
  },
  journal: [],
  checkpoints: [],
  pendingSteers: [],
};

const BASE_USAGE: AgentUsageLedgerResponse = {
  ok: true,
  summary: {
    turnCount: 1,
    turnsWithUsage: 1,
    turnsWithCost: 1,
    avgDurationSec: 1.5,
    avgFirstUserVisibleSec: 0.4,
    totalTokens: null,
    knownTotalTokens: 800,
    knownAvgTokensPerTurn: 800,
    totalCostUsd: null,
    knownTotalCostUsd: 0.005,
    knownCacheSavedUsd: 0.001,
    modelCacheHitPct: null,
    knownModelCacheHitPct: 40,
    toolCacheHitRate: 0.5,
    cacheHits: 1,
    cacheMisses: 1,
    usageCoveragePct: 100,
    costCoveragePct: 100,
    totalRetries: 0,
    errorCount: 0,
    byModel: {},
  },
  recent: [],
};

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Stage 4 EnvironmentHealthPanel", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("fires zero network requests while collapsed by default", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");

    render(
      <EnvironmentHealthPanel projectId="proj_s4" refreshTick={0} onToast={vi.fn()} />
    );

    const toggle = screen.getByTestId("env-health-toggle-btn");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(toggle.textContent).toContain("环境体检与 Godot 4 / 诊断导出");
    expect(screen.queryByTestId("env-health-body")).toBeNull();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("expands to fetch environment health and renders readinessPct, badges, checks, and fixHint", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(makeJsonResponse(HEALTH_SAMPLE));

    render(
      <EnvironmentHealthPanel projectId="proj_s4" refreshTick={0} onToast={vi.fn()} />
    );

    fireEvent.click(screen.getByTestId("env-health-toggle-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("s4-readiness-pct").textContent).toBe("75%");
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/stage4/health/environment?project_id=proj_s4",
      expect.any(Object)
    );
    const countsText = screen.getByTestId("s4-health-counts").textContent || "";
    expect(countsText).toContain("正常 2");
    expect(countsText).toContain("提醒 1");
    expect(countsText).toContain("缺失 1");
    expect(countsText).toContain("共 4 项");

    expect(screen.getByTestId("s4-check-python").textContent).toContain("Python 3.11+");
    expect(screen.getByTestId("s4-check-godot").textContent).toContain("Godot 4 CLI");
    expect(screen.getByTestId("s4-fixhint-godot").textContent).toContain("安装 Godot 4.3+");
    expect(screen.getByTestId("s4-fixhint-blender").textContent).toContain("blender.org");
  });

  it("re-fetches environment health when clicking the refresh button", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(makeJsonResponse(HEALTH_SAMPLE))
      .mockResolvedValueOnce(
        makeJsonResponse({ ...HEALTH_SAMPLE, readinessPct: 100 })
      );

    render(
      <EnvironmentHealthPanel projectId="proj_s4" refreshTick={0} onToast={vi.fn()} />
    );
    fireEvent.click(screen.getByTestId("env-health-toggle-btn"));
    await waitFor(() => expect(screen.getByTestId("s4-readiness-pct").textContent).toBe("75%"));

    fireEvent.click(screen.getByTestId("s4-refresh-btn"));
    await waitFor(() => expect(screen.getByTestId("s4-readiness-pct").textContent).toBe("100%"));
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  it("exports redacted diagnostics zip via POST, triggers Blob download, revokes URL, and toasts", async () => {
    const onToast = vi.fn();
    const fakeBlob = new Blob(["PK\x03\x04zipdata"], { type: "application/zip" });
    const createUrlSpy = vi.fn(() => "blob:http://localhost/diag-123");
    const revokeUrlSpy = vi.fn();
    const originalCreate = URL.createObjectURL;
    const originalRevoke = URL.revokeObjectURL;
    URL.createObjectURL = createUrlSpy;
    URL.revokeObjectURL = revokeUrlSpy;

    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage4/health/environment")) {
        return makeJsonResponse(HEALTH_SAMPLE);
      }
      if (url === "/api/stage4/diagnostics/export") {
        return new Response(fakeBlob, {
          status: 200,
          headers: {
            "Content-Type": "application/zip",
            "Content-Disposition": 'attachment; filename="gamecraft-diag-proj_s4.zip"',
          },
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    try {
      render(
        <EnvironmentHealthPanel projectId="proj_s4" refreshTick={0} onToast={onToast} />
      );
      fireEvent.click(screen.getByTestId("env-health-toggle-btn"));
      await waitFor(() => expect(screen.getByTestId("s4-export-diagnostics-btn")).toBeTruthy());

      fireEvent.click(screen.getByTestId("s4-export-diagnostics-btn"));

      await waitFor(() => {
        expect(onToast).toHaveBeenCalledWith("已导出脱敏诊断包：gamecraft-diag-proj_s4.zip");
      });

      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/stage4/diagnostics/export",
        expect.objectContaining({
          method: "POST",
          body: JSON.stringify({ project_id: "proj_s4" }),
        })
      );
      expect(createUrlSpy).toHaveBeenCalledTimes(1);
      expect(clickSpy).toHaveBeenCalledTimes(1);
      expect(revokeUrlSpy).toHaveBeenCalledWith("blob:http://localhost/diag-123");
    } finally {
      URL.createObjectURL = originalCreate;
      URL.revokeObjectURL = originalRevoke;
    }
  });

  it("shows honest error alert and skips blob download when diagnostics export fails", async () => {
    const onToast = vi.fn();
    const createUrlSpy = vi.fn(() => "blob:should-not-happen");
    const originalCreate = URL.createObjectURL;
    URL.createObjectURL = createUrlSpy;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage4/health/environment")) {
        return makeJsonResponse(HEALTH_SAMPLE);
      }
      return makeJsonResponse({ detail: "打包空间不足" }, 500);
    });

    try {
      render(
        <EnvironmentHealthPanel projectId="proj_s4" refreshTick={0} onToast={onToast} />
      );
      fireEvent.click(screen.getByTestId("env-health-toggle-btn"));
      await waitFor(() => expect(screen.getByTestId("s4-export-diagnostics-btn")).toBeTruthy());

      fireEvent.click(screen.getByTestId("s4-export-diagnostics-btn"));
      await waitFor(() => {
        expect(screen.getByTestId("s4-export-error").textContent).toContain("打包空间不足");
      });
      expect(createUrlSpy).not.toHaveBeenCalled();
      expect(onToast).toHaveBeenCalledWith("诊断导出失败：打包空间不足");
    } finally {
      URL.createObjectURL = originalCreate;
    }
  });

  it("switches to Godot 4 inspect view and displays metadata, scenes, scripts, CLI and MCP bridge", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage4/health/environment")) {
        return makeJsonResponse(HEALTH_SAMPLE);
      }
      if (url.includes("/api/stage4/godot/inspect")) {
        return makeJsonResponse(GODOT_PROJECT_INSPECT);
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(
      <EnvironmentHealthPanel projectId="proj_godot" refreshTick={0} onToast={vi.fn()} />
    );
    fireEvent.click(screen.getByTestId("env-health-toggle-btn"));
    await waitFor(() => expect(screen.getByTestId("s4-tab-godot")).toBeTruthy());

    fireEvent.click(screen.getByTestId("s4-tab-godot"));
    await waitFor(() => {
      expect(screen.getByTestId("s4-godot-project-meta").textContent).toContain(
        "Starlight Platformer"
      );
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/stage4/godot/inspect?project_id=proj_godot",
      expect.any(Object)
    );
    expect(screen.getByTestId("s4-godot-cli-box").textContent).toContain("4.3.stable");
    expect(screen.getByTestId("s4-godot-cli-box").textContent).toContain("godot4");
    expect(screen.getByTestId("s4-godot-mcp-box").textContent).toContain("godot-mcp");
    expect(screen.getByTestId("s4-godot-project-meta").textContent).toContain(
      "res://scenes/main.tscn"
    );
    expect(screen.getByTestId("s4-godot-project-meta").textContent).toContain("GameState");
    expect(screen.getByTestId("s4-godot-files-box").textContent).toContain("res://scenes/hud.tscn");
    expect(screen.getByTestId("s4-godot-files-box").textContent).toContain("res://scripts/player.gd");
  });

  it("shows honest missing CLI status and external MCP preset hint when unconfigured", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage4/health/environment")) {
        return makeJsonResponse(HEALTH_SAMPLE);
      }
      return makeJsonResponse(GODOT_NO_CLI_NO_BRIDGE);
    });

    render(
      <EnvironmentHealthPanel projectId="proj_godot" refreshTick={0} onToast={vi.fn()} />
    );
    fireEvent.click(screen.getByTestId("env-health-toggle-btn"));
    fireEvent.click(screen.getByTestId("s4-tab-godot"));

    await waitFor(() => {
      expect(screen.getByTestId("s4-godot-cli-box").textContent).toContain("未安装");
    });
    expect(screen.getByTestId("s4-godot-mcp-box").textContent).toContain("Godot 4 MCP");
    expect(screen.getByTestId("s4-godot-mcp-box").textContent).toContain("外部 MCP");
  });

  it("runs Godot verify and displays static res:// broken links, warnings, and honest no-CLI status", async () => {
    const onToast = vi.fn();
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage4/health/environment")) {
        return makeJsonResponse(HEALTH_SAMPLE);
      }
      if (url.includes("/api/stage4/godot/inspect")) {
        return makeJsonResponse(GODOT_NO_CLI_NO_BRIDGE);
      }
      if (url === "/api/stage4/godot/verify") {
        return makeJsonResponse(VERIFY_WITH_STATIC_ERRORS);
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(
      <EnvironmentHealthPanel projectId="proj_godot" refreshTick={0} onToast={onToast} />
    );
    fireEvent.click(screen.getByTestId("env-health-toggle-btn"));
    fireEvent.click(screen.getByTestId("s4-tab-godot"));
    await waitFor(() => expect(screen.getByTestId("s4-godot-verify-btn")).toBeTruthy());

    fireEvent.click(screen.getByTestId("s4-godot-verify-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("s4-godot-verify-result")).toBeTruthy();
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/stage4/godot/verify",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ project_id: "proj_godot" }),
      })
    );
    expect(screen.getByTestId("s4-godot-cli-ran-badge").textContent).toContain(
      "未装 CLI（仅静态检查）"
    );
    const issuesText = screen.getByTestId("s4-godot-verify-issues").textContent || "";
    expect(issuesText).toContain("RES_NOT_FOUND");
    expect(issuesText).toContain("scenes/main.tscn:14");
    expect(issuesText).toContain("res://sprites/hero_missing.png");
    expect(issuesText).toContain("UNUSED_INPUT");
    expect(onToast).toHaveBeenCalledWith("Godot 4 校验发现 1 项错误");
  });

  it("displays clean pass state when Godot verify runs CLI successfully", async () => {
    const onToast = vi.fn();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage4/health/environment")) {
        return makeJsonResponse(HEALTH_SAMPLE);
      }
      if (url.includes("/api/stage4/godot/inspect")) {
        return makeJsonResponse(GODOT_PROJECT_INSPECT);
      }
      return makeJsonResponse(VERIFY_CLEAN_WITH_CLI);
    });

    render(
      <EnvironmentHealthPanel projectId="proj_godot" refreshTick={0} onToast={onToast} />
    );
    fireEvent.click(screen.getByTestId("env-health-toggle-btn"));
    fireEvent.click(screen.getByTestId("s4-tab-godot"));
    await waitFor(() => expect(screen.getByTestId("s4-godot-verify-btn")).toBeTruthy());

    fireEvent.click(screen.getByTestId("s4-godot-verify-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("s4-godot-cli-ran-badge").textContent).toContain("CLI 已实跑");
    });
    expect(screen.getByTestId("s4-godot-verify-result").textContent).toContain("通过");
    expect(onToast).toHaveBeenCalledWith("Godot 4 工程校验通过（静态检查 + CLI 实跑）");
  });

  it("renders friendly empty state guidance for non-Godot projects without verify button", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stage4/health/environment")) {
        return makeJsonResponse(HEALTH_SAMPLE);
      }
      return makeJsonResponse(GODOT_NON_PROJECT);
    });

    render(
      <EnvironmentHealthPanel projectId="proj_web" refreshTick={0} onToast={vi.fn()} />
    );
    fireEvent.click(screen.getByTestId("env-health-toggle-btn"));
    fireEvent.click(screen.getByTestId("s4-tab-godot"));

    await waitFor(() => {
      expect(screen.getByTestId("s4-godot-empty")).toBeTruthy();
    });
    expect(screen.getByTestId("s4-godot-empty").textContent).toContain("project.godot");
    expect(screen.queryByTestId("s4-godot-verify-btn")).toBeNull();
  });
});

describe("Stage 4 McpGatewayPopover external presets & WorkflowRunDrawer coexistence", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("prefills Godot 4 MCP preset without auto-submitting and keeps allowWrites=false", async () => {
    vi.spyOn(stage2Api, "getMcpServers").mockResolvedValue({
      ok: true,
      projectId: "proj_s4",
      servers: [],
    });
    const upsertSpy = vi.spyOn(stage2Api, "upsertMcpServer");

    render(
      <McpGatewayPopover
        status={SAMPLE_GATEWAY_STATUS}
        projectId="proj_s4"
        open={true}
        onToggle={vi.fn()}
        onClose={vi.fn()}
        onStatusChange={vi.fn()}
        onToast={vi.fn()}
      />
    );

    fireEvent.click(screen.getByRole("tab", { name: "外部 MCP" }));
    await waitFor(() => expect(screen.getByTestId("mcp-ext-preset-godot")).toBeTruthy());

    fireEvent.click(screen.getByTestId("mcp-ext-preset-godot"));

    await waitFor(() => expect(screen.getByTestId("mcp-ext-form")).toBeTruthy());
    expect((screen.getByLabelText("服务 ID") as HTMLInputElement).value).toBe("godot-mcp");
    expect((screen.getByLabelText("作用域") as HTMLSelectElement).value).toBe("project");
    expect((screen.getByLabelText("传输类型") as HTMLSelectElement).value).toBe("stdio");
    expect((screen.getByLabelText("启动命令 (command)") as HTMLInputElement).value).toBe("npx");
    expect(
      (screen.getByLabelText("参数 (args，空格或换行分隔)") as HTMLInputElement).value
    ).toBe("-y godot-mcp");
    expect((screen.getByLabelText("说明（可选）") as HTMLInputElement).value).toContain(
      "Godot 4 编辑器实时场景树"
    );
    const allowWritesBox = screen.getByRole("checkbox", {
      name: /允许写入操作/,
    }) as HTMLInputElement;
    expect(allowWritesBox.checked).toBe(false);
    expect(upsertSpy).not.toHaveBeenCalled();
  });

  it("prefills 外部生图 MCP HTTP preset and clears back to empty default without auto-submitting", async () => {
    vi.spyOn(stage2Api, "getMcpServers").mockResolvedValue({
      ok: true,
      projectId: "proj_s4",
      servers: [],
    });
    const upsertSpy = vi.spyOn(stage2Api, "upsertMcpServer");

    render(
      <McpGatewayPopover
        status={SAMPLE_GATEWAY_STATUS}
        projectId="proj_s4"
        open={true}
        onToggle={vi.fn()}
        onClose={vi.fn()}
        onStatusChange={vi.fn()}
        onToast={vi.fn()}
      />
    );

    fireEvent.click(screen.getByRole("tab", { name: "外部 MCP" }));
    await waitFor(() => expect(screen.getByTestId("mcp-ext-preset-image")).toBeTruthy());

    fireEvent.click(screen.getByTestId("mcp-ext-preset-image"));

    await waitFor(() => expect(screen.getByTestId("mcp-ext-form")).toBeTruthy());
    expect((screen.getByLabelText("服务 ID") as HTMLInputElement).value).toBe("image-gen-mcp");
    expect((screen.getByLabelText("作用域") as HTMLSelectElement).value).toBe("project");
    expect((screen.getByLabelText("传输类型") as HTMLSelectElement).value).toBe("http");
    expect((screen.getByLabelText("端点 URL") as HTMLInputElement).value).toBe(
      "http://127.0.0.1:8788/mcp"
    );
    expect((screen.getByLabelText("说明（可选）") as HTMLInputElement).value).toContain(
      "sprite2d"
    );
    expect(
      (screen.getByRole("checkbox", { name: /允许写入操作/ }) as HTMLInputElement).checked
    ).toBe(false);
    expect(upsertSpy).not.toHaveBeenCalled();

    // Clear preset resets back to default empty form
    fireEvent.click(screen.getByTestId("mcp-ext-preset-clear"));
    expect((screen.getByLabelText("服务 ID") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("传输类型") as HTMLSelectElement).value).toBe("stdio");
    expect((screen.getByLabelText("启动命令 (command)") as HTMLInputElement).value).toBe("");
    expect(upsertSpy).not.toHaveBeenCalled();
  });

  it("coexists cleanly in WorkflowRunDrawer with telemetry, ledger, and minigame preflight with zero Stage 4 fetches on mount", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    vi.spyOn(api, "getSessionWorkflow").mockResolvedValue(BASE_WORKFLOW_STATE);
    vi.spyOn(api, "getAgentUsageLedger").mockResolvedValue(BASE_USAGE);
    vi.spyOn(stage2Api, "getProgress").mockResolvedValue({
      ok: true,
      projectId: "proj_s4",
      goal: "Stage 4 共存校验",
      revision: 1,
      counts: { total: 0, verified: 0, in_progress: 0, pending: 0, blocked: 0, dropped: 0 },
      nextReadyFeatureIds: [],
      features: [],
    });

    render(
      <WorkflowRunDrawer
        projectId="proj_s4"
        sessionId="sess_s4"
        refreshTick={0}
        onToast={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId("wf-usage-tokens").textContent).toContain("800");
      expect(screen.getByTestId("ledger-goal").textContent).toContain("Stage 4 共存校验");
    });

    expect(screen.getByTestId("minigame-toggle-btn").getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByTestId("env-health-toggle-btn").getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("Stage 4 测试记忆摘要")).toBeTruthy();

    // Neither Stage 3 minigame nor Stage 4 health/godot endpoint should be fetched while collapsed
    const calledUrls = fetchSpy.mock.calls.map((c) => String(c[0]));
    expect(calledUrls.some((u) => u.includes("/api/stage4/"))).toBe(false);
    expect(calledUrls.some((u) => u.includes("/api/stage3/minigame/"))).toBe(false);
  });
});
