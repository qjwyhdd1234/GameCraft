import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ErrorBoundary } from "../ErrorBoundary";

describe("ErrorBoundary (W1-G1 crash containment)", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("catches render exceptions and recovers on retry without blanking", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let shouldThrow = true;

    function FlakyPane() {
      if (shouldThrow) {
        throw new Error("Simulated WebGL context failure");
      }
      return <div data-testid="recovered-pane">Pane Healthy</div>;
    }

    const onReset = vi.fn();
    render(
      <ErrorBoundary scope="pane" label="实机视口" onReset={onReset}>
        <FlakyPane />
      </ErrorBoundary>
    );

    const fallback = screen.getByTestId("error-boundary-pane");
    expect(fallback.textContent).toContain("实机视口暂时遇到渲染异常");
    expect(fallback.textContent).toContain("Simulated WebGL context failure");

    shouldThrow = false;
    fireEvent.click(screen.getByRole("button", { name: "重试渲染" }));
    expect(onReset).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("recovered-pane").textContent).toBe("Pane Healthy");
  });

  it("auto-resets pane error state when resetKey changes", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    function KeyedPane({ fail }: { fail: boolean }) {
      if (fail) throw new Error("Bad project payload");
      return <div data-testid="keyed-ok">Switched Project OK</div>;
    }

    const { rerender } = render(
      <ErrorBoundary scope="pane" label="画布工作区" resetKey="proj_a">
        <KeyedPane fail={true} />
      </ErrorBoundary>
    );
    expect(screen.getByTestId("error-boundary-pane")).toBeTruthy();

    rerender(
      <ErrorBoundary scope="pane" label="画布工作区" resetKey="proj_b">
        <KeyedPane fail={false} />
      </ErrorBoundary>
    );
    expect(screen.getByTestId("keyed-ok").textContent).toBe("Switched Project OK");
  });
});
