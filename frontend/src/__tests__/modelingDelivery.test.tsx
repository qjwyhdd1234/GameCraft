import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ChatPane } from "../components/ChatPane";
import type { ChatMessage, TurnDeliverable } from "../types";

function makeAssistantMessage(deliverable: TurnDeliverable, metaExtra: Record<string, any> = {}): ChatMessage {
  return {
    id: `msg_${Math.random().toString(36).slice(2, 8)}`,
    session_id: "sess_deliv",
    role: "assistant",
    content: "已完成树的建模。",
    tool_events: [],
    pick_ids: [],
    created_at: new Date().toISOString(),
    meta: {
      deliverable,
      ...metaExtra,
    },
  };
}

function renderChatWith(
  messages: ChatMessage[],
  handlers: Partial<{
    onInspectDeliverable3D: (d: TurnDeliverable) => void;
    onRefineDeliverable: (d: TurnDeliverable) => void;
    onExportDeliverable: (d: TurnDeliverable) => void;
    onPlaceDeliverableInStudio: (d: TurnDeliverable) => void;
  }> = {}
) {
  return render(
    <ChatPane
      projectId="proj_deliv"
      widthPercent={50}
      activeSession={{
        id: "sess_deliv",
        project_id: "proj_deliv",
        title: "建模测试",
        provider: "cli_agy",
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      }}
      messages={messages}
      modelCatalog={[]}
      provider="cli_agy"
      model="gemini-3.1-flash-lite"
      effort="medium"
      mode="agent"
      speed="auto"
      workflowDomain="scene_prop_foliage"
      attachedPicks={[]}
      mentionedFiles={[]}
      sending={false}
      liveStatus=""
      liveText=""
      liveTools={[]}
      onSelectModel={() => {}}
      onRefreshCatalog={() => {}}
      onManageProviders={() => {}}
      onChangeEffort={() => {}}
      onChangeMode={() => {}}
      onChangeSpeed={() => {}}
      onChangeWorkflowDomain={() => {}}
      onRemovePick={() => {}}
      onAddMentionFile={() => {}}
      onRemoveMentionFile={() => {}}
      onUploadImage={() => {}}
      onOpenSnapshot={() => {}}
      onQuickAction={() => {}}
      onSend={() => {}}
      onStop={() => {}}
      onToast={() => {}}
      {...handlers}
    />
  );
}

describe("Modeling Deliverable Card & Honest Critic Display (R2.10 Track C)", () => {
  afterEach(() => {
    cleanup();
  });

  it("renders ready GLB deliverable card with metadata, preview, and action callbacks", () => {
    const deliverable: TurnDeliverable = {
      type: "model_3d",
      name: "SM_StylizedOakTree_01",
      status: "ready",
      primaryAsset: "assets/models/stylized_oak_tree/SM_StylizedOakTree_01.glb",
      previewType: "interactive_3d",
      previewImageUrl: "/api/workspace/raw?path=assets/models/stylized_oak_tree/review_sheet.png",
      targetPanel: "modeling_editor",
      placedInStudio: false,
      meshCount: 2,
      triCount: 14946,
    };
    const onInspect = vi.fn();
    const onRefine = vi.fn();
    const onExport = vi.fn();
    const onPlace = vi.fn();

    renderChatWith([makeAssistantMessage(deliverable)], {
      onInspectDeliverable3D: onInspect,
      onRefineDeliverable: onRefine,
      onExportDeliverable: onExport,
      onPlaceDeliverableInStudio: onPlace,
    });

    const card = screen.getByTestId("deliverable-card");
    expect(card.textContent).toContain("SM_StylizedOakTree_01");
    expect(card.textContent).toContain("3D 交互预览");
    expect(card.textContent).toContain("未投放 Studio");
    expect(card.textContent).toContain("2 网格");
    expect(card.textContent).toContain("14,946 面");
    expect(screen.getByAltText("SM_StylizedOakTree_01 预览").getAttribute("src")).toContain("review_sheet.png");

    fireEvent.click(screen.getByRole("button", { name: "3D 旋转查看" }));
    fireEvent.click(screen.getByRole("button", { name: "改款 / 精修" }));
    fireEvent.click(screen.getByRole("button", { name: "导出" }));
    fireEvent.click(screen.getByRole("button", { name: "主动投放 Studio" }));

    expect(onInspect).toHaveBeenCalledWith(deliverable);
    expect(onRefine).toHaveBeenCalledWith(deliverable);
    expect(onExport).toHaveBeenCalledWith(deliverable);
    expect(onPlace).toHaveBeenCalledWith(deliverable);
  });

  it("displays explicit error + fallback image for invalid/broken model (never claims ready)", () => {
    const broken: TurnDeliverable = {
      type: "model_3d",
      name: "BrokenTree",
      status: "invalid_model",
      primaryAsset: "assets/models/broken/BrokenTree.glb",
      previewImageUrl: "/api/workspace/raw?path=assets/models/broken/review_sheet.png",
      placedInStudio: false,
      error: "invalid_glb_magic",
    };

    renderChatWith([makeAssistantMessage(broken)]);

    const card = screen.getByTestId("deliverable-card");
    expect(card.className).toContain("is-invalid");
    expect(screen.getByRole("alert").textContent).toContain("invalid_glb_magic");
    expect(screen.getByAltText("BrokenTree 预览").getAttribute("src")).toContain("review_sheet.png");
    expect(screen.queryByRole("button", { name: "3D 旋转查看" })).toBeNull();
    expect(screen.queryByRole("button", { name: "主动投放 Studio" })).toBeNull();
  });

  it("shows editable parametric draft badge and hides place button when already placed", () => {
    const draftDeliverable: TurnDeliverable = {
      type: "model_3d",
      name: "ParametricPine",
      status: "ready",
      draftId: "draft_tree_9",
      draftVersionId: "v2_abc",
      partCount: 31,
      previewType: "interactive_3d",
      placedInStudio: true,
    };

    renderChatWith([makeAssistantMessage(draftDeliverable)]);

    const card = screen.getByTestId("deliverable-card");
    expect(card.textContent).toContain("参数化可编辑草稿");
    expect(card.textContent).toContain("31 部件");
    expect(card.textContent).toContain("已投放 Studio");
    expect(screen.queryByRole("button", { name: "主动投放 Studio" })).toBeNull();
  });

  it("displays '独立评审跳过' instead of '已通过视觉评审' when critic was skipped", () => {
    const deliverable: TurnDeliverable = {
      type: "model_3d",
      name: "QuickOak",
      status: "ready",
      previewType: "interactive_3d",
      placedInStudio: false,
    };

    renderChatWith([
      makeAssistantMessage(deliverable, {
        workflow: {
          critic: { skipped: true, reason: "no_critic_model" },
          criticDisplayStatus: "skipped",
          visualReviewed: false,
        },
      }),
    ]);

    expect(screen.getByTestId("critic-skipped-badge").textContent).toContain("独立评审跳过");
    expect(screen.getByTestId("deliverable-card").textContent).not.toContain("已通过视觉评审");
    expect(screen.getByTestId("deliverable-card").textContent).not.toContain("视觉评审通过");
  });
});
