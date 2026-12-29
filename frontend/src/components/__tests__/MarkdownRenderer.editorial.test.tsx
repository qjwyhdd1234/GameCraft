import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MarkdownRenderer } from "../MarkdownRenderer";

afterEach(() => {
  cleanup();
});

describe("MarkdownRenderer (editorial typography)", () => {
  it("renders editorial root classes and clear heading hierarchy", () => {
    const md = [
      "# 游戏架构总览",
      "## 核心循环",
      "### 玩家控制",
      "#### 细节说明",
      "",
      "正文段落支持 **加粗**、*斜体* 与 ~~删除线~~。",
    ].join("\n");

    const { container } = render(<MarkdownRenderer text={md} />);
    const root = container.firstElementChild as HTMLElement;
    expect(root.classList.contains("md-body")).toBe(true);
    expect(root.classList.contains("md-editorial")).toBe(true);
    expect(root.classList.contains("is-compact")).toBe(false);

    expect(container.querySelector("h1")?.textContent).toBe("游戏架构总览");
    expect(container.querySelector("h2")?.textContent).toBe("核心循环");
    expect(container.querySelector("h3")?.textContent).toBe("玩家控制");
    expect(container.querySelector("h4")?.textContent).toBe("细节说明");
    expect(container.querySelector("strong")?.textContent).toBe("加粗");
    expect(container.querySelector("em")?.textContent).toBe("斜体");
    expect(container.querySelector("del.md-del")?.textContent).toBe("删除线");
  });

  it("renders neutral inline code and clickable file chips for game/code extensions", () => {
    const onClickFileLink = vi.fn();
    const md = [
      "调用 `move_and_slide()` 时，请检查：",
      "- `scripts/player.gd`",
      "- `res://scenes/main.tscn#L12-L20`",
      "- `project.godot`",
      "- `src/systems/hud.ts`",
      "- `assets/sfx/jump.wav`",
      "- `tools/build.mjs`",
    ].join("\n");

    const { container } = render(
      <MarkdownRenderer text={md} onClickFileLink={onClickFileLink} />
    );

    const inlineCode = container.querySelector("code.md-inline-code");
    expect(inlineCode?.textContent).toBe("move_and_slide()");

    const chips = Array.from(container.querySelectorAll("button.md-file-chip"));
    expect(chips.map((c) => c.textContent)).toEqual([
      "player.gd",
      "main.tscn",
      "project.godot",
      "hud.ts",
      "jump.wav",
      "build.mjs",
    ]);

    expect(chips[1].getAttribute("title")).toContain("res://scenes/main.tscn#L12-L20");

    fireEvent.click(chips[0]);
    fireEvent.click(chips[1]);
    fireEvent.click(chips[3]);
    expect(onClickFileLink).toHaveBeenNthCalledWith(1, "scripts/player.gd");
    expect(onClickFileLink).toHaveBeenNthCalledWith(2, "res://scenes/main.tscn#L12-L20");
    expect(onClickFileLink).toHaveBeenNthCalledWith(3, "src/systems/hud.ts");
  });

  it("highlights diff code blocks with add/del/hunk/meta lines and summary stats", () => {
    const md = [
      "```diff",
      "--- a/scripts/player.gd",
      "+++ b/scripts/player.gd",
      "@@ -10,3 +10,4 @@",
      " var speed := 180",
      "-var jump_force := -320",
      "+var jump_force := -380",
      "+var coyote_time := 0.12",
      "```",
    ].join("\n");

    const { container } = render(<MarkdownRenderer text={md} />);
    const card = container.querySelector(".code-card");
    expect(card?.classList.contains("is-diff")).toBe(true);
    expect(card?.getAttribute("data-lang")).toBe("diff");
    expect(card?.querySelector(".code-card-lang")?.textContent).toBe("diff");
    expect(card?.querySelector(".code-diff-stat-add")?.textContent).toBe("+2");
    expect(card?.querySelector(".code-diff-stat-del")?.textContent).toBe("-1");

    expect(container.querySelectorAll(".code-diff-line.is-meta").length).toBe(2);
    expect(container.querySelectorAll(".code-diff-line.is-hunk").length).toBe(1);
    expect(container.querySelectorAll(".code-diff-line.is-ctx").length).toBe(1);
    expect(container.querySelectorAll(".code-diff-line.is-del").length).toBe(1);
    expect(container.querySelectorAll(".code-diff-line.is-add").length).toBe(2);
  });

  it("highlights gdscript, css, and html syntax tokens cleanly", () => {
    const md = [
      "```gd",
      "extends CharacterBody2D",
      "# 玩家移动",
      "@export var speed: float = 240.0",
      "```",
      "",
      "```css",
      ".hud { color: #ff6600; font-size: 14px; }",
      "```",
      "",
      "```html",
      '<div class="score">100</div>',
      "```",
    ].join("\n");

    const { container } = render(<MarkdownRenderer text={md} />);
    const cards = container.querySelectorAll(".code-card");
    expect(cards.length).toBe(3);
    expect(cards[0].getAttribute("data-lang")).toBe("gdscript");
    expect(cards[0].querySelector(".tok-cmt")?.textContent).toBe("# 玩家移动");
    expect(cards[0].querySelector(".tok-ann")?.textContent).toBe("@export");
    expect(cards[0].querySelector(".tok-kw")?.textContent).toBe("extends");
    expect(cards[0].querySelector(".tok-num")?.textContent).toBe("240.0");

    expect(cards[1].getAttribute("data-lang")).toBe("css");
    expect(cards[1].querySelector(".tok-key")?.textContent).toBe("color");
    expect(cards[1].querySelector(".tok-num")?.textContent).toBe("#ff6600");

    expect(cards[2].getAttribute("data-lang")).toBe("html");
    expect(cards[2].querySelector(".tok-kw")?.textContent).toBe("<div");
  });

  it("collapses long code blocks, expands on click, and toggles line numbers", () => {
    const lines = Array.from({ length: 24 }, (_, i) => `const line_${i + 1} = ${i + 1};`);
    const md = ["```ts", ...lines, "```"].join("\n");

    const { container } = render(<MarkdownRenderer text={md} />);
    const card = container.querySelector(".code-card") as HTMLElement;
    expect(card.classList.contains("is-collapsed")).toBe(true);
    expect(card.querySelector(".code-card-lines")?.textContent).toBe("24 行");

    const expandVeil = card.querySelector(".code-expand-veil") as HTMLButtonElement;
    expect(expandVeil.textContent).toContain("展开剩余 6 行");
    expect(card.textContent).not.toContain("line_24");

    fireEvent.click(expandVeil);
    expect(card.classList.contains("is-collapsed")).toBe(false);
    expect(card.textContent).toContain("line_24");

    const lnBtn = screen.getByRole("button", { name: "显示行号" });
    fireEvent.click(lnBtn);
    const gutter = card.querySelector(".code-ln-gutter");
    expect(gutter?.querySelectorAll("span").length).toBe(24);
    expect(screen.getByRole("button", { name: "隐藏行号" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("renders scrollable GFM tables with alignments and escaped pipes", () => {
    const md = [
      "| 模块 | 状态 | 耗时 |",
      "| :--- | :---: | ---: |",
      "| `player.gd` | 完成 | 12ms |",
      "| `a \\| b` | 进行中 | 8ms |",
    ].join("\n");

    const { container } = render(<MarkdownRenderer text={md} />);
    const wrap = container.querySelector(".md-table-wrap");
    expect(wrap).not.toBeNull();

    const headers = Array.from(container.querySelectorAll("th"));
    expect(headers.map((th) => th.style.textAlign)).toEqual(["left", "center", "right"]);

    const rows = Array.from(container.querySelectorAll("tbody tr"));
    expect(rows.length).toBe(2);
    expect(rows[1].querySelector("td code")?.textContent).toBe("a | b");
  });

  it("renders task lists with rounded checkbox states", () => {
    const md = [
      "- [x] 完成主场景搭设",
      "- [ ] 接入跳跃音效",
      "- [X] 校验首包体积",
    ].join("\n");

    const { container } = render(<MarkdownRenderer text={md} />);
    expect(container.querySelector("ul.md-task-list")).not.toBeNull();
    const boxes = Array.from(container.querySelectorAll('[role="checkbox"]'));
    expect(boxes.length).toBe(3);
    expect(boxes.map((b) => b.getAttribute("aria-checked"))).toEqual(["true", "false", "true"]);
    expect(boxes[0].classList.contains("done")).toBe(true);
    expect(boxes[1].classList.contains("done")).toBe(false);
    expect(container.querySelectorAll(".md-task-done-text").length).toBe(2);
  });

  it("supports compact mode with .is-compact class and tighter collapse threshold", () => {
    const lines = Array.from({ length: 15 }, (_, i) => `print(${i + 1})`);
    const md = ["步骤更新", "", "```py", ...lines, "```"].join("\n");

    const { container, rerender } = render(<MarkdownRenderer text={md} />);
    expect(container.firstElementChild?.classList.contains("is-compact")).toBe(false);
    expect(container.querySelector(".code-card")?.classList.contains("is-collapsed")).toBe(false);

    rerender(<MarkdownRenderer text={md} compact />);
    expect(container.firstElementChild?.classList.contains("is-compact")).toBe(true);
    expect(container.querySelector(".code-card")?.classList.contains("is-collapsed")).toBe(true);
    expect(container.querySelector(".code-expand-veil")?.textContent).toContain("展开剩余 3 行");
  });

  it("renders all five callout kinds and standard blockquotes", () => {
    const md = [
      "> [!NOTE]",
      "> 说明内容",
      "",
      "> [!TIP]",
      "> 提示内容",
      "",
      "> [!IMPORTANT]",
      "> 重点内容",
      "",
      "> [!WARNING]",
      "> 注意内容",
      "",
      "> [!CAUTION]",
      "> 风险内容",
      "",
      "> 普通引用段落",
    ].join("\n");

    const { container } = render(<MarkdownRenderer text={md} />);
    expect(container.querySelector(".md-callout.note .md-callout-head")?.textContent).toContain("说明");
    expect(container.querySelector(".md-callout.tip .md-callout-head")?.textContent).toContain("提示");
    expect(container.querySelector(".md-callout.important .md-callout-head")?.textContent).toContain("重点");
    expect(container.querySelector(".md-callout.warning .md-callout-head")?.textContent).toContain("注意");
    expect(container.querySelector(".md-callout.caution .md-callout-head")?.textContent).toContain("风险");
    expect(container.querySelector(".md-blockquote")?.textContent).toBe("普通引用段落");
  });

  it("prevents XSS from javascript: links and raw HTML tags while preserving https links", () => {
    const md = [
      "危险链接 [点我](javascript:alert(1))",
      "",
      "安全链接 [文档](https://example.com/docs)",
      "",
      "<script>alert('xss')</script>",
    ].join("\n");

    const { container } = render(<MarkdownRenderer text={md} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.textContent).toContain("<script>alert('xss')</script>");

    const anchors = Array.from(container.querySelectorAll("a"));
    expect(anchors.length).toBe(1);
    expect(anchors[0].getAttribute("href")).toBe("https://example.com/docs");
    expect(anchors[0].getAttribute("rel")).toBe("noopener noreferrer");
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
  });
});
