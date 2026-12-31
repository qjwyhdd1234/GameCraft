import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EngineChoiceDialog } from "../EngineChoiceDialog";

function mount(props: Partial<React.ComponentProps<typeof EngineChoiceDialog>> = {}) {
  const onConfirm = vi.fn(), onClose = vi.fn();
  render(<EngineChoiceDialog project={{ name: "老工程", kind: "roblox" }} onConfirm={onConfirm}
    carryPrompt={false} onClose={onClose} error="" busy={false} {...props} />);
  return { onConfirm, onClose };
}

describe("Choose engine before opening a new chat", () => {
  afterEach(cleanup);

  it("requires explicit confirmation and cancellation is side effect free", () => {
    const { onConfirm, onClose } = mount();
    expect((screen.getByText("创建并开始对话") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByText("Web 网页游戏"));
    fireEvent.click(screen.getByText("取消"));
    expect(onConfirm).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("reuses an existing project with its original binding", () => {
    const { onConfirm } = mount();
    fireEvent.click(screen.getByText("老工程"));
    fireEvent.click(screen.getByText("新建对话"));
    expect(onConfirm).toHaveBeenCalledWith({ kind: "roblox", reuse: true, name: "" });
  });

  it.each([
    ["roblox", "Roblox Studio", null],
    ["web", "Web 网页游戏", null],
    ["mini_wx", "Web 网页游戏", "微信小游戏"],
    ["mini_tt", "Web 网页游戏", "抖音小游戏"],
    ["godot", "Godot 4", null],
  ] as const)(
    "creates an independent %s workspace only after confirmation",
    (kind, engineLabel, targetLabel) => {
      const { onConfirm } = mount();
      fireEvent.click(screen.getByText(engineLabel));
      if (targetLabel) {
        fireEvent.click(screen.getByText(targetLabel));
      }
      fireEvent.change(screen.getByLabelText("工程名称"), { target: { value: "  漫游 " } });
      expect(onConfirm).not.toHaveBeenCalled();
      fireEvent.click(screen.getByText("创建并开始对话"));
      expect(onConfirm).toHaveBeenCalledWith({ kind, name: "漫游", reuse: false });
    }
  );

  it("does not transfer directly into an existing project or allow double submission", () => {
    const { onConfirm } = mount({ carryPrompt: true, busy: true });
    expect(screen.queryByText("老工程")).toBeNull();
    fireEvent.click(screen.getByText("Web 网页游戏"));
    fireEvent.click(screen.getByText("正在创建…"));
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("shows 3 core engines, expands Web publish targets smoothly on Web click, and updates brand accent", () => {
    const { onClose } = mount({ closing: false });
    const dialog = document.querySelector("dialog.gc-engine-dialog") as HTMLDialogElement;
    expect(dialog).toBeTruthy();

    // Target drawer starts collapsed when no Web engine is selected
    const drawer = dialog.querySelector(".gc-web-targets-wrap") as HTMLElement;
    expect(drawer.classList.contains("is-open")).toBe(false);
    expect(drawer.getAttribute("aria-hidden")).toBe("true");

    // Clicking Web expands target drawer (Browser H5 / WeChat / Douyin)
    fireEvent.click(screen.getByText("Web 网页游戏"));
    expect(drawer.classList.contains("is-open")).toBe(true);
    expect(drawer.getAttribute("aria-hidden")).toBe("false");
    expect(dialog.style.getPropertyValue("--engine-accent")).toBe("#f16529");

    // Switching target to WeChat updates accent dynamically to WeChat green
    fireEvent.click(screen.getByText("微信小游戏"));
    expect(dialog.style.getPropertyValue("--engine-accent")).toBe("#07c160");

    // Switching to Godot collapses the Web target drawer and updates accent to Godot blue
    fireEvent.click(screen.getByText("Godot 4"));
    expect(drawer.classList.contains("is-open")).toBe(false);
    expect(dialog.style.getPropertyValue("--engine-accent")).toBe("#478cbf");

    // Clicking backdrop closes cleanly
    fireEvent.mouseDown(dialog);
    expect(onClose).toHaveBeenCalledOnce();
  });
});
