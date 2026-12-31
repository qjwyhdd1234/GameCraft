"""Adapters return model data only. The host owns all editor and project tools."""

import asyncio
from contextlib import nullcontext
import hashlib
import inspect
import json
import uuid
from pathlib import Path
from typing import Any

from ...engines.cc_switch import resolve_cc_switch_provider
from .. import models as m
from ..runtime_policy import AgentRuntimePolicy
from . import context_budget as cb, evidence as ev_mod, planner_pool, turn_transport
from .contracts import Binding
from .provider_contracts import classify_runtime_error
from .turn_directory import TurnDirectory
from .turn_transport import TurnTransport


CLI_IDLE_SEC = 360


async def _request_with_cancel(cancel_event, call, *args, **kwargs):
    if cancel_event is None:
        return await call(*args, **kwargs)

    async def dispatch():
        # A stop may have been queued during checkout or while scheduling this task.
        if cancel_event.is_set():
            raise asyncio.CancelledError("cancelled before model request")
        return await call(*args, **kwargs)

    async def wait_for_cancel():
        if inspect.iscoroutinefunction(getattr(cancel_event, "wait", None)):
            await cancel_event.wait()
        else:
            # A synchronous Event.wait() would block the entire event loop.
            while not cancel_event.is_set():
                await asyncio.sleep(0.05)

    request = asyncio.create_task(dispatch())
    stop = asyncio.create_task(wait_for_cancel())
    try:
        done, _ = await asyncio.wait((request, stop), return_when=asyncio.FIRST_COMPLETED)
        if stop in done or cancel_event.is_set():
            if stop in done:
                stop.result()
            raise asyncio.CancelledError("cancelled during model request")
        return request.result()
    finally:
        # Keep the workspace and image snapshots alive until the adapter unwinds.
        for task in (request, stop):
            if not task.done():
                task.cancel()
        await asyncio.gather(request, stop, return_exceptions=True)


def _supports_kwarg(fn, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


class PlanningFailure(RuntimeError):
    def __init__(self, message, attempt, diagnostic: dict[str, Any] | None = None):
        super().__init__(message)
        self.attempt = attempt
        self.diagnostic = diagnostic if diagnostic is not None else classify_planning_failure(attempt, message)
        self.error_category = classify_runtime_error(
            message,
            code=str((self.diagnostic or {}).get("kind") or "") or None,
        )
        if self.diagnostic.get("kind") == "budget_insufficient":
            # Isolated CLI planning receives the same localized, safe errors as
            # the native CLI adapters. Keep them out of tool-failure telemetry.
            from .adapters.cli_agy_adapter import classify_cli_error

            self.error_category = classify_cli_error(attempt, message)


def classify_planning_failure(attempt: dict[str, Any] | None, message: str = "") -> dict[str, Any]:
    """Classify isolated planning failures honestly without misattribution or blind retries.

    Kinds: `protocol_unknown`, `tool_attempt`, `budget_insufficient`, `vision_unavailable`,
    `attachment_missing`, `model_mismatch`, `timeout`, `unknown`.
    """
    att = attempt if isinstance(attempt, dict) else {}
    msg = str(message or att.get("error") or att.get("text") or "").strip()
    low = msg.lower()
    if att.get("timed_out"):
        kind = "timeout"
    elif att.get("planner_protocol_rejected"):
        kind = "protocol_unknown"
    elif att.get("planner_tool_attempted") or att.get("tool_events"):
        kind = "tool_attempt"
    elif any(tok in low for tok in ("额度", "请求过于频繁", "quota", "429", "rate limit", "rate_limit", "usage limit", "usage_limit", "credits", "resource_exhausted", "budget")):
        kind = "budget_insufficient"
    elif any(tok in low for tok in ("不支持图片", "vision_unavailable", "no_image_attachments", "model_marked_non_vision")):
        kind = "vision_unavailable"
    elif any(tok in low for tok in ("视觉附件不可用", "sha256_mismatch", "missing_file", "unreadable_file", "bytes_mismatch")):
        kind = "attachment_missing"
    elif any(tok in low for tok in ("模型不一致", "model mismatch", "与指定模型不一致")):
        kind = "model_mismatch"
    else:
        kind = "unknown"
    return {
        "kind": kind,
        "retryable": False,
        "sandboxViolated": False,
        "event": str(att.get("planner_tool_event") or ""),
        "message": msg[:450],
    }


_NON_VISION_MARKERS = (
    "deepseek-reasoner",
    "text-only",
    "text_only",
    "no-vision",
    "no_vision",
    "novision",
    "vision-off",
    "without-vision",
)


def _as_optional_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    return None


def normalize_gemini_request(agent, req):
    """Resolve the two names before intake chooses a model and native opt-in."""
    aliases = ("gemini", "gemini_api")
    selected = req.get("provider_override") or req.get("provider")
    model = req.get("model_override") or req.get("model")
    if selected and selected not in aliases:
        return req
    if not selected or not model:
        cfg_store = getattr(agent, "config_store", None)
        engine = ((cfg_store.load() if cfg_store and hasattr(cfg_store, "load") else None) or {}).get("engine") or {}
        selected = selected or engine.get("provider")
        if not selected:
            get_session = getattr(getattr(agent, "db", None), "get_session", None)
            if callable(get_session) and req.get("session_id"):
                selected = (get_session(req["session_id"]) or {}).get("provider")
        if selected not in aliases:
            return req
        if not model and engine.get("provider") in aliases:
            model = engine.get("model")
    return dict(req, provider_override="gemini_api", model_override=model or "")


class Provider:
    def __init__(self, engine, provider, model, effort):
        self.engine = dict(engine)
        self.channel = {}
        if provider == "cli_codex":
            model = model or m.codex_default_model()
        elif provider in ("gemini", "gemini_api"):
            model = model or engine.get("geminiModel")
        elif provider == "openai_compat":
            model = model or engine.get("openaiModel")
        elif provider.startswith(("custom:", "ccswitch:")):
            self.channel = (
                resolve_cc_switch_provider(provider, engine.get("ccSwitchDbPath", ""))
                if provider.startswith("ccswitch:")
                else next(
                    (
                        row
                        for row in engine.get("customProviders", [])
                        if row["id"] == provider.split(":", 1)[1]
                    ),
                    None,
                )
            )
            if not self.channel:
                raise ValueError("模型通道已失效，请重新选择。")
            model = model or (self.channel.get("models") or [""])[0]
        if not isinstance(model, str) or not model.strip():
            raise ValueError("请先明确选择后台模型，未发起创作。")
        self.binding = Binding(provider, model.strip(), effort)

        self._turn = None
        self.transport_stats = {}

    def begin_turn(self, project_id, session_id):
        self._turn = TurnTransport(project_id, session_id)
        self.transport_stats = self._turn.stats
        self._settled = False

    def configure_pool(self, *, project_binding, mode, read_only, preview_only,
                       compaction_epoch=0, undo_epoch=0, boundary="", history="", owner="", valid=None):
        if self.binding.provider == "cli_agy" and project_binding and all(self._turn.scope):
            self._turn.pool_options = dict(
                project_binding=project_binding, mode=mode, read_only=read_only, preview_only=preview_only,
                compaction_epoch=compaction_epoch, undo_epoch=undo_epoch, boundary=boundary, history=history,
                owner=owner, valid=valid,
            )

    def settle(self, status, *, history=None):
        self._settled = status in ("completed", "answered", "partial", "waiting_user")
        if self._turn and self._turn.pool_options and history is not None:
            self._turn.pool_options["history"] = history

    async def discard_planner(self):
        if self._turn and self.binding.provider == "cli_agy":
            self._turn.pool_options = None
            await self._turn.close()

    async def end_turn(self):
        if self._turn is not None:
            transport, self._turn = self._turn, None
            key = transport.pool_key
            await planner_pool.release(transport, self._settled and key is not None
                                       and key.credentials == turn_transport._credentials_for(self.binding.provider))

    def planning_seconds(self) -> int:
        return CLI_IDLE_SEC

    def supports_images(self) -> bool:
        provider_low = (self.binding.provider or "").lower()
        # Isolated CLI planning mode (editor_only=True) only permits image attachments on cli_codex.
        # cli_agy and other non-codex CLIs reject attachments in run_local_cli_turn and must report False honestly.
        if provider_low.startswith("cli_") and provider_low != "cli_codex":
            return False
        for source in (self.channel, self.engine):
            if not isinstance(source, dict):
                continue
            for key in ("supportsVision", "supportsImages", "vision"):
                if key in source and source[key] is not None:
                    flag = _as_optional_bool(source[key])
                    if flag is not None:
                        return flag
        model_low = (self.binding.model or "").lower()
        if any(marker in model_low or marker in provider_low for marker in _NON_VISION_MARKERS):
            return False
        return True

    def describe_visual_capability(self) -> dict[str, Any]:
        """Return explicit vision support metadata without falling back silently."""
        supported = self.supports_images()
        provider_low = (self.binding.provider or "").lower()
        model_low = (self.binding.model or "").lower()
        reason = "supported"
        if not supported:
            if provider_low.startswith("cli_") and provider_low != "cli_codex":
                reason = "cli_provider_no_image_attachments"
            elif any(marker in model_low or marker in provider_low for marker in _NON_VISION_MARKERS):
                reason = "model_marked_non_vision"
            else:
                reason = "channel_vision_disabled"
        return {
            "provider": self.binding.provider,
            "model": self.binding.model,
            "supportsImages": supported,
            "reason": reason,
            "degradedStatus": None if supported else "image_unavailable",
        }

    def model_window_info(self, policy: AgentRuntimePolicy | None = None) -> dict[str, Any]:
        """Resolve context window capability and provenance for the bound model."""
        pol = policy if isinstance(policy, AgentRuntimePolicy) else AgentRuntimePolicy().clamp()
        tokens, source = pol.resolve_model_window(self.binding.model, self.binding.provider)
        return {
            "provider": self.binding.provider,
            "model": self.binding.model,
            "windowTokens": int(tokens),
            "windowSource": source,
            "outputReserveTokens": int(pol.output_reserve_tokens),
            "safetyMarginTokens": int(pol.safety_margin_tokens),
            "turnSoftTokenBudget": int(pol.turn_soft_token_budget),
        }

    def model_window_tokens(self, policy: AgentRuntimePolicy | None = None) -> int:
        """Return a positive integer context window token limit (never None)."""
        return int(self.model_window_info(policy=policy)["windowTokens"])

    def _measure_outbound_request(
        self,
        system: Any,
        prompt: Any,
        *,
        attempt_id: str,
        image_count: int,
        adapter_kind: str,
    ) -> dict[str, Any]:
        """Measure sanitized outbound serialization counts at the exact adapter boundary.

        Contains lengths, byte sizes, conservative token estimates, and window provenance only.
        Never includes raw prompts, source code, credentials, image bytes, or private handles.
        """
        sys_s = str(system or "")
        prm_s = str(prompt or "")
        sys_chars = len(sys_s)
        prm_chars = len(prm_s)
        sys_bytes = len(sys_s.encode("utf-8"))
        prm_bytes = len(prm_s.encode("utf-8"))
        if adapter_kind == "cli":
            joined = sys_s + "\n" + prm_s
            wire_chars = len(joined)
            wire_bytes = len(joined.encode("utf-8"))
            est_tokens = cb.estimate_tokens_conservative(joined)
        else:
            wire_chars = sys_chars + prm_chars
            wire_bytes = sys_bytes + prm_bytes
            est_tokens = cb.estimate_tokens_conservative(sys_s) + cb.estimate_tokens_conservative(prm_s)
        win = self.model_window_info()
        return {
            "outboundPrefixMatchRatio": None,
            "attemptId": attempt_id,
            "adapterKind": adapter_kind,
            "provider": self.binding.provider,
            "model": self.binding.model,
            "systemChars": sys_chars,
            "systemUtf8Bytes": sys_bytes,
            "promptChars": prm_chars,
            "promptUtf8Bytes": prm_bytes,
            "wireChars": wire_chars,
            "wireUtf8Bytes": wire_bytes,
            "imageCount": int(image_count),
            "estimatedInputTokens": est_tokens,
            "isEstimated": True,
            "windowTokens": win["windowTokens"],
            "windowSource": win["windowSource"],
            "sanitized": True,
        }

    async def ask(
        self,
        system,
        prompt,
        images=(),
        *,
        image_specs: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
        attempt_id: str | None = None,
        evidence_ids: list[str | None] | tuple[str | None, ...] | None = None,
        emit=None,
        cli_conversation_id: str | None = None,
        micro_fast: bool = False,
        cancel_event=None,
    ):
        b = self.binding
        eff_attempt = str(attempt_id).strip() if attempt_id else f"att_{uuid.uuid4().hex[:12]}"
        supports_vision = self.supports_images()

        raw_sources: list[Any] = []
        if image_specs is not None:
            raw_sources = list(image_specs)
            if images and len(images) != len(raw_sources):
                err = ValueError("视觉附件数量与 image_specs 不一致，已拒绝发送。")
                setattr(
                    err,
                    "visual_receipt",
                    {
                        "attemptId": eff_attempt,
                        "visualState": "image_unavailable",
                        "evaluated": False,
                        "degraded": True,
                        "reason": "image_spec_count_mismatch",
                        "reasonCode": "image_spec_count_mismatch",
                        "submittedEvidenceIds": [],
                        "claimedEvidenceIds": [],
                        "mismatchedEvidenceIds": [],
                        "provider": b.provider,
                        "model": b.model,
                        "supportsImages": supports_vision,
                        "images": [],
                        "error": str(err),
                    },
                )
                raise err
        else:
            raw_sources = list(images or ())

        # Read each attachment's bytes EXACTLY ONCE, verify expected sha256/bytes, and hold
        # immutable bytes in memory so validated payload == actually transmitted payload.
        manifest: list[dict[str, Any]] = []
        immutable_blobs: list[tuple[bytes, str]] = []
        for idx, item in enumerate(raw_sources):
            ev_id: str | None = None
            expected_sha: str | None = None
            expected_bytes: int | None = None
            declared_mime: str | None = None
            path_str = ""
            raw: bytes | None = None
            unavailable_reason: str | None = None

            fallback_img = images[idx] if (image_specs is not None and images and idx < len(images)) else None
            if isinstance(item, dict):
                if item.get("evidenceId"):
                    ev_id = str(item["evidenceId"]).strip() or None
                if item.get("sha256"):
                    expected_sha = str(item["sha256"]).strip().lower() or None
                exp_bytes_raw = item.get("bytes")
                if isinstance(exp_bytes_raw, int) and exp_bytes_raw > 0:
                    expected_bytes = exp_bytes_raw
                if item.get("mimeType"):
                    declared_mime = str(item["mimeType"]).strip() or None
                raw_field = item.get("bytes_data")
                if raw_field is None and isinstance(item.get("rawBytes"), (bytes, bytearray, memoryview)):
                    raw_field = item.get("rawBytes")
                if isinstance(raw_field, (bytes, bytearray, memoryview)):
                    raw = bytes(raw_field)
                if item.get("path"):
                    path_str = str(item["path"])
                elif isinstance(fallback_img, (Path, str)):
                    path_str = str(fallback_img)
            elif isinstance(item, (bytes, bytearray, memoryview)):
                raw = bytes(item)
            elif isinstance(item, (Path, str)):
                path_str = str(item)
            else:
                unavailable_reason = "unsupported_image_type"

            if evidence_ids is not None and idx < len(evidence_ids) and evidence_ids[idx]:
                ev_id = str(evidence_ids[idx]).strip() or ev_id

            if raw is None and unavailable_reason is None:
                if not path_str:
                    unavailable_reason = "missing_path"
                else:
                    p = Path(path_str)
                    if not p.is_file():
                        unavailable_reason = "missing_file"
                    else:
                        try:
                            raw = p.read_bytes()
                        except OSError:
                            unavailable_reason = "unreadable_file"

            actual_sha: str | None = None
            if raw is not None and unavailable_reason is None:
                if not raw:
                    unavailable_reason = "empty_image"
                else:
                    w, h, mime = ev_mod._image_dimensions(raw)
                    actual_sha = ev_mod.compute_image_sha256(raw)
                    if expected_sha and actual_sha != expected_sha:
                        unavailable_reason = "sha256_mismatch"
                    elif expected_bytes is not None and len(raw) != expected_bytes:
                        unavailable_reason = "bytes_mismatch"
                    elif mime == "application/octet-stream":
                        unavailable_reason = "invalid_image"
                    else:
                        eff_mime = declared_mime or mime
                        manifest.append(
                            {
                                "index": idx,
                                "attemptId": eff_attempt,
                                "evidenceId": ev_id,
                                "path": path_str,
                                "sha256": actual_sha,
                                "expectedSha256": expected_sha,
                                "bytes": len(raw),
                                "width": w,
                                "height": h,
                                "mimeType": eff_mime,
                                "available": True,
                                "status": "ready",
                                "unavailableReason": None,
                            }
                        )
                        immutable_blobs.append((raw, eff_mime))
                        continue

            manifest.append(
                {
                    "index": idx,
                    "attemptId": eff_attempt,
                    "evidenceId": ev_id,
                    "path": path_str,
                    "sha256": actual_sha,
                    "expectedSha256": expected_sha,
                    "bytes": len(raw) if raw is not None else 0,
                    "width": None,
                    "height": None,
                    "mimeType": declared_mime,
                    "available": False,
                    "status": "image_unavailable",
                    "unavailableReason": unavailable_reason or "image_unavailable",
                }
            )

        available_entries = [item for item in manifest if item.get("available") is True]
        submitted_eids = [str(item["evidenceId"]) for item in available_entries if item.get("evidenceId")]

        def _make_receipt(
            *,
            request_succeeded: bool,
            response_parseable: bool = True,
            error: str | None = None,
            reason_override: str | None = None,
        ) -> dict[str, Any]:
            outcome = ev_mod.classify_visual_attempt_outcome(
                has_images=bool(manifest),
                supports_vision=supports_vision,
                total_count=len(manifest),
                available_count=len(available_entries),
                request_succeeded=request_succeeded,
                response_parseable=response_parseable,
                submitted_evidence_ids=submitted_eids,
                attempt_id=eff_attempt,
                error=error,
            )
            if reason_override:
                outcome["reasonCode"] = reason_override
            return {
                **outcome,
                "reason": outcome["reasonCode"],
                "provider": b.provider,
                "model": b.model,
                "supportsImages": supports_vision,
                "images": manifest,
            }

        if manifest and not supports_vision:
            err = ValueError(
                f"当前模型通道 {b.provider} / {b.model} 不支持图片输入，"
                "请切换到支持视觉的模型或移除图片选区。"
            )
            setattr(err, "visual_receipt", _make_receipt(request_succeeded=False, error=str(err), reason_override="vision_unavailable"))
            raise err

        if manifest and len(available_entries) < len(manifest):
            bad_reasons = [
                str(item.get("unavailableReason") or "image_unavailable")
                for item in manifest
                if not item.get("available")
            ]
            bad_items = [
                f"#{item['index']}:{item.get('unavailableReason') or 'image_unavailable'}"
                for item in manifest
                if not item.get("available")
            ]
            primary_reason = "sha256_mismatch" if "sha256_mismatch" in bad_reasons else bad_reasons[0]
            err = ValueError(f"视觉附件不可用（{', '.join(bad_items)}），已拒绝静默降级为纯文本请求。")
            setattr(err, "visual_receipt", _make_receipt(request_succeeded=False, error=str(err), reason_override=primary_reason))
            raise err

        def _mime_ext(mime_val: str) -> str:
            low = (mime_val or "").lower()
            if "jpeg" in low or "jpg" in low:
                return ".jpg"
            if "webp" in low:
                return ".webp"
            return ".png"

        # Materialize verified immutable bytes into an isolated temp dir cleaned up in finally
        # so the model adapter can never observe a mutated file on disk after verification.
        with TurnDirectory(prefix="gc-vis-") as vis_dir:
            send_paths: list[Path] = []
            vis_dir_path = Path(vis_dir)
            for idx, (blob, eff_mime) in enumerate(immutable_blobs):
                snap_path = vis_dir_path / f"img_{idx}{_mime_ext(eff_mime)}"
                snap_path.write_bytes(blob)
                send_paths.append(snap_path)
            send_images = tuple(send_paths)

            if b.provider.startswith("cli_"):
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError("cancelled before cli turn")
                original_prompt = system + "\n" + prompt
                transport = self._turn
                if transport and not _supports_kwarg(m.run_local_cli_turn, "transport"):
                    transport = None
                if transport and b.provider == "cli_agy":
                    system, prompt, reusable = await transport.prepare(
                        system, prompt, b, window_tokens=self.model_window_tokens())
                    if not reusable:
                        transport = None
                req_measurement = self._measure_outbound_request(
                    system,
                    prompt,
                    attempt_id=eff_attempt,
                    image_count=len(send_images),
                    adapter_kind="cli",
                )
                if self._turn:
                    self._turn.stats["sentChars"] += len(system) + 1 + len(prompt)
                editor_only = True
                cli_kwargs: dict[str, Any] = dict(
                    engine_cfg=self.engine,
                    model=b.model,
                    effort=b.effort,
                    mode="ask",
                    attached_images=list(send_images),
                    editor_only=editor_only,
                    timeout=self.planning_seconds(),
                )
                if transport:
                    cli_kwargs["transport"] = transport
                    cli_kwargs["fresh_prompt"] = original_prompt
                # models.run_local_cli_turn & codex_exec_args strictly forbid resuming a CLI
                # conversation in isolated ephemeral planning mode (editor_only=True).
                eff_conv_id = str(cli_conversation_id or "").strip() if not editor_only else ""
                if eff_conv_id and _supports_kwarg(m.run_local_cli_turn, "cli_conversation_id"):
                    cli_kwargs["cli_conversation_id"] = eff_conv_id
                if _supports_kwarg(m.run_local_cli_turn, "idle_only"):
                    cli_kwargs["idle_only"] = True
                if callable(emit) and _supports_kwarg(m.run_local_cli_turn, "emit"):
                    cli_kwargs["emit"] = emit
                if micro_fast and _supports_kwarg(m.run_local_cli_turn, "micro_fast"):
                    cli_kwargs["micro_fast"] = True
                # Never point a planning subprocess at the game or grant write access.
                try:
                    # AGY has a separate profile directory. Its outer launch root
                    # must remain empty even for the isolated guard retry.
                    workspace = (nullcontext(self._turn.workspace())
                                 if self._turn and b.provider == "cli_codex"
                                 else TurnDirectory(prefix="gc-plan-"))
                    previous = transport.last_decision if transport else ""
                    with workspace as folder:
                        r = await _request_with_cancel(
                            cancel_event,
                            m.run_local_cli_turn,
                            b.provider,
                            system + "\n" + prompt,
                            Path(folder),
                            **cli_kwargs,
                        )
                except BaseException as exc:
                    setattr(exc, "visual_receipt", _make_receipt(request_succeeded=False, error=str(exc)))
                    setattr(exc, "request_measurement", req_measurement)
                    if not getattr(exc, "error_category", None):
                        setattr(exc, "error_category", classify_runtime_error(exc))
                    raise
                if self._turn:
                    req_measurement["outboundPrefixMatchRatio"] = self.transport_stats.get("outboundPrefixMatchRatio")
                    self._turn.stats["processReuses"] += int(bool(r.get("process_reused")))
                    if previous and r.get("process_reused"):
                        counts = self._turn.stats["reuseByDecision"]
                        counts[previous] = counts.get(previous, 0) + 1
                        self._turn.stats["crossTurnReused"] |= previous == "cross_turn"
                if not r.get("ok") or r.get("timed_out") or r.get("tool_events"):
                    err_msg = (
                        "规划进程尝试自行执行工具，已停止。"
                        if r.get("tool_events")
                        else str(r.get("error") or r.get("text") or "模型未返回有效结果")[:450]
                    )
                    receipt = _make_receipt(request_succeeded=False, error=err_msg)
                    diagnostic = classify_planning_failure(r, err_msg)
                    r = dict(
                        r,
                        attemptId=eff_attempt,
                        visualReceipt=receipt,
                        planningDiagnostic=diagnostic,
                        requestMeasurement=req_measurement,
                    )
                    pf = PlanningFailure(err_msg, r, diagnostic=diagnostic)
                    setattr(pf, "visual_receipt", receipt)
                    setattr(pf, "request_measurement", req_measurement)
                    raise pf
                if b.provider == "cli_agy" and r.get("reported_model") and r["reported_model"] != b.model:
                    err_msg = f"模型不一致，选择 {b.model}，服务报告 {r['reported_model']}，未执行工具。"
                    receipt = _make_receipt(request_succeeded=False, error=err_msg)
                    diagnostic = classify_planning_failure(r, err_msg)
                    r = dict(
                        r,
                        attemptId=eff_attempt,
                        visualReceipt=receipt,
                        planningDiagnostic=diagnostic,
                        requestMeasurement=req_measurement,
                    )
                    pf = PlanningFailure(err_msg, r, diagnostic=diagnostic)
                    setattr(pf, "visual_receipt", receipt)
                    setattr(pf, "request_measurement", req_measurement)
                    raise pf
                receipt = _make_receipt(request_succeeded=True)
                usage_src = r.get("usage_source") or b.provider
                usage_norm = r.get("usage_normalized") or m.normalize_provider_usage(
                    r.get("usage") if isinstance(r.get("usage"), dict) else None,
                    usage_src,
                )
                returned_conv_id = str(r.get("cli_conversation_id") or eff_conv_id or "").strip()
                return dict(
                    r,
                    attemptId=eff_attempt,
                    visualReceipt=receipt,
                    usage_source=usage_src,
                    usage_normalized=usage_norm,
                    requestMeasurement=req_measurement,
                    cli_conversation_id=returned_conv_id,
                    session_reused=bool(r.get("process_reused") or (eff_conv_id and r.get("session_reused", True))),
                )

            req_measurement = self._measure_outbound_request(
                system,
                prompt,
                attempt_id=eff_attempt,
                image_count=len(send_images),
                adapter_kind="api",
            )
            try:
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError("cancelled before api turn")
                # Each HTTP adapter already bounds connection, write and read inactivity.
                if self._turn:
                    self._turn.stats["sentChars"] += len(system) + len(prompt)
                res = await _request_with_cancel(cancel_event, self._api, system, prompt, send_images)
                if self._turn:
                    req_measurement["outboundPrefixMatchRatio"] = self.transport_stats.get("outboundPrefixMatchRatio")
                    self._turn.stats["httpClientReuses"] += int(bool(res.get("http_client_reused")))
            except BaseException as exc:
                setattr(exc, "visual_receipt", _make_receipt(request_succeeded=False, error=str(exc)))
                setattr(exc, "request_measurement", req_measurement)
                if not getattr(exc, "error_category", None):
                    setattr(exc, "error_category", classify_runtime_error(exc))
                raise
            receipt = _make_receipt(request_succeeded=True)
            return dict(
                res,
                attemptId=eff_attempt,
                visualReceipt=receipt,
                requestMeasurement=req_measurement,
            )

    async def _api(self, system, text, images):
        b, cfg, ch = self.binding, self.engine, self.channel
        proto = (
            ch.get("protocol", "openai")
            if ch
            else {"gemini": "gemini", "gemini_api": "gemini", "openai_compat": "openai"}.get(b.provider)
        )
        key = ch.get("apiKey", "") if ch else cfg.get("openaiApiKey", "")
        url = ch.get("baseUrl", "") if ch else cfg.get("openaiBaseUrl", "")
        api_effort = m.resolve_api_effort(b.provider, b.model, b.effort, protocol=str(proto or ""))
        if proto == "gemini":
            client = m.GeminiAPIAdapter(
                [key] if ch else cfg.get("geminiApiKeys", []),
                b.model,
                (url if ch else cfg.get("geminiBaseUrl")) or "https://generativelanguage.googleapis.com",
            )
            _kw = dict(
                system_prompt=system,
                contents=[{"role": "user", "parts": m.build_gemini_user_parts(text, images)}],
                max_429_retries=0,
            )
            if _supports_kwarg(client.generate, "effort"):
                _kw["effort"] = api_effort
            if self._turn:
                client._turn_scope = (*self._turn.scope, b.provider, b.model, b.effort)
                client._wire_transport = self._turn
            data = await client.generate(**_kw)
            answer, calls, _ = m.parse_gemini_response(data)
            if calls:
                raise ValueError("模型返回了未登记的外部调用。")
        elif proto == "anthropic":
            client = m.AnthropicAPIAdapter(key, url or "https://api.anthropic.com", b.model)
            _kw = dict(
                system_prompt=system,
                messages=[{"role": "user", "content": m.build_anthropic_user_content(text, images)}],
                stream=False,
            )
            if _supports_kwarg(client.messages, "enable_prompt_cache"):
                _kw["enable_prompt_cache"] = True
            if _supports_kwarg(client.messages, "effort"):
                _kw["effort"] = api_effort
            if self._turn:
                client._turn_scope = (*self._turn.scope, b.provider, b.model, b.effort)
                client._wire_transport = self._turn
            data = await client.messages(**_kw)
            blocks = data.get("content") if isinstance(data.get("content"), list) else []
            if any(isinstance(p, dict) and p.get("type") == "tool_use" for p in blocks):
                raise ValueError("模型返回了未登记的外部调用。")
            answer = "".join(p.get("text", "") for p in blocks if isinstance(p, dict) and p.get("type") == "text")
        elif proto == "openai_responses":
            client = m.OpenAIResponsesAdapter(key, url or "https://api.openai.com/v1", b.model)
            _kw = dict(
                instructions=system,
                input_items=[{"role": "user", "content": m.build_responses_user_content(text, images)}],
                stream=False,
                max_429_retries=0,
            )
            if _supports_kwarg(client.respond, "prompt_cache_key"):
                proj_id = str(self._turn.scope[0]) if self._turn and self._turn.scope else ""
                engine_kind = str(ch.get("engineKind") or cfg.get("engineKind") or "")
                cache_scope = [proj_id, engine_kind, str(b.model), str(system or "")]
                _kw["prompt_cache_key"] = hashlib.sha256(
                    json.dumps(cache_scope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                ).hexdigest()[:64]
            if _supports_kwarg(client.respond, "effort"):
                _kw["effort"] = api_effort
            if self._turn:
                client._turn_scope = (*self._turn.scope, b.provider, b.model, b.effort)
                client._wire_transport = self._turn
            data = await client.respond(**_kw)
            answer, calls, _ = m.extract_responses_output(data)
            if calls:
                raise ValueError("模型返回了未登记的外部调用。")
        elif proto in ("openai", "openai_compat"):
            client = m.OpenAICompatAdapter(key, url or "https://api.openai.com/v1", b.model)
            _kw = dict(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": m.build_openai_user_content(text, images)},
                ],
                max_429_retries=0,
            )
            if _supports_kwarg(client.chat, "effort"):
                _kw["effort"] = api_effort
            if self._turn:
                client._turn_scope = (*self._turn.scope, b.provider, b.model, b.effort)
                client._wire_transport = self._turn
            data = await client.chat(**_kw)
            choices = data.get("choices") if isinstance(data.get("choices"), list) else []
            msg = (
                choices[0].get("message")
                if choices and isinstance(choices[0], dict) and isinstance(choices[0].get("message"), dict)
                else {}
            )
            if msg.get("tool_calls"):
                raise ValueError("模型返回了未登记的外部调用。")
            answer = msg.get("content") if isinstance(msg.get("content"), str) else ""
        else:
            raise ValueError(f"不支持所选协议 {proto}")
        raw_usage = data.get("usageMetadata") or data.get("usage")
        return dict(
            text=answer,
            http_client_reused=getattr(client, "http_client_reused", False),
            reported_model=data.get("modelVersion") or data.get("model"),
            effective_effort=api_effort or None,
            requested_effort=b.effort or None,
            usage=raw_usage if isinstance(raw_usage, dict) and raw_usage else None,
            usage_source=proto,
            usage_normalized=m.normalize_provider_usage(
                raw_usage if isinstance(raw_usage, dict) else None,
                proto,
            ),
            provider_request_id=data.get("responseId") or data.get("id") or None,
        )
