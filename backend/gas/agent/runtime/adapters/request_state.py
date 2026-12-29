"""Prepare native requests privately and install history only on an accepted response."""
from __future__ import annotations

from copy import copy
from typing import Any

from ...runtime_policy import AgentRuntimePolicy, _group_atomic_blocks, validate_tool_call_pairs
from ..context_budget import estimate_tokens_conservative
from ..contracts import encode


class RequestRejected(ValueError):
    pass


class PreparedHistory:
    """Adapters only append new messages. Existing entries stay immutable."""

    def __init__(self, live):
        self.live = live
        self.generation = live.get("_generation", 0)
        self.state = {key: copy(value) for key, value in live.items()}
        self.pending_key = "pending_fn_responses" if "contents" in live else "pending_tool_results"
        self.pending = list(live[self.pending_key])
        self.state["_prefix_size"] = len(live.get("contents", live.get("messages", ())))

    def commit(self):
        current = self.live[self.pending_key]
        if (self.live.get("_generation", 0) != self.generation
                or current[:len(self.pending)] != self.pending):
            raise RequestRejected("会话已变化，不能提交过期的模型响应。")
        self.state[self.pending_key] = current[len(self.pending):]
        self.state.pop("_prefix_size", None)
        self.state["_generation"] = self.generation + 1
        self.live.update(self.state)


def input_allowance(policy, model, provider):
    default = AgentRuntimePolicy()
    resolver = getattr(policy, "resolve_model_window_tokens", None)
    window = resolver(model, provider) if resolver else getattr(policy, "model_window_tokens", default.model_window_tokens)
    return max(0, window - getattr(policy, "output_reserve_tokens", default.output_reserve_tokens)
               - getattr(policy, "safety_margin_tokens", default.safety_margin_tokens))


def fit_body(body: dict[str, Any], state: dict, request, protocol: str) -> dict:
    """Account for provider-owned history in addition to the host's prompt projection."""
    limit = request.input_limit_tokens
    key = {"gemini":"contents", "responses":"input"}.get(protocol, "messages")
    from ..native_tool_schema import dynamic_context

    wire = body[key]
    # Ephemeral tail belongs to this wire request only, never to retained history.
    tail_message = dynamic_context(request.context_projection)
    suffix = []
    if tail_message:
        suffix = [{"role": "user", "parts": [{"text": tail_message}]}] if protocol == "gemini" else [
            {"role": "user", "content": tail_message}]
        body[key] = wire + suffix
    items = state[key] if protocol != "responses" else wire
    external = body.get("previous_response_id") if protocol == "responses" else None
    if not external and not validate_tool_call_pairs(items, protocol=protocol)[0]:
        raise RequestRejected("工具调用与回执不配对，请重新核对会话。")
    serialized = encode(body)
    estimate = estimate_tokens_conservative(serialized)
    # A previous_response_id reduces transport bytes, not server-side context.
    prior = state.get("_response_tokens", 0) if external else 0
    dropped = 0
    if limit is not None and estimate + prior > limit:
        if external and not request.continuation and request.user_text and not any(
            item.get("type") == "function_call_output" for item in items
        ):
            # Start a new chain only with a portable host projection.
            if "recentHistory" in request.context_projection:
                body.pop("previous_response_id")
                state["previous_response_id"] = None
                prior = 0
                request.wire_metrics["chainReset"] = True
        elif not external and protocol != "responses":
            blocks = _group_atomic_blocks(items, protocol)
            # Keep a leading user anchor and a contiguous suffix, including the latest
            # actual user input and all currently pending call/result siblings.
            fixed = wire[:len(wire)-len(items)]
            anchor = blocks[:1] if blocks and blocks[0][0].get("role") == "user" else []
            tail = blocks[len(anchor):]
            # Any block intersecting the new input (including results for a
            # previous assistant call) is indivisible. Preserve the latest user
            # instruction even when many subsequent tool groups are removed.
            start = len(anchor[0]) if anchor else 0
            required = set()
            newest_user = None
            for i, block in enumerate(tail):
                start += len(block)
                if start > state["_prefix_size"]:
                    required.add(i)
                if block[0].get("role") == "user":
                    newest_user = i
            if newest_user is not None:
                required.add(newest_user)
            if tail:
                required.add(len(tail) - 1)
            available = limit - estimate_tokens_conservative(encode({**body, key: fixed + suffix}))
            for block in anchor + [tail[i] for i in required]:
                available -= estimate_tokens_conservative(encode(block))
            for i in reversed(range(len(tail))):
                if i in required:
                    continue
                cost = estimate_tokens_conservative(encode(tail[i]))
                if cost > available:
                    break
                required.add(i)
                available -= cost
            selected = [v for block in anchor + [tail[i] for i in sorted(required)] for v in block]
            dropped = len(items) - len(selected)
            if dropped:
                state[key] = selected
                body[key] = fixed + selected + suffix
        serialized = encode(body)
        estimate = estimate_tokens_conservative(serialized)
    request.wire_metrics.update(inputLimit=limit, requestBytes=len(serialized.encode()),
                                estimatedTokens=estimate + prior, droppedItems=dropped,
                                priorReportedTokens=prior, isEstimated=True)
    if limit is not None and estimate + prior > limit:
        raise RequestRejected(f"上下文预算不足，受保护内容约 {estimate + prior} Token，可用 {limit}。")
    return body
