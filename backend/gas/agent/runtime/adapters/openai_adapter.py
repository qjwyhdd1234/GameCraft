"""OpenAI native ProviderAdapter supporting Responses API and Chat Completions SSE (Batch R3-A)."""

from __future__ import annotations

from .request_state import PreparedHistory, RequestRejected, build_native_body, record_image_dispatch
from ..turn_context import native_request
from ...models import parse_tool_arguments_json, resolve_api_effort

from .. import native_tool_schema as schema

import asyncio
import json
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


def _argument_fragment(value: Any) -> str:
    # Preserve explicit false, null and arrays for validation instead of treating them as missing.
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


class OpenAIProviderAdapter:
    """Transport-only adapter for `openai_responses` and `openai_chat` / `openai_compat`."""

    def __init__(
        self,
        *,
        provider_id: str = "openai",
        model_id: str = "gpt-4.1",
        protocol: str = "openai_responses",
        base_url: str = "https://api.openai.com/v1",
        api_key: str = "",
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
        self.protocol = protocol if protocol in ("openai_responses", "openai_chat") else "openai_responses"
        self.base_url = str(base_url or "https://api.openai.com/v1").rstrip("/")
        self._api_key = str(api_key or "")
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
            {
                "previous_response_id": None,
                "messages": [],
                "pending_tool_results": [],
            },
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
        hid = f"oai_{uuid.uuid4().hex[:12]}"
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
        st["pending_tool_results"].append(safe_payload)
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
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _build_request_body(
        self,
        session: ModelSessionHandle,
        request: ModelRequest,
        *, prepared: PreparedHistory | None = None,
    ) -> tuple[str, dict[str, Any]]:
        st = (prepared or PreparedHistory(self._state(session.handle_id))).state
        request = native_request(st, request)
        proto = session.binding.protocol or self.protocol
        tools = request.context_projection.get("tools") if isinstance(request.context_projection, dict) else None
        catalog = bool(tools and "providerName" in tools[0])
        context = schema.native_context(request.context_projection)
        model = session.binding.model_id or self.model_id
        effort = resolve_api_effort(self.provider_id, model, request.effort or session.binding.effort,
                                    protocol="openai_responses" if proto == "openai_responses" else "openai")
        if effort:
            request.wire_metrics["effectiveEffort"] = effort

        if proto == "openai_responses":
            url = f"{self.base_url}/responses"
            inputs: list[dict[str, Any]] = []
            if st["pending_tool_results"]:
                for tr in st["pending_tool_results"]:
                    inputs.append(
                        {
                            "type": "function_call_output",
                            "call_id": tr["callId"],
                            "output": json.dumps(tr, ensure_ascii=False),
                        }
                    )
                st["pending_tool_results"].clear()
            if request.user_text:
                inputs.append({"role": "user", "content": request.user_text})
            body: dict[str, Any] = {
                "model": model,
                "input": inputs,
                "stream": True,
            }
            if st["previous_response_id"]:
                body["previous_response_id"] = st["previous_response_id"]
            elif session.native_session_id and "recentHistory" not in request.context_projection:
                body["previous_response_id"] = session.native_session_id
            if context:
                body["instructions"] = context
            if isinstance(tools, list) and tools:
                body["tools"] = schema.to_openai_responses_tools(tools) if catalog else tools
            if effort:
                body["reasoning"] = {"effort": effort}
            if request.max_output_tokens:
                body["max_output_tokens"] = int(request.max_output_tokens)
            body["prompt_cache_key"] = schema.prompt_cache_key(request, body, context)
            return url, build_native_body(self, session.binding, body, st, request, "responses")

        # openai_chat / openai_compat
        url = f"{self.base_url}/chat/completions"
        if st["pending_tool_results"]:
            for tr in st["pending_tool_results"]:
                st["messages"].append(
                    {
                        "role": "tool",
                        "tool_call_id": tr["callId"],
                        "content": json.dumps(tr, ensure_ascii=False),
                    }
                )
            st["pending_tool_results"].clear()
        if request.user_text:
            st["messages"].append({"role": "user", "content": request.user_text})
        body = {
            "model": model,
            "messages": list(st["messages"]),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if isinstance(tools, list) and tools:
            body["tools"] = schema.to_openai_chat_tools(tools) if catalog else tools
        if context:
            body["messages"].insert(0, {"role": "system", "content": context})
        if effort:
            body["reasoning_effort"] = effort
        if request.max_output_tokens:
            body["max_completion_tokens" if effort else "max_tokens"] = int(request.max_output_tokens)
        body["prompt_cache_key"] = schema.prompt_cache_key(request, body, context)
        return url, build_native_body(self, session.binding, body, st, request, "openai")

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
        proto = session.binding.protocol or self.protocol

        yield make_session_started(
            turn_id=tid,
            session_id=sid,
            provider_id=session.binding.provider_id or self.provider_id,
            model_id=session.binding.model_id or self.model_id,
            protocol=proto,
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

        emitted_any_tool = False
        assistant_text_parts: list[str] = []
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
                                and not emitted_any_tool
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

                        # Parse SSE events incrementally
                        pending_fn_calls: dict[str, dict[str, Any]] = {}
                        chat_tool_calls: dict[int, dict[str, Any]] = {}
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
                            if raw_data == "[DONE]":
                                break
                            try:
                                chunk = json.loads(raw_data)
                            except Exception:
                                continue
                            if not isinstance(chunk, dict):
                                continue

                            if proto == "openai_responses":
                                etype = str(chunk.get("type") or event_name or "")
                                if etype == "response.created":
                                    rid = str((chunk.get("response") or {}).get("id") or "")
                                    if rid:
                                        st["previous_response_id"] = rid
                                elif etype == "response.output_text.delta":
                                    delta = str(chunk.get("delta") or "")
                                    if delta:
                                        assistant_text_parts.append(delta)
                                        yield make_text_delta(turn_id=tid, session_id=sid, text=delta, seq=_next_seq())
                                elif etype == "response.output_item.added":
                                    item = chunk.get("item") if isinstance(chunk.get("item"), dict) else {}
                                    if item.get("type") == "function_call":
                                        iid = str(item.get("id") or chunk.get("item_id") or "")
                                        pending_fn_calls[iid] = {
                                            "call_id": str(item.get("call_id") or iid or f"call_{uuid.uuid4().hex[:8]}"),
                                            "name": str(item.get("name") or ""),
                                            "arguments": _argument_fragment(item.get("arguments", "")),
                                        }
                                elif etype == "response.function_call_arguments.delta":
                                    iid = str(chunk.get("item_id") or "")
                                    if iid in pending_fn_calls:
                                        pending_fn_calls[iid]["arguments"] += _argument_fragment(chunk.get("delta"))
                                elif etype == "response.output_item.done":
                                    item = chunk.get("item") if isinstance(chunk.get("item"), dict) else {}
                                    if item.get("type") == "function_call":
                                        iid = str(item.get("id") or chunk.get("item_id") or "")
                                        rec = pending_fn_calls.pop(iid, {})
                                        cid = str(item.get("call_id") or rec.get("call_id") or f"call_{uuid.uuid4().hex[:8]}")
                                        fname = str(item.get("name") or rec.get("name") or "")
                                        raw_args = _argument_fragment(item.get("arguments", "")) or rec.get("arguments")
                                        emitted_any_tool = True
                                        stop_reason = "tool_calls"
                                        yield make_tool_call(
                                            turn_id=tid,
                                            session_id=sid,
                                            call_id=cid,
                                            name=fname,
                                            arguments=parse_tool_arguments_json(raw_args),
                                            origin="model_native",
                                            seq=_next_seq(),
                                        )
                                elif etype == "response.completed":
                                    resp_obj = chunk.get("response") if isinstance(chunk.get("response"), dict) else {}
                                    rid = str(resp_obj.get("id") or "")
                                    if rid:
                                        st["previous_response_id"] = rid
                                    usage = resp_obj.get("usage") if isinstance(resp_obj.get("usage"), dict) else {}
                                    if usage:
                                        yield make_provider_usage(
                                            source="openai", usage=usage, turn_id=tid, session_id=sid,
                                            seq=_next_seq(),
                                        )
                                    if not emitted_any_tool and not any(t.strip() for t in assistant_text_parts):
                                        # Some gateways include public text only in the terminal event.
                                        from ...models import extract_responses_output

                                        text, _, _ = extract_responses_output(resp_obj)
                                        if not text:
                                            raise RequestRejected("Responses 返回空流，保留上一份历史。")
                                        assistant_text_parts.append(text)
                                        yield make_text_delta(turn_id=tid, session_id=sid, text=text, seq=_next_seq())
                                    st["_response_tokens"] = int(usage.get("total_tokens") or (
                                        int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)))
                                    prepared.commit()
                                    session.native_session_id = st["previous_response_id"]
                                    yield make_turn_completed(
                                        turn_id=tid,
                                        session_id=sid,
                                        stop_reason=stop_reason,
                                        seq=_next_seq(),
                                    )
                                    session.touch()
                                    return
                                elif etype == "error":
                                    err_obj = chunk.get("error") if isinstance(chunk.get("error"), dict) else {}
                                    msg = str(err_obj.get("message") or chunk.get("message") or "OpenAI stream error")
                                    yield make_error(turn_id=tid, session_id=sid, message=msg, seq=_next_seq())
                                    return
                            else:
                                # openai_chat SSE format
                                usage = chunk.get("usage") if isinstance(chunk.get("usage"), dict) else None
                                if usage:
                                    yield make_provider_usage(
                                        source="openai", usage=usage, turn_id=tid, session_id=sid,
                                        seq=_next_seq(),
                                    )
                                choices = chunk.get("choices") or []
                                if not choices:
                                    continue
                                ch0 = choices[0] if isinstance(choices[0], dict) else {}
                                delta = ch0.get("delta") if isinstance(ch0.get("delta"), dict) else {}
                                if delta.get("content"):
                                    txt = str(delta["content"])
                                    assistant_text_parts.append(txt)
                                    yield make_text_delta(turn_id=tid, session_id=sid, text=txt, seq=_next_seq())
                                for tc in delta.get("tool_calls") or []:
                                    if not isinstance(tc, dict):
                                        continue
                                    idx = int(tc.get("index") or 0)
                                    rec = chat_tool_calls.setdefault(idx, {"call_id": "", "name": "", "arguments": ""})
                                    if tc.get("id"):
                                        rec["call_id"] = str(tc["id"])
                                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                                    if fn.get("name"):
                                        rec["name"] += str(fn["name"])
                                    if "arguments" in fn:
                                        rec["arguments"] += _argument_fragment(fn["arguments"])
                                finish = ch0.get("finish_reason")
                                if finish:
                                    stop_reason = str(finish)

                        # Flush remaining chat tool_calls
                        if proto != "openai_responses" and chat_tool_calls:
                            assistant_msg: dict[str, Any] = {
                                "role": "assistant",
                                "content": "".join(assistant_text_parts) or None,
                                "tool_calls": [],
                            }
                            for idx in sorted(chat_tool_calls.keys()):
                                rec = chat_tool_calls[idx]
                                cid = rec["call_id"] or f"call_{uuid.uuid4().hex[:8]}"
                                assistant_msg["tool_calls"].append(
                                    {
                                        "id": cid,
                                        "type": "function",
                                        "function": {"name": rec["name"], "arguments": rec["arguments"] or "{}"},
                                    }
                                )
                                emitted_any_tool = True
                                yield make_tool_call(
                                    turn_id=tid,
                                    session_id=sid,
                                    call_id=cid,
                                    name=rec["name"],
                                    arguments=parse_tool_arguments_json(rec["arguments"]),
                                    origin="model_native",
                                    seq=_next_seq(),
                                )
                            st["messages"].append(assistant_msg)
                        elif proto != "openai_responses" and assistant_text_parts:
                            st["messages"].append({"role": "assistant", "content": "".join(assistant_text_parts)})

                        if proto == "openai_responses":
                            raise RequestRejected("Responses 未收到完成事件，保留上一份历史。")
                        if not chat_tool_calls and not any(t.strip() for t in assistant_text_parts):
                            raise RequestRejected("Chat 返回空流，保留上一份历史。")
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
                            and attempt < self._max_retries and not emitted_any_tool and not assistant_text_parts):
                        attempt += 1
                        await asyncio.sleep(self._backoff_base * (2 ** (attempt - 1)))
                        continue
                    yield make_error(
                        turn_id=tid,
                        session_id=sid,
                        message=str(exc) or "OpenAI request timed out",
                        code="PROVIDER_TIMEOUT",
                        seq=_next_seq(),
                    )
                    return
                except httpx.RequestError as exc:
                    if attempt < self._max_retries and not emitted_any_tool and not assistant_text_parts:
                        attempt += 1
                        await asyncio.sleep(self._backoff_base * (2 ** (attempt - 1)))
                        continue
                    yield make_error(
                        turn_id=tid,
                        session_id=sid,
                        message=str(exc) or "OpenAI connection error",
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
