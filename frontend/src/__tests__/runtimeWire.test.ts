import { expect, it } from "vitest";
import { createInitialModelTurnLiveState, reduceModelRuntimeEvent } from "../runtimeChat";
import { getPerfSnapshot, markFirstModelText, markTurnDone, markTurnStart, markVisibleStreamText, resetPerfTrace } from "../perfTrace";

it("consumes ModelEvent.to_dict with payload, preserving the outer request and time", () => {
  const wire = (type: string, payload: Record<string, unknown>) => ({
    type, turnId: "outer", sessionId: "s", ts: 1700000000, payload
  });
  let s = createInitialModelTurnLiveState();
  s = reduceModelRuntimeEvent(s, wire("model_session_started", { providerId: "api", modelId: "sample" }));
  s = reduceModelRuntimeEvent(s, wire("model_turn_started", { turnId: "inner" }));
  s = reduceModelRuntimeEvent(s, wire("model_text_delta", { text: "Hello" }));
  s = reduceModelRuntimeEvent(s, wire("model_tool_call", { name: "project.read", arguments: { text: "internal" } }));
  expect(s).toMatchObject({providerId:"api",modelId:"sample",turnId:"outer",streamedText:"Hello",currentTool:"project.read",firstUsefulAt:1700000000000});
});

it("does not conflate receiving model text with visible streamed text", () => {
  resetPerfTrace();
  markTurnStart("answer", {}, 500);
  markFirstModelText("answer", 550);
  expect(getPerfSnapshot().latest?.firstVisibleStreamTextMs).toBeNull();
  markVisibleStreamText("answer", 576);
  markVisibleStreamText("answer", 590);
  expect(getPerfSnapshot().latest?.firstVisibleStreamTextMs).toBe(576);
  markTurnStart("fast", {}, 600);
  markTurnDone("fast", 620);
  markVisibleStreamText("fast", 650);
  expect(getPerfSnapshot().latest?.firstVisibleStreamTextMs).toBeNull();
  resetPerfTrace();
});
