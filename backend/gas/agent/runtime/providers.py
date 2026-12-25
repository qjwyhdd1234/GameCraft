"""Adapters return model data only. The host owns all editor and project tools."""

import asyncio
import tempfile
import uuid
from pathlib import Path
from typing import Any

from ...engines.cc_switch import resolve_cc_switch_provider
from .. import models as m
from . import evidence as ev_mod
from .contracts import Binding


class PlanningFailure(RuntimeError):
    def __init__(self, message, attempt):
        super().__init__(message)
        self.attempt = attempt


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


class Provider:
    def __init__(self, engine, provider, model, effort):
        self.engine = dict(engine)
        self.channel = {}
        if provider == "cli_codex":
            model = model or m.codex_default_model()
        elif provider == "gemini_api":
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

    async def ask(
        self,
        system,
        prompt,
        images=(),
        *,
        attempt_id: str | None = None,
        evidence_ids: list[str | None] | tuple[str | None, ...] | None = None,
    ):
        b = self.binding
        img_tuple = tuple(images or ())
        eff_attempt = str(attempt_id).strip() if attempt_id else f"att_{uuid.uuid4().hex[:12]}"
        supports_vision = self.supports_images()
        manifest = (
            ev_mod.build_image_attachment_manifest(
                img_tuple,
                attempt_id=eff_attempt,
                evidence_ids=evidence_ids,
            )
            if img_tuple
            else []
        )
        available_entries = [item for item in manifest if item.get("available") is True]
        submitted_eids = [str(item["evidenceId"]) for item in available_entries if item.get("evidenceId")]

        def _make_receipt(
            *,
            request_succeeded: bool,
            response_parseable: bool = True,
            error: str | None = None,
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
            return {
                **outcome,
                "provider": b.provider,
                "model": b.model,
                "supportsImages": supports_vision,
                "images": manifest,
            }

        if img_tuple and not supports_vision:
            err = ValueError(
                f"当前模型通道 {b.provider} / {b.model} 不支持图片输入，"
                "请切换到支持视觉的模型或移除图片选区。"
            )
            setattr(err, "visual_receipt", _make_receipt(request_succeeded=False, error=str(err)))
            raise err

        if img_tuple and len(available_entries) < len(manifest):
            bad_items = [
                f"#{item['index']}:{item.get('unavailableReason') or 'image_unavailable'}"
                for item in manifest
                if not item.get("available")
            ]
            err = ValueError(f"视觉附件不可用（{', '.join(bad_items)}），已拒绝静默降级为纯文本请求。")
            setattr(err, "visual_receipt", _make_receipt(request_succeeded=False, error=str(err)))
            raise err

        send_images = tuple(
            Path(item["path"]) if isinstance(item, dict) and item.get("path") else item
            for item in img_tuple
        )

        if b.provider.startswith("cli_"):
            # Never point a planning subprocess at the game or grant write access.
            try:
                with tempfile.TemporaryDirectory(prefix="gc-plan-") as folder:
                    r = await m.run_local_cli_turn(
                        b.provider,
                        system + "\n" + prompt,
                        Path(folder),
                        engine_cfg=self.engine,
                        model=b.model,
                        effort=b.effort,
                        mode="ask",
                        attached_images=list(send_images),
                        editor_only=True,
                        timeout=150,
                    )
            except BaseException as exc:
                setattr(exc, "visual_receipt", _make_receipt(request_succeeded=False, error=str(exc)))
                raise
            if not r.get("ok") or r.get("timed_out") or r.get("tool_events"):
                err_msg = (
                    "规划进程尝试自行执行工具，已停止。"
                    if r.get("tool_events")
                    else str(r.get("error") or r.get("text") or "模型未返回有效结果")[:450]
                )
                receipt = _make_receipt(request_succeeded=False, error=err_msg)
                r = dict(r, attemptId=eff_attempt, visualReceipt=receipt)
                pf = PlanningFailure(err_msg, r)
                setattr(pf, "visual_receipt", receipt)
                raise pf
            if b.provider == "cli_agy" and r.get("reported_model") and r["reported_model"] != b.model:
                err_msg = f"模型不一致，选择 {b.model}，服务报告 {r['reported_model']}，未执行工具。"
                receipt = _make_receipt(request_succeeded=False, error=err_msg)
                r = dict(r, attemptId=eff_attempt, visualReceipt=receipt)
                pf = PlanningFailure(err_msg, r)
                setattr(pf, "visual_receipt", receipt)
                raise pf
            receipt = _make_receipt(request_succeeded=True)
            return dict(r, attemptId=eff_attempt, visualReceipt=receipt)

        try:
            async with asyncio.timeout(160):
                res = await self._api(system, prompt, send_images)
        except BaseException as exc:
            setattr(exc, "visual_receipt", _make_receipt(request_succeeded=False, error=str(exc)))
            raise
        receipt = _make_receipt(request_succeeded=True)
        return dict(res, attemptId=eff_attempt, visualReceipt=receipt)

    async def _api(self, system, text, images):
        b, cfg, ch = self.binding, self.engine, self.channel
        proto = (
            ch.get("protocol", "openai")
            if ch
            else {"gemini_api": "gemini", "openai_compat": "openai"}.get(b.provider)
        )
        key = ch.get("apiKey", "") if ch else cfg.get("openaiApiKey", "")
        url = ch.get("baseUrl", "") if ch else cfg.get("openaiBaseUrl", "")
        if proto == "gemini":
            client = m.GeminiAPIAdapter(
                [key] if ch else cfg.get("geminiApiKeys", []),
                b.model,
                (url if ch else cfg.get("geminiBaseUrl")) or "https://generativelanguage.googleapis.com",
            )
            data = await client.generate(
                system_prompt=system,
                contents=[{"role": "user", "parts": m.build_gemini_user_parts(text, images)}],
                max_429_retries=0,
            )
            answer, calls, _ = m.parse_gemini_response(data)
            if calls:
                raise ValueError("模型返回了未登记的外部调用。")
        elif proto == "anthropic":
            client = m.AnthropicAPIAdapter(key, url or "https://api.anthropic.com", b.model)
            data = await client.messages(
                system_prompt=system,
                messages=[{"role": "user", "content": m.build_anthropic_user_content(text, images)}],
                stream=False,
            )
            blocks = data.get("content") if isinstance(data.get("content"), list) else []
            if any(isinstance(p, dict) and p.get("type") == "tool_use" for p in blocks):
                raise ValueError("模型返回了未登记的外部调用。")
            answer = "".join(p.get("text", "") for p in blocks if isinstance(p, dict) and p.get("type") == "text")
        elif proto == "openai_responses":
            client = m.OpenAIResponsesAdapter(key, url or "https://api.openai.com/v1", b.model)
            data = await client.respond(
                instructions=system,
                input_items=[{"role": "user", "content": m.build_responses_user_content(text, images)}],
                stream=False,
                max_429_retries=0,
            )
            answer, calls, _ = m.extract_responses_output(data)
            if calls:
                raise ValueError("模型返回了未登记的外部调用。")
        elif proto in ("openai", "openai_compat"):
            client = m.OpenAICompatAdapter(key, url or "https://api.openai.com/v1", b.model)
            data = await client.chat(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": m.build_openai_user_content(text, images)},
                ],
                max_429_retries=0,
            )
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
        return dict(
            text=answer,
            reported_model=data.get("modelVersion") or data.get("model"),
            usage=data.get("usageMetadata") or data.get("usage"),
        )
