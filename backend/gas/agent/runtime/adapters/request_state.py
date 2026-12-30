"""Prepare native requests privately and install history only on an accepted response."""
from __future__ import annotations

import base64
from copy import copy
from dataclasses import replace
import json
from typing import Any

from ...runtime_policy import AgentRuntimePolicy, _group_atomic_blocks, _is_tool_result_msg, validate_tool_call_pairs
from ..context_budget import estimate_tokens_conservative
from ..contracts import encode
from ..provider_capabilities import ProviderDiscoveryRequest, discover_provider_capabilities
from ..turn_context import native_body


_MICRO_COMPACT_HINT = "已折叠旧只读内容，如需细节请按行号/偏移重读"
_MICRO_COMPACT_KEEP_KEYS = ("callId", "ok", "status", "summary", "errorCode")
_MICRO_COMPACT_ADDRESS_KEYS = (
    "path",
    "version",
    "startLine",
    "endLine",
    "totalLines",
    "eof",
    "nextCursor",
    "totalMatches",
    "draftId",
    "versionId",
)
_TOOL_RESULT_MICRO_COMPACT_THRESHOLD = 24000
_ESTIMATED_TOKENS_PER_IMAGE = 2048


def _compact_tool_payload(payload: dict[str, Any], orig_chars: int, min_chars: int) -> tuple[dict[str, Any] | None, int]:
    if not isinstance(payload, dict):
        return None, 0
    if payload.get("microCompacted") is True:
        return None, 0
    if payload.get("ok") is not True or payload.get("mutated") is True:
        return None, 0
    if orig_chars < min_chars:
        return None, 0
    compacted: dict[str, Any] = {}
    for k in _MICRO_COMPACT_KEEP_KEYS:
        if k in payload and payload[k] is not None:
            val = payload[k]
            if k == "summary" and isinstance(val, str) and len(val) > 300:
                val = val[:299] + "…"
            compacted[k] = val
    for k in _MICRO_COMPACT_ADDRESS_KEYS:
        if k in payload and payload[k] is not None:
            compacted[k] = payload[k]
    raw_data = payload.get("data")
    if isinstance(raw_data, dict):
        preserved_data = {
            k: raw_data[k]
            for k in _MICRO_COMPACT_ADDRESS_KEYS
            if k in raw_data and raw_data[k] is not None
        }
        if preserved_data:
            compacted["data"] = preserved_data
    compacted["microCompacted"] = True
    compacted["originalChars"] = orig_chars
    compacted["omittedChars"] = 0
    compacted["hint"] = _MICRO_COMPACT_HINT
    draft_len = len(encode(compacted))
    compacted["omittedChars"] = max(0, orig_chars - draft_len)
    new_len = len(encode(compacted))
    if new_len >= orig_chars:
        return None, 0
    return compacted, orig_chars - new_len


def _tool_result_total_chars(items: list, protocol: str) -> int:
    total = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        if protocol == "openai" and item.get("role") == "tool":
            c = item.get("content")
            if isinstance(c, str):
                total += len(c)
        elif protocol == "anthropic" and item.get("role") == "user" and isinstance(item.get("content"), list):
            for blk in item["content"]:
                if isinstance(blk, dict) and blk.get("type") == "tool_result":
                    c = blk.get("content")
                    if isinstance(c, str):
                        total += len(c)
        elif protocol == "gemini" and item.get("role") == "user" and isinstance(item.get("parts"), list):
            for part in item["parts"]:
                fr = part.get("functionResponse") if isinstance(part, dict) else None
                if isinstance(fr, dict) and isinstance(fr.get("response"), dict):
                    total += len(encode(fr["response"]))
    return total


def _safe_loads_dict(raw: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def micro_compact_tool_results(
    items: list,
    protocol: str,
    *,
    keep_recent_turns: int = 2,
    min_chars: int = 1800,
) -> tuple[list, int, int]:
    """Fold old oversized read-only successful tool results without mutating caller objects."""
    if not items or protocol not in ("openai", "anthropic", "gemini"):
        return list(items), 0, 0
    blocks = _group_atomic_blocks(items, protocol)
    tool_turn_indices = [
        bi for bi, block in enumerate(blocks)
        if any(isinstance(msg, dict) and _is_tool_result_msg(msg, protocol) for msg in block)
    ]
    keep_n = max(0, int(keep_recent_turns))
    protected = set(tool_turn_indices[-keep_n:]) if keep_n > 0 else set()
    eff_min_chars = max(0, int(min_chars))

    out: list = []
    compacted_count = 0
    saved_chars = 0

    for bi, block in enumerate(blocks):
        if bi in protected:
            out.extend(block)
            continue
        for item in block:
            if not isinstance(item, dict) or not _is_tool_result_msg(item, protocol):
                out.append(item)
                continue
            if protocol == "openai" and item.get("role") == "tool":
                raw = item.get("content")
                if isinstance(raw, str) and len(raw) >= eff_min_chars:
                    payload = _safe_loads_dict(raw)
                    compacted, _ = _compact_tool_payload(payload, len(raw), eff_min_chars) if payload is not None else (None, 0)
                    if compacted is not None:
                        new_raw = encode(compacted)
                        if len(new_raw) < len(raw):
                            new_item = dict(item)
                            new_item["content"] = new_raw
                            out.append(new_item)
                            compacted_count += 1
                            saved_chars += len(raw) - len(new_raw)
                            continue
                out.append(item)
            elif protocol == "anthropic" and item.get("role") == "user" and isinstance(item.get("content"), list):
                content = item["content"]
                new_blocks: list[Any] | None = None
                for idx, blk in enumerate(content):
                    if not (isinstance(blk, dict) and blk.get("type") == "tool_result" and blk.get("is_error") is not True):
                        continue
                    raw = blk.get("content")
                    if not (isinstance(raw, str) and len(raw) >= eff_min_chars):
                        continue
                    payload = _safe_loads_dict(raw)
                    compacted, _ = _compact_tool_payload(payload, len(raw), eff_min_chars) if payload is not None else (None, 0)
                    if compacted is None:
                        continue
                    new_raw = encode(compacted)
                    if len(new_raw) >= len(raw):
                        continue
                    if new_blocks is None:
                        new_blocks = list(content)
                    blk_copy = dict(blk)
                    blk_copy["content"] = new_raw
                    new_blocks[idx] = blk_copy
                    compacted_count += 1
                    saved_chars += len(raw) - len(new_raw)
                if new_blocks is not None:
                    new_item = dict(item)
                    new_item["content"] = new_blocks
                    out.append(new_item)
                else:
                    out.append(item)
            elif protocol == "gemini" and item.get("role") == "user" and isinstance(item.get("parts"), list):
                parts = item["parts"]
                new_parts: list[Any] | None = None
                for idx, part in enumerate(parts):
                    fr = part.get("functionResponse") if isinstance(part, dict) else None
                    if not (isinstance(fr, dict) and isinstance(fr.get("response"), dict)):
                        continue
                    resp = fr["response"]
                    orig_chars = len(encode(resp))
                    if orig_chars < eff_min_chars:
                        continue
                    compacted, delta = _compact_tool_payload(resp, orig_chars, eff_min_chars)
                    if compacted is None or delta <= 0:
                        continue
                    if new_parts is None:
                        new_parts = list(parts)
                    fr_copy = dict(fr)
                    fr_copy["response"] = compacted
                    part_copy = dict(part)
                    part_copy["functionResponse"] = fr_copy
                    new_parts[idx] = part_copy
                    compacted_count += 1
                    saved_chars += delta
                if new_parts is not None:
                    new_item = dict(item)
                    new_item["parts"] = new_parts
                    out.append(new_item)
                else:
                    out.append(item)
            else:
                out.append(item)

    return out, compacted_count, saved_chars


def _memory_summary_tail(projection: dict[str, Any]) -> str:
    from ..native_tool_schema import dynamic_context
    slim = {k: v for k, v in projection.items() if k != "recentHistory"}
    return dynamic_context(slim, continuation=False)


class RequestRejected(ValueError):
    pass


def _image_parts(adapter, binding, request, protocol):
    """Use only the host-supplied bytes. Paths and evidence metadata stay local."""
    if not request.attachments:
        return []
    from ..providers import _NON_VISION_MARKERS

    provider = getattr(binding, "provider_id", None) or adapter.provider_id
    model = binding.model_id or adapter.model_id
    caps = discover_provider_capabilities(ProviderDiscoveryRequest(
        provider, model, adapter.protocol, adapter._engine_cfg, adapter._channel_cfg, adapter._api_capabilities,
    ))
    metrics = request.wire_metrics
    metrics.update(imageSubmitted=False, imageBytes=0, visualStatus="image_unavailable")
    if not caps.vision_input or any(m in model.lower() or m in provider.lower() for m in _NON_VISION_MARKERS):
        return []

    parts = []
    size = 0
    for item in request.attachments:
        if not isinstance(item, dict):
            return []
        data = item.get("bytes_data")
        mime = str(item.get("mimeType") or "").lower()
        if not isinstance(data, (bytes, bytearray)) or not data or mime not in (
            "image/png", "image/jpeg", "image/webp", "image/gif"
        ):
            return []
        size += len(data)
        encoded = base64.b64encode(data).decode("ascii")
        if protocol == "gemini":
            parts.append({"inlineData": {"mimeType": mime, "data": encoded}})
        elif protocol == "anthropic":
            parts.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": encoded}})
        elif protocol == "responses":
            parts.append({"type": "input_image", "image_url": f"data:{mime};base64,{encoded}"})
        else:
            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
    metrics.update(visualStatus="prepared", preparedImageBytes=size)
    return parts


def record_image_dispatch(request):
    """An HTTP response confirms dispatch. Building a body or waiting for a pool slot does not."""
    metrics = request.wire_metrics
    if metrics.get("visualStatus") == "prepared":
        metrics.update(imageSubmitted=True, imageBytes=metrics["preparedImageBytes"], visualStatus="submitted")


def _user_parts(message, protocol):
    if protocol == "gemini":
        return message["parts"]
    content = message["content"]
    if isinstance(content, list):
        return content
    return [{"type": "input_text" if protocol == "responses" else "text", "text": content}]


def _join_users(messages, protocol):
    """Merge adjacent user content without editing any retained message or signed model block."""
    field = "parts" if protocol == "gemini" else "content"
    joined = []
    for message in messages:
        if message.get("role") == "user" and joined and joined[-1].get("role") == "user":
            parts = _user_parts(joined[-1], protocol) + _user_parts(message, protocol)
            joined[-1] = {"role": "user", field: parts}
        else:
            joined.append(message)
    return joined


def build_native_body(adapter, binding, body, state, request, protocol, *, breakpoint=None):
    """Fit logical history first, then assemble the exact provider wire before prefix accounting."""
    images = _image_parts(adapter, binding, request, protocol)
    key = {"gemini": "contents", "responses": "input"}.get(protocol, "messages")
    strict = protocol in ("anthropic", "gemini")
    if not images and not strict:
        return native_body(body, state, request, protocol)
    metrics = request.wire_metrics
    # Base64 is transport data. Reserve a visual estimate separately from text tokens.
    image_tokens = len(images) * _ESTIMATED_TOKENS_PER_IMAGE
    limit = request.input_limit_tokens
    if images and limit is not None:
        request = replace(request, input_limit_tokens=max(0, limit - image_tokens))
    tail = None

    def finalize(fitted, history_len):
        nonlocal tail
        if breakpoint:
            breakpoint(fitted, history_len)
        messages = list(fitted[key])
        if metrics.get("tailChars"):
            tail = messages.pop()
        if images:
            field = "parts" if protocol == "gemini" else "content"
            if request.user_text:
                last = messages.pop()
                images_with_text = _user_parts(last, protocol) + images
            else:
                images_with_text = images
            messages.append({"role": "user", field: images_with_text})
        if tail:
            messages.append(tail)
        fitted[key] = _join_users(messages, protocol) if strict else messages

    # The rolling cache marker must land on the stable result/text before the
    # transient image and host tail join it. Preserve separate blocks until then.
    if strict:
        state["_deferUserJoin"] = True
    elif protocol == "responses":
        # The server owns Responses history, so the callback has no local prefix.
        state["input"] = []
    try:
        fitted = native_body(body, state, request, protocol, breakpoint=finalize)
    finally:
        state.pop("_deferUserJoin", None)
        if protocol == "responses":
            state.pop("input", None)
    if images:
        metrics.update(inputLimit=limit, imageTokens=image_tokens,
                       estimatedTokens=metrics["estimatedTokens"] + image_tokens)
    if strict:
        # native_body appends the last wire item for replay. Stage only its host
        # delta until an assistant response arrives, never the image or duplicate results.
        if tail and state[key] and state[key][-1] is fitted[key][-1]:
            state[key].pop()
            state["_pendingHostTail"] = (key, tail)
        state[key] = _join_users(state[key], protocol)
    return fitted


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
        replay = self.state.pop("_pendingHostTail", None)
        if replay:
            key, tail = replay
            messages = self.state[key]
            if messages and messages[-1].get("role") in ("assistant", "model"):
                protocol = "gemini" if key == "contents" else "anthropic"
                messages[-2:-1] = _join_users([*messages[-2:-1], tail], protocol)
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

    proj = request.context_projection if isinstance(request.context_projection, dict) else {}
    is_continuation = bool(getattr(request, "continuation", False))
    wire = body[key]
    # Ephemeral tail belongs to this wire request only, never to retained history.
    tail_message = dynamic_context(proj, continuation=is_continuation)
    tail_deduplicated = bool(is_continuation and (proj.get("recentHistory") or proj.get("memorySummary")))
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
    micro_compacted = 0
    micro_saved = 0

    if not external and protocol != "responses":
        should_micro_compact = (
            (limit is not None and estimate + prior > limit)
            or _tool_result_total_chars(items, protocol) > _TOOL_RESULT_MICRO_COMPACT_THRESHOLD
        )
        if should_micro_compact:
            fixed = wire[:len(wire) - len(items)]
            compacted_items, micro_compacted, micro_saved = micro_compact_tool_results(
                items,
                protocol,
                keep_recent_turns=2,
                min_chars=1800,
            )
            if micro_compacted > 0:
                items = compacted_items
                state[key] = compacted_items
                body[key] = fixed + compacted_items + suffix
                serialized = encode(body)
                estimate = estimate_tokens_conservative(serialized)

    if limit is not None and estimate + prior > limit:
        if external and not request.continuation and request.user_text and not any(
            item.get("type") == "function_call_output" for item in items
        ):
            # Start a new chain only with a portable host projection.
            if "recentHistory" in proj:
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
            eff_suffix = suffix
            eff_tail = tail_message
            eff_dedup = tail_deduplicated
            if is_continuation and proj.get("memorySummary") and len(required) < len(tail):
                restored_tail = _memory_summary_tail(proj)
                if restored_tail:
                    eff_tail = restored_tail
                    eff_dedup = False
                    eff_suffix = [{"role": "user", "parts": [{"text": restored_tail}]}] if protocol == "gemini" else [
                        {"role": "user", "content": restored_tail}]
            available = limit - estimate_tokens_conservative(encode({**body, key: fixed + eff_suffix}))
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
                if eff_suffix is not suffix:
                    tail_message = eff_tail
                    tail_deduplicated = eff_dedup
                    suffix = eff_suffix
                body[key] = fixed + selected + suffix
        serialized = encode(body)
        estimate = estimate_tokens_conservative(serialized)
    request.wire_metrics.update(
        inputLimit=limit,
        requestBytes=len(serialized.encode()),
        estimatedTokens=estimate + prior,
        droppedItems=dropped,
        priorReportedTokens=prior,
        isEstimated=True,
        tailChars=len(tail_message),
        tailDeduplicated=tail_deduplicated,
        microCompactedResults=micro_compacted,
        microCompactedSavedChars=micro_saved,
    )
    if limit is not None and estimate + prior > limit:
        raise RequestRejected(f"上下文预算不足，受保护内容约 {estimate + prior} Token，可用 {limit}。")
    if protocol in ("anthropic", "gemini") and not state.get("_deferUserJoin"):
        body[key] = _join_users(body[key], protocol)
        request.wire_metrics["requestBytes"] = len(encode(body).encode())
    return body
