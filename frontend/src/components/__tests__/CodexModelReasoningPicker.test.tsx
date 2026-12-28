import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { CodexModelReasoningPicker } from "../CodexModelReasoningPicker";
import type { ModelCatalogGroup } from "../../types";

afterEach(cleanup);

const groups: ModelCatalogGroup[] = [
  {
    provider: "cli_codex",
    name: "Codex CLI",
    badge: "CLI",
    ready: true,
    supportsEffort: true,
    models: [
      { id: "gpt-6.3-astra", label: "GPT-6.3 Astra", supportsEffort: true },
      { id: "gpt-6.2-sol", label: "GPT-6.2 Sol", supportsEffort: true },
    ],
  },
];

const options = [
  { value: "low" as const, label: "低", sub: "快速" },
  { value: "medium" as const, label: "中", sub: "均衡" },
  { value: "high" as const, label: "高", sub: "深度" },
  { value: "xhigh" as const, label: "超高", sub: "极高" },
];

describe("Codex-style model and reasoning picker", () => {
  it("uses one compact trigger, discrete slider, infinity action, and model subpanel", () => {
    const onChangeEffort = vi.fn();
    const onSelectModel = vi.fn();
    render(
      <CodexModelReasoningPicker
        groups={groups}
        provider="cli_codex"
        model="gpt-6.3-astra"
        effort="high"
        effortOptions={options}
        onChangeEffort={onChangeEffort}
        onSelectModel={onSelectModel}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    const trigger = screen.getByRole("button", { name: "模型与思考程度" });
    expect(trigger.textContent).toContain("GPT-6.3 Astra");
    expect(trigger.textContent).toContain("高");
    fireEvent.click(trigger);

    expect(screen.getByRole("dialog", { name: "模型与思考程度" })).toBeTruthy();
    expect(screen.getAllByText("高").length).toBeGreaterThanOrEqual(1);
    const range = screen.getByRole("slider", { name: "推理强度" });
    expect((range as HTMLInputElement).value).toBe("2");
    fireEvent.change(range, { target: { value: "3" } });
    expect(onChangeEffort).toHaveBeenCalledWith("xhigh");
    fireEvent.click(screen.getByRole("button", { name: "最高思考档位" }));
    expect(onChangeEffort).toHaveBeenCalledWith("xhigh");

    fireEvent.click(screen.getByRole("button", { name: /GPT-6\.3 Astra/ }));
    expect(screen.getByText("模型")).toBeTruthy();
    expect(screen.getByRole("menuitemradio", { name: "GPT-6.3 Astra" }).getAttribute("aria-checked")).toBe("true");
    fireEvent.click(screen.getByRole("menuitemradio", { name: "GPT-6.2 Sol" }));
    expect(onSelectModel).toHaveBeenCalledWith("cli_codex", "gpt-6.2-sol");
    expect(screen.queryByRole("dialog", { name: "模型与思考程度" })).toBeNull();
  });

  it("does not draw a fake reasoning slider when the selected model has no effort support", () => {
    render(
      <CodexModelReasoningPicker
        groups={[{ ...groups[0], models: [{ id: "plain", label: "Plain", supportsEffort: false }] }]}
        provider="cli_codex"
        model="plain"
        effort="high"
        effortOptions={[]}
        onChangeEffort={vi.fn()}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "模型与思考程度" }));
    expect(screen.queryByRole("slider", { name: "推理强度" })).toBeNull();
    expect(screen.getAllByText("Plain").length).toBe(2);
  });
});
