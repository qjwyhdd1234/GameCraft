import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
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

const multiVendorGroups: ModelCatalogGroup[] = [
  {
    provider: "cli_codex",
    name: "Codex CLI (本地代理)",
    badge: "CLI",
    ready: true,
    supportsEffort: true,
    models: [
      {
        id: "gpt-6.3-astra",
        label: "GPT-6.3 Astra",
        supportsEffort: true,
        effortLevels: [
          { value: "low", label: "低" },
          { value: "medium", label: "中" },
          { value: "high", label: "高" },
          { value: "xhigh", label: "极高" },
        ],
      },
    ],
  },
  {
    provider: "cli_agy",
    name: "Antigravity CLI (多模型网关)",
    badge: "AGY",
    ready: true,
    supportsEffort: true,
    models: [
      { id: "gemini-neon-low", label: "Gemini Neon (Low)", supportsEffort: true },
      { id: "gemini-neon-medium", label: "Gemini Neon (Medium)", supportsEffort: true },
      { id: "gemini-neon-high", label: "Gemini Neon (High)", supportsEffort: true },
      { id: "gemini-neon-xhigh", label: "Gemini Neon (XHigh)", supportsEffort: true },
      { id: "claude-opus-4-6", label: "Claude Opus 4.6", supportsEffort: true },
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
    expect(trigger.querySelector("[data-vendor='openai']")).toBeTruthy();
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
    expect(screen.getByText("当前模型不支持调节思考强度")).toBeTruthy();
  });

  it("renders matching vendor icon on trigger across OpenAI, Google, and Anthropic", () => {
    const { rerender } = render(
      <CodexModelReasoningPicker
        groups={multiVendorGroups}
        provider="cli_codex"
        model="gpt-6.3-astra"
        effort="high"
        effortOptions={options}
        onChangeEffort={vi.fn()}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    const trigger = screen.getByRole("button", { name: "模型与思考程度" });
    expect(trigger.querySelector("[data-vendor='openai']")).toBeTruthy();

    rerender(
      <CodexModelReasoningPicker
        groups={multiVendorGroups}
        provider="cli_agy"
        model="gemini-neon-high"
        effort="high"
        effortOptions={options}
        onChangeEffort={vi.fn()}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(trigger.querySelector("[data-vendor='google']")).toBeTruthy();
    expect(trigger.textContent).toContain("Gemini Neon");
    expect(trigger.textContent).not.toContain("(High)");

    rerender(
      <CodexModelReasoningPicker
        groups={multiVendorGroups}
        provider="cli_agy"
        model="claude-opus-4-6"
        effort="high"
        effortOptions={options}
        onChangeEffort={vi.fn()}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(trigger.querySelector("[data-vendor='anthropic']")).toBeTruthy();
  });

  it("aligns discrete slider fill, active dot, and thumb coordinates and marks infinity active at max", () => {
    const { rerender } = render(
      <CodexModelReasoningPicker
        groups={groups}
        provider="cli_codex"
        model="gpt-6.3-astra"
        effort="medium"
        effortOptions={options}
        onChangeEffort={vi.fn()}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "模型与思考程度" }));
    const dialog = screen.getByRole("dialog", { name: "模型与思考程度" });
    const fill = dialog.querySelector(".gc-codex-picker-track-fill") as HTMLElement;
    const thumb = dialog.querySelector(".gc-codex-picker-thumb") as HTMLElement;
    const dots = Array.from(dialog.querySelectorAll(".gc-codex-picker-track i")) as HTMLElement[];
    const infinityBtn = screen.getByRole("button", { name: "最高思考档位" });

    expect(dots).toHaveLength(4);
    expect(fill.style.width).toBe(thumb.style.left);
    expect(dots[1].style.left).toBe(thumb.style.left);
    expect(dots[0].classList.contains("filled")).toBe(true);
    expect(dots[1].classList.contains("filled")).toBe(true);
    expect(dots[2].classList.contains("filled")).toBe(false);
    expect(infinityBtn.classList.contains("active")).toBe(false);
    expect(infinityBtn.getAttribute("aria-pressed")).toBe("false");

    rerender(
      <CodexModelReasoningPicker
        groups={groups}
        provider="cli_codex"
        model="gpt-6.3-astra"
        effort="xhigh"
        effortOptions={options}
        onChangeEffort={vi.fn()}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );
    expect(fill.style.width).toBe(thumb.style.left);
    expect(dots[3].style.left).toBe(thumb.style.left);
    expect(["calc(100% - 11px)", "calc(11px + (100% - 22px) * 1)"]).toContain(thumb.style.left);
    expect(dots[3].classList.contains("filled")).toBe(true);
    expect(infinityBtn.classList.contains("active")).toBe(true);
    expect(infinityBtn.getAttribute("aria-pressed")).toBe("true");
  });

  it("groups models by vendor, supports vendor filter tabs, and folds cli_agy same-family variants", () => {
    const onSelectModel = vi.fn();
    render(
      <CodexModelReasoningPicker
        groups={multiVendorGroups}
        provider="cli_agy"
        model="gemini-neon-medium"
        effort="xhigh"
        effortOptions={options}
        onChangeEffort={vi.fn()}
        onSelectModel={onSelectModel}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "模型与思考程度" }));
    fireEvent.click(screen.getByRole("button", { name: /Gemini Neon/ }));

    // Vendor sections follow VENDOR_ORDER: OpenAI -> Google -> Anthropic
    const dialog = screen.getByRole("dialog", { name: "模型与思考程度" });
    const sectionHeads = Array.from(dialog.querySelectorAll(".gc-codex-picker-section-head")).map(
      (el) => el.textContent?.replace(/\d+$/, "").trim()
    );
    expect(sectionHeads).toEqual(["OpenAI", "Google", "Anthropic"]);

    // Vendor tabs appear with folded counts (1 OpenAI + 1 folded Google family + 1 Anthropic = 3)
    const tablist = screen.getByRole("tablist", { name: "按厂家筛选" });
    expect(within(tablist).getByRole("tab", { name: /全部/ }).textContent).toContain("3");
    expect(within(tablist).getByRole("tab", { name: /Google/ }).textContent).toContain("1");

    // cli_agy family variants are folded into a single row and marked checked if any sibling is active
    const radios = screen.getAllByRole("menuitemradio");
    expect(radios).toHaveLength(3);
    const geminiRow = screen.getByRole("menuitemradio", { name: "Gemini Neon" });
    expect(geminiRow.getAttribute("aria-checked")).toBe("true");
    expect(geminiRow.textContent).toContain("4 档思考");
    expect(geminiRow.textContent).toContain("Antigravity CLI");
    expect(geminiRow.textContent).not.toContain("(多模型网关)");

    // Filter to Google hides redundant section header and narrows list
    fireEvent.click(within(tablist).getByRole("tab", { name: /Google/ }));
    expect(dialog.querySelectorAll(".gc-codex-picker-section-head")).toHaveLength(0);
    expect(screen.getAllByRole("menuitemradio")).toHaveLength(1);

    // Selecting folded family picks the variant matching current effort ("xhigh")
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Gemini Neon" }));
    expect(onSelectModel).toHaveBeenCalledWith("cli_agy", "gemini-neon-xhigh");
    expect(screen.queryByRole("dialog", { name: "模型与思考程度" })).toBeNull();
  });

  it("closes globally on Escape key from anywhere in the document", () => {
    render(
      <CodexModelReasoningPicker
        groups={multiVendorGroups}
        provider="cli_codex"
        model="gpt-6.3-astra"
        effort="high"
        effortOptions={options}
        onChangeEffort={vi.fn()}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    const trigger = screen.getByRole("button", { name: "模型与思考程度" });
    fireEvent.click(trigger);
    expect(screen.getByRole("dialog", { name: "模型与思考程度" })).toBeTruthy();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "模型与思考程度" })).toBeNull();

    // Also closes from inside models subpanel search input
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole("button", { name: /GPT-6\.3 Astra/ }));
    const search = screen.getByPlaceholderText(/搜索 OpenAI/);
    fireEvent.keyDown(search, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "模型与思考程度" })).toBeNull();
  });

  it("maps effort levels to calm/warm/intense/ultra intensity with particles, aurora, ratio var, and ultra hints", () => {
    const fullOptions = [
      { value: "low" as const, label: "低", sub: "快速" },
      { value: "medium" as const, label: "中", sub: "均衡" },
      { value: "high" as const, label: "高", sub: "深度" },
      { value: "xhigh" as const, label: "极高", sub: "严密" },
      { value: "max" as const, label: "最高", sub: "满配" },
      { value: "ultra" as const, label: "极致", sub: "多步" },
      { value: "persistent" as const, label: "持久", sub: "长链路" },
    ];

    const onChangeEffort = vi.fn();
    const { rerender } = render(
      <CodexModelReasoningPicker
        groups={groups}
        provider="cli_codex"
        model="gpt-6.3-astra"
        effort="low"
        effortOptions={fullOptions}
        onChangeEffort={onChangeEffort}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    const trigger = screen.getByRole("button", { name: "模型与思考程度" });
    expect(trigger.getAttribute("data-effort")).toBe("low");
    expect(trigger.getAttribute("data-intensity")).toBe("calm");

    fireEvent.click(trigger);
    const dialog = screen.getByRole("dialog", { name: "模型与思考程度" });
    expect(dialog.getAttribute("data-intensity")).toBe("calm");
    expect(dialog.style.getPropertyValue("--gc-ratio")).toBe("0");

    const particles = dialog.querySelector(".gc-codex-picker-particles");
    const aurora = dialog.querySelector(".gc-codex-picker-aurora");
    expect(particles).toBeTruthy();
    expect(particles?.getAttribute("aria-hidden")).toBe("true");
    expect(aurora?.getAttribute("aria-hidden")).toBe("true");
    expect(particles!.querySelectorAll(".gc-codex-star").length).toBeGreaterThanOrEqual(14);
    expect(dialog.querySelector(".gc-codex-picker-ultra-hint")).toBeNull();

    const cases: Array<{ effort: (typeof fullOptions)[number]["value"]; intensity: string; hint?: string }> = [
      { effort: "medium", intensity: "warm" },
      { effort: "high", intensity: "warm" },
      { effort: "xhigh", intensity: "intense" },
      { effort: "max", intensity: "intense" },
      { effort: "ultra", intensity: "ultra", hint: "多步深度推演" },
      { effort: "persistent", intensity: "ultra", hint: "持久自主推进" },
    ];

    for (const c of cases) {
      rerender(
        <CodexModelReasoningPicker
          groups={groups}
          provider="cli_codex"
          model="gpt-6.3-astra"
          effort={c.effort}
          effortOptions={fullOptions}
          onChangeEffort={onChangeEffort}
          onSelectModel={vi.fn()}
          onRefresh={vi.fn()}
          onManageProviders={vi.fn()}
        />
      );
      expect(trigger.getAttribute("data-effort")).toBe(c.effort);
      expect(trigger.getAttribute("data-intensity")).toBe(c.intensity);
      expect(dialog.getAttribute("data-effort")).toBe(c.effort);
      expect(dialog.getAttribute("data-intensity")).toBe(c.intensity);

      const hintEl = dialog.querySelector(".gc-codex-picker-ultra-hint");
      if (c.hint) {
        expect(hintEl?.textContent).toContain(c.hint);
      } else {
        expect(hintEl).toBeNull();
      }
    }

    // Trigger echoes persistent state with infinity icon
    expect(trigger.textContent).toContain("持久");
    expect(trigger.querySelector(".gc-codex-trigger-infinity")).toBeTruthy();

    // Switching to models subpanel hides FX layer cleanly
    fireEvent.click(screen.getByRole("button", { name: /GPT-6\.3 Astra/ }));
    expect(dialog.querySelector(".gc-codex-picker-particles")).toBeNull();
    expect(dialog.querySelector(".gc-codex-picker-aurora")).toBeNull();
  });

  it("sets data-intensity=none and omits particles/aurora for non-effort models", () => {
    render(
      <CodexModelReasoningPicker
        groups={[{ ...groups[0], models: [{ id: "plain", label: "Plain", supportsEffort: false }] }]}
        provider="cli_codex"
        model="plain"
        effort="ultra"
        effortOptions={[]}
        onChangeEffort={vi.fn()}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    const trigger = screen.getByRole("button", { name: "模型与思考程度" });
    expect(trigger.getAttribute("data-intensity")).toBe("none");

    fireEvent.click(trigger);
    const dialog = screen.getByRole("dialog", { name: "模型与思考程度" });
    expect(dialog.getAttribute("data-intensity")).toBe("none");
    expect(dialog.querySelector(".gc-codex-picker-particles")).toBeNull();
    expect(dialog.querySelector(".gc-codex-picker-aurora")).toBeNull();
    expect(dialog.querySelector(".gc-codex-picker-ultra-hint")).toBeNull();
  });

  it("toggles persistent infinity mode back to last standard effort when clicked again", () => {
    const fullOptions = [
      { value: "low" as const, label: "低", sub: "快速" },
      { value: "medium" as const, label: "中", sub: "均衡" },
      { value: "high" as const, label: "高", sub: "深度" },
      { value: "persistent" as const, label: "持久", sub: "长链路" },
    ];
    const onChangeEffort = vi.fn();

    render(
      <CodexModelReasoningPicker
        groups={groups}
        provider="cli_codex"
        model="gpt-6.3-astra"
        effort="medium"
        effortOptions={fullOptions}
        onChangeEffort={onChangeEffort}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "模型与思考程度" }));
    const infinityBtn = screen.getByRole("button", { name: "最高思考档位" });

    fireEvent.click(infinityBtn);
    expect(onChangeEffort).toHaveBeenLastCalledWith("persistent");
    expect(infinityBtn.classList.contains("active")).toBe(true);

    // Clicking active persistent infinity toggles back to remembered "medium"
    fireEvent.click(infinityBtn);
    expect(onChangeEffort).toHaveBeenLastCalledWith("medium");
    expect(infinityBtn.classList.contains("active")).toBe(false);
  });
});
