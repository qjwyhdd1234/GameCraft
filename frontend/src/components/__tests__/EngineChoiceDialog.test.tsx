import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EngineChoiceDialog } from "../EngineChoiceDialog";

function mount(props: Partial<React.ComponentProps<typeof EngineChoiceDialog>> = {}) {
  const onConfirm = vi.fn(), onClose = vi.fn();
  render(<EngineChoiceDialog project={{name:"老工程", kind:"roblox"}} onConfirm={onConfirm}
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
    const {onConfirm} = mount();
    fireEvent.click(screen.getByText("老工程"));
    fireEvent.click(screen.getByText("新建对话"));
    expect(onConfirm).toHaveBeenCalledWith({ kind:"roblox", reuse:true, name:"" });
  });
  it.each([["web","Web 网页游戏"],["mini_wx","微信小游戏"],["mini_tt","抖音小游戏"],["roblox","Roblox Studio"]])(
    "creates an independent %s workspace only after confirmation", (kind, label) => {
      const {onConfirm} = mount();
      fireEvent.click(screen.getByText(label));
      fireEvent.change(screen.getByLabelText("工程名称"), {target:{value:"  漫游 "}});
      expect(onConfirm).not.toHaveBeenCalled();
      fireEvent.click(screen.getByText("创建并开始对话"));
      expect(onConfirm).toHaveBeenCalledWith({kind, name:"漫游", reuse:false});
    });
  it("does not transfer directly into an existing project or allow double submission", () => {
    const {onConfirm} = mount({carryPrompt:true, busy:true});
    expect(screen.queryByText("老工程")).toBeNull();
    fireEvent.click(screen.getByText("Web 网页游戏"));
    fireEvent.click(screen.getByText("正在创建…"));
    expect(onConfirm).not.toHaveBeenCalled();
  });
  it("renders authentic platform SVG brand icons, dynamic accent state, backdrop close, and closing class", () => {
    const { onClose } = mount({ closing: false });
    const dialog = document.querySelector("dialog.gc-engine-dialog") as HTMLDialogElement;
    expect(dialog).toBeTruthy();
    expect(dialog.classList.contains("closing")).toBe(false);

    // 1 current project card + 5 engine cards each render an official brand SVG inside .gc-engine-icon-wrap
    const brandTiles = dialog.querySelectorAll(".gc-engine-icon-wrap svg");
    expect(brandTiles.length).toBeGreaterThanOrEqual(6);

    // Selecting Godot updates dynamic accent and has-selection state
    fireEvent.click(screen.getByText("Godot 4"));
    expect(dialog.classList.contains("has-selection")).toBe(true);
    expect(dialog.style.getPropertyValue("--engine-accent")).toBe("#478cbf");

    // Clicking backdrop closes cleanly
    fireEvent.mouseDown(dialog);
    expect(onClose).toHaveBeenCalledOnce();
  });
});
