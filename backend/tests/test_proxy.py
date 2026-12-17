"""Unit tests for cross-platform OS/VPN system proxy detection & resilient HTTP client."""

from __future__ import annotations

import unittest
from unittest import mock

from fastapi.testclient import TestClient

from gas.app import create_app
from gas.engines.clash_ctl import _parse_clash_listeners, _yaml_scalar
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

        resp_nodes = client.get("/api/network/proxy/nodes")
        self.assertEqual(resp_nodes.status_code, 200)
        nb = resp_nodes.json()
        self.assertTrue(nb["ok"])
        self.assertIn("groups", nb)

    def test_clash_yaml_and_listener_parser(self) -> None:
        sample = """
mixed-port: 7897
external-controller: '127.0.0.1:9097'
secret: 'my-secret-123'
listeners:
- name: antigravity-us
  type: mixed
  port: 7896
  listen: 127.0.0.1
  proxy: US-Node
tun:
  enable: true
"""
        self.assertEqual(_yaml_scalar(sample, "mixed-port"), "7897")
        self.assertEqual(_yaml_scalar(sample, "external-controller"), "127.0.0.1:9097")
        self.assertEqual(_yaml_scalar(sample, "secret"), "my-secret-123")
        lns = _parse_clash_listeners(sample)
        self.assertEqual(len(lns), 1)
        self.assertEqual(lns[0]["port"], 7896)
        self.assertEqual(lns[0]["proxy"], "US-Node")

    def test_usage_tracker_passes_proxy_env_and_failure_cooldown(self) -> None:
        from gas.engines import usage_tracker

        usage_tracker._AGY_FAIL_UNTIL = 0.0
        usage_tracker._AGY_FAIL_CACHE = None
        seen_envs: list[dict[str, str]] = []

        def fake_run(cmd, **kwargs):
            seen_envs.append(dict(kwargs.get("env") or {}))
            raise TimeoutError("timed out")

        with mock.patch("gas.engines.usage_tracker.find_agy_bin", return_value="/usr/local/bin/agy"), \
             mock.patch("gas.engines.usage_tracker.build_subprocess_env", return_value={"HTTPS_PROXY": "http://127.0.0.1:17877"}), \
             mock.patch("gas.engines.usage_tracker.subprocess.run", side_effect=fake_run):
            first = usage_tracker._query_agy_usage_sync()
            second = usage_tracker._query_agy_usage_sync()
            forced = usage_tracker._query_agy_usage_sync(force=True)

        self.assertFalse(first["ok"])
        self.assertFalse(second["ok"])
        self.assertFalse(forced["ok"])
        self.assertEqual(len(seen_envs), 2)
        self.assertEqual(seen_envs[0]["HTTPS_PROXY"], "http://127.0.0.1:17877")


if __name__ == "__main__":
    unittest.main()
