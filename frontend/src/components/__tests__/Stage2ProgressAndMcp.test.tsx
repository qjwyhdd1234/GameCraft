import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ProgressLedgerPanel } from "../ProgressLedgerPanel";
import { WorkflowRunDrawer } from "../WorkflowRunDrawer";
import { McpGatewayPopover } from "../McpGatewayPopover";
import { stage2Api, type ExternalMcpServer, type ProgressLedgerResponse } from "../../apiStage2";
import { api } from "../../api";
import type { AgentUsageLedgerResponse, McpGatewayStatus, SessionWorkflowState } from "../../types";

const sampleLedger: ProgressLedgerResponse = {
  ok: true,
  projectId: "proj_s2",
  goal: "完成 Stage 2B 垂直切片并打通自动化验收",
  versionId: "v_101",
  revision: 3,
  updatedAt: "2026-12-29T11:00:00Z",
  counts: {
    total: 3,
    verified: 1,
    in_progress: 1,
    pending: 1,
    blocked: 0,
    dropped: 0,
  },
  nextReadyFeatureIds: ["feat-hud"],
  features: [
    {
      id: "feat-core",
      title: "核心状态机初始化",
      category: "gameplay",
      priority: "P0",
      status: "verified",
      dependsOn: [],
      acceptanceCriteria: ["状态切换无异常"],
      evidence: {
        verifiedLevel: "automated_test",
        testCommand: "pytest tests/test_core.py",
        evidenceId: "ev_001",
      },
      note: "已通过单测",
    },
    {
      id: "feat-hud",
      title: "血条与能量 HUD",
      category: "ui",
      priority: "P0",
      status: "in_progress",
      dependsOn: ["feat-core"],
      acceptanceCriteria: ["低血量闪红", "能量实时同步"],
      note: "待补齐动效",
    },
    {
      id: "feat-sfx",
      title: "跳跃与受击音效",
      category: "audio",
      priority: "P2",
      status: "pending",
      dependsOn: ["feat-hud"],
      acceptanceCriteria: ["WAV 无爆音"],
    },
  ],
};

const sampleServers: ExternalMcpServer[] = [
  {
    serverId: "blender-local",
    transport: "stdio",
    source: "project",
    enabled: true,
    allowWrites: false,
    timeoutSec: 30,
    description: "本地 Blender 建模桥接",
    command: "uvx",
    args: ["blender-mcp", "--port", "9876"],
    envKeys: ["BLENDER_TOKEN"],
    hasSecrets: true,
  },
  {
    serverId: "docs-hub",
    transport: "http",
    source: "global",
    enabled: true,
    allowWrites: true,
    timeoutSec: 20,
    description: "全局文档检索服务",
    url: "https://mcp.example.com/docs",
    headerKeys: ["Authorization"],
    hasSecrets: true,
  },
];

const sampleGatewayStatus: McpGatewayStatus = {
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

const baseWorkflowState: SessionWorkflowState = {
  sessionId: "sess_s2",
  memory: {
    session_id: "sess_s2",
    project_id: "proj_s2",
    summary_md: "已搭建主场景框架",
    facts: {},
    compacted_count: 2,
    updated_at: "2026-12-29T10:00:00Z",
  },
  journal: [],
  checkpoints: [],
  pendingSteers: [],
};

const baseUsage: AgentUsageLedgerResponse = {
  ok: true,
  summary: {
    turnCount: 1,
    turnsWithUsage: 1,
    turnsWithCost: 1,
    avgDurationSec: 2.0,
    avgFirstUserVisibleSec: 0.5,
    totalTokens: null,
    knownTotalTokens: 1200,
    knownAvgTokensPerTurn: 1200,
    totalCostUsd: null,
    knownTotalCostUsd: 0.01,
    knownCacheSavedUsd: 0.002,
    modelCacheHitPct: null,
    knownModelCacheHitPct: 50,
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

describe("Stage 2B ProgressLedgerPanel & WorkflowRunDrawer integration", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders goal, counts, nextReady highlight, dependencies, evidence and notes", async () => {
    vi.spyOn(stage2Api, "getProgress").mockResolvedValue(sampleLedger);

    render(
      <ProgressLedgerPanel
        projectId="proj_s2"
        refreshTick={0}
        onToast={vi.fn()}
        onSendPrompt={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId("ledger-goal").textContent).toContain("完成 Stage 2B 垂直切片");
    });

    expect(screen.getByTestId("ledger-counts").textContent).toContain("总计 3");
    expect(screen.getByTestId("ledger-counts").textContent).toContain("已验证 1");
    expect(screen.getByTestId("ledger-counts").textContent).toContain("进行中 1");
    expect(screen.getByTestId("ledger-counts").textContent).toContain("待做 1");
    expect(screen.getByTestId("ledger-ready-feat-hud").textContent).toContain("可立即推进");
    expect(screen.getByText("pytest tests/test_core.py")).toBeTruthy();
    expect(screen.getByText("证据: ev_001")).toBeTruthy();
    expect(screen.getByText("依赖: feat-core")).toBeTruthy();
    expect(screen.getByText("备注：待补齐动效")).toBeTruthy();
  });

  it("calls getProgress with status filter when switching filter buttons", async () => {
    const getSpy = vi.spyOn(stage2Api, "getProgress").mockResolvedValue(sampleLedger);

    render(<ProgressLedgerPanel projectId="proj_s2" refreshTick={0} onToast={vi.fn()} />);

    await waitFor(() => expect(getSpy).toHaveBeenCalledWith("proj_s2", undefined));

    fireEvent.click(screen.getByRole("button", { name: "阻塞" }));
    await waitFor(() => expect(getSpy).toHaveBeenCalledWith("proj_s2", "blocked"));

    fireEvent.click(screen.getByRole("button", { name: "已验证" }));
    await waitFor(() => expect(getSpy).toHaveBeenCalledWith("proj_s2", "verified"));
  });

  it("submits verified status with inline manual_review evidence", async () => {
    vi.spyOn(stage2Api, "getProgress").mockResolvedValue(sampleLedger);
    const updateSpy = vi.spyOn(stage2Api, "updateProgress").mockResolvedValue({ ok: true });
    const onToast = vi.fn();

    render(<ProgressLedgerPanel projectId="proj_s2" refreshTick={0} onToast={onToast} />);

    await waitFor(() => expect(screen.getByTestId("ledger-item-feat-hud")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("更新 feat-hud 状态"), {
      target: { value: "verified" },
    });
    expect(screen.getByTestId("ledger-verify-box-feat-hud")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("实证说明 feat-hud"), {
      target: { value: "manual_hud_smoke_pass" },
    });
    fireEvent.click(screen.getByTestId("ledger-verify-confirm-feat-hud"));

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith({
        project_id: "proj_s2",
        featureId: "feat-hud",
        status: "verified",
        baseVersion: "v_101",
        note: "manual_hud_smoke_pass",
        evidence: {
          verifiedLevel: "manual_review",
          testCommand: "manual_hud_smoke_pass",
        },
      });
    });
    expect(onToast).toHaveBeenCalledWith("已验证完成 feat-hud");
  });

  it("adds a new feature via inline form calling planProgress", async () => {
    vi.spyOn(stage2Api, "getProgress").mockResolvedValue(sampleLedger);
    const planSpy = vi.spyOn(stage2Api, "planProgress").mockResolvedValue({ ok: true });

    render(<ProgressLedgerPanel projectId="proj_s2" refreshTick={0} onToast={vi.fn()} />);

    await waitFor(() => expect(screen.getByTestId("ledger-toggle-add")).toBeTruthy());
    fireEvent.click(screen.getByTestId("ledger-toggle-add"));

    fireEvent.change(screen.getByLabelText("特性 ID"), { target: { value: "feat-save-v1" } });
    fireEvent.change(screen.getByLabelText("优先级"), { target: { value: "P0" } });
    fireEvent.change(screen.getByLabelText("特性标题"), { target: { value: "本地存档读写" } });
    fireEvent.change(screen.getByLabelText("验收标准"), {
      target: { value: "重启后保留进度，损坏存档自动回退" },
    });

    fireEvent.click(screen.getByRole("button", { name: "保存特性" }));

    await waitFor(() => {
      expect(planSpy).toHaveBeenCalledWith({
        project_id: "proj_s2",
        baseVersion: "v_101",
        replace: false,
        features: [
          {
            id: "feat-save-v1",
            title: "本地存档读写",
            priority: "P0",
            category: undefined,
            acceptanceCriteria: ["重启后保留进度", "损坏存档自动回退"],
          },
        ],
      });
    });
  });

  it("triggers onSendPrompt when clicking 让 AI 推进下一项", async () => {
    vi.spyOn(stage2Api, "getProgress").mockResolvedValue(sampleLedger);
    const onSendPrompt = vi.fn();

    render(
      <ProgressLedgerPanel
        projectId="proj_s2"
        refreshTick={0}
        onToast={vi.fn()}
        onSendPrompt={onSendPrompt}
      />
    );

    await waitFor(() => expect(screen.getByTestId("ledger-advance-btn")).toBeTruthy());
    fireEvent.click(screen.getByTestId("ledger-advance-btn"));

    expect(onSendPrompt).toHaveBeenCalledTimes(1);
    expect(onSendPrompt.mock.calls[0][0]).toContain("feat-hud");
    expect(onSendPrompt.mock.calls[0][0]).toContain("血条与能量 HUD");
  });

  it("coexists cleanly with WorkflowRunDrawer telemetry and memory sections", async () => {
    vi.spyOn(api, "getSessionWorkflow").mockResolvedValue(baseWorkflowState);
    vi.spyOn(api, "getAgentUsageLedger").mockResolvedValue(baseUsage);
    vi.spyOn(stage2Api, "getProgress").mockResolvedValue(sampleLedger);

    render(
      <WorkflowRunDrawer
        projectId="proj_s2"
        sessionId="sess_s2"
        refreshTick={0}
        onToast={vi.fn()}
        onSendPrompt={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId("wf-usage-tokens").textContent).toContain("1,200");
      expect(screen.getByTestId("ledger-item-feat-hud")).toBeTruthy();
    });
    expect(screen.getByText("已搭建主场景框架")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "当前工程" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "全局" })).toBeTruthy();
  });
});

describe("Stage 2B McpGatewayPopover external MCP tab", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  function renderPopover(projectId = "proj_s2") {
    return render(
      <McpGatewayPopover
        status={sampleGatewayStatus}
        projectId={projectId}
        open={true}
        onToggle={vi.fn()}
        onClose={vi.fn()}
        onStatusChange={vi.fn()}
        onToast={vi.fn()}
      />
    );
  }

  it("switches to 外部 MCP tab and displays server badges without leaking secrets", async () => {
    const listSpy = vi.spyOn(stage2Api, "getMcpServers").mockResolvedValue({
      ok: true,
      projectId: "proj_s2",
      servers: sampleServers,
    });

    renderPopover("proj_s2");
    fireEvent.click(screen.getByRole("tab", { name: "外部 MCP" }));

    await waitFor(() => {
      expect(listSpy).toHaveBeenCalledWith("proj_s2");
      expect(screen.getByTestId("mcp-ext-card-blender-local")).toBeTruthy();
      expect(screen.getByTestId("mcp-ext-card-docs-hub")).toBeTruthy();
    });

    const blenderText = screen.getByTestId("mcp-ext-card-blender-local").textContent || "";
    expect(blenderText).toContain("工程级");
    expect(blenderText).toContain("stdio");
    expect(blenderText).toContain("只读");
    expect(blenderText).toContain("密钥已配置");
    expect(blenderText).toContain("BLENDER_TOKEN");

    const docsText = screen.getByTestId("mcp-ext-card-docs-hub").textContent || "";
    expect(docsText).toContain("全局");
    expect(docsText).toContain("HTTP");
    expect(docsText).toContain("允许写入");
    expect(screen.getByTestId("mcp-ext-warn-docs-hub")).toBeTruthy();
  });

  it("toggles allowWrites via upsert preserving existing secrets", async () => {
    vi.spyOn(stage2Api, "getMcpServers").mockResolvedValue({
      ok: true,
      projectId: "proj_s2",
      servers: sampleServers,
    });
    const upsertSpy = vi.spyOn(stage2Api, "upsertMcpServer").mockResolvedValue({ ok: true });

    renderPopover("proj_s2");
    fireEvent.click(screen.getByRole("tab", { name: "外部 MCP" }));

    await waitFor(() => expect(screen.getByTestId("mcp-ext-toggle-write-blender-local")).toBeTruthy());
    fireEvent.click(screen.getByTestId("mcp-ext-toggle-write-blender-local"));

    await waitFor(() => {
      expect(upsertSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          project_id: "proj_s2",
          scope: "project",
          serverId: "blender-local",
          transport: "stdio",
          allowWrites: true,
          preserveExistingSecrets: true,
        })
      );
    });
  });

  it("creates new stdio and http external MCP servers", async () => {
    vi.spyOn(stage2Api, "getMcpServers").mockResolvedValue({
      ok: true,
      projectId: "proj_s2",
      servers: [],
    });
    const upsertSpy = vi.spyOn(stage2Api, "upsertMcpServer").mockResolvedValue({ ok: true });

    renderPopover("proj_s2");
    fireEvent.click(screen.getByRole("tab", { name: "外部 MCP" }));
    await waitFor(() => expect(screen.getByTestId("mcp-ext-add-btn")).toBeTruthy());

    // Create stdio server
    fireEvent.click(screen.getByTestId("mcp-ext-add-btn"));
    fireEvent.change(screen.getByLabelText("服务 ID"), { target: { value: "fs-helper" } });
    fireEvent.change(screen.getByLabelText("启动命令 (command)"), { target: { value: "npx" } });
    fireEvent.change(screen.getByLabelText("参数 (args，空格或换行分隔)"), {
      target: { value: "-y server-fs ." },
    });
    fireEvent.click(screen.getByTestId("mcp-ext-save-btn"));

    await waitFor(() => {
      expect(upsertSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          scope: "project",
          serverId: "fs-helper",
          transport: "stdio",
          command: "npx",
          args: ["-y", "server-fs", "."],
        })
      );
    });

    // Create http server
    fireEvent.click(screen.getByTestId("mcp-ext-add-btn"));
    fireEvent.change(screen.getByLabelText("作用域"), { target: { value: "global" } });
    fireEvent.change(screen.getByLabelText("传输类型"), { target: { value: "http" } });
    fireEvent.change(screen.getByLabelText("服务 ID"), { target: { value: "remote-wiki" } });
    fireEvent.change(screen.getByLabelText("端点 URL"), {
      target: { value: "https://wiki.example.com/mcp" },
    });
    fireEvent.click(screen.getByTestId("mcp-ext-save-btn"));

    await waitFor(() => {
      expect(upsertSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          scope: "global",
          serverId: "remote-wiki",
          transport: "http",
          url: "https://wiki.example.com/mcp",
        })
      );
    });
  });

  it("deletes an external MCP server with scope and project_id", async () => {
    vi.spyOn(stage2Api, "getMcpServers").mockResolvedValue({
      ok: true,
      projectId: "proj_s2",
      servers: sampleServers,
    });
    const delSpy = vi.spyOn(stage2Api, "deleteMcpServer").mockResolvedValue({ ok: true });

    renderPopover("proj_s2");
    fireEvent.click(screen.getByRole("tab", { name: "外部 MCP" }));
    await waitFor(() => expect(screen.getByTestId("mcp-ext-delete-docs-hub")).toBeTruthy());

    fireEvent.click(screen.getByTestId("mcp-ext-delete-docs-hub"));
    await waitFor(() => {
      expect(delSpy).toHaveBeenCalledWith("docs-hub", "global", "proj_s2");
    });
  });

  it("probes tools and renders both discovered tools and sanitized errors", async () => {
    vi.spyOn(stage2Api, "getMcpServers").mockResolvedValue({
      ok: true,
      projectId: "proj_s2",
      servers: sampleServers,
    });
    const probeSpy = vi
      .spyOn(stage2Api, "probeMcpServerTools")
      .mockResolvedValueOnce({
        ok: true,
        serverId: "blender-local",
        tools: [
          {
            serverId: "blender-local",
            name: "scene_list",
            description: "读取当前场景物体",
            annotations: { readOnly: true },
            writeAllowed: false,
          },
          {
            serverId: "blender-local",
            name: "mesh_export",
            description: "导出 GLB 资源",
            annotations: { readOnly: false, destructive: true },
            writeAllowed: false,
          },
        ],
      })
      .mockResolvedValueOnce({
        ok: false,
        serverId: "docs-hub",
        error: "401 Unauthorized (token=[REDACTED])",
      });

    renderPopover("proj_s2");
    fireEvent.click(screen.getByRole("tab", { name: "外部 MCP" }));
    await waitFor(() => expect(screen.getByTestId("mcp-ext-probe-blender-local")).toBeTruthy());

    fireEvent.click(screen.getByTestId("mcp-ext-probe-blender-local"));
    await waitFor(() => {
      const box = screen.getByTestId("mcp-ext-tools-blender-local").textContent || "";
      expect(box).toContain("scene_list");
      expect(box).toContain("只读");
      expect(box).toContain("mesh_export");
      expect(box).toContain("写入");
    });
    expect(probeSpy).toHaveBeenCalledWith("blender-local", {
      project_id: "proj_s2",
      refresh: true,
    });

    fireEvent.click(screen.getByTestId("mcp-ext-probe-docs-hub"));
    await waitFor(() => {
      const box = screen.getByTestId("mcp-ext-tools-docs-hub").textContent || "";
      expect(box).toContain("401 Unauthorized (token=[REDACTED])");
    });
  });
});
