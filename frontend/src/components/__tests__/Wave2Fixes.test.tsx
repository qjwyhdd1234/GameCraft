import React, { useRef, useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDialogFocusTrap } from "../../hooks/useDialogFocusTrap";
import { CommandPalette } from "../CommandPalette";
import { IntentResolutionBanner } from "../IntentResolutionBanner";
import { QuickPeekTunerFloat } from "../QuickPeekTunerFloat";
import { api } from "../../api";
import type { TuningOverviewResponse } from "../../types";

function DialogHarness({ onClose }: { onClose: () => void }) {
  const [open, setOpen] = useState(true);
  const dialogRef = useRef<HTMLDivElement>(null);
  useDialogFocusTrap(dialogRef, open, () => {
    setOpen(false);
    onClose();
  });
  return (
    <div>
      <button data-testid="outside-btn">Outside</button>
      {open && (
        <div ref={dialogRef} role="dialog" aria-modal="true" tabIndex={-1} data-testid="trap-dialog">
          <button data-testid="first-btn">First</button>
          <button data-testid="last-btn">Last</button>
        </div>
      )}
    </div>
  );
}

describe("Wave 2 frontend fixes (W2-G1 / W2-G2)", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("useDialogFocusTrap traps Tab/Shift+Tab and closes on Escape", () => {
    const onClose = vi.fn();
    render(<DialogHarness onClose={onClose} />);

    const first = screen.getByTestId("first-btn");
    const last = screen.getByTestId("last-btn");
    expect(document.activeElement).toBe(first);

    last.focus();
    fireEvent.keyDown(document, { key: "Tab" });
    expect(document.activeElement).toBe(first);

    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(last);

    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("CommandPalette exposes dialog ARIA semantics and closes on Escape", () => {
    const onClose = vi.fn();
    render(
      <CommandPalette
        open={true}
        projectId="proj_1"
        modelCatalog={[]}
        models={[]}
        snapshots={[]}
        onClose={onClose}
        onSelectLlmModel={vi.fn()}
        onCaptureStudio={vi.fn()}
        onCreateSession={vi.fn()}
        onSwitchTab={vi.fn()}
        onToggleSidebar={vi.fn()}
        onToggleMaximize={vi.fn()}
        onOpenSettings={vi.fn()}
        onRefreshStudio={vi.fn()}
        onSetMode={vi.fn()}
        onOpenFile={vi.fn()}
        onMentionFile={vi.fn()}
        onSelectModel={vi.fn()}
        onSelectSnapshot={vi.fn()}
      />
    );

    const dialog = screen.getByRole("dialog");
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });

  it("IntentResolutionBanner uses theme-safe CSS tokens instead of hardcoded dark backgrounds", () => {
    const { container } = render(
      <IntentResolutionBanner
        variant="island"
        resolution={{
          ok: true,
          strategy: "confirm_high_risk",
          riskLevel: "high",
          spokenPlan: "确认删除 2 个路灯？",
        }}
        onDismiss={vi.fn()}
      />
    );
    const root = container.firstElementChild as HTMLElement;
    expect(root).toBeTruthy();
    expect(root.getAttribute("style") || "").toContain("var(--ag-err-bg");
    expect(root.getAttribute("style") || "").not.toContain("#cbd5e1");
    expect(root.getAttribute("style") || "").not.toContain("rgba(255,255,255");
  });

  it("QuickPeekTunerFloat ignores stale project overview response after project switch", async () => {
    let resolveProjA!: (val: TuningOverviewResponse) => void;
    let resolveProjB!: (val: TuningOverviewResponse) => void;
    const overviewSpy = vi.spyOn(api, "getTuningOverview").mockImplementation((pid?: string) => {
      if (pid === "proj_a") {
        return new Promise((res) => {
          resolveProjA = res;
        });
      }
      return new Promise((res) => {
        resolveProjB = res;
      });
    });
    vi.spyOn(api, "listEvolutions").mockResolvedValue({ ok: true, projectId: "proj_b", evolutions: [] });

    const { rerender } = render(
      <QuickPeekTunerFloat
        projectId="proj_a"
        studioConnected={false}
        snapshots={[]}
        activeSnapshot={null}
        onSwitchCanvasKind={vi.fn()}
        onSnapshotCreated={vi.fn()}
        onSendPrompt={vi.fn()}
        onToast={vi.fn()}
      />
    );

    expect(overviewSpy).toHaveBeenCalledWith("proj_a");

    rerender(
      <QuickPeekTunerFloat
        projectId="proj_b"
        studioConnected={false}
        snapshots={[]}
        activeSnapshot={null}
        onSwitchCanvasKind={vi.fn()}
        onSnapshotCreated={vi.fn()}
        onSendPrompt={vi.fn()}
        onToast={vi.fn()}
      />
    );
    expect(overviewSpy).toHaveBeenCalledWith("proj_b");

    await act(async () => {
      resolveProjB({
        ok: true,
        projectId: "proj_b",
        configs: [
          {
            path: "src/config_b.lua",
            name: "config_b.lua",
            paramCount: 1,
            params: [
              {
                id: "p_b",
                file: "src/config_b.lua",
                configName: "config_b.lua",
                key: "SpeedB",
                label: "SpeedB",
                category: "gameplay",
                type: "number",
                value: 42,
                min: 0,
                max: 100,
                step: 1,
                line: 1,
              },
            ],
          },
        ],
        timePresets: [],
        showcaseMedia: [],
      });
    });

    await waitFor(() => {
      expect(screen.getByText("SpeedB")).toBeTruthy();
    });

    await act(async () => {
      resolveProjA({
        ok: true,
        projectId: "proj_a",
        configs: [
          {
            path: "src/config_a.lua",
            name: "config_a.lua",
            paramCount: 1,
            params: [
              {
                id: "p_a",
                file: "src/config_a.lua",
                configName: "config_a.lua",
                key: "StaleSpeedA",
                label: "StaleSpeedA",
                category: "gameplay",
                type: "number",
                value: 99,
                min: 0,
                max: 100,
                step: 1,
                line: 1,
              },
            ],
          },
        ],
        timePresets: [],
        showcaseMedia: [],
      });
    });

    expect(screen.queryByText("StaleSpeedA")).toBeNull();
    expect(screen.getByText("SpeedB")).toBeTruthy();
  });

  it("api.ts removes external AbortSignal listener once timeout-guarded request settles", async () => {
    const controller = new AbortController();
    const addSpy = vi.spyOn(controller.signal, "addEventListener");
    const removeSpy = vi.spyOn(controller.signal, "removeEventListener");
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ running: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );

    await api.startMcpGateway({ withTunnel: false }, { signal: controller.signal });
    expect(addSpy).toHaveBeenCalledTimes(1);
    expect(removeSpy).toHaveBeenCalledTimes(1);
  });
});
