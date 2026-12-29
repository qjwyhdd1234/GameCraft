"""JSON compatibility ProviderAdapter wrapping existing `Provider.ask()` (Batch R3-B)."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, AsyncIterator

from ..contracts import Decision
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
    strip_sensitive_payload,
)
from ..provider_events import (
    ModelEvent,
    make_cancelled,
    make_error,
    make_provider_usage,
    make_session_started,
    make_text_delta,
    make_tool_call,
    make_turn_completed,
    make_turn_started,
    make_usage,
)

_DEFAULT_COMPAT_SYSTEM = (
    "You are GameCraft's game development assistant. Respond with exactly one raw JSON object: "
    '{"kind":"observe","tool":"...","args":{}} or '
    '{"kind":"call","tool":"...","args":{}} or '
    '{"kind":"finish","message":"..."}.'
)


def _decision_issue(exc: Exception) -> tuple[str, str]:
    """Preserve structured Decision.parse error semantics without echoing raw model text."""
    if isinstance(exc, json.JSONDecodeError):
        return (
            "DECISION_JSON",
            f"JSON 语法错误，行 {exc.lineno} 列 {exc.colno}。检查引号、换行转义和闭合。",
        )
    return {
        "重复字段": ("DECISION_DUPLICATE", "同一个 JSON 对象中不能有重复字段。"),
        "未知的决策字段": ("DECISION_FIELDS", "只使用契约列出的顶层字段，工具参数应放入 args。"),
        "缺少工具名": ("DECISION_TOOL", "单项工具请求应指定 tool。"),
        "goals 条目缺少 id/target/effect": ("DECISION_GOALS", "每个目标都需要 id、target 和 effect。"),
        "observe 不能同时指定 tool/args 与 calls": (
            "DECISION_BATCH",
            "观察请求仅选用 calls 或 tool 与 args 其中一种形式。",
        ),
    }.get(str(exc), ("DECISION_SCHEMA", "决策对象未通过结构校验，检查 kind 对应的字段和类型。"))


def _extract_usage(resp: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    norm = resp.get("usage_normalized")
    raw = resp.get("usage")
    src = norm if isinstance(norm, dict) and norm else (raw if isinstance(raw, dict) else {})
    if not src:
        return None, None, None

    def _pick(*keys: str) -> int | None:
        for k in keys:
            val = src.get(k)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
        return None

    return (
        _pick("inputTokens", "input_tokens", "prompt_tokens", "promptTokenCount"),
        _pick("outputTokens", "output_tokens", "completion_tokens", "candidatesTokenCount"),
        _pick("cacheReadTokens", "cache_read_tokens", "cached_tokens", "cache_read_input_tokens"),
    )


_NORMALIZED_USAGE_KEYS: frozenset[str] = frozenset(
    {"inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "thinkingTokens", "totalTokens"}
)


def _extract_usage_event(
    resp: dict[str, Any],
    *,
    source: str,
    turn_id: str,
    session_id: str,
    seq: int,
) -> ModelEvent | None:
    """Build a complete model_usage event without double-counting already-normalized dicts."""
    norm = resp.get("usage_normalized")
    raw = resp.get("usage")
    has_norm = isinstance(norm, dict) and bool(norm)
    has_raw = isinstance(raw, dict) and bool(raw)
    if not has_norm and not has_raw:
        return None

    def _pick(src: dict[str, Any], *keys: str) -> int | None:
        for k in keys:
            val = src.get(k)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                return val
        return None

    def _from_normalized(src: dict[str, Any], fallback_raw: dict[str, Any] | None) -> ModelEvent | None:
        in_tok = _pick(src, "inputTokens", "input_tokens", "prompt_tokens", "promptTokenCount")
        out_tok = _pick(src, "outputTokens", "output_tokens", "completion_tokens", "candidatesTokenCount")
        cache_tok = _pick(
            src,
            "cacheReadTokens",
            "cache_read_tokens",
            "cached_tokens",
            "cache_read_input_tokens",
            "cachedContentTokenCount",
        )
        cache_write_tok = _pick(
            src,
            "cacheWriteTokens",
            "cache_write_tokens",
            "cache_creation_input_tokens",
        )
        thinking_tok = _pick(
            src,
            "thinkingTokens",
            "thinking_tokens",
            "invisible_tokens",
            "reasoning_output_tokens",
            "reasoning_tokens",
            "thoughtsTokenCount",
        )
        total_tok = _pick(src, "totalTokens", "total_tokens", "totalTokenCount")
        if total_tok is None and isinstance(fallback_raw, dict):
            total_tok = _pick(fallback_raw, "totalTokens", "total_tokens", "totalTokenCount")
        if all(
            v is None
            for v in (in_tok, out_tok, cache_tok, cache_write_tok, thinking_tok, total_tok)
        ):
            return None
        ev = make_usage(
            turn_id=turn_id,
            session_id=session_id,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cache_read_tokens=cache_tok,
            seq=seq,
        )
        if cache_write_tok is not None:
            ev.payload["cacheWriteTokens"] = cache_write_tok
        if thinking_tok is not None:
            ev.payload["thinkingTokens"] = thinking_tok
        if total_tok is not None:
            ev.payload["totalTokens"] = total_tok
        return ev

    if has_norm:
        return _from_normalized(norm, raw if has_raw else None)

    assert isinstance(raw, dict)
    if any(k in _NORMALIZED_USAGE_KEYS for k in raw):
        return _from_normalized(raw, None)

    ev = make_provider_usage(
        source=str(resp.get("usage_source") or source or "generic"),
        usage=raw,
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
    )
    if all(v is None for v in ev.payload.values()):
        return None
    return ev


def _build_compat_prompt(
    request: ModelRequest,
    pending_tool_results: list[dict[str, Any]],
) -> str:
    parts: list[str] = []
    if request.context_projection:
        safe_ctx = strip_sensitive_payload(request.context_projection)
        parts.append(
            "[context]\n" + json.dumps(safe_ctx, ensure_ascii=False, separators=(",", ":"))
        )
    if pending_tool_results:
        parts.append(
            "[tool_results]\n"
            + json.dumps(pending_tool_results, ensure_ascii=False, separators=(",", ":"))
        )
    if request.user_text:
        parts.append(request.user_text)
    return "\n\n".join(parts) if parts else ""


class JsonCompatProviderAdapter:
    """Transport-only adapter bridging existing single-JSON `Provider.ask()` protocol."""

    def __init__(
        self,
        *,
        provider_id: str = "json_compat",
        model_id: str = "",
        effort: str | None = None,
        system_prompt: str = "",
        engine_cfg: dict[str, Any] | None = None,
        channel_cfg: dict[str, Any] | None = None,
        api_capabilities: dict[str, Any] | None = None,
        fallback_provider: Any = None,
    ) -> None:
        self.provider_id = provider_id
        self.model_id = model_id
        self.protocol = "json_compat"
        self._effort = effort
        self._system_prompt = system_prompt or _DEFAULT_COMPAT_SYSTEM
        self._engine_cfg = dict(engine_cfg or {})
        self._channel_cfg = dict(channel_cfg or {})
        self._api_capabilities = (
            dict(api_capabilities) if isinstance(api_capabilities, dict) else None
        )
        self._fallback_provider = fallback_provider

        self._session_state: dict[str, dict[str, Any]] = {}
        self._cancel_reasons: dict[str, str] = {}
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}

    def _state(self, handle_id: str) -> dict[str, Any]:
        return self._session_state.setdefault(
            handle_id,
            {"pending_tool_results": []},
        )

    def _resolve_provider(self, session: ModelSessionHandle) -> Any:
        if self._fallback_provider is not None:
            return self._fallback_provider
        from ..providers import Provider

        prov_id = session.binding.provider_id or self.provider_id
        model_id = session.binding.model_id or self.model_id
        effort = session.binding.effort or self._effort or ""
        self._fallback_provider = Provider(self._engine_cfg, prov_id, model_id, effort)
        return self._fallback_provider

    async def discover(self, request: ProviderDiscoveryRequest) -> ProviderCapabilities:
        eff_req = ProviderDiscoveryRequest(
            provider_id=request.provider_id or self.provider_id,
            model_id=request.model_id or self.model_id,
            protocol="json_compat",
            engine_cfg=request.engine_cfg or self._engine_cfg,
            channel_cfg=request.channel_cfg or self._channel_cfg,
            api_capabilities=(
                request.api_capabilities
                if request.api_capabilities is not None
                else self._api_capabilities
            ),
        )
        return discover_provider_capabilities(eff_req)

    async def open_session(self, binding: ModelBinding) -> ModelSessionHandle:
        hid = f"jsc_{uuid.uuid4().hex[:12]}"
        handle = ModelSessionHandle(
            handle_id=hid,
            binding=binding,
            project_id=str(self._channel_cfg.get("projectId") or ""),
            gamecraft_session_id=str(binding.session_id or ""),
            engine_kind=str(self._channel_cfg.get("engineKind") or ""),
            native_session_id=None,
            reused=False,
        )
        self._state(hid)
        return handle

    async def submit_tool_result(
        self,
        session: ModelSessionHandle,
        result: ToolResultEnvelope,
    ) -> None:
        state = self._state(session.handle_id)
        state["pending_tool_results"].append(result.to_model_payload())
        session.touch()

    async def cancel(self, session: ModelSessionHandle, reason: str) -> None:
        hid = session.handle_id
        self._cancel_reasons[hid] = str(reason or "user_cancelled")
        task = self._active_tasks.get(hid)
        if task is not None and not task.done():
            task.cancel()

    async def close(self, session: ModelSessionHandle) -> None:
        hid = session.handle_id
        task = self._active_tasks.pop(hid, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass
        session.closed = True
        self._cancel_reasons.pop(hid, None)
        self._session_state.pop(hid, None)

    async def run_turn(
        self,
        session: ModelSessionHandle,
        request: ModelRequest,
    ) -> AsyncIterator[ModelEvent]:
        hid = session.handle_id
        turn_id = request.turn_id
        gc_sid = request.session_id or session.gamecraft_session_id
        seq = 0

        def _next_seq() -> int:
            nonlocal seq
            seq += 1
            return seq

        if session.closed:
            yield make_error(
                turn_id=turn_id,
                session_id=gc_sid,
                message="JSON compat session is closed.",
                code="SESSION_INVALID",
                seq=_next_seq(),
            )
            return

        state = self._state(hid)
        session.touch()
        eff_model = str(session.binding.model_id or self.model_id or "").strip()
        eff_effort = request.effort if request.effort is not None else session.binding.effort

        yield make_session_started(
            turn_id=turn_id,
            session_id=gc_sid,
            provider_id=session.binding.provider_id or self.provider_id,
            model_id=eff_model,
            protocol=self.protocol,
            reused=False,
            seq=_next_seq(),
        )
        yield make_turn_started(
            turn_id=turn_id,
            session_id=gc_sid,
            effort=eff_effort,
            tool_mode="compat_json",
            seq=_next_seq(),
        )

        pre_cancel = self._cancel_reasons.pop(hid, None)
        if pre_cancel is not None:
            yield make_cancelled(
                turn_id=turn_id,
                session_id=gc_sid,
                reason=pre_cancel,
                seq=_next_seq(),
            )
            return

        pending_results = list(state["pending_tool_results"])
        state["pending_tool_results"].clear()
        prompt = _build_compat_prompt(request, pending_results)

        provider = self._resolve_provider(session)
        task = asyncio.create_task(provider.ask(self._system_prompt, prompt))
        self._active_tasks[hid] = task

        try:
            try:
                resp = await task
            except asyncio.CancelledError:
                reason = self._cancel_reasons.pop(hid, None) or "user_cancelled"
                yield make_cancelled(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    reason=reason,
                    seq=_next_seq(),
                )
                return
            except Exception as exc:
                err_cat = classify_runtime_error(exc)
                yield make_error(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    message=str(exc),
                    code=err_cat,
                    seq=_next_seq(),
                )
                return

            cancel_after = self._cancel_reasons.pop(hid, None)
            if cancel_after is not None:
                yield make_cancelled(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    reason=cancel_after,
                    seq=_next_seq(),
                )
                return

            resp_dict = resp if isinstance(resp, dict) else {"text": str(resp or "")}
            usage_event = _extract_usage_event(
                resp_dict,
                source=str(resp_dict.get("usage_source") or self.provider_id or "generic"),
                turn_id=turn_id,
                session_id=gc_sid,
                seq=seq + 1,
            )
            if usage_event is not None:
                usage_event.seq = _next_seq()
                yield usage_event

            raw_text = str(resp_dict.get("text") or "")
            try:
                decision = Decision.parse(raw_text)
            except Exception as exc:
                code, hint = _decision_issue(exc)
                yield ModelEvent(
                    type="model_error",
                    turn_id=turn_id,
                    session_id=gc_sid,
                    seq=_next_seq(),
                    payload={
                        "errorCategory": "MODEL_OUTPUT_INVALID",
                        "errorCode": code,
                        "message": hint,
                    },
                )
                return

            if decision.kind == "observe":
                if decision.calls:
                    for idx, entry in enumerate(decision.calls):
                        yield make_tool_call(
                            turn_id=turn_id,
                            session_id=gc_sid,
                            call_id=f"jcall_{turn_id}_{idx}_{uuid.uuid4().hex[:6]}",
                            name=str(entry["tool"]),
                            arguments=dict(entry.get("args") or {}),
                            origin="model_json",
                            seq=_next_seq(),
                        )
                else:
                    yield make_tool_call(
                        turn_id=turn_id,
                        session_id=gc_sid,
                        call_id=f"jcall_{turn_id}_{uuid.uuid4().hex[:8]}",
                        name=decision.tool,
                        arguments=dict(decision.args or {}),
                        origin="model_json",
                        seq=_next_seq(),
                    )
                yield make_turn_completed(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    stop_reason="tool_use",
                    seq=_next_seq(),
                )
                return

            if decision.kind == "call":
                yield make_tool_call(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    call_id=f"jcall_{turn_id}_{uuid.uuid4().hex[:8]}",
                    name=decision.tool,
                    arguments=dict(decision.args or {}),
                    origin="model_json",
                    seq=_next_seq(),
                )
                yield make_turn_completed(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    stop_reason="tool_use",
                    seq=_next_seq(),
                )
                return

            # finish / clarify / propose
            if decision.message:
                yield make_text_delta(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    text=decision.message,
                    seq=_next_seq(),
                )
            yield make_turn_completed(
                turn_id=turn_id,
                session_id=gc_sid,
                stop_reason="end_turn",
                seq=_next_seq(),
            )
        finally:
            self._active_tasks.pop(hid, None)
            if not task.done():
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
