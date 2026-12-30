"""Antigravity (`cli_agy`) persistent CLI session ProviderAdapter (Batch R3-B).

Also provides the shared `_CliSessionAdapterBase` reused by `cli_codex_adapter.py`
so CLI session handling, emit->ModelEvent bridging, cancellation, error
classification, and telemetry remain consistent across CLI providers.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from ..provider_adapter import ModelSessionHandle
from ..turn_directory import TurnDirectory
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
    make_status,
    make_text_delta,
    make_turn_completed,
    make_turn_started,
    make_usage,
)

CliRunner = Callable[..., Awaitable[dict[str, Any]]]

_SESSION_INVALID_RE = re.compile(
    r"(?:session|conversation|thread).{0,24}(?:not\s+found|expired|invalid|unknown|missing)"
    r"|invalid[_\s-]?session"
    r"|会话(?:不存在|已失效|过期|无效)",
    re.IGNORECASE,
)
_QUOTA_RE = re.compile(
    r"insufficient[_\s-]?quota|quota\s*exceed|usage\s*limit|credits?|resource[_\s-]?exhausted"
    r"|billing|额度用尽|额度不足|配额",
    re.IGNORECASE,
)
_RATE_LIMIT_RE = re.compile(
    r"rate[_\s-]?limit|too\s+many\s+requests|\b429\b|throttl|请求受限|请求过于频繁",
    re.IGNORECASE,
)
_AUTH_RE = re.compile(
    r"unauthorized|unauthenticated|invalid[_\s-]?api[_\s-]?key|\b401\b|\b403\b"
    r"|not\s+logged\s+in|auth(?:entication)?\s+fail|refresh[_\s-]?token"
    r"|登录失效|登录不可用|未登录|无权限|认证失败",
    re.IGNORECASE,
)
_TIMEOUT_RE = re.compile(
    r"timed?\s*out|timeout|deadline[_\s-]?exceeded|gateway\s+timeout|超时",
    re.IGNORECASE,
)


def classify_cli_error(
    result: dict[str, Any] | None,
    message: str = "",
) -> str:
    """Classify CLI exit/error payloads into standard ERROR_CATEGORIES."""
    r = result if isinstance(result, dict) else {}
    if r.get("timed_out"):
        return "PROVIDER_TIMEOUT"

    raw_code = str(r.get("error_code") or r.get("errorCode") or r.get("code") or "").strip()
    raw_status = r.get("status_code") if "status_code" in r else r.get("statusCode")
    status_int: int | None = None
    if isinstance(raw_status, int) and not isinstance(raw_status, bool):
        status_int = raw_status

    combined = " ".join(
        part
        for part in (
            str(message or ""),
            str(r.get("error") or ""),
            str(r.get("stderr") or ""),
            str(r.get("text") or ""),
        )
        if part
    )

    if raw_code:
        cat = classify_runtime_error(combined, code=raw_code, status_code=status_int)
        if cat != "TOOL_EXECUTION_FAILED":
            return cat

    if status_int is not None:
        cat = classify_runtime_error(combined, status_code=status_int)
        if cat != "TOOL_EXECUTION_FAILED":
            return cat

    if _SESSION_INVALID_RE.search(combined):
        return "SESSION_INVALID"
    if _TIMEOUT_RE.search(combined):
        return "PROVIDER_TIMEOUT"
    if _QUOTA_RE.search(combined):
        return "PROVIDER_QUOTA"
    if _RATE_LIMIT_RE.search(combined):
        return "PROVIDER_RATE_LIMIT"
    if _AUTH_RE.search(combined):
        return "PROVIDER_AUTH"

    cat = classify_runtime_error(combined, status_code=status_int)
    if cat == "TOOL_EXECUTION_FAILED":
        return "PROVIDER_UNAVAILABLE"
    return cat


def _extract_usage_counts(result: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    norm = result.get("usage_normalized")
    raw = result.get("usage")
    src = norm if isinstance(norm, dict) and norm else (raw if isinstance(raw, dict) else {})
    if not src:
        return None, None, None

    def _pick(*keys: str) -> int | None:
        for k in keys:
            val = src.get(k)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
        return None

    in_tok = _pick("inputTokens", "input_tokens", "prompt_tokens", "promptTokenCount")
    out_tok = _pick("outputTokens", "output_tokens", "completion_tokens", "candidatesTokenCount")
    cache_tok = _pick(
        "cacheReadTokens",
        "cache_read_tokens",
        "cached_tokens",
        "cache_read_input_tokens",
        "cachedContentTokenCount",
    )
    return in_tok, out_tok, cache_tok


_NORMALIZED_USAGE_KEYS: frozenset[str] = frozenset(
    {"inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "thinkingTokens", "totalTokens"}
)


def _extract_usage_event(
    result: dict[str, Any],
    *,
    source: str,
    turn_id: str,
    session_id: str,
    seq: int,
) -> ModelEvent | None:
    """Build a complete model_usage event without double-counting already-normalized dicts."""
    norm = result.get("usage_normalized")
    raw = result.get("usage")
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
        source=str(result.get("usage_source") or source or "generic"),
        usage=raw,
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
    )
    if all(v is None for v in ev.payload.values()):
        return None
    return ev


def _map_cli_status_code(raw_ev: dict[str, Any]) -> str:
    code = str(raw_ev.get("statusCode") or raw_ev.get("code") or "").strip().lower()
    if code in (
        "connecting",
        "resuming_session",
        "analyzing",
        "reading_scene",
        "reading_project",
        "executing_tool",
        "verifying_result",
        "retrying",
        "stopping",
        "idle",
    ):
        return code
    text = str(raw_ev.get("text") or raw_ev.get("message") or "").lower()
    if any(k in text for k in ("恢复", "resume")):
        return "resuming_session"
    if any(k in text for k in ("重试", "retry")):
        return "retrying"
    if any(k in text for k in ("停止", "stop")):
        return "stopping"
    if any(k in text for k in ("验证", "verify")):
        return "verifying_result"
    if any(k in text for k in ("执行", "tool", "运行")):
        return "executing_tool"
    if any(k in text for k in ("场景", "scene")):
        return "reading_scene"
    if any(k in text for k in ("工程", "project")):
        return "reading_project"
    return "analyzing"


def _build_cli_prompt(
    request: ModelRequest,
    pending_tool_results: list[dict[str, Any]],
) -> str:
    parts: list[str] = []
    if request.context_projection:
        safe_ctx = strip_sensitive_payload(request.context_projection)
        from ..turn_context import serialize_model_payload
        parts.append("[context]\n" + serialize_model_payload(safe_ctx))
    if pending_tool_results:
        parts.append(
            "[tool_results]\n"
            + json.dumps(pending_tool_results, ensure_ascii=False, separators=(",", ":"))
        )
    if request.user_text:
        parts.append(request.user_text)
    return "\n\n".join(parts) if parts else ""


def _sec_to_ms(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return round(float(value) * 1000.0, 3)
    return None


class _CliSessionAdapterBase:
    """Shared transport-only adapter base for resumable local CLI providers."""

    def __init__(
        self,
        *,
        cli_provider: str,
        provider_id: str,
        model_id: str = "",
        handle_prefix: str = "cli",
        engine_cfg: dict[str, Any] | None = None,
        channel_cfg: dict[str, Any] | None = None,
        api_capabilities: dict[str, Any] | None = None,
        runner: CliRunner | None = None,
        micro_fast: bool = False,
        mode: str = "agent",
        timeout: int = 360,
    ) -> None:
        self._cli_provider = cli_provider
        self.provider_id = provider_id
        self.model_id = model_id
        self.protocol = "cli_session"
        self._handle_prefix = handle_prefix
        self._engine_cfg = dict(engine_cfg or {})
        self._channel_cfg = dict(channel_cfg or {})
        self._api_capabilities = (
            dict(api_capabilities) if isinstance(api_capabilities, dict) else None
        )
        self._runner = runner
        self._micro_fast = bool(micro_fast)
        self._mode = str(mode or "agent")
        self._timeout = max(15, int(timeout or 360))

        self._session_state: dict[str, dict[str, Any]] = {}
        self._cancel_reasons: dict[str, str] = {}
        self._active_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self.last_telemetry: dict[str, Any] = {}

    def _state(self, handle_id: str) -> dict[str, Any]:
        return self._session_state.setdefault(
            handle_id,
            {"pending_tool_results": [], "telemetry": []},
        )

    def _resolve_runner(self) -> CliRunner:
        if self._runner is not None:
            return self._runner
        from ... import models as models_mod

        return models_mod.run_local_cli_turn

    async def discover(self, request: ProviderDiscoveryRequest) -> ProviderCapabilities:
        eff_req = ProviderDiscoveryRequest(
            provider_id=request.provider_id or self.provider_id,
            model_id=request.model_id or self.model_id,
            protocol=request.protocol or self.protocol,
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
        hid = f"{self._handle_prefix}_{uuid.uuid4().hex[:12]}"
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

    def _record_telemetry(self, handle_id: str, entry: dict[str, Any]) -> None:
        self.last_telemetry = dict(entry)
        state = self._session_state.get(handle_id)
        if state is not None:
            state["telemetry"].append(dict(entry))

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
                message="CLI session is closed.",
                code="SESSION_INVALID",
                seq=_next_seq(),
            )
            return

        state = self._state(hid)
        resume_id = str(session.native_session_id or "").strip()
        is_reused = bool(resume_id)
        session.reused = is_reused
        session.touch()

        eff_model = str(session.binding.model_id or self.model_id or "").strip()
        eff_effort = str(
            request.effort if request.effort is not None else (session.binding.effort or "")
        ).strip()

        yield make_session_started(
            turn_id=turn_id,
            session_id=gc_sid,
            provider_id=session.binding.provider_id or self.provider_id,
            model_id=eff_model,
            protocol=self.protocol,
            reused=is_reused,
            seq=_next_seq(),
        )
        yield make_turn_started(
            turn_id=turn_id,
            session_id=gc_sid,
            effort=eff_effort or None,
            tool_mode=request.response_mode,
            seq=_next_seq(),
        )

        # Check pre-cancelled handle before spawning/resuming CLI.
        pre_cancel = self._cancel_reasons.pop(hid, None)
        if pre_cancel is not None:
            self._record_telemetry(
                hid,
                {
                    "turnId": turn_id,
                    "providerId": self.provider_id,
                    "cliProvider": self._cli_provider,
                    "modelId": eff_model,
                    "sessionReused": is_reused,
                    "processSpawnMs": None,
                    "ttftMs": None,
                    "usage": None,
                    "cliConversationId": resume_id,
                    "errorCategory": "CANCELLED",
                    "sessionCleared": False,
                    "writesReplayed": False,
                },
            )
            yield make_cancelled(
                turn_id=turn_id,
                session_id=gc_sid,
                reason=pre_cancel,
                seq=_next_seq(),
            )
            return

        yield make_status(
            turn_id=turn_id,
            session_id=gc_sid,
            status_code="resuming_session" if is_reused else "connecting",
            seq=_next_seq(),
        )

        pending_results = list(state["pending_tool_results"])
        state["pending_tool_results"].clear()
        prompt = _build_cli_prompt(request, pending_results)

        tmp_ctx: TurnDirectory | None = None
        proj_root_str = str(request.project_root or "").strip()
        if proj_root_str and Path(proj_root_str).is_dir():
            project_root = Path(proj_root_str)
        else:
            tmp_ctx = TurnDirectory(prefix="gc-cli-turn-")
            project_root = Path(tmp_ctx.name)

        queue: asyncio.Queue[ModelEvent | object] = asyncio.Queue()
        done_sentinel = object()
        t_start = time.perf_counter()
        streamed_text = False
        first_delta_ms: float | None = None
        runner = self._resolve_runner()

        async def _emit(raw_ev: dict[str, Any]) -> None:
            nonlocal streamed_text, first_delta_ms
            if not isinstance(raw_ev, dict):
                return
            ev_type = str(raw_ev.get("type") or "").strip().lower()
            if ev_type == "token":
                delta = raw_ev.get("delta")
                if isinstance(delta, str) and delta:
                    streamed_text = True
                    if first_delta_ms is None:
                        first_delta_ms = round((time.perf_counter() - t_start) * 1000.0, 3)
                    await queue.put(
                        make_text_delta(
                            turn_id=turn_id,
                            session_id=gc_sid,
                            text=delta,
                            seq=_next_seq(),
                        )
                    )
            elif ev_type == "status":
                await queue.put(
                    make_status(
                        turn_id=turn_id,
                        session_id=gc_sid,
                        status_code=_map_cli_status_code(raw_ev),
                        seq=_next_seq(),
                    )
                )
            elif ev_type == "tool_start":
                await queue.put(
                    make_status(
                        turn_id=turn_id,
                        session_id=gc_sid,
                        status_code="executing_tool",
                        seq=_next_seq(),
                    )
                )
            elif ev_type == "tool_end":
                await queue.put(
                    make_status(
                        turn_id=turn_id,
                        session_id=gc_sid,
                        status_code="verifying_result",
                        seq=_next_seq(),
                    )
                )

        async def _run_task() -> dict[str, Any]:
            try:
                return await runner(
                    self._cli_provider,
                    prompt,
                    project_root,
                    engine_cfg=self._engine_cfg,
                    model=eff_model,
                    effort=eff_effort,
                    mode=self._mode,
                    cli_conversation_id=resume_id,
                    micro_fast=self._micro_fast,
                    emit=_emit,
                    timeout=self._timeout,
                )
            finally:
                await queue.put(done_sentinel)

        task = asyncio.create_task(_run_task())
        self._active_tasks[hid] = task

        try:
            while True:
                item = await queue.get()
                if item is done_sentinel:
                    break
                assert isinstance(item, ModelEvent)
                yield item

            try:
                result = await task
            except asyncio.CancelledError:
                reason = self._cancel_reasons.pop(hid, None) or "user_cancelled"
                self._record_telemetry(
                    hid,
                    {
                        "turnId": turn_id,
                        "providerId": self.provider_id,
                        "cliProvider": self._cli_provider,
                        "modelId": eff_model,
                        "sessionReused": is_reused,
                        "processSpawnMs": None,
                        "ttftMs": first_delta_ms,
                        "usage": None,
                        "cliConversationId": str(session.native_session_id or ""),
                        "errorCategory": "CANCELLED",
                        "sessionCleared": False,
                        "writesReplayed": False,
                    },
                )
                yield make_cancelled(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    reason=reason,
                    seq=_next_seq(),
                )
                return
            except Exception as exc:
                session.native_session_id = None
                session.reused = False
                err_cat = classify_cli_error(None, str(exc))
                self._record_telemetry(
                    hid,
                    {
                        "turnId": turn_id,
                        "providerId": self.provider_id,
                        "cliProvider": self._cli_provider,
                        "modelId": eff_model,
                        "sessionReused": is_reused,
                        "processSpawnMs": None,
                        "ttftMs": first_delta_ms,
                        "usage": None,
                        "cliConversationId": "",
                        "errorCategory": err_cat,
                        "sessionCleared": True,
                        "writesReplayed": False,
                    },
                )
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
                self._record_telemetry(
                    hid,
                    {
                        "turnId": turn_id,
                        "providerId": self.provider_id,
                        "cliProvider": self._cli_provider,
                        "modelId": eff_model,
                        "sessionReused": is_reused,
                        "processSpawnMs": _sec_to_ms((result or {}).get("process_spawn_sec")),
                        "ttftMs": first_delta_ms
                        if first_delta_ms is not None
                        else _sec_to_ms((result or {}).get("ttft_sec")),
                        "usage": (result or {}).get("usage"),
                        "cliConversationId": str(session.native_session_id or ""),
                        "errorCategory": "CANCELLED",
                        "sessionCleared": False,
                        "writesReplayed": False,
                    },
                )
                yield make_cancelled(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    reason=cancel_after,
                    seq=_next_seq(),
                )
                return

            res = result if isinstance(result, dict) else {}
            spawn_ms = _sec_to_ms(res.get("process_spawn_sec"))
            ttft_ms = (
                first_delta_ms if first_delta_ms is not None else _sec_to_ms(res.get("ttft_sec"))
            )
            usage_event = _extract_usage_event(
                res,
                source=str(res.get("usage_source") or self._cli_provider or "generic"),
                turn_id=turn_id,
                session_id=gc_sid,
                seq=seq + 1,
            )
            usage_snapshot = dict(usage_event.payload) if usage_event is not None else None

            ok = bool(res.get("ok")) and not bool(res.get("timed_out"))
            if not ok:
                # Abnormal CLI exit: invalidate persisted CLI session without replaying writes.
                session.native_session_id = None
                session.reused = False
                err_msg = str(
                    res.get("error") or res.get("text") or res.get("stderr") or "CLI execution failed"
                )
                err_cat = classify_cli_error(res, err_msg)
                self._record_telemetry(
                    hid,
                    {
                        "turnId": turn_id,
                        "providerId": self.provider_id,
                        "cliProvider": self._cli_provider,
                        "modelId": eff_model,
                        "sessionReused": is_reused,
                        "processSpawnMs": spawn_ms,
                        "ttftMs": ttft_ms,
                        "usage": usage_snapshot,
                        "cliConversationId": "",
                        "errorCategory": err_cat,
                        "sessionCleared": True,
                        "writesReplayed": False,
                    },
                )
                if usage_event is not None:
                    usage_event.seq = _next_seq()
                    yield usage_event
                yield make_error(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    message=err_msg,
                    code=err_cat,
                    status_code=res.get("status_code")
                    if isinstance(res.get("status_code"), int)
                    else None,
                    seq=_next_seq(),
                )
                return

            new_cid = str(res.get("cli_conversation_id") or "").strip()
            if new_cid:
                session.native_session_id = new_cid

            final_text = str(res.get("text") or "")
            if not streamed_text and final_text:
                if first_delta_ms is None:
                    first_delta_ms = round((time.perf_counter() - t_start) * 1000.0, 3)
                yield make_text_delta(
                    turn_id=turn_id,
                    session_id=gc_sid,
                    text=final_text,
                    seq=_next_seq(),
                )

            if usage_event is not None:
                usage_event.seq = _next_seq()
                yield usage_event

            self._record_telemetry(
                hid,
                {
                    "turnId": turn_id,
                    "providerId": self.provider_id,
                    "cliProvider": self._cli_provider,
                    "modelId": eff_model,
                    "sessionReused": is_reused,
                    "processSpawnMs": spawn_ms,
                    "ttftMs": ttft_ms,
                    "usage": usage_snapshot,
                    "cliConversationId": str(session.native_session_id or ""),
                    "errorCategory": None,
                    "sessionCleared": False,
                    "writesReplayed": False,
                },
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
            if tmp_ctx is not None:
                tmp_ctx.cleanup()


class CliAgyProviderAdapter(_CliSessionAdapterBase):
    """Transport-only ProviderAdapter wrapping Antigravity (`agy`) CLI sessions."""

    def __init__(
        self,
        *,
        provider_id: str = "cli_agy",
        model_id: str = "",
        engine_cfg: dict[str, Any] | None = None,
        channel_cfg: dict[str, Any] | None = None,
        api_capabilities: dict[str, Any] | None = None,
        runner: CliRunner | None = None,
        micro_fast: bool = False,
        mode: str = "agent",
        timeout: int = 360,
    ) -> None:
        super().__init__(
            cli_provider="cli_agy",
            provider_id=provider_id,
            model_id=model_id,
            handle_prefix="agy",
            engine_cfg=engine_cfg,
            channel_cfg=channel_cfg,
            api_capabilities=api_capabilities,
            runner=runner,
            micro_fast=micro_fast,
            mode=mode,
            timeout=timeout,
        )
