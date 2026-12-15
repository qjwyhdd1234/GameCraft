"""Unit tests for cross-platform OS/VPN system proxy detection & resilient HTTP client."""

from __future__ import annotations

import unittest
from unittest import mock

from fastapi.testclient import TestClient

from gas.app import create_app
from gas.engines.proxy import (
    _is_loopback_url,
    _parse_scutil_proxy_output,
    build_subprocess_env,
    format_network_error,
    resolve_proxy_settings,
)


class TestSystemProxy(unittest.TestCase):
    def test_parse_macos_scutil_proxy(self) -> None:
        sample = """
<dictionary> {
  ExceptionsList : <array> {
    0 : 127.0.0.1
    1 : *.local
    2 : 169.254/16
  }
  HTTPEnable : 1
  HTTPPort : 7890
  HTTPProxy : 127.0.0.1
  HTTPSEnable : 1
  HTTPSPort : 7890
  HTTPSProxy : 127.0.0.1
  SOCKSEnable : 1
  SOCKSPort : 7891
  SOCKSProxy : 127.0.0.1
}
"""
        parsed = _parse_scutil_proxy_output(sample)
        self.assertEqual(parsed["httpProxy"], "http://127.0.0.1:7890")
        self.assertEqual(parsed["httpsProxy"], "http://127.0.0.1:7890")
        self.assertEqual(parsed["socksProxy"], "socks5://127.0.0.1:7891")
        self.assertIn("127.0.0.1", parsed["noProxy"])
        self.assertIn("localhost", parsed["noProxy"])

    def test_loopback_bypass(self) -> None:
        self.assertTrue(_is_loopback_url("http://127.0.0.1:4000/v1/models"))
        self.assertTrue(_is_loopback_url("http://localhost:11434/v1/chat/completions"))
        self.assertFalse(_is_loopback_url("https://api.openai.com/v1/chat/completions"))

    def test_manual_and_direct_modes(self) -> None:
        manual = resolve_proxy_settings({"proxyMode": "manual", "proxyUrl": "127.0.0.1:7897"})
        self.assertEqual(manual["mode"], "manual")
        self.assertEqual(manual["effectiveProxy"], "http://127.0.0.1:7897")

        direct = resolve_proxy_settings({"proxyMode": "direct"})
        self.assertEqual(direct["mode"], "direct")
        self.assertEqual(direct["effectiveProxy"], "")

    def test_subprocess_env_inherits_proxy(self) -> None:
        env = build_subprocess_env({"proxyMode": "manual", "proxyUrl": "http://127.0.0.1:7890"})
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:7890")
        self.assertEqual(env["HTTP_PROXY"], "http://127.0.0.1:7890")
        self.assertIn("127.0.0.1", env["NO_PROXY"])

    def test_format_network_error_actionable(self) -> None:
        msg = format_network_error(TimeoutError("timed out"), "https://api.openai.com", {"proxyMode": "direct"})
        self.assertIn("超时", msg)
        self.assertIn("VPN", msg)

    def test_fastapi_proxy_endpoint(self) -> None:
        app = create_app()
        client = TestClient(app)
        resp = client.get("/api/network/proxy")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertIn("mode", body)
        self.assertIn("effectiveNoProxy", body)


if __name__ == "__main__":
    unittest.main()
