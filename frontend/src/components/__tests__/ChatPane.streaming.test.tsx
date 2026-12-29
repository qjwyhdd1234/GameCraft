import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import {
  createInitialModelTurnLiveState,
  markCancelStopped,
  reduceModelRuntimeEvent,
  requestTurnCancel,
  sanitizeModelStreamDelta,
} from "../../runtimeChat";
import { ChatPane } from "../ChatPane";
import type { ModelRuntimeEvent } from "../../types";

function livePane(extra?: Partial<React.ComponentProps<typeof ChatPane>>) {
  return (
    <ChatPane
      projectId="proj_stream"
      widthPercent={50}
      activeSession={{
        id: "sess_stream",
        project_id: "proj_stream",
        title: "Stream",
        provider: "openai",
        created_at: "2026-12-28T00:00:00Z",
        updated_at: "2026-12-28T00:00:00Z",
      }}
      messages={[]}
      modelCatalog={[]}
      provider="openai"
      model="gpt-5.4"
      effort="medium"
      mode="agent"
      speed="auto"
      attachedPicks={[]}
      mentionedFiles={[]}
      sending={true}
      liveStatus="处理中"
      liveText=""
      liveTools={[]}
      onSelectModel={vi.fn()}
      onRefreshCatalog={vi.fn()}
      onManageProviders={vi.fn()}
      onChangeEffort={vi.fn()}
      onChangeMode={vi.fn()}
      onChangeSpeed={vi.fn()}
      onRemovePick={vi.fn()}
      onAddMentionFile={vi.fn()}
      onRemoveMentionFile={vi.fn()}
      onUploadImage={vi.fn()}
      onOpenSnapshot={vi.fn()}
      onQuickAction={vi.fn()}
      onSend={vi.fn()}
      onStop={vi.fn()}
      onToast={vi.fn()}
      {...(extra || {})}
    />
  );
}

function renderLiveChatPane(extra?: Partial<React.ComponentProps<typeof ChatPane>>) {
  return render(livePane(extra));
}

describe("Inline activity in the conversation", () => {
  afterEach(() => { cleanup(); vi.useRealTimers(); });

  it("presents Web tool activity without exposing implementation ids", () => {
    renderLiveChatPane({ streamRequestId: "r", modelRuntimeState: createInitialModelTurnLiveState(),
      liveTools: [{ id: "x", tool: "web.build", status: "ok", detail: "web_build · web_12345", summary: "web_12345" },
                  { id: "y", tool: "web_observe_frame", status: "running" }] });
    fireEvent.click(screen.getByRole("button", {name: "正在执行"}));
    expect(screen.getByTestId("activity-steps").textContent).toContain("构建游戏");
    expect(screen.getByTestId("activity-steps").textContent).toContain("查看游戏画面");
    expect(document.body.textContent).not.toMatch(/web[._]/);
  });

  it("opens one current-turn disclosure through thinking, concurrent tools and new model text", () => {
    const base=createInitialModelTurnLiveState();
    const view=renderLiveChatPane({streamRequestId:"r1",modelRuntimeState:base});
    const button=screen.getByRole("button",{name:"正在思考"});
    expect(button.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(button);
    const pane=()=>screen.getByTestId("activity-steps");
    expect(pane().textContent).toContain("尚无公开步骤");
    const note = reduceModelRuntimeEvent(base,{type:"assistant_commentary",source:"model",step:1,text:"我会读取两个入口。"});
    const a={id:"x",tool:"project.read",detail:"读取甲",status:"ok" as const,summary:"完成，undoToken=SECRET"};
    const b={id:"y",tool:"project.read",detail:"读取乙",status:"running" as const};
    view.rerender(livePane({streamRequestId:"r1",modelRuntimeState:note,liveTools:[a,b]}));
    expect(screen.getByRole("button",{name:"正在执行"}).getAttribute("aria-expanded")).toBe("true");
    expect(pane().textContent).toContain("我会读取两个入口。");
    expect(pane().textContent).toContain("读取甲");
    expect(pane().textContent).toContain("读取乙");
    expect(pane().textContent).not.toContain("SECRET");
    view.rerender(livePane({streamRequestId:"r1",modelRuntimeState:note,liveTools:[a,{...b,status:"err",summary:"文件不存在"}]}));
    expect(pane().textContent).toContain("文件不存在");
    expect(pane().textContent).toContain("未通过");
    view.rerender(livePane({streamRequestId:"r2",modelRuntimeState:base}));
    expect(screen.queryByTestId("activity-steps")).toBeNull();
  });

  it("shows a usable cache breakdown and labels AGY output without adding reasoning twice", () => {
    const metrics={provider:"cli_agy",totalTokens:20238,reportedTotalTokens:20238,processedTokens:69121,uncachedInputTokens:17744,cacheReadTokens:48883,
      inputTokens:66627,outputTokens:2494,thinkingTokens:2329,cacheReadStatus:"known" as const};
    const view=renderLiveChatPane({sending:false,messages:[{id:"reply",role:"assistant",session_id:"sess_stream",
      content:"读好了。",created_at:"",tool_events:[],pick_ids:[],meta:{metrics}}]});
    const text=view.container.querySelector(".ag-telemetry")?.textContent;
    expect(text).toContain("通道报告 20.2k");
    expect(text).toContain("累计处理 69.1k");
    expect(text).toContain("未缓存输入 17.7k");
    expect(text).toContain("缓存读取 48.9k");
    expect(text).toContain("含推理 2.33k");
  });

  it("distinguishes a measured main request from an unmetered concurrent summary", () => {
    const metrics = { provider:"cli_agy", totalTokens:510, totalTokensBasis:"partial",
      usageByPurpose:{ primary:{requests:1,totalTokens:510}, compaction:{requests:1,totalTokens:null} },
      compaction:{ background:true, mode:"extract", foregroundMs:125 } };
    const view = renderLiveChatPane({sending:false,messages:[{id:"reply",role:"assistant",session_id:"sess_stream",
      content:"完成",created_at:"",tool_events:[],pick_ids:[],meta:{metrics}}]});
    const text = view.container.querySelector(".ag-telemetry")?.textContent;
    expect(text).toContain("主请求 510");
    expect(text).toContain("后台摘要用量未知");
    expect(text).not.toContain("摘要 0");
  });

  it("distinguishes incomplete cache reports from zero hits and missing prices", () => {
    const metrics={provider:"cli_agy",cacheReadStatus:"partial" as const,cacheHitPct:null,
      costStatus:"rate_unknown" as const,costUsd:null};
    const view=renderLiveChatPane({sending:false,messages:[{id:"reply",role:"assistant",session_id:"sess_stream",
      content:"已完成。",created_at:"",tool_events:[],pick_ids:[],meta:{metrics}}]});
    const text=view.container.querySelector(".ag-telemetry")?.textContent;
    expect(text).toContain("缓存数据不全");
    expect(text).toContain("未配置费率");
    expect(text).not.toContain("0%");
    expect(text).not.toContain("$0");
  });

  it("uses one transient line for thinking, real tool execution, and waiting after the last parallel result", () => {
    const s = createInitialModelTurnLiveState();
    const view = renderLiveChatPane({turnPhase:"sending", modelRuntimeState:s});
    const line = () => screen.getByTestId("turn-activity");
    expect(line().textContent).toBe("正在思考");
    expect(line().closest(".chat-feed-inner")).toBeTruthy();
    expect(line().closest(".composer-shell")).toBeNull();
    expect(screen.queryByTestId("composer-progress-bar")).toBeNull();
    const note = reduceModelRuntimeEvent(s, {type:"assistant_commentary", source:"model", step:1, text:"我先看两个文件。"});
    const a = {id:"a", tool:"project.read", detail:"读取文件甲", status:"running" as const};
    const b = {...a, id:"b", detail:"读取文件乙"};
    view.rerender(livePane({modelRuntimeState:note, liveTools:[a,b], turnPhase:"tool_running"}));
    expect(line().textContent).toBe("正在执行");
    expect(screen.queryByText("正在思考")).toBeNull();
    const completed = {...a, status:"ok" as const};
    view.rerender(livePane({modelRuntimeState:note, liveTools:[completed,b], turnPhase:"waiting_model"}));
    expect(line().textContent).toBe("正在执行");
    view.rerender(livePane({modelRuntimeState:note, liveTools:[completed,{...b,status:"ok"}], turnPhase:"waiting_model"}));
    expect(line().textContent).toBe("正在思考");
    expect(view.container.querySelectorAll(".gc-inline-actions")).toHaveLength(1);
    expect(screen.getByText("我先看两个文件。")).toBeTruthy();
    expect(view.container.querySelector(".gc-inline-actions summary")?.textContent).toContain("2");
    view.rerender(livePane({sending:false}));
    expect(screen.queryByTestId("turn-activity")).toBeNull();
  });

  it("keeps the same concise action summary when a turn without commentary becomes history", () => {
    const read = {tool:"project.read", detail:"读取项目文件"};
    const view = renderLiveChatPane({liveTools:[{...read, status:"ok"}], turnPhase:"waiting_model"});
    expect(screen.getByText("已读取项目文件")).toBeTruthy();
    view.rerender(livePane({sending:false, messages:[{id:"a",role:"assistant",content:"读好了。",session_id:"sess_stream",
      created_at:"",pick_ids:[], tool_events:[{...read,ok:true}]}]}));
    expect(screen.getByText("已读取项目文件")).toBeTruthy();
    expect(screen.queryByTestId("turn-activity")).toBeNull();
    expect(screen.queryByText(/已执行 1 步操作/)).toBeNull();
  });

  it("gets out of the way of incoming public text, returns in a pause, and clears on terminal states", () => {
    vi.useFakeTimers();
    const view=renderLiveChatPane({turnPhase:"waiting_model", liveText:"你好"});
    const activity=()=>screen.queryByTestId("turn-activity");
    expect(activity()).toBeNull();
    act(()=>vi.advanceTimersByTime(800));
    view.rerender(livePane({turnPhase:"waiting_model", liveText:"你好，世界。"}));
    act(()=>vi.advanceTimersByTime(600));
    expect(activity()).toBeNull();
    act(()=>vi.advanceTimersByTime(1100));
    expect(activity()?.textContent).toBe("正在思考");
    view.rerender(livePane({turnPhase:"waiting_user"}));
    expect(activity()).toBeNull();
    view.rerender(livePane({turnPhase:"stopping"}));
    expect(activity()?.textContent).toBe("正在停止");
    for (const modelState of ["error","cancelled","completed"] as const) {
      view.rerender(livePane({modelRuntimeState:{...createInitialModelTurnLiveState(),modelState}}));
      expect(activity()).toBeNull();
    }
    view.rerender(livePane({sending:false, messages:[{id:"a",role:"assistant",content:"答复",session_id:"sess_stream",created_at:"",
      pick_ids:[],tool_events:[],meta:{modelCommentary:[{step:1,text:"核对完成。"}]}}]}));
    act(()=>vi.advanceTimersByTime(2500));
    expect(activity()).toBeNull();
  });

  it("handles native tool events without a legacy timeline, including the return to thinking", () => {
    const start=createInitialModelTurnLiveState();
    const running=reduceModelRuntimeEvent(start,{ type:"model_tool_call", payload:{name:"project.read", callId:"file-a"} });
    const view=renderLiveChatPane({modelRuntimeState:running});
    expect(screen.getByTestId("turn-activity").textContent).toBe("正在执行");
    const both=reduceModelRuntimeEvent(running,{type:"model_tool_call", payload:{name:"project.read", callId:"file-b"}});
    const one=reduceModelRuntimeEvent(both,{type:"model_tool_result", payload:{callId:"file-b"}});
    const delayed=reduceModelRuntimeEvent(one,{type:"model_status",payload:{status:"thinking"}});
    view.rerender(livePane({modelRuntimeState:delayed}));
    expect(screen.getByTestId("turn-activity").textContent).toBe("正在执行");
    const finished=reduceModelRuntimeEvent(delayed,{type:"model_tool_result", payload:{callId:"file-a"}});
    view.rerender(livePane({modelRuntimeState:finished}));
    expect(screen.getByTestId("turn-activity").textContent).toBe("正在思考");
    const streaming=reduceModelRuntimeEvent(finished,{type:"model_text_delta",text:"读好了。"});
    view.rerender(livePane({modelRuntimeState:streaming}));
    expect(screen.queryByTestId("turn-activity")).toBeNull();
  });
});

describe("Batch R5-UI: Standard model_* streaming event & cancel state machine", () => {
  afterEach(() => {
    cleanup();
  });

  it("keeps model commentary across tool calls without appending it to the final answer", () => {
    let s = createInitialModelTurnLiveState();
    const note = { type: "assistant_commentary", step: 1, text: "我会核对入口文件。", source: "model", promote: true };
    s = reduceModelRuntimeEvent(s, { type: "model_text_delta", text: note.text });
    s = reduceModelRuntimeEvent(s, note);
    s = reduceModelRuntimeEvent(s, note);
    s = reduceModelRuntimeEvent(s, { ...note, step: 2, afterTools: 1, text: "查到引用路径有误，" });
    s = reduceModelRuntimeEvent(s, { ...note, step: 2, afterTools: 1, text: "查到引用路径有误，我来修改。" });
    s = reduceModelRuntimeEvent(s, { type: "model_text_delta", text: "已改好。" });
    expect(s.streamedText).toBe("已改好。");
    const { container } = renderLiveChatPane({ modelRuntimeState: s, liveTools: [
      { tool: "project.read", status: "ok", detail: "读取项目文件" }
    ] });
    expect(screen.getAllByText(note.text)).toHaveLength(1);
    expect(container.querySelector(".dc-live-head")).toBeNull();
    expect(screen.getByRole("button", { name: "停止执行" })).toBeTruthy();
    expect(container.textContent).toContain("查到引用路径有误，我来修改。");
    expect(container.textContent!.indexOf(note.text)).toBeLessThan(container.textContent!.indexOf("读取项目文件"));
    expect(container.textContent!.indexOf("读取项目文件")).toBeLessThan(container.textContent!.indexOf("查到引用路径有误"));
    expect(container.textContent!.indexOf(note.text)).toBeLessThan(container.textContent!.indexOf("已改好。"));
    const cancelled = requestTurnCancel(s);
    expect(reduceModelRuntimeEvent(cancelled, { ...note, step: 3 })).toBe(cancelled);
  });

  it("keeps just one verified receipt with model commentary and never hides pending approval", () => {
    const receipt = { operationId: "op", turnId: "run", projectId: "proj_stream", sessionId: "sess_stream",
      status: "committed", mutationStatus: "verified", mutated: true, undoKind: "runtime", hostSummary: "核验成功" };
    const props = { sending: false, messages: [{
      id: "assistant1", role: "assistant" as const, session_id: "sess_stream", content: "已经处理好了。", created_at: "",
      tool_events: [], pick_ids: [], meta: { modelCommentary: [{step: 1, text: "我来检查。"}], operationReceipt: receipt },
    }] };
    const first = renderLiveChatPane({ ...props, liveIntentResolution: {strategy: "runtime", operationReceipt: receipt} });
    expect(screen.getAllByText("核验成功")).toHaveLength(1);
    expect(screen.getByTestId("message-receipt-card").closest("details")?.open).toBe(false);
    first.unmount();
    renderLiveChatPane({ ...props, liveIntentResolution: {
      strategy: "confirm_high_risk", pendingOperationId: "new", operationReceipt: { ...receipt, status: "awaiting_approval" },
    }, onConfirmPendingIntent: vi.fn() });
    expect(screen.getAllByText("核验成功")).toHaveLength(2);
  });

  it("keeps a single high-risk approval with no generic bypass on the same message", () => {
    const receipt = {operationId:"op",turnId:"turn",projectId:"proj_stream",sessionId:"sess_stream",
      status:"awaiting_approval",mutated:false,pendingOperationId:"pending",pendingApproval:{id:"pending",state:"pending"}};
    renderLiveChatPane({sending:false, onConfirmPendingIntent:vi.fn(), messages:[{
      id:"a",role:"assistant",session_id:"sess_stream",content:"请确认这次操作。",created_at:"",
      tool_events:[],pick_ids:[],meta:{operationReceipt:receipt}
    }],liveIntentResolution:{strategy:"confirm_high_risk",pendingOperationId:"pending",operationReceipt:receipt}});
    expect(screen.getByTestId("intent-btn-confirm-high-risk")).toBeTruthy();
    expect(screen.queryByTestId("receipt-btn-approve")).toBeNull();
  });

  it("does not turn the host's initial neutral intent or private notes into a chat message", () => {
    const { container } = renderLiveChatPane({
      liveStatus: "正在等待模型…", liveThinking: "内部内容", liveIntentResolution: {
        strategy: "agent_direct", operationReceipt: {operationId: "o", turnId: "t", projectId: "proj_stream",
          sessionId: "sess_stream", status: "executing", mutated: false},
      },
    });
    expect(container.textContent).not.toMatch(/检查点执行|正在等待模型|正在深度思考|内部内容/);
  });

  it("replaces public draft text with one canonical answer and clears it on retry", () => {
    const start = createInitialModelTurnLiveState();
    const draft = { type: "assistant_draft", source: "model", step: 1, text: "先看场景。" };
    const state = reduceModelRuntimeEvent(start, draft);
    expect(state.answerDraft).toBe(draft.text);
    expect(reduceModelRuntimeEvent(state, { ...draft, text: "" }).answerDraft).toBe("");
    expect(reduceModelRuntimeEvent(requestTurnCancel(state), draft).answerDraft).toBeFalsy();
    const result = reduceModelRuntimeEvent(state, {type: "model_text_delta", text: "先看场景。再看材质。"});
    expect(result.streamedText).toBe("先看场景。再看材质。");
    expect(result.answerDraft).toBeFalsy();
    const view = renderLiveChatPane({modelRuntimeState: state});
    expect(screen.getByText("先看场景。")).toBeTruthy();
    view.unmount();
  });

  it("does not add a checkpoint banner to an ordinary answer after the stream ends", () => {
    const receipt = { operationId:"op", turnId:"turn", projectId:"proj_stream", sessionId:"sess_stream",
      status:"answered", mutationStatus:"none", mutated:false, undoKind:"none", goalCoverage:"unlisted" };
    const {container} = renderLiveChatPane({sending:false, messages:[{
      id:"reply", role:"assistant", session_id:"sess_stream", content:"可以用两种换行符。", created_at:"",
      tool_events:[], pick_ids:[], meta:{operationReceipt:receipt}
    }], liveIntentResolution:{strategy:"agent_direct", operationReceipt:receipt}});
    expect(container.textContent).not.toMatch(/检查点执行|未登记目标清单|无变更/);
    expect(screen.getAllByText("可以用两种换行符。")).toHaveLength(1);
  });

  it("continues only the latest interrupted turn without replaying its original request", () => {
    const onSend = vi.fn(), onRetryMessage = vi.fn();
    const receipt = { operationId:"o", turnId:"t", projectId:"proj_stream", sessionId:"sess_stream",
      status:"cancelled", mutationStatus:"verified", mutated:true };
    const msg = {id:"sys", role:"system" as const, session_id:"sess_stream", content:"已停止", created_at:"",
      tool_events:[], pick_ids:[], meta:{operationReceipt:receipt}};
    const props = {sending:false, messages:[msg], onSend, onRetryMessage};
    const view = renderLiveChatPane(props);
    fireEvent.click(screen.getByRole("button", {name:"继续上次任务"}));
    expect(onSend).toHaveBeenCalledWith(expect.stringContaining("先核对"));
    expect(onRetryMessage).not.toHaveBeenCalled();
    for (const changed of [{status:"completed"},{mutationStatus:"unknown"},{projectId:"other"},{sessionId:"other"}]) {
      view.rerender(livePane({...props,messages:[{...msg,meta:{operationReceipt:{...receipt,...changed}}}]}));
      expect(screen.queryByText("继续上次任务")).toBeNull();
    }
    view.rerender(livePane({...props, sending:true}));
    expect(screen.queryByText("继续上次任务")).toBeNull();
  });

  it("shows the model's own earlier words separately from an interrupted system receipt", () => {
    renderLiveChatPane({ sending: false, messages: [{
      id: "sys", role: "system", session_id: "sess_stream", content: "等待超时", created_at: "",
      tool_events: [], pick_ids: [], meta: {modelCommentary: [{step: 1, text: "我先看一下入口。"}]},
    }] });
    expect(screen.getByText("我先看一下入口。")).toBeTruthy();
    expect(screen.getByTestId("system-message-card").textContent).not.toContain("我先看一下入口。");
  });

  it("handles all 10 model_* events, records firstUsefulAt once, and sanitizes raw thinking/secrets", () => {
    let state = createInitialModelTurnLiveState();
    const events: ModelRuntimeEvent[] = [
      {
        type: "model_session_started",
        providerId: "openai",
        modelId: "gpt-5.4",
        protocol: "openai_responses",
        reconnectable: true,
        ts: 100,
      },
      {
        type: "model_turn_started",
        turnId: "turn_1",
        providerId: "openai",
        modelId: "gpt-5.4",
        protocol: "openai_responses",
        cancelable: true,
        ts: 110,
      },
      {
        type: "model_text_delta",
        delta: "<think>secret chain</think>你好，undoToken=tok_123 ",
        ts: 250,
      },
      {
        type: "model_text_delta",
        text: "世界！",
        ts: 300,
      },
      {
        type: "model_status",
        status: "verifying",
        progress: "正在回读验证",
        ts: 320,
      },
      {
        type: "model_tool_call",
        toolName: "project.read",
        toolProgress: "读取 src/game.js",
        ts: 340,
      },
      {
        type: "model_tool_result",
        toolName: "project.read",
        verificationState: "verified",
        toolProgress: "读取完成",
        ts: 360,
      },
      {
        type: "model_usage",
        usage: { inputTokens: 120, outputTokens: 32 },
        ts: 370,
      },
      {
        type: "model_turn_completed",
        verificationState: "verified",
        ts: 400,
      },
    ];

    for (const ev of events) {
      state = reduceModelRuntimeEvent(state, ev as unknown as Record<string, unknown>, ev.ts);
    }

    expect(state.turnId).toBe("turn_1");
    expect(state.providerId).toBe("openai");
    expect(state.modelId).toBe("gpt-5.4");
    expect(state.protocol).toBe("openai_responses");
    expect(state.connectionState).toBe("connected");
    expect(state.reconnectable).toBe(true);
    expect(state.modelState).toBe("completed");
    expect(state.currentTool).toBeNull();
    expect(state.cancelable).toBe(false);
    expect(state.verificationState).toBe("verified");
    expect(state.firstUsefulAt).toBe(250);
    expect(state.streamedText).toContain("你好，");
    expect(state.streamedText).toContain("世界！");
    expect(state.streamedText).not.toContain("secret chain");
    expect(state.streamedText).not.toContain("tok_123");

    expect(sanitizeModelStreamDelta("<thinking>hidden</thinking>ok sk-1234567890abcdef")).toBe(
      "ok [REDACTED]"
    );
  });

  it("enforces cancel state machine requested -> stopping -> stopped | stop_failed and drops late deltas/tool calls", () => {
    let state = createInitialModelTurnLiveState();
    state = reduceModelRuntimeEvent(
      state,
      { type: "model_turn_started", turnId: "t_cancel", protocol: "anthropic_messages", modelId: "claude-sonnet" },
      10
    );
    state = reduceModelRuntimeEvent(state, { type: "model_text_delta", delta: "前段内容" }, 20);
    state = requestTurnCancel(state);
    expect(state.cancelState).toBe("requested");
    state = requestTurnCancel(state);
    expect(state.cancelState).toBe("stopping");

    // Late non-terminal delta and tool call after cancel requested/stopping MUST be ignored
    state = reduceModelRuntimeEvent(state, { type: "model_text_delta", delta: "迟到文本" }, 30);
    state = reduceModelRuntimeEvent(state, { type: "model_tool_call", toolName: "project.write" }, 35);
    expect(state.streamedText).toBe("前段内容");
    expect(state.currentTool).toBeNull();

    const failedStop = markCancelStopped(state, false, "TIMEOUT");
    expect(failedStop.cancelState).toBe("stop_failed");
    expect(failedStop.cancelable).toBe(true);

    const stopped = markCancelStopped(failedStop, true);
    expect(stopped.cancelState).toBe("stopped");
    expect(stopped.modelState).toBe("cancelled");
    expect(stopped.cancelable).toBe(false);

    // Terminal model_cancelled event also cleanly transitions
    const cancelledByEv = reduceModelRuntimeEvent(state, { type: "model_cancelled", reason: "用户取消" }, 50);
    expect(cancelledByEv.cancelState).toBe("stopped");
    expect(cancelledByEv.modelState).toBe("cancelled");
    expect(cancelledByEv.errorCategory).toBe("CANCELLED");

    // Even after stopped, late deltas are ignored
    const afterStopped = reduceModelRuntimeEvent(cancelledByEv, { type: "model_text_delta", delta: "更晚文本" }, 60);
    expect(afterStopped.streamedText).toBe("前段内容");
  });

  it("handles model_error cleanly and stays compatible with legacy WS events", () => {
    let s = createInitialModelTurnLiveState();
    s = reduceModelRuntimeEvent(s, { type: "request_ack", turnId: "leg_1" }, 1);
    s = reduceModelRuntimeEvent(s, { type: "tool_start", tool: "scene.inspect" }, 2);
    expect(s.modelState).toBe("tool_running");
    expect(s.currentTool).toBe("scene.inspect");
    s = reduceModelRuntimeEvent(s, { type: "tool_end", tool: "scene.inspect", verified: true }, 3);
    expect(s.currentTool).toBeNull();
    expect(s.verificationState).toBe("verified");
    s = reduceModelRuntimeEvent(
      s,
      { type: "model_error", errorCategory: "PROVIDER_TIMEOUT", message: "上游超时" },
      4
    );
    expect(s.modelState).toBe("error");
    expect(s.connectionState).toBe("disconnected");
    expect(s.errorCategory).toBe("PROVIDER_TIMEOUT");
  });

  it("renders public model text, never protocol and status labels, and keeps stop actionable", () => {
    const onStop = vi.fn();
    const onCancelStateChange = vi.fn();
    const events: Record<string, unknown>[] = [
      {
        type: "model_turn_started",
        turnId: "t_ui_1",
        providerId: "gemini",
        modelId: "gemini-2.5-pro",
        protocol: "gemini_native",
      },
      {
        type: "model_text_delta",
        delta: "<think>不应显示</think>正在修改游戏参数。",
      },
      {
        type: "model_tool_call",
        toolName: "project.patch",
        toolProgress: "更新 src/game.js",
      },
      {
        type: "model_status",
        status: "verifying",
        verificationState: "checking",
      },
    ];

    renderLiveChatPane({
      modelRuntimeEvents: events,
      onStop,
      onCancelStateChange,
    });

    expect(screen.queryByTestId("model-runtime-bar")).toBeNull();
    expect(document.body.textContent).not.toMatch(/gemini_native|更新 src|project.patch|checking|模型处理中/);
    expect(screen.getByTestId("model-streamed-text").textContent).toContain("正在修改游戏参数。");
    expect(screen.getByTestId("model-streamed-text").textContent).not.toContain("不应显示");

    const stopButtons = screen.getAllByRole("button", { name: /停止/ });
    expect(stopButtons.length).toBeGreaterThanOrEqual(1);
    fireEvent.click(stopButtons[0]);
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(onCancelStateChange).toHaveBeenCalledWith(
      expect.objectContaining({ cancelState: "requested" })
    );
    expect((screen.getByRole("button", {name:"正在停止"}) as HTMLButtonElement).disabled).toBe(true);
  });
});
