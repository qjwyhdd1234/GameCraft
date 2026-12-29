import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { WorkflowRunDrawer } from "../WorkflowRunDrawer";
import { api } from "../../api";
import type { AgentUsageLedgerResponse, SessionWorkflowState } from "../../types";

const baseWorkflowState: SessionWorkflowState = {
  sessionId: "sess_1",
  memory: {
    session_id: "sess_1",
    project_id: "proj_1",
    summary_md: "已搭建主场景框架",
    facts: { touchedAssets: ["src/main.js"] },
    compacted_count: 4,
    updated_at: "2026-12-29T10:00:00Z",
  },
  journal: [
    {
      id: "jr_1",
      session_id: "sess_1",
      project_id: "proj_1",
      speed: "fast",
      stage_title: "执行回合",
      status: "ok",
      summary: "完成构建并通过检查",
      created_at: "2026-12-29T10:01:00Z",
    },
  ],
  checkpoints: [],
  pendingSteers: [],
};

const fullUsageResponse: AgentUsageLedgerResponse = {
  ok: true,
  summary: {
    turnCount: 4,
    turnsWithUsage: 3,
    turnsWithCost: 3,
    avgDurationSec: 4.25,
    avgFirstUserVisibleSec: 1.15,
    totalTokens: null,
    knownTotalTokens: 48200,
    knownAvgTokensPerTurn: 16067,
    knownInputTokens: 40000,
    knownOutputTokens: 8200,
    knownCacheReadTokens: 28000,
    knownCacheWriteTokens: 4000,
    knownThinkingTokens: 1200,
    totalCostUsd: null,
    knownTotalCostUsd: 0.1234,
    knownCacheSavedUsd: 0.0456,
    modelCacheHitPct: null,
    knownModelCacheHitPct: 70.0,
    toolCacheHitRate: 0.625,
    cacheHits: 5,
    cacheMisses: 3,
    usageCoveragePct: 75.0,
    costCoveragePct: 75.0,
    compactionTotalTokens: 3200,
    totalRetries: 2,
    errorCount: 1,
    byModel: {
      "claude-sonnet-4": {
        turns: 3,
        tokens: 38200,
        costUsd: 0.11,
        knownTokens: 38200,
        knownCostUsd: 0.11,
        knownCacheHitPct: 72.5,
        avgDurationSec: 4.1,
      },
    },
    byProvider: {
      anthropic: { turns: 3, knownTokens: 38200, knownCostUsd: 0.11, errorCount: 1 },
    },
  },
  recent: Array.from({ length: 6 }, (_, i) => ({
    ts: 1700000000 + i,
    sessionId: "sess_1",
    projectId: "proj_1",
    runId: `run_${i}`,
    provider: "anthropic",
    model: i === 1 ? "gemini-3.5-flash" : "claude-sonnet-4",
    protocol: "anthropic_messages",
    toolMode: "native",
    status: i === 1 ? "error" : "ok",
    durationSec: 2.5 + i,
    ttftSec: 0.8,
    firstUserVisibleSec: 1.0,
    inputTokens: 10000,
    outputTokens: 2000,
    totalTokens: i === 2 ? null : 12000,
    knownTokens: i === 2 ? null : 12000,
    cacheReadTokens: 7000,
    cacheHitPct: i === 2 ? null : 70.0,
    costUsd: 0.03,
    cacheSavedUsd: 0.01,
    toolCalls: 2,
    cacheHits: 1,
    retries: i === 1 ? 1 : 0,
    errorCode: i === 1 ? "rate_limit" : "",
  })),
};

describe("WorkflowRunDrawer telemetry card", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders honest usage summary, model stats, and at most 5 recent rows", async () => {
    vi.spyOn(api, "getSessionWorkflow").mockResolvedValue(baseWorkflowState);
    const usageSpy = vi.spyOn(api, "getAgentUsageLedger").mockResolvedValue(fullUsageResponse);

    render(
      <WorkflowRunDrawer
        projectId="proj_1"
        sessionId="sess_1"
        refreshTick={0}
        onToast={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId("wf-usage-tokens").textContent).toContain("48,200");
    });

    expect(usageSpy).toHaveBeenCalledWith({ limit: 50, sessionId: "sess_1" });
    expect(screen.getByTestId("wf-usage-tokens").textContent).toContain("覆盖 3/4");
    expect(screen.getByTestId("wf-usage-tokens").textContent).toContain("16,067");
    expect(screen.getByTestId("wf-usage-cost").textContent).toContain("$0.1234");
    expect(screen.getByTestId("wf-usage-cost").textContent).toContain("省 $0.0456");
    expect(screen.getByTestId("wf-usage-cache").textContent).toContain("70.0%");
    expect(screen.getByTestId("wf-usage-cache").textContent).toContain("62.5%");
    expect(screen.getByTestId("wf-usage-cache").textContent).toContain("5/3");
    expect(screen.getByTestId("wf-usage-latency").textContent).toContain("4.25s");
    expect(screen.getByTestId("wf-usage-latency").textContent).toContain("1.15s");
    expect(screen.getByTestId("wf-usage-latency").textContent).toContain("重试 2");
    expect(screen.getByTestId("wf-usage-latency").textContent).toContain("报错 1");
    expect(screen.getByText("按模型汇总 (1)")).toBeTruthy();
    expect(screen.getAllByTestId("wf-usage-recent-row")).toHaveLength(5);
    expect(screen.getByText("rate_limit")).toBeTruthy();
    // Memory card still renders normally
    expect(screen.getByText("已搭建主场景框架")).toBeTruthy();
  });

  it("switches between session, project, and global scopes with correct query params", async () => {
    vi.spyOn(api, "getSessionWorkflow").mockResolvedValue(baseWorkflowState);
    const usageSpy = vi.spyOn(api, "getAgentUsageLedger").mockResolvedValue(fullUsageResponse);

    render(
      <WorkflowRunDrawer
        projectId="proj_1"
        sessionId="sess_1"
        refreshTick={0}
        onToast={vi.fn()}
      />
    );

    await waitFor(() => expect(usageSpy).toHaveBeenCalledTimes(1));
    expect(usageSpy).toHaveBeenLastCalledWith({ limit: 50, sessionId: "sess_1" });

    fireEvent.click(screen.getByRole("tab", { name: "当前工程" }));
    await waitFor(() => expect(usageSpy).toHaveBeenCalledTimes(2));
    expect(usageSpy).toHaveBeenLastCalledWith({ limit: 50, projectId: "proj_1" });

    fireEvent.click(screen.getByRole("tab", { name: "全局" }));
    await waitFor(() => expect(usageSpy).toHaveBeenCalledTimes(3));
    expect(usageSpy).toHaveBeenLastCalledWith({ limit: 50 });
  });

  it("displays 未报告 instead of fabricating 0 when telemetry fields are missing", async () => {
    vi.spyOn(api, "getSessionWorkflow").mockResolvedValue(baseWorkflowState);
    vi.spyOn(api, "getAgentUsageLedger").mockResolvedValue({
      ok: true,
      summary: {
        turnCount: 2,
        turnsWithUsage: 0,
        turnsWithCost: 0,
        avgDurationSec: null,
        avgFirstUserVisibleSec: null,
        totalTokens: null,
        knownTotalTokens: 0,
        knownAvgTokensPerTurn: null,
        totalCostUsd: null,
        knownTotalCostUsd: 0,
        knownCacheSavedUsd: null,
        modelCacheHitPct: null,
        knownModelCacheHitPct: null,
        toolCacheHitRate: null,
        cacheHits: null,
        cacheMisses: null,
        usageCoveragePct: 0,
        costCoveragePct: 0,
        totalRetries: null,
        errorCount: null,
        byModel: {},
      },
      recent: [
        {
          model: "mystery-model",
          status: "unknown",
          totalTokens: null,
          knownTokens: null,
          cacheHitPct: null,
          durationSec: null,
        },
      ],
    });

    render(
      <WorkflowRunDrawer
        projectId="proj_1"
        sessionId="sess_1"
        refreshTick={0}
        onToast={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId("wf-usage-tokens").textContent).toContain("未报告");
    });

    expect(screen.getByTestId("wf-usage-tokens").textContent).not.toContain("0 ·");
    expect(screen.getByTestId("wf-usage-cost").textContent).toContain("未报告");
    expect(screen.getByTestId("wf-usage-cache").textContent).toContain("未报告");
    expect(screen.getByTestId("wf-usage-latency").textContent).toContain("未报告");
    expect(screen.getByTestId("wf-usage-recent-row").textContent).toContain("—");
  });

  it("fails soft on usage ledger error without breaking memory, checkpoints, or journal", async () => {
    vi.spyOn(api, "getSessionWorkflow").mockResolvedValue(baseWorkflowState);
    vi.spyOn(api, "getAgentUsageLedger").mockRejectedValue(new Error("network boom"));

    render(
      <WorkflowRunDrawer
        projectId="proj_1"
        sessionId="sess_1"
        refreshTick={0}
        onToast={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId("wf-usage-error")).toBeTruthy();
    });

    expect(screen.getByText("已搭建主场景框架")).toBeTruthy();
    expect(screen.getByText("完成构建并通过检查")).toBeTruthy();
    expect(screen.getByText("安全存档点 (0)")).toBeTruthy();
  });
});
