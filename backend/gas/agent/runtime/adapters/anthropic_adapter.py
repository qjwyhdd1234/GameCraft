"""Anthropic Messages native SSE ProviderAdapter (Batch R3-A)."""

from __future__ import annotations

from .request_state import PreparedHistory, RequestRejected, build_native_body, record_image_dispatch
from ..turn_context import native_request
from ...models import TOOL_ARG_PARSE_ERROR_KEY, parse_tool_arguments_json, resolve_api_effort

from .. import native_tool_schema as schema

import asyncio
import json
import re
import uuid
from typing import Any, AsyncIterator

import httpx

from ..provider_adapter import ModelSessionHandle
from ..provider_capabilities import (
    ProviderCapabilities,
    ProviderDiscoveryRequest,
    discover_provider_capabilities,
)
from ..provider_contracts import (
    ModelBinding,
    ModelRequest,
    ToolResultEnvelope,
    classify_runtime_error,
)
from ..provider_events import (
    ModelEvent,
    make_cancelled,
    make_error,
    make_session_started,
    make_text_delta,
    make_tool_call,
    make_turn_completed,
    make_turn_started,
    make_provider_usage,
)
from .http_pool import ProviderHttpPool, get_http_pool, account_key


def _is_retryable_status(status_code: int) -> bool:
    return status_code in (429, 500, 502, 503, 504, 529)


def _configure_thinking(body, effort):
    model = body["model"].lower().rsplit("/", 1)[-1]
    if not effort or not model.startswith(("claude-opus-", "claude-sonnet-")):
        return False
    adaptive = re.match(r"claude-(?:opus|sonnet)-(?:4[-.][6-9]|5)(?:-|$)", model)
    if adaptive:
        if effort == "max" and "opus" not in model:
            return False
        body["thinking"] = {"type": "adaptive"}
        body["output_config"] = {"effort": effort}
        return True
    # Earlier extended-thinking models require a budget below max_tokens.
    budget = {"low": 1024, "medium": 2048, "high": 4096}.get(effort)
    if not budget or body["max_tokens"] <= 1024:
        return False
    available = max(1024, body["max_tokens"] - 1024)
    body["thinking"] = {"type": "enabled", "budget_tokens": min(budget, available)}
    if model.startswith(("claude-opus-4-5", "claude-opus-4.5")):
        body["output_config"] = {"effort": effort}
    return True


def _strip_message_cache_control(msg: dict[str, Any]) -> dict[str, Any]:
    content = msg.get("content")
    if not isinstance(content, list):
        return msg
    changed = False
    new_blocks: list[Any] = []
    for blk in content:
        if isinstance(blk, dict) and "cache_control" in blk:
            blk_copy = dict(blk)
            blk_copy.pop("cache_control", None)
            new_blocks.append(blk_copy)
            changed = True
        else:
            new_blocks.append(blk)
    if not changed:
        return msg
    msg_copy = dict(msg)
    msg_copy["content"] = new_blocks
    return msg_copy


def _count_cache_control_blocks(body: dict[str, Any]) -> int:
    count = 0
    for section_key in ("system", "tools"):
        section = body.get(section_key)
        if isinstance(section, list):
            for item in section:
                if isinstance(item, dict) and "cache_control" in item:
                    count += 1
    messages = body.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if isinstance(content, list):
                for blk in content:
                    if isinstance(blk, dict) and "cache_control" in blk:
                        count += 1
    return count


def _attach_cache_control(msg: dict[str, Any]) -> dict[str, Any] | None:
    content = msg.get("content")
    if isinstance(content, str):
        if not content.strip():
            return None
        msg_copy = dict(msg)
        msg_copy["content"] = [
            {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
        ]
        return msg_copy
    if isinstance(content, list) and content:
        for bi in range(len(content) - 1, -1, -1):
            blk = content[bi]
            if not isinstance(blk, dict):
                continue
            if blk.get("type") in ("thinking", "redacted_thinking"):
                continue
            if blk.get("type") == "text" and not str(blk.get("text") or "").strip():
                continue
            new_blocks = list(content)
            blk_copy = dict(blk)
            blk_copy["cache_control"] = {"type": "ephemeral"}
            new_blocks[bi] = blk_copy
            msg_copy = dict(msg)
            msg_copy["content"] = new_blocks
            return msg_copy
    return None


def _apply_rolling_cache_breakpoint(body: dict[str, Any], history_len: int) -> None:
    messages = body.get("messages")
    if not isinstance(messages, list) or history_len < 2 or not messages:
        return
    cleaned = [
        _strip_message_cache_control(msg) if isinstance(msg, dict) else msg
        for msg in messages
    ]
    static_count = 0
    for section_key in ("system", "tools"):
        section = body.get(section_key)
        if isinstance(section, list):
            for item in section:
                if isinstance(item, dict) and "cache_control" in item:
                    static_count += 1
    if static_count >= 3:
        body["messages"] = cleaned
        return
    target_end = min(history_len, len(cleaned))
    for idx in range(target_end - 1, -1, -1):
        msg = cleaned[idx]
        if not isinstance(msg, dict):
            continue
        marked = _attach_cache_control(msg)
        if marked is not None:
            cleaned[idx] = marked
            break
    body["messages"] = cleaned


class AnthropicProviderAdapter:
    """Transport-only adapter for Anthropic Messages streaming API."""

    def __init__(
        self,
        *,
        provider_id: str = "anthropic",
        model_id: str = "claude-sonnet-4-20250514",
        base_url: str = "https://api.anthropic.com",
        api_key: str = "",
        anthropic_version: str = "2023-06-01",
        account_scope: str | None = None,
        verify_tls: bool = True,
        engine_cfg: dict[str, Any] | None = None,
        channel_cfg: dict[str, Any] | None = None,
        api_capabilities: dict[str, Any] | None = None,
        pool: ProviderHttpPool | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 2,
        backoff_base: float = 0.05,
    ) -> None:
        self.provider_id = provider_id
        self.model_id = model_id
        self.protocol = "anthropic_messages"
        self.base_url = str(base_url or "https://api.anthropic.com").rstrip("/")
        self._api_key = str(api_key or "")
        self._anthropic_version = str(anthropic_version or "2023-06-01")
        self._account_scope = account_scope
        self._verify_tls = bool(verify_tls)
        self._engine_cfg = dict(engine_cfg or {})
        self._channel_cfg = dict(channel_cfg or {})
        self._api_capabilities = dict(api_capabilities) if isinstance(api_capabilities, dict) else None
        self._pool = pool
        self._transport = transport
        self._max_retries = max(0, int(max_retries))
        self._backoff_base = max(0.0, float(backoff_base))

        self._session_state: dict[str, dict[str, Any]] = {}
        self._cancel_flags: dict[str, asyncio.Event] = {}
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}

    def _state(self, handle_id: str) -> dict[str, Any]:
        return self._session_state.setdefault(
            handle_id,
            {"messages": [], "pending_tool_results": []},
        )

    def _cancel_event(self, handle_id: str) -> asyncio.Event:
        ev = self._cancel_flags.get(handle_id)
        if ev is None:
            ev = asyncio.Event()
            self._cancel_flags[handle_id] = ev
        return ev

    async def discover(self, request: ProviderDiscoveryRequest) -> ProviderCapabilities:
        eff_req = ProviderDiscoveryRequest(
            provider_id=request.provider_id or self.provider_id,
            model_id=request.model_id or self.model_id,
            protocol=request.protocol or self.protocol,
            engine_cfg=request.engine_cfg or self._engine_cfg,
            channel_cfg=request.channel_cfg or self._channel_cfg,
            api_capabilities=request.api_capabilities if request.api_capabilities is not None else self._api_capabilities,
        )
        return discover_provider_capabilities(eff_req)

    async def open_session(self, binding: ModelBinding) -> ModelSessionHandle:
        hid = f"ant_{uuid.uuid4().hex[:12]}"
        handle = ModelSessionHandle(
            handle_id=hid,
            binding=binding,
            project_id=str(self._channel_cfg.get("projectId") or ""),
            gamecraft_session_id=str(binding.session_id or ""),
            engine_kind=str(self._channel_cfg.get("engineKind") or ""),
            native_session_id=None,
            reused=False,
            closed=False,
        )
        self._state(hid)
        self._cancel_flags[hid] = asyncio.Event()
        return handle

    async def submit_tool_result(
        self,
        session: ModelSessionHandle,
        result: ToolResultEnvelope,
    ) -> None:
        st = self._state(session.handle_id)
        safe_payload = result.to_model_payload()
        st["pending_tool_results"].append(
            {
                "type": "tool_result",
                "tool_use_id": safe_payload["callId"],
                "content": json.dumps(safe_payload, ensure_ascii=False),
                "is_error": not safe_payload["ok"],
            }
        )
        session.touch()

    async def cancel(self, session: ModelSessionHandle, reason: str = "user_cancelled") -> None:
        ev = self._cancel_event(session.handle_id)
        ev.set()
        task = self._active_tasks.get(session.handle_id)
        if task is not None and not task.done():
            task.cancel()

    async def close(self, session: ModelSessionHandle) -> None:
        await self.cancel(session, "session_closed")
        session.closed = True
        self._session_state.pop(session.handle_id, None)
        self._cancel_flags.pop(session.handle_id, None)
        self._active_tasks.pop(session.handle_id, None)

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
            "anthropic-version": self._anthropic_version,
        }
        if self._api_key:
            headers["x-api-key"] = self._api_key
        return headers

    def _build_request_body(
        self,
        session: ModelSessionHandle,
        request: ModelRequest,
        *, prepared: PreparedHistory | None = None,
    ) -> tuple[str, dict[str, Any]]:
        st = (prepared or PreparedHistory(self._state(session.handle_id))).state
        request = native_request(st, request)
        if st["pending_tool_results"]:
            st["messages"].append({"role": "user", "content": list(st["pending_tool_results"])})
            st["pending_tool_results"].clear()
        if request.user_text:
            st["messages"].append({"role": "user", "content": request.user_text})

        body: dict[str, Any] = {
            "model": session.binding.model_id or self.model_id,
            "max_tokens": int(request.max_output_tokens or 4096),
            "messages": list(st["messages"]),
            "stream": True,
        }
        effort = resolve_api_effort(self.provider_id, body["model"], request.effort or session.binding.effort,
                                    protocol="anthropic")
        if _configure_thinking(body, effort):
            request.wire_metrics["effectiveEffort"] = effort
        proj = request.context_projection if isinstance(request.context_projection, dict) else {}
        context = schema.native_context(proj)
        if context:
            body["system"] = [{"type": "text", "text": context, "cache_control": {"type": "ephemeral"}}]
        if isinstance(proj.get("tools"), list) and proj["tools"]:
            tools = proj["tools"]
            declared = schema.to_anthropic_tools(tools) if "providerName" in tools[0] else tools
            body["tools"] = [*declared[:-1], {**declared[-1], "cache_control": {"type": "ephemeral"}}]
        base = self.base_url if self.base_url.endswith("/v1") else self.base_url + "/v1"
        fitted = build_native_body(self, session.binding, body, st, request, "anthropic",
                                   breakpoint=_apply_rolling_cache_breakpoint)
        request.wire_metrics["cacheBreakpoints"] = _count_cache_control_blocks(fitted)
        return f"{base}/messages", fitted

    async def run_turn(
        self,
        session: ModelSessionHandle,
        request: ModelRequest,
    ) -> AsyncIterator[ModelEvent]:
        hid = session.handle_id
        cancel_ev = self._cancel_event(hid)
        cancel_ev.clear()
        cur_task = asyncio.current_task()
        if cur_task is not None:
            self._active_tasks[hid] = cur_task

        seq = 0

        def _next_seq() -> int:
            nonlocal seq
            seq += 1
            return seq

        tid = request.turn_id
        sid = request.session_id or session.gamecraft_session_id

        yield make_session_started(
            turn_id=tid,
            session_id=sid,
            provider_id=session.binding.provider_id or self.provider_id,
            model_id=session.binding.model_id or self.model_id,
            protocol=self.protocol,
            reused=session.reused,
            seq=_next_seq(),
        )
        yield make_turn_started(
            turn_id=tid,
            session_id=sid,
            effort=request.effort or session.binding.effort,
            tool_mode=request.response_mode or session.binding.tool_mode,
            seq=_next_seq(),
        )

        headers = self._build_headers()
        emitted_output = False
        attempt = 0

        pool = self._pool or get_http_pool()
        client = None
        try:
            prepared = PreparedHistory(self._state(hid))
            st = prepared.state
            url, body = self._build_request_body(session, request, prepared=prepared)
            client, _reused, _acq_ms = await pool.acquire_client(
                self.provider_id,
                self.base_url,
                account_scope=account_key(session.binding.account_scope or self._account_scope,
                                          self._api_key, request.project_id, sid, session.binding.protocol),
                leased=True,
                verify_tls=self._verify_tls,
                transport=self._transport,
            )
            while True:
                if cancel_ev.is_set():
                    yield make_cancelled(turn_id=tid, session_id=sid, seq=_next_seq())
                    return
                try:
                    async with client.stream("POST", url, headers=headers, json=body) as resp:
                        record_image_dispatch(request)
                        if resp.status_code >= 400:
                            err_bytes = await resp.aread()
                            err_text = err_bytes.decode("utf-8", errors="replace")[:400]
                            if (
                                _is_retryable_status(resp.status_code)
                                and attempt < self._max_retries
                                and not emitted_output
                            ):
                                attempt += 1
                                await asyncio.sleep(self._backoff_base * (2 ** (attempt - 1)))
                                continue
                            cat = classify_runtime_error(err_text, status_code=resp.status_code)
                            yield make_error(
                                turn_id=tid,
                                session_id=sid,
                                message=f"HTTP {resp.status_code}: {err_text}",
                                code=cat,
                                status_code=resp.status_code,
                                seq=_next_seq(),
                            )
                            return

                        active_blocks: dict[int, dict[str, Any]] = {}
                        assistant_content: list[dict[str, Any]] = []
                        usage_snapshot = {}
                        stop_reason = "end_turn"
                        event_name = ""

                        async for line in resp.aiter_lines():
                            if cancel_ev.is_set():
                                yield make_cancelled(turn_id=tid, session_id=sid, seq=_next_seq())
                                return
                            if not line:
                                event_name = ""
                                continue
                            if line.startswith("event:"):
                                event_name = line[6:].strip()
                                continue
                            if not line.startswith("data:"):
                                continue
                            raw_data = line[5:].strip()
                            if not raw_data:
                                continue
                            try:
                                chunk = json.loads(raw_data)
                            except Exception:
                                continue
                            if not isinstance(chunk, dict):
                                continue

                            etype = str(chunk.get("type") or event_name or "")
                            if etype == "message_start":
                                msg = chunk.get("message") if isinstance(chunk.get("message"), dict) else {}
                                usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
                                usage_snapshot.update({k: v for k, v in usage.items() if v is not None})
                            elif etype == "content_block_start":
                                idx = int(chunk.get("index") or 0)
                                cb = chunk.get("content_block") if isinstance(chunk.get("content_block"), dict) else {}
                                btype = str(cb.get("type") or "")
                                if btype == "tool_use":
                                    active_blocks[idx] = {
                                        "type": "tool_use",
                                        "id": str(cb.get("id") or f"toolu_{uuid.uuid4().hex[:8]}"),
                                        "name": str(cb.get("name") or ""),
                                        "input_json": "",
                                        "input": cb.get("input", {}),
                                    }
                                elif btype in ("thinking", "redacted_thinking"):
                                    # Signed blocks belong to private replay, never to text deltas.
                                    active_blocks[idx] = dict(cb)
                                elif btype == "text":
                                    init_txt = str(cb.get("text") or "")
                                    active_blocks[idx] = {"type": "text", "text": init_txt}
                                    if init_txt:
                                        emitted_output = True
                                        yield make_text_delta(turn_id=tid, session_id=sid, text=init_txt, seq=_next_seq())
                            elif etype == "content_block_delta":
                                idx = int(chunk.get("index") or 0)
                                delta = chunk.get("delta") if isinstance(chunk.get("delta"), dict) else {}
                                dtype = str(delta.get("type") or "")
                                if dtype == "text_delta":
                                    txt = str(delta.get("text") or "")
                                    if txt and idx in active_blocks and active_blocks[idx]["type"] == "text":
                                        active_blocks[idx]["text"] += txt
                                        emitted_output = True
                                        yield make_text_delta(turn_id=tid, session_id=sid, text=txt, seq=_next_seq())
                                elif dtype in ("thinking_delta", "signature_delta"):
                                    block = active_blocks.get(idx)
                                    field = "signature" if dtype == "signature_delta" else "thinking"
                                    if block and block["type"] == "thinking" and isinstance(delta.get(field), str):
                                        block[field] = str(block.get(field) or "") + delta[field]
                                elif dtype == "input_json_delta":
                                    part_json = delta.get("partial_json")
                                    if idx in active_blocks and active_blocks[idx]["type"] == "tool_use":
                                        if isinstance(part_json, str):
                                            active_blocks[idx]["input_json"] += part_json
                                        else:
                                            active_blocks[idx]["invalid_delta"] = True
                            elif etype == "content_block_stop":
                                idx = int(chunk.get("index") or 0)
                                blk = active_blocks.pop(idx, None)
                                if blk is None:
                                    continue
                                if blk["type"] == "text":
                                    assistant_content.append({"type": "text", "text": blk["text"]})
                                elif blk["type"] in ("thinking", "redacted_thinking"):
                                    assistant_content.append(blk)
                                elif blk["type"] == "tool_use":
                                    if blk.get("invalid_delta") or not isinstance(blk["input"], dict):
                                        parsed_args = {TOOL_ARG_PARSE_ERROR_KEY: "Expected tool_use.input object and JSON deltas"}
                                    else:
                                        parsed_args = parse_tool_arguments_json(blk["input_json"] or blk["input"])
                                    assistant_content.append(
                                        {
                                            "type": "tool_use",
                                            "id": blk["id"],
                                            "name": blk["name"],
                                            "input": parsed_args,
                                        }
                                    )
                                    emitted_output = True
                                    yield make_tool_call(
                                        turn_id=tid,
                                        session_id=sid,
                                        call_id=blk["id"],
                                        name=blk["name"],
                                        arguments=parsed_args,
                                        origin="model_native",
                                        seq=_next_seq(),
                                    )
                            elif etype == "message_delta":
                                delta = chunk.get("delta") if isinstance(chunk.get("delta"), dict) else {}
                                if delta.get("stop_reason"):
                                    stop_reason = str(delta["stop_reason"])
                                usage = chunk.get("usage") if isinstance(chunk.get("usage"), dict) else {}
                                usage_snapshot.update({k: v for k, v in usage.items() if v is not None})
                            elif etype == "error":
                                err_obj = chunk.get("error") if isinstance(chunk.get("error"), dict) else {}
                                msg = str(err_obj.get("message") or "Anthropic stream error")
                                yield make_error(turn_id=tid, session_id=sid, message=msg, seq=_next_seq())
                                return

                        if active_blocks or not any(
                            b["type"] == "tool_use" or (b["type"] == "text" and b["text"].strip())
                            for b in assistant_content
                        ):
                            raise RequestRejected("Anthropic 返回空流或未闭合的内容块，保留上一份历史。")
                        st["messages"].append({"role": "assistant", "content": assistant_content})
                        if usage_snapshot:
                            yield make_provider_usage(
                                source="anthropic", usage=usage_snapshot, turn_id=tid, session_id=sid,
                                seq=_next_seq(),
                            )
                        prepared.commit()
                        yield make_turn_completed(
                            turn_id=tid,
                            session_id=sid,
                            stop_reason=stop_reason,
                            seq=_next_seq(),
                        )
                        session.touch()
                        return
                except httpx.TimeoutException as exc:
                    if (isinstance(exc, (httpx.ConnectTimeout, httpx.PoolTimeout))
                            and attempt < self._max_retries and not emitted_output):
                        attempt += 1
                        await asyncio.sleep(self._backoff_base * (2 ** (attempt - 1)))
                        continue
                    yield make_error(
                        turn_id=tid,
                        session_id=sid,
                        message=str(exc) or "Anthropic request timed out",
                        code="PROVIDER_TIMEOUT",
                        seq=_next_seq(),
                    )
                    return
                except httpx.RequestError as exc:
                    if attempt < self._max_retries and not emitted_output:
                        attempt += 1
                        await asyncio.sleep(self._backoff_base * (2 ** (attempt - 1)))
                        continue
                    yield make_error(
                        turn_id=tid,
                        session_id=sid,
                        message=str(exc) or "Anthropic connection error",
                        code="PROVIDER_UNAVAILABLE",
                        seq=_next_seq(),
                    )
                    return
        except RequestRejected as exc:
            yield make_error(turn_id=tid, session_id=sid, message=str(exc),
                             code="CONTEXT_EXPIRED", seq=_next_seq())
            return
        except asyncio.CancelledError:
            yield make_cancelled(turn_id=tid, session_id=sid, seq=_next_seq())
            return
        finally:
            if client is not None:
                pool.release(client)
            self._active_tasks.pop(hid, None)
