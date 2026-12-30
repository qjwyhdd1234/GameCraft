"""Unit tests for Batch R1-A provider contracts, capabilities, events, and adapter protocol."""

from __future__ import annotations

import unittest
from typing import AsyncIterator

from gas.agent.runtime.provider_adapter import ModelSessionHandle, ProviderAdapter
from gas.agent.runtime.provider_capabilities import (
    ProviderCapabilities,
    ProviderDiscoveryRequest,
    discover_provider_capabilities,
)
from gas.agent.runtime.provider_contracts import (
    ERROR_CATEGORIES,
    VALID_PROTOCOLS,
    VALID_TOOL_MODES,
    ModelBinding,
    ModelRequest,
    ToolCallEnvelope,
    ToolResultEnvelope,
    classify_runtime_error,
)
from gas.agent.runtime.provider_events import (
    MODEL_EVENT_TYPES,
    SAFE_STATUS_CODES,
    ModelEvent,
    make_cancelled,
    make_error,
    make_session_started,
    make_status,
    make_text_delta,
    make_tool_call,
    make_tool_result,
    make_turn_completed,
    make_turn_started,
    make_usage,
    sanitize_event_payload,
)


class _DummyAdapter:
    async def discover(self, request: ProviderDiscoveryRequest) -> ProviderCapabilities:
        return discover_provider_capabilities(request)

    async def open_session(self, binding: ModelBinding) -> ModelSessionHandle:
        return ModelSessionHandle(
            handle_id="h_1",
            binding=binding,
            project_id="p_1",
            gamecraft_session_id="s_1",
            engine_kind="roblox",
        )

    async def run_turn(
        self, session: ModelSessionHandle, request: ModelRequest
    ) -> AsyncIterator[ModelEvent]:
        yield make_turn_started(turn_id=request.turn_id, session_id=session.gamecraft_session_id)
        yield make_turn_completed(turn_id=request.turn_id, session_id=session.gamecraft_session_id)

    async def submit_tool_result(
        self, session: ModelSessionHandle, result: ToolResultEnvelope
    ) -> None:
        return None

    async def cancel(self, session: ModelSessionHandle, reason: str) -> None:
        return None

    async def close(self, session: ModelSessionHandle) -> None:
        session.closed = True


class TestR1ProviderContracts(unittest.TestCase):
    def test_constants_and_binding_fingerprint_sensitivity(self) -> None:
        self.assertEqual(
            VALID_PROTOCOLS,
            {
                "openai_responses",
                "openai_chat",
                "anthropic_messages",
                "gemini_native",
                "cli_session",
                "json_compat",
            },
        )
        self.assertEqual(VALID_TOOL_MODES, {"native", "compat_json"})
        self.assertEqual(len(ERROR_CATEGORIES), 15)

        base = ModelBinding(
            provider_id="openai",
            model_id="gpt-5",
            protocol="openai_responses",
            account_scope="acct_a",
            effort="medium",
            session_id="s_native_1",
            capability_revision="r1",
            tool_mode="native",
            speed="balanced",
            effort_source="speed",
        )
        fp0 = base.fingerprint(project_id="proj_a", session_id="sess_1", engine_kind="roblox")
        self.assertEqual(len(fp0), 64)
        self.assertEqual(fp0, base.fingerprint(project_id="proj_a", session_id="sess_1", engine_kind="roblox"))

        # Every isolation dimension must change the fingerprint.
        self.assertNotEqual(fp0, base.fingerprint(project_id="proj_b", session_id="sess_1", engine_kind="roblox"))
        self.assertNotEqual(fp0, base.fingerprint(project_id="proj_a", session_id="sess_2", engine_kind="roblox"))
        self.assertNotEqual(fp0, base.fingerprint(project_id="proj_a", session_id="sess_1", engine_kind="web"))
        for field_kwargs in (
            {"provider_id": "anthropic"},
            {"model_id": "gpt-5-mini"},
            {"protocol": "openai_chat"},
            {"account_scope": "acct_b"},
            {"effort": "high"},
            {"capability_revision": "r2"},
            {"tool_mode": "compat_json"},
        ):
            changed = ModelBinding(**{**base.__dict__, **field_kwargs})
            self.assertNotEqual(
                fp0,
                changed.fingerprint(project_id="proj_a", session_id="sess_1", engine_kind="roblox"),
                field_kwargs,
            )

        with self.assertRaises(ValueError):
            ModelBinding(provider_id="openai", model_id="m", protocol="bogus")
        with self.assertRaises(ValueError):
            ModelBinding(provider_id="openai", model_id="m", protocol="openai_chat", tool_mode="bogus")

    def test_envelopes_strip_undo_tokens_and_secrets(self) -> None:
        call = ToolCallEnvelope(
            call_id="c1",
            provider_call_id="pc1",
            name="mesh.generate",
            arguments={"title": "Crate"},
            project_id="proj_a",
            session_id="sess_1",
            scope_epoch="e1",
            origin="model_native",
        )
        self.assertEqual(call.origin, "model_native")
        with self.assertRaises(ValueError):
            ToolCallEnvelope(
                call_id="c2",
                provider_call_id=None,
                name="x",
                arguments={},
                project_id="p",
                session_id="s",
                scope_epoch="e",
                origin="invalid",
            )

        res = ToolResultEnvelope(
            call_id="c1",
            ok=True,
            verified=True,
            mutated=True,
            status="completed",
            summary="Done with sk-proj-1234567890abcdefghijklmnop",
            data={
                "draftId": "d_1",
                "undoToken": "meshundo:secretblob",
                "nested": {
                    "api_key": "should_drop",
                    "accessToken": "should_drop",
                    "password": "pw",
                    "safeNote": "ok",
                    "leakedTokenStr": "effectundo:abc123",
                },
            },
            operation_id="op_1",
            undoable=True,
            receipt={
                "operationId": "op_1",
                "undo_token": "secret",
                "authorization": "Bearer abcdefghijklmnopqrstuvwxyz12345",
                "verified": True,
            },
        )
        payload = res.to_model_payload()
        self.assertNotIn("sk-proj-", payload["summary"])
        self.assertEqual(payload["data"]["draftId"], "d_1")
        self.assertNotIn("undoToken", payload["data"])
        self.assertNotIn("api_key", payload["data"]["nested"])
        self.assertNotIn("accessToken", payload["data"]["nested"])
        self.assertNotIn("password", payload["data"]["nested"])
        self.assertEqual(payload["data"]["nested"]["safeNote"], "ok")
        self.assertEqual(payload["data"]["nested"]["leakedTokenStr"], "[REDACTED]")
        self.assertNotIn("undo_token", payload["receipt"])
        self.assertNotIn("authorization", payload["receipt"])
        self.assertTrue(payload["receipt"]["verified"])
        self.assertEqual(payload["operationId"], "op_1")
        self.assertTrue(payload["undoable"])

    def test_classify_all_15_error_categories(self) -> None:
        cases = [
            ("401 unauthorized invalid api key", None, 401, "PROVIDER_AUTH"),
            ("insufficient_quota billing required", None, 402, "PROVIDER_QUOTA"),
            ("too many requests", None, 429, "PROVIDER_RATE_LIMIT"),
            (TimeoutError("read timed out"), None, None, "PROVIDER_TIMEOUT"),
            ("service unavailable 503", None, 503, "PROVIDER_UNAVAILABLE"),
            ("malformed SSE stream parse error", None, None, "PROTOCOL_INVALID"),
            ("invalid json response", "DECISION_JSON", None, "MODEL_OUTPUT_INVALID"),
            ("schema validation failed", "INVALID_ARGUMENT", None, "TOOL_ARGUMENT_INVALID"),
            ("cross project access", "WRONG_PROJECT", None, "TOOL_SCOPE_DENIED"),
            ("stale revision", "VERSION_CONFLICT", None, "TOOL_VERSION_CONFLICT"),
            ("something exploded in tool", None, None, "TOOL_EXECUTION_FAILED"),
            ("readback mismatch", "VERIFICATION_FAILED", None, "VERIFICATION_FAILED"),
            ("user aborted", "CANCELLED", None, "CANCELLED"),
            ("context_length_exceeded", None, None, "CONTEXT_EXPIRED"),
            ("session not found", "SESSION_INVALID", None, "SESSION_INVALID"),
        ]
        seen = set()
        for err, code, sc, expected in cases:
            got = classify_runtime_error(err, code=code, status_code=sc)
            self.assertEqual(got, expected, (err, code, sc))
            seen.add(got)
        self.assertEqual(seen, ERROR_CATEGORIES)

    def test_discover_capabilities_five_channels_and_precedence(self) -> None:
        # Five major channel snapshots.
        openai_caps = discover_provider_capabilities(
            ProviderDiscoveryRequest(provider_id="openai", model_id="m1", protocol="openai_responses")
        )
        self.assertTrue(openai_caps.native_tool_calls)
        self.assertTrue(openai_caps.persistent_session)
        self.assertEqual(openai_caps.to_dict()["maxContextTokens"], 128000)

        anthropic_caps = discover_provider_capabilities(
            ProviderDiscoveryRequest(provider_id="anthropic", model_id="m2", protocol="anthropic_messages")
        )
        self.assertTrue(anthropic_caps.native_tool_calls)
        self.assertFalse(anthropic_caps.persistent_session)
        self.assertEqual(anthropic_caps.max_context_tokens, 200000)

        gemini_caps = discover_provider_capabilities(
            ProviderDiscoveryRequest(provider_id="gemini", model_id="m3", protocol="gemini_native")
        )
        self.assertTrue(gemini_caps.native_tool_calls)
        self.assertTrue(gemini_caps.structured_output)

        cli_caps = discover_provider_capabilities(
            ProviderDiscoveryRequest(provider_id="agy", model_id="m4", protocol="cli_session")
        )
        self.assertFalse(cli_caps.native_tool_calls)
        self.assertTrue(cli_caps.resumable_session)
        self.assertEqual(cli_caps.source, "protocol:cli_agy")

        compat_caps = discover_provider_capabilities(
            ProviderDiscoveryRequest(provider_id="custom", model_id="gpt-5-fake", protocol="json_compat")
        )
        # Never infer capabilities from model_id substring ("gpt-5-fake").
        self.assertFalse(compat_caps.native_tool_calls)
        self.assertFalse(compat_caps.streaming)

        # Precedence: api_capabilities > channel_cfg > engine_cfg > protocol > fallback.
        merged = discover_provider_capabilities(
            ProviderDiscoveryRequest(
                provider_id="custom",
                model_id="local",
                protocol="json_compat",
                engine_cfg={"maxContextTokens": 16000, "visionInput": True},
                channel_cfg={"maxContextTokens": 48000, "nativeToolCalls": True},
                api_capabilities={"nativeToolCalls": False, "maxOutputTokens": 12000, "capabilityRevision": "r9"},
            )
        )
        self.assertFalse(merged.native_tool_calls)  # api overrides channel/protocol
        self.assertTrue(merged.vision_input)  # engine_cfg overrides protocol json_compat default
        self.assertFalse(merged.streaming)  # untouched protocol json_compat default still applies
        self.assertEqual(merged.max_output_tokens, 12000)  # api wins over protocol
        self.assertEqual(merged.max_context_tokens, 48000)  # channel_cfg overrides engine_cfg and protocol
        self.assertEqual(merged.source, "api_capabilities")
        self.assertEqual(merged.capability_revision, "r9")

        # Unknown provider/protocol uses user overrides over conservative fallback.
        fallback_with_cfg = discover_provider_capabilities(
            ProviderDiscoveryRequest(
                provider_id="unknown_vendor",
                model_id="x",
                engine_cfg={"streaming": False},
                channel_cfg={"streaming": True, "maxContextTokens": 99000},
            )
        )
        self.assertTrue(fallback_with_cfg.streaming)
        self.assertEqual(fallback_with_cfg.max_context_tokens, 99000)
        self.assertFalse(fallback_with_cfg.native_tool_calls)
        self.assertEqual(fallback_with_cfg.source, "channel_cfg")

    def test_events_sanitization_and_adapter_protocol(self) -> None:
        self.assertEqual(len(MODEL_EVENT_TYPES), 10)
        events = [
            make_session_started(turn_id="t1", session_id="s1", provider_id="openai", model_id="m", protocol="openai_responses", reused=True),
            make_turn_started(turn_id="t1", session_id="s1", effort="low", tool_mode="native"),
            make_text_delta(turn_id="t1", session_id="s1", text="hi"),
            make_status(turn_id="t1", session_id="s1", status_code="secret internal prompt leak"),
            make_tool_call(turn_id="t1", session_id="s1", call_id="c1", name="scene.inspect", arguments={"undoToken": "drop"}),
            make_tool_result(turn_id="t1", session_id="s1", call_id="c1", ok=True, status="ok", summary="done"),
            make_usage(turn_id="t1", session_id="s1", input_tokens=10, output_tokens=5, cache_read_tokens=2),
            make_turn_completed(turn_id="t1", session_id="s1"),
            make_error(turn_id="t1", session_id="s1", message="429 throttled", status_code=429),
            make_cancelled(turn_id="t1", session_id="s1"),
        ]
        self.assertEqual({e.type for e in events}, MODEL_EVENT_TYPES)
        status_ev = events[3].to_dict()
        self.assertIn(status_ev["payload"]["statusCode"], SAFE_STATUS_CODES)
        self.assertNotIn("secret", status_ev["payload"]["message"])
        self.assertNotIn("undoToken", events[4].to_dict()["payload"]["arguments"])

        cleaned = sanitize_event_payload(
            {
                "raw_thinking": "hidden",
                "systemPrompt": "secret",
                "apiKey": "sk-12345678901234567890",
                "text": "visible",
                "safe": "Bearer abcdefghijklmnopqrstuvwxyz",
            }
        )
        self.assertEqual(cleaned, {"text": "visible", "safe": "[REDACTED]"})

        self.assertIsInstance(_DummyAdapter(), ProviderAdapter)
        binding = ModelBinding(provider_id="openai", model_id="m", protocol="openai_responses")
        handle = ModelSessionHandle(
            handle_id="h1",
            binding=binding,
            project_id="p1",
            gamecraft_session_id="s1",
            engine_kind="roblox",
        )
        self.assertEqual(handle.fingerprint(), binding.fingerprint(project_id="p1", session_id="s1", engine_kind="roblox"))
        handle.touch()


if __name__ == "__main__":
    unittest.main()
