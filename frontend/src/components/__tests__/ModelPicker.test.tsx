import React from "react";
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { ModelPicker } from "../ModelPicker";
import type { ModelCatalogGroup } from "../../types";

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
