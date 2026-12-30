"""Gemini native SSE (`streamGenerateContent?alt=sse`) ProviderAdapter (Batch R3-A)."""

from __future__ import annotations

from .request_state import PreparedHistory, RequestRejected, build_native_body, record_image_dispatch
from ..turn_context import native_request
from ...models import TOOL_ARG_PARSE_ERROR_KEY, resolve_api_effort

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


class GeminiProviderAdapter:
    """Transport-only adapter for Gemini native `streamGenerateContent?alt=sse`."""

    def __init__(
        self,
        *,
        provider_id: str = "gemini",
        model_id: str = "gemini-3.8-flash",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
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
        self.protocol = "gemini_native"
        self.base_url = str(base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        if self.base_url == "https://generativelanguage.googleapis.com":
            self.base_url += "/v1beta"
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
            {"contents": [], "pending_fn_responses": [], "call_id_to_name": {}, "provider_ids": set()},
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
        hid = f"gem_{uuid.uuid4().hex[:12]}"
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
        fn_name = st["call_id_to_name"].get(safe_payload["callId"], safe_payload["callId"])
        st["pending_fn_responses"].append(
            {
                "functionResponse": {
                    **({"id": result.call_id} if result.call_id in st["provider_ids"] else {}),
                    "name": fn_name,
                    "response": safe_payload,
                }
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
        }
        if self._api_key:
            headers["x-goog-api-key"] = self._api_key
        return headers

    def _build_request_body(
        self,
        session: ModelSessionHandle,
        request: ModelRequest,
        *, prepared: PreparedHistory | None = None,
    ) -> tuple[str, dict[str, Any]]:
        st = (prepared or PreparedHistory(self._state(session.handle_id))).state
        request = native_request(st, request)
        if st["pending_fn_responses"]:
            st["contents"].append({"role": "user", "parts": list(st["pending_fn_responses"])})
            st["pending_fn_responses"].clear()
        if request.user_text:
            st["contents"].append({"role": "user", "parts": [{"text": request.user_text}]})

        model = session.binding.model_id or self.model_id
        url = f"{self.base_url}/models/{model}:streamGenerateContent?alt=sse"
        body: dict[str, Any] = {
            "contents": list(st["contents"]),
        }
        proj = request.context_projection if isinstance(request.context_projection, dict) else {}
        context = schema.native_context(proj)
        if context:
            body["systemInstruction"] = {"parts": [{"text": context}]}
        tools = proj.get("tools")
        if isinstance(tools, list) and tools:
            if "providerName" in tools[0]:
                body["tools"] = schema.to_gemini_tools(tools)
            elif isinstance(tools[0], dict) and "functionDeclarations" in tools[0]:
                body["tools"] = tools
            else:
                body["tools"] = [{"functionDeclarations": tools}]
        gen_cfg: dict[str, Any] = {}
        if request.max_output_tokens:
            gen_cfg["maxOutputTokens"] = int(request.max_output_tokens)
        effort = resolve_api_effort(self.provider_id, model, request.effort or session.binding.effort,
                                    protocol="gemini")
        leaf = model.lower().rsplit("/", 1)[-1]
        if effort in ("low", "medium", "high"):
            if leaf.startswith(("gemini-2.5-pro", "gemini-2.5-flash")):
                budget = {"low": 1024, "medium": 2048, "high": 4096}[effort]
                gen_cfg["thinkingConfig"] = {"thinkingBudget": budget}
            elif leaf.startswith(("gemini-3", "gemini-4")):
                if leaf.startswith("gemini-3-pro") and effort == "medium":
                    effort = "high"
                gen_cfg["thinkingConfig"] = {"thinkingLevel": effort.upper()}
        if "thinkingConfig" in gen_cfg:
            request.wire_metrics["effectiveEffort"] = effort
        if gen_cfg:
            body["generationConfig"] = gen_cfg
        return url, build_native_body(self, session.binding, body, st, request, "gemini")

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

                        model_parts: list[dict[str, Any]] = []
                        usage_snapshot = {}
                        stop_reason = "end_turn"

                        async for line in resp.aiter_lines():
                            if cancel_ev.is_set():
                                yield make_cancelled(turn_id=tid, session_id=sid, seq=_next_seq())
                                return
                            if not line or not line.startswith("data:"):
                                continue
                            raw_data = line[5:].strip()
                            if not raw_data or raw_data == "[DONE]":
                                continue
                            try:
                                chunk = json.loads(raw_data)
                            except Exception:
                                continue
                            if not isinstance(chunk, dict):
                                continue

                            if isinstance(chunk.get("error"), dict):
                                msg = str(chunk["error"].get("message") or "Gemini stream error")
                                yield make_error(turn_id=tid, session_id=sid, message=msg, seq=_next_seq())
                                return

                            usage = chunk.get("usageMetadata") if isinstance(chunk.get("usageMetadata"), dict) else None
                            if usage:
                                usage_snapshot.update({k: v for k, v in usage.items() if v is not None})

                            for cand in chunk.get("candidates") or []:
                                if not isinstance(cand, dict):
                                    continue
                                if cand.get("finishReason"):
                                    stop_reason = str(cand["finishReason"]).lower()
                                content = cand.get("content") if isinstance(cand.get("content"), dict) else {}
                                for part in content.get("parts") or []:
                                    if not isinstance(part, dict):
                                        continue
                                    if part.get("thought") is True:
                                        if part.get("thoughtSignature"):
                                            model_parts.append(dict(part))  # private replay only
                                        continue
                                    if "text" in part and part["text"]:
                                        txt = str(part["text"])
                                        emitted_output = True  # retries would duplicate already streamed text
                                        model_parts.append(dict(part))
                                        yield make_text_delta(turn_id=tid, session_id=sid, text=txt, seq=_next_seq())
                                    elif isinstance(part.get("functionCall"), dict):
                                        fc = part["functionCall"]
                                        fname = str(fc.get("name") or "")
                                        fargs = fc.get("args", {})
                                        if not isinstance(fargs, dict):
                                            fargs = {TOOL_ARG_PARSE_ERROR_KEY: "Expected functionCall.args object"}
                                        cid = str(fc.get("id") or f"gem_call_{uuid.uuid4().hex[:8]}")
                                        st["call_id_to_name"][cid] = fname
                                        if fc.get("id"):
                                            st["provider_ids"].add(cid)
                                        model_parts.append(dict(part))
                                        emitted_output = True
                                        stop_reason = "tool_calls"
                                        yield make_tool_call(
                                            turn_id=tid,
                                            session_id=sid,
                                            call_id=cid,
                                            name=fname,
                                            arguments=fargs,
                                            origin="model_native",
                                            seq=_next_seq(),
                                        )
                                    elif part.get("thoughtSignature"):
                                        model_parts.append(dict(part))

                        if not any(not p.get("thought") and (str(p.get("text") or "").strip()
                                   or p.get("functionCall")) for p in model_parts):
                            raise RequestRejected("Gemini 返回空流，保留上一份历史。")
                        st["contents"].append({"role": "model", "parts": model_parts})
                        if usage_snapshot:
                            yield make_provider_usage(
                                source="gemini", usage=usage_snapshot, turn_id=tid, session_id=sid,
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
                    # A read timeout may follow minutes of paid generation. Only
                    # retry timeouts that occurred before dispatching the POST.
                    if (isinstance(exc, (httpx.ConnectTimeout, httpx.PoolTimeout))
                            and attempt < self._max_retries and not emitted_output):
                        attempt += 1
                        await asyncio.sleep(self._backoff_base * (2 ** (attempt - 1)))
                        continue
                    yield make_error(
                        turn_id=tid,
                        session_id=sid,
                        message=str(exc) or "Gemini request timed out",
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
                        message=str(exc) or "Gemini connection error",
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
