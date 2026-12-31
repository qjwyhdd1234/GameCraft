import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from gas.agent import models
from gas.agent.runtime import providers
from gas.agent.runtime.adapters.cli_agy_adapter import classify_cli_error
from gas.agent.runtime.provider_contracts import classify_runtime_error


class CliAgyEofClassificationAndRetryTests(unittest.IsolatedAsyncioTestCase):
    def test_oauth2_url_eof_and_transport_errors_never_misclassify_as_auth(self) -> None:
        transport_cases = [
            'error: Eligibility check failed: Get "https://www.googleapis.com/oauth2/v2/userinfo": EOF',
            'Eligibility check failed: Post "https://oauth2.googleapis.com/token": unexpected EOF',
            'Get "https://www.googleapis.com/oauth2/v2/userinfo": read tcp 127.0.0.1:51234->127.0.0.1:7897: wsarecv: An existing connection was forcibly closed by the remote host.',
            'Get "https://www.googleapis.com/oauth2/v2/userinfo": proxyconnect tcp: dial tcp 127.0.0.1:7897: connectex: No connection could be made',
            'Get "https://accounts.google.com/o/oauth2/auth": connection reset by peer',
            'Get "https://example.com/login": remote error: tls: handshake failure',
        ]
        for detail in transport_cases:
            with self.subTest(provider="cli_agy", detail=detail):
                msg = models._cli_failure("cli_agy", detail)
                self.assertNotIn("登录失效", msg)
                self.assertIn("EOF/代理断开", msg)
                self.assertEqual(classify_cli_error({"ok": False, "error": msg}), "PROVIDER_UNAVAILABLE")
                self.assertEqual(classify_runtime_error(msg), "PROVIDER_UNAVAILABLE")
                self.assertEqual(providers.PlanningFailure(msg, {"ok": False, "error": msg}).error_category, "PROVIDER_UNAVAILABLE")

            with self.subTest(provider="cli_codex", detail=detail):
                msg_codex = models._cli_failure("cli_codex", detail)
                self.assertNotIn("登录失效", msg_codex)
                self.assertIn("EOF/代理断开", msg_codex)
                self.assertEqual(classify_cli_error({"ok": False, "error": msg_codex}), "PROVIDER_UNAVAILABLE")

    def test_oauth2_url_timeout_classifies_as_provider_timeout(self) -> None:
        timeout_cases = [
            'Get "https://www.googleapis.com/oauth2/v2/userinfo": context deadline exceeded',
            'Get "https://www.googleapis.com/oauth2/v2/userinfo": net/http: TLS handshake timeout',
            'Post "https://oauth2.googleapis.com/token": i/o timeout',
        ]
        for detail in timeout_cases:
            with self.subTest(detail=detail):
                msg = models._cli_failure("cli_agy", detail)
                self.assertNotIn("登录失效", msg)
                self.assertIn("超时", msg)
                self.assertEqual(classify_cli_error({"ok": False, "error": msg}), "PROVIDER_TIMEOUT")
                self.assertEqual(classify_runtime_error(msg), "PROVIDER_TIMEOUT")
                self.assertEqual(providers.PlanningFailure(msg, {"ok": False, "error": msg}).error_category, "PROVIDER_TIMEOUT")

    def test_unknown_error_with_oauth2_url_does_not_false_match_auth(self) -> None:
        detail = 'Get "https://www.googleapis.com/oauth2/v2/userinfo": unknown internal glitch'
        msg = models._cli_failure("cli_agy", detail)
        self.assertNotIn("登录失效", msg)
        self.assertIn("未成功返回", msg)

    def test_real_auth_errors_still_classify_as_provider_auth(self) -> None:
        auth_cases = [
            "HTTP 401 Unauthorized",
            "HTTP 403 Forbidden from https://api.example.com (proxy 127.0.0.1:7897)",
            "rpc error: code = Unauthenticated desc = invalid_grant",
            "PermissionDenied: token expired",
            "Please run agy auth login to continue",
            "Error: not logged in",
            "authentication failed: missing credentials",
        ]
        for detail in auth_cases:
            with self.subTest(provider="cli_agy", detail=detail):
                msg = models._cli_failure("cli_agy", detail)
                self.assertIn("登录失效或无权限", msg)
                self.assertEqual(classify_cli_error({"ok": False, "error": msg}), "PROVIDER_AUTH")

        codex_msg = models._cli_failure("cli_codex", "401 Unauthorized: please run codex login")
        self.assertIn("codex login", codex_msg)
        self.assertEqual(classify_cli_error({"ok": False, "error": codex_msg}), "PROVIDER_AUTH")

    async def test_editor_only_retries_once_on_pre_response_eof_and_recovers(self) -> None:
        eof_msg = models._cli_failure(
            "cli_agy",
            'error: Eligibility check failed: Get "https://www.googleapis.com/oauth2/v2/userinfo": EOF',
        )
        calls: list[dict] = []

        async def _fake_execute(provider, prompt, project_root, engine_cfg, model, effort, mode,
                                attached_images, cli_conversation_id, micro_fast, emit, timeout,
                                editor_only, attempt, *, idle_only=False, transport=None):
            calls.append({"prompt": prompt, "transport": transport, "editor_only": editor_only})
            if len(calls) == 1:
                return {
                    "ok": False,
                    "text": eof_msg,
                    "error": eof_msg,
                    "ttft_sec": None,
                    "usage": None,
                    "tool_events": [],
                    "outer_cli_calls": 1,
                    "duration_sec": 0.42,
                }
            return {
                "ok": True,
                "text": '{"kind":"finish","message":"ok"}',
                "error": None,
                "ttft_sec": 0.35,
                "usage": {"prompt_tokens": 100, "completion_tokens": 12},
                "tool_events": [],
                "outer_cli_calls": 1,
                "duration_sec": 1.15,
            }

        with tempfile.TemporaryDirectory() as tmp:
            sentinel_transport = object()
            with (
                patch.object(models, "_execute_cli", new=AsyncMock(side_effect=_fake_execute)),
                patch.object(models, "_CLI_TRANSIENT_NETWORK_RETRY_DELAY_SEC", 0.0),
            ):
                res = await models.run_local_cli_turn(
                    "cli_agy",
                    "delta prompt",
                    Path(tmp),
                    engine_cfg={},
                    model="gemini-4-neon-high",
                    editor_only=True,
                    idle_only=True,
                    fresh_prompt="full fresh prompt",
                    transport=sentinel_transport,
                )

        self.assertTrue(res["ok"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["prompt"], "delta prompt")
        self.assertIs(calls[0]["transport"], sentinel_transport)
        self.assertEqual(calls[1]["prompt"], "full fresh prompt")
        self.assertIsNone(calls[1]["transport"])
        self.assertEqual(res["outer_cli_calls"], 2)
        self.assertEqual(res["transient_network_retry_count"], 1)
        self.assertEqual(len(res["cli_attempts"]), 2)

    async def test_editor_only_stops_after_one_retry_if_eof_persists(self) -> None:
        eof_msg = models._cli_failure(
            "cli_agy",
            'error: Eligibility check failed: Get "https://www.googleapis.com/oauth2/v2/userinfo": EOF',
        )
        fake = AsyncMock(return_value={
            "ok": False,
            "text": eof_msg,
            "error": eof_msg,
            "ttft_sec": None,
            "usage": None,
            "tool_events": [],
            "outer_cli_calls": 1,
            "duration_sec": 0.5,
        })
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(models, "_execute_cli", new=fake),
                patch.object(models, "_CLI_TRANSIENT_NETWORK_RETRY_DELAY_SEC", 0.0),
            ):
                res = await models.run_local_cli_turn(
                    "cli_agy",
                    "hello",
                    Path(tmp),
                    engine_cfg={},
                    model="gemini-4-neon-high",
                    editor_only=True,
                    idle_only=True,
                )

        self.assertFalse(res["ok"])
        self.assertEqual(fake.await_count, 2)
        self.assertEqual(res["transient_network_retry_count"], 1)
        self.assertEqual(len(res["cli_attempts"]), 2)
        self.assertIn("EOF/代理断开", res["error"])
        self.assertEqual(classify_cli_error(res), "PROVIDER_UNAVAILABLE")

    async def test_no_retry_for_auth_post_ttft_timeout_protocol_or_non_editor_mode(self) -> None:
        eof_msg = models._cli_failure(
            "cli_agy",
            'error: Eligibility check failed: Get "https://www.googleapis.com/oauth2/v2/userinfo": EOF',
        )
        auth_msg = models._cli_failure("cli_agy", "HTTP 401 Unauthorized")
        no_retry_cases = [
            ("auth_error", {"ok": False, "text": auth_msg, "error": auth_msg, "ttft_sec": None}, True),
            ("post_ttft_eof", {"ok": False, "text": eof_msg, "error": eof_msg, "ttft_sec": 0.9}, True),
            ("timed_out", {"ok": False, "timed_out": True, "text": eof_msg, "error": eof_msg, "ttft_sec": None}, True),
            ("has_usage", {"ok": False, "text": eof_msg, "error": eof_msg, "ttft_sec": None, "usage": {"prompt_tokens": 5}}, True),
            ("protocol_rejected", {"ok": False, "text": eof_msg, "error": eof_msg, "ttft_sec": None, "planner_protocol_rejected": True}, True),
            ("non_editor_mode", {"ok": False, "text": eof_msg, "error": eof_msg, "ttft_sec": None}, False),
        ]
        for label, attempt_payload, editor_only in no_retry_cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                fake = AsyncMock(return_value={
                    "tool_events": [],
                    "outer_cli_calls": 1,
                    "duration_sec": 0.3,
                    **attempt_payload,
                })
                with (
                    patch.object(models, "_execute_cli", new=fake),
                    patch.object(models, "_CLI_TRANSIENT_NETWORK_RETRY_DELAY_SEC", 0.0),
                ):
                    res = await models.run_local_cli_turn(
                        "cli_agy",
                        "hello",
                        Path(tmp),
                        engine_cfg={},
                        model="gemini-4-neon-high",
                        editor_only=editor_only,
                        idle_only=editor_only,
                    )
                self.assertFalse(res["ok"])
                self.assertEqual(fake.await_count, 1)
                self.assertNotIn("transient_network_retry_count", res)


if __name__ == "__main__":
    unittest.main()
