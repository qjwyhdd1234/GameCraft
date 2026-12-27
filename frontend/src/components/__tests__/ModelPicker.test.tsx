import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ModelPicker } from "../ModelPicker";
import { inferModelVendor, resolveModelEffortSpec } from "../VendorIcon";
import type { ModelCatalogGroup } from "../../types";

afterEach(cleanup);

const GROUPS: ModelCatalogGroup[] = [
  {
    provider: "cli_agy",
    name: "Antigravity CLI",
    badge: "CLI",
    ready: true,
    supportsEffort: true,
    models: [
      { id: "gemini-4-neon-high", label: "Gemini 4 Neon (High)" },
      { id: "gemini-helium-high", label: "Gemini Helium (High)" },
    ],
  },
];

const RICH_GROUPS: ModelCatalogGroup[] = [
  {
    provider: "cli_codex",
    name: "Codex CLI",
    badge: "CLI",
    ready: true,
    supportsEffort: true,
    models: [
      {
        id: "gpt-6.3-astra",
        label: "GPT-6.3 Astra",
        vendor: "openai",
        supportsEffort: true,
        defaultEffort: "high",
        effortLevels: [
          { value: "none", label: "None · 关" },
          { value: "minimal", label: "Min · 极简" },
          { value: "low", label: "Low · 极速" },
          { value: "medium", label: "Med · 均衡" },
          { value: "high", label: "High · 深度" },
          { value: "xhigh", label: "XHigh · 极限" },
          { value: "max", label: "Max · 最大" },
        ],
      },
      {
        id: "gpt-4o",
        label: "GPT-4o",
        vendor: "openai",
        supportsEffort: false,
      },
    ],
  },
  {
    provider: "cli_agy",
    name: "Antigravity CLI",
    badge: "CLI",
    ready: true,
    supportsEffort: true,
    models: [
      {
        id: "gemini-4-neon-low",
        label: "Gemini 4 Neon (Low)",
        vendor: "google",
        effortFamilyId: "gemini-4-neon",
        familyLabel: "Gemini 4 Neon",
        fixedEffort: "low",
        effortModelMap: {
          low: "gemini-4-neon-low",
          medium: "gemini-4-neon-medium",
          high: "gemini-4-neon-high",
          xhigh: "gemini-4-neon-xhigh",
        },
        effortLevels: [
          { value: "low", label: "Low · 极速" },
          { value: "medium", label: "Med · 均衡" },
          { value: "high", label: "High · 深度" },
          { value: "xhigh", label: "XHigh · 极限" },
        ],
      },
      {
        id: "gemini-4-neon-medium",
        label: "Gemini 4 Neon (Medium)",
        vendor: "google",
        effortFamilyId: "gemini-4-neon",
        familyLabel: "Gemini 4 Neon",
        fixedEffort: "medium",
        effortModelMap: {
          low: "gemini-4-neon-low",
          medium: "gemini-4-neon-medium",
          high: "gemini-4-neon-high",
          xhigh: "gemini-4-neon-xhigh",
        },
        effortLevels: [
          { value: "low", label: "Low · 极速" },
          { value: "medium", label: "Med · 均衡" },
          { value: "high", label: "High · 深度" },
          { value: "xhigh", label: "XHigh · 极限" },
        ],
      },
      {
        id: "gemini-4-neon-high",
        label: "Gemini 4 Neon (High)",
        vendor: "google",
        effortFamilyId: "gemini-4-neon",
        familyLabel: "Gemini 4 Neon",
        fixedEffort: "high",
        effortModelMap: {
          low: "gemini-4-neon-low",
          medium: "gemini-4-neon-medium",
          high: "gemini-4-neon-high",
          xhigh: "gemini-4-neon-xhigh",
        },
        effortLevels: [
          { value: "low", label: "Low · 极速" },
          { value: "medium", label: "Med · 均衡" },
          { value: "high", label: "High · 深度" },
          { value: "xhigh", label: "XHigh · 极限" },
        ],
      },
      {
        id: "gemini-4-neon-xhigh",
        label: "Gemini 4 Neon (XHigh)",
        vendor: "google",
        effortFamilyId: "gemini-4-neon",
        familyLabel: "Gemini 4 Neon",
        fixedEffort: "xhigh",
        effortModelMap: {
          low: "gemini-4-neon-low",
          medium: "gemini-4-neon-medium",
          high: "gemini-4-neon-high",
          xhigh: "gemini-4-neon-xhigh",
        },
        effortLevels: [
          { value: "low", label: "Low · 极速" },
          { value: "medium", label: "Med · 均衡" },
          { value: "high", label: "High · 深度" },
          { value: "xhigh", label: "XHigh · 极限" },
        ],
      },
      {
        id: "claude-sonnet-4-5",
        label: "Claude Sonnet 4.5",
        vendor: "anthropic",
        defaultEffort: "medium",
        effortLevels: [
          { value: "low", label: "Low · 极速" },
          { value: "medium", label: "Med · 均衡" },
          { value: "high", label: "High · 深度" },
        ],
      },
    ],
  },
];

describe("ModelPicker activeDisplay fidelity (A0-02)", () => {
  it("shows exact matched model label when model exists in catalog", () => {
    render(
      <ModelPicker
        groups={GROUPS}
        provider="cli_agy"
        model="gemini-helium-high"
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(screen.getByText("Gemini Helium (High)")).toBeTruthy();
  });

  it("shows configured model id with unmatched notice instead of silently falling back to first model", () => {
    render(
      <ModelPicker
        groups={GROUPS}
        provider="cli_agy"
        model="gemini-custom-unlisted"
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(screen.getByText("gemini-custom-unlisted（目录未匹配）")).toBeTruthy();
    expect(screen.queryByText("Gemini 4 Neon (High)")).toBeNull();
  });

  it("handles empty catalog without fabricating a model label", () => {
    render(
      <ModelPicker
        groups={[]}
        provider="cli_agy"
        model="gemini-helium-high"
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(screen.getByText("gemini-helium-high（目录未匹配）")).toBeTruthy();
  });

  it("falls back to first catalog model only when no model id is configured", () => {
    render(
      <ModelPicker
        groups={GROUPS}
        provider="cli_agy"
        model=""
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(screen.getByText("Gemini 4 Neon (High)")).toBeTruthy();
  });
});

describe("ModelPicker vendor icons, vendor grouping & effort family collapse", () => {
  it("renders matching vendor SVG icon on trigger for OpenAI, Google, and Anthropic", () => {
    const { container, rerender } = render(
      <ModelPicker
        groups={RICH_GROUPS}
        provider="cli_codex"
        model="gpt-6.3-astra"
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(container.querySelector("button.popover-trigger [data-vendor='openai']")).toBeTruthy();

    rerender(
      <ModelPicker
        groups={RICH_GROUPS}
        provider="cli_agy"
        model="gemini-4-neon-high"
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(container.querySelector("button.popover-trigger [data-vendor='google']")).toBeTruthy();

    rerender(
      <ModelPicker
        groups={RICH_GROUPS}
        provider="cli_agy"
        model="claude-sonnet-4-5"
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(container.querySelector("button.popover-trigger [data-vendor='anthropic']")).toBeTruthy();

    expect(inferModelVendor("deepseek-r1", "ccswitch:1")).toBe("deepseek");
    expect(inferModelVendor("qwen3-coder-plus", "custom:1")).toBe("qwen");
  });

  it("groups menu by vendor and filters models when clicking vendor tabs", () => {
    const { container } = render(
      <ModelPicker
        groups={RICH_GROUPS}
        provider="cli_codex"
        model="gpt-6.3-astra"
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    fireEvent.click(container.querySelector("button.popover-trigger")!);
    expect(container.querySelector("[data-vendor-section='openai']")).toBeTruthy();
    expect(container.querySelector("[data-vendor-section='google']")).toBeTruthy();
    expect(container.querySelector("[data-vendor-section='anthropic']")).toBeTruthy();

    // Filter to Anthropic only
    fireEvent.click(container.querySelector("[data-vendor-tab='anthropic']")!);
    expect(container.querySelector("[data-vendor-section='anthropic']")).toBeTruthy();
    expect(container.querySelector("[data-vendor-section='openai']")).toBeNull();
    expect(container.querySelector("[data-vendor-section='google']")).toBeNull();

    // Back to all
    fireEvent.click(screen.getByRole("tab", { name: /全部/ }));
    expect(container.querySelector("[data-vendor-section='openai']")).toBeTruthy();
    expect(container.querySelector("[data-vendor-section='google']")).toBeTruthy();
  });

  it("collapses multi-tier cli_agy family into one entry and picks variant matching current effort", () => {
    const onSelect = vi.fn();
    const { container } = render(
      <ModelPicker
        groups={RICH_GROUPS}
        provider="cli_codex"
        model="gpt-6.3-astra"
        effort="xhigh"
        onSelect={onSelect}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    fireEvent.click(container.querySelector("button.popover-trigger")!);

    // Only one collapsed row for Gemini 4 Neon with 4-tier badge
    const googleSection = container.querySelector("[data-vendor-section='google']")!;
    expect(googleSection.querySelectorAll(".model-picker-item").length).toBe(1);
    expect(googleSection.textContent).toContain("Gemini 4 Neon");
    expect(googleSection.textContent).toContain("4 档思考");

    // Clicking the collapsed family picks the xhigh variant to match current effort
    fireEvent.click(googleSection.querySelector(".model-picker-item")!);
    expect(onSelect).toHaveBeenCalledWith("cli_agy", "gemini-4-neon-xhigh");
  });

  it("resolves dynamic per-model effort specs and effortModelMap linkage", () => {
    // 7-tier Codex model
    const astra = resolveModelEffortSpec(RICH_GROUPS, "cli_codex", "gpt-6.3-astra");
    expect(astra.supportsEffort).toBe(true);
    expect(astra.options.map((o) => o.value)).toEqual([
      "none",
      "minimal",
      "low",
      "medium",
      "high",
      "xhigh",
      "max",
    ]);
    expect(astra.defaultEffort).toBe("high");

    // 3-tier Anthropic model
    const claude = resolveModelEffortSpec(RICH_GROUPS, "cli_agy", "claude-sonnet-4-5");
    expect(claude.supportsEffort).toBe(true);
    expect(claude.options.map((o) => o.value)).toEqual(["low", "medium", "high"]);
    expect(claude.defaultEffort).toBe("medium");

    // Model without effort support
    const gpt4o = resolveModelEffortSpec(RICH_GROUPS, "cli_codex", "gpt-4o");
    expect(gpt4o.supportsEffort).toBe(false);
    expect(gpt4o.options).toEqual([]);

    // Explicit effortModelMap & fixedEffort linkage
    const neon = resolveModelEffortSpec(RICH_GROUPS, "cli_agy", "gemini-4-neon-high");
    expect(neon.supportsEffort).toBe(true);
    expect(neon.fixedEffort).toBe("high");
    expect(neon.effortModelMap?.xhigh).toBe("gemini-4-neon-xhigh");

    // Legacy fallback without effortLevels (infers sibling family & hides gpt-4o)
    const legacyGroups: ModelCatalogGroup[] = [
      {
        provider: "cli_agy",
        name: "Antigravity CLI",
        badge: "CLI",
        ready: true,
        supportsEffort: true,
        models: [
          { id: "gemini-carbon-low", label: "Gemini Carbon (Low)" },
          { id: "gemini-carbon-high", label: "Gemini Carbon (High)" },
        ],
      },
      {
        provider: "openai_compat",
        name: "OpenAI API",
        badge: "API",
        ready: true,
        supportsEffort: true,
        models: [{ id: "gpt-4o-mini", label: "GPT-4o mini" }],
      },
    ];
    const legacyCarbon = resolveModelEffortSpec(legacyGroups, "cli_agy", "gemini-carbon-low");
    expect(legacyCarbon.supportsEffort).toBe(true);
    expect(legacyCarbon.options.map((o) => o.value)).toEqual(["low", "high"]);
    expect(legacyCarbon.effortModelMap?.high).toBe("gemini-carbon-high");
    expect(resolveModelEffortSpec(legacyGroups, "openai_compat", "gpt-4o-mini").supportsEffort).toBe(false);
  });
});
