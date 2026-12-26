import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { deriveHostLifecycleSummary, HostLifecycleStrip } from "../../App";
import { ProjectMemoryPanel } from "../ProjectMemoryPanel";
import type { OperationReceipt, WebPreviewState } from "../../types";

describe("Phase 2 Track A-03 Host Lifecycle & Staleness Strip", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("distinguishes built/preview/verified states and flags stale preview + historical export", () => {
    const webState: WebPreviewState = {
      projectId: "proj_web_1",
      running: true,
      url: "http://127.0.0.1:4173",
      artifactId: "art_1",
      sourceRevision: "rev_001",
      currentSourceRevision: "rev_002",
      latestSourceRevision: "rev_001",
      stale: true,
      inputOwner: "none",
      inputEpoch: 1,
      lastExportZipPath: "exports/game_rev001.zip",
    };
    const receipt: OperationReceipt = {
      operationId: "op_1",
      turnId: "run_1",
      projectId: "proj_web_1",
      sessionId: "sess_1",
      status: "committed",
      mutated: true,
      allGoalsVerified: true,
      verifiedTargets: ["src/player.js"],
      undoKind: "runtime",
      undoToken: "run_1",
    };

    const summary = deriveHostLifecycleSummary({
      projectId: "proj_web_1",
      webState,
      latestReceipt: receipt,
      exportedRevision: "rev_001",
    });

    expect(summary.previewBehindByEdit).toBe(true);
    expect(summary.exportIsHistorical).toBe(true);
    expect(summary.verifiedTargets).toEqual(["src/player.js"]);

    const onOpenDiff = vi.fn();
    const onOpenEvidence = vi.fn();
    const onLocateArtifact = vi.fn();
    const onUndo = vi.fn();

    render(
      <HostLifecycleStrip
        summary={summary}
        canUndo={true}
        onOpenDiff={onOpenDiff}
        onOpenEvidence={onOpenEvidence}
        onLocateArtifact={onLocateArtifact}
        onUndo={onUndo}
      />
    );

    expect(screen.getByTestId("hl-warn-preview-stale").textContent).toBe("当前预览落后一次修改");
    expect(screen.getByTestId("hl-warn-export-historical").textContent).toBe("导出的是历史版本");
    expect(screen.getByTestId("hl-badge-verified").textContent).toContain("1 项");

    fireEvent.click(screen.getByTestId("hl-btn-diff"));
    fireEvent.click(screen.getByTestId("hl-btn-evidence"));
    fireEvent.click(screen.getByTestId("hl-btn-locate-export"));
    fireEvent.click(screen.getByTestId("hl-btn-undo"));

    expect(onOpenDiff).toHaveBeenCalledTimes(1);
    expect(onOpenEvidence).toHaveBeenCalledTimes(1);
    expect(onLocateArtifact).toHaveBeenCalledTimes(1);
    expect(onUndo).toHaveBeenCalledTimes(1);
  });

  it("disables export/undo buttons while an action is in flight and surfaces partial cancel / external stale", () => {
    const receipt: OperationReceipt = {
      operationId: "op_cancel",
      turnId: "run_cancel",
      projectId: "proj_web_1",
      sessionId: "sess_1",
      status: "partial",
      mutated: true,
      remainingCount: 2,
    };

    const summary = deriveHostLifecycleSummary({
      projectId: "proj_web_1",
      webState: {
        projectId: "proj_web_1",
        running: false,
        url: "",
        artifactId: "",
        sourceRevision: "rev_1",
        inputOwner: "none",
        inputEpoch: 0,
        lastExportZipPath: "exports/old.zip",
      },
      latestReceipt: receipt,
      inFlightAction: "export",
      externalStale: true,
    });

    expect(summary.phase).toBe("external_stale");
    render(
      <HostLifecycleStrip
        summary={summary}
        canUndo={true}
        onLocateArtifact={vi.fn()}
        onUndo={vi.fn()}
      />
    );

    expect(screen.getByTestId("hl-warn-external-stale")).toBeTruthy();
    expect((screen.getByTestId("hl-btn-locate-export") as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByTestId("hl-btn-undo") as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("Phase 2 Track C-07 ProjectMemoryPanel", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it("renders disabled state without fetching project memory API", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    render(
      <ProjectMemoryPanel
        projectId="proj_mem_1"
        sessionId="sess_1"
        enabled={false}
        scopeMode="on_demand"
        onToggleEnabled={vi.fn()}
        onChangeScopeMode={vi.fn()}
      />
    );

    expect(screen.getByTestId("memory-disabled-state").textContent).toContain("仍完整可用");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("separates 4 buckets, handles 409 conflict on edit, logical forget confirmation, and index rebuild", async () => {
    let patchCount = 0;
    const onOpenFile = vi.fn();
    const onOpenReceipt = vi.fn();
    const onToast = vi.fn();

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (method === "GET" && url.includes("/api/projects/proj_mem_1/memory")) {
        return Response.json({
          ok: true,
          projectId: "proj_mem_1",
          memoryEpoch: 4,
          items: [
            {
              memoryId: "mem_dec_1",
              projectId: "proj_mem_1",
              category: "decision",
              title: "双端输入方案",
              content: "保持键盘和触屏都可玩",
              revision: 2,
              state: "fresh",
              authority: "confirmed",
              origin: "user_ui",
              dependencies: [{ sourceKind: "file", sourceRef: "src/input.js", dependencyMode: "hard" }],
              evidenceRefs: ["op_ev_1"],
              lastValidatedAt: "2026-12-26T00:00:00Z",
            },
            {
              memoryId: "mem_stale_1",
              projectId: "proj_mem_1",
              category: "bug_fix",
              title: "旧移速说明",
              content: "主角移速 660",
              revision: 3,
              status: "stale",
              stale: true,
              authority: "candidate",
            },
            {
              memoryId: "mem_pref_1",
              projectId: "proj_mem_1",
              category: "preference",
              title: "色调偏好",
              content: "暖色夜灯对比冷雾",
              revision: 1,
              state: "fresh",
              authority: "confirmed",
            },
          ],
          nextCursor: null,
        });
      }
      if (method === "PATCH" && url.includes("/api/projects/proj_mem_1/memory/mem_dec_1")) {
        patchCount += 1;
        return Response.json({ ok: false, error: "revision_conflict" }, { status: 409 });
      }
      if (method === "POST" && url.includes("/api/projects/proj_mem_1/memory/mem_stale_1/forget")) {
        return Response.json({ ok: true, forgotten: true, memoryId: "mem_stale_1" });
      }
      if (method === "POST" && url.includes("/api/projects/proj_mem_1/memory/rebuild-index")) {
        return Response.json({ ok: true, indexedNodes: 42, indexEpoch: 2 });
      }
      return Response.json({ ok: true });
    });

    render(
      <ProjectMemoryPanel
        projectId="proj_mem_1"
        projectName="QA Web"
        sessionId="sess_abc12345"
        sessionMemory={{
          session_id: "sess_abc12345",
          project_id: "proj_mem_1",
          summary_md: "当前正在调试触屏按键映射。",
          facts: {},
          compacted_count: 1,
          updated_at: "2026-12-26T00:00:00Z",
        }}
        personalPreferenceText="回复尽量简洁。"
        referencedMemoryIds={["mem_dec_1"]}
        enabled={true}
        scopeMode="auto"
        onToggleEnabled={vi.fn()}
        onChangeScopeMode={vi.fn()}
        onOpenFile={onOpenFile}
        onOpenReceipt={onOpenReceipt}
        onToast={onToast}
      />
    );

    // Wait for live items to render
    await waitFor(() => {
      expect(screen.getByTestId("memory-bucket-project").textContent).toContain("双端输入方案");
    });

    // All 4 distinct buckets populated
    expect(screen.getByTestId("memory-bucket-session").textContent).toContain("当前正在调试触屏按键映射");
    expect(screen.getByTestId("memory-bucket-referenced").textContent).toContain("双端输入方案");
    expect(screen.getByTestId("memory-bucket-project").textContent).toContain("旧移速说明");
    expect(screen.getByTestId("memory-bucket-preferences").textContent).toContain("暖色夜灯对比冷雾");
    expect(screen.getByTestId("memory-bucket-preferences").textContent).toContain("回复尽量简洁");

    // Source link callbacks
    fireEvent.click(screen.getByText(/src\/input\.js/));
    expect(onOpenFile).toHaveBeenCalledWith("src/input.js");
    fireEvent.click(screen.getByText(/op_ev_1/));
    expect(onOpenReceipt).toHaveBeenCalledWith("op_ev_1");

    // Edit triggers 409 conflict banner without silent overwrite
    fireEvent.click(screen.getByTestId("memory-edit-mem_dec_1"));
    fireEvent.change(screen.getByLabelText("记忆内容"), { target: { value: "新内容" } });
    fireEvent.click(screen.getByTestId("memory-save-mem_dec_1"));

    const conflictBanner = await screen.findByTestId("memory-conflict-banner");
    expect(conflictBanner.textContent).toContain("409 冲突");
    expect(patchCount).toBe(1);

    const patchCall = fetchSpy.mock.calls.find(([u, i]) => i?.method === "PATCH" && String(u).includes("mem_dec_1"));
    const patchBody = JSON.parse(String(patchCall![1]!.body));
    expect(patchBody.expectedRevision).toBe(2);
    expect(typeof patchBody.requestId).toBe("string");

    // Forget shows logical-forget semantics before submitting and sends expectedRevision
    expect(screen.getByTestId("memory-state-mem_stale_1").textContent).toBe("已过期");
    fireEvent.click(screen.getByTestId("memory-forget-mem_stale_1"));
    const forgetConfirm = screen.getByTestId("memory-forget-confirm-mem_stale_1");
    expect(forgetConfirm.textContent).toContain("不会删除原工程源码");
    fireEvent.click(screen.getByTestId("memory-forget-submit-mem_stale_1"));

    await waitFor(() => {
      expect(screen.queryByTestId("memory-card-mem_stale_1")).toBeNull();
    });
    const forgetCall = fetchSpy.mock.calls.find(([u, i]) => i?.method === "POST" && String(u).includes("mem_stale_1/forget"));
    const forgetBody = JSON.parse(String(forgetCall![1]!.body));
    expect(forgetBody.expectedRevision).toBe(3);

    // Rebuild index
    fireEvent.click(screen.getByTestId("memory-btn-rebuild-index"));
    await waitFor(() => {
      expect(onToast).toHaveBeenCalledWith(expect.stringContaining("42 个节点"));
    });
  });

  it("shows honest 403 isolation error when backend rejects cross-project access", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      Response.json({ ok: false, error: "wrong_project" }, { status: 403 })
    );

    render(
      <ProjectMemoryPanel
        projectId="proj_other"
        enabled={true}
        scopeMode="on_demand"
        onToggleEnabled={vi.fn()}
        onChangeScopeMode={vi.fn()}
      />
    );

    const errBanner = await screen.findByTestId("memory-error-banner");
    expect(errBanner.textContent).toContain("无权访问此工程记忆");
  });

  it("P1-03: syncs enabled/mode from host response, shows settingsError, and disables controls while busy", async () => {
    const onSyncSettings = vi.fn();
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      Response.json({
        ok: true,
        projectId: "proj_sync",
        enabled: true,
        mode: "auto",
        items: [],
        nextCursor: null,
      })
    );

    const { rerender } = render(
      <ProjectMemoryPanel
        projectId="proj_sync"
        enabled={true}
        scopeMode="on_demand"
        settingsBusy={false}
        settingsError="保存失败，已回滚"
        onToggleEnabled={vi.fn()}
        onChangeScopeMode={vi.fn()}
        onSyncSettings={onSyncSettings}
      />
    );

    await waitFor(() => {
      expect(onSyncSettings).toHaveBeenCalledWith({ enabled: true, mode: "auto" });
    });
    expect(screen.getByTestId("memory-settings-error").textContent).toContain("保存失败，已回滚");

    rerender(
      <ProjectMemoryPanel
        projectId="proj_sync"
        enabled={true}
        scopeMode="auto"
        settingsBusy={true}
        onToggleEnabled={vi.fn()}
        onChangeScopeMode={vi.fn()}
      />
    );
    expect((screen.getByTestId("memory-toggle-enabled") as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByTestId("memory-scope-select") as HTMLSelectElement).disabled).toBe(true);
  });

  it("P1-03: api settings endpoints target per-project host routes and never touch shared localStorage", async () => {
    const { api } = await import("../../api");
    window.localStorage.setItem("gc_project_memory_enabled", "true");
    window.localStorage.setItem("gc_project_memory_scope", "auto");

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input: any, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/projects/proj_A/memory/settings") && (!init?.method || init.method === "GET")) {
        return Response.json({ ok: true, projectId: "proj_A", enabled: true, mode: "auto" });
      }
      if (url.endsWith("/api/projects/proj_B/memory/settings") && (!init?.method || init.method === "GET")) {
        return Response.json({ ok: true, projectId: "proj_B", enabled: false, mode: "off" });
      }
      if (url.endsWith("/api/projects/proj_B/memory/settings") && init?.method === "PATCH") {
        return Response.json({ ok: false, error: "persist_failed" }, { status: 500 });
      }
      return Response.json({ ok: true });
    });

    const a = await api.getProjectMemorySettings("proj_A");
    const b = await api.getProjectMemorySettings("proj_B");
    expect(a).toEqual({ ok: true, projectId: "proj_A", enabled: true, mode: "auto" });
    expect(b).toEqual({ ok: true, projectId: "proj_B", enabled: false, mode: "off" });

    await expect(api.updateProjectMemorySettings("proj_B", { enabled: true, mode: "on_demand" })).rejects.toThrow(/persist_failed/);
    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/projects/proj_B/memory/settings",
      expect.objectContaining({ method: "PATCH" })
    );

    window.localStorage.removeItem("gc_project_memory_enabled");
    window.localStorage.removeItem("gc_project_memory_scope");
  });
});
