"""Wave 1. Exercise the same ASGI boundary as a local socket, using disposable stores."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from gas import cli, config, voice_mcp_stdio
from gas.app import create_app
from gas.db import StudioDB


class LocalBoundary(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp)
        self.project = self.root / "project"
        self.project.mkdir()
        self.cfg = config.ConfigStore(self.root / "config.json")
        self.pid = self.cfg.add_project(str(self.project), "P", "web")["activeProjectId"]
        self.db = StudioDB(self.root / "studio.db")
        self.dist = self.root / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<html><head></head></html>")
        self.client = self.make_client()
        self.headers = {"X-GameCraft-Token": config.get_local_auth_token()}

    def make_client(self):
        app = create_app(config_store=self.cfg, db=self.db, frontend_dist=self.dist)
        client = TestClient(app, base_url="http://127.0.0.1:47890", client=("127.0.0.1", 32100))
        self.addCleanup(client.close)
        return client

    def test_default_deny_before_handlers_and_validation(self):
        for method, path in [
            ("GET", "/api/projects"),
            ("POST", "/api/studio/verify-gameplay"),
            ("PATCH", "/api/config"),
            ("DELETE", "/api/sessions/missing"),
            ("POST", "/api/stage2/mcp-servers/upsert"),
            ("POST", "/api/fleet/authorize"),
            ("POST", "/api/gemini-web/ingest-image"),
            ("POST", "/api/providers/probe"),
            ("GET", "/api/new-route"),
            ("GET", "/openapi.json"),
            ("POST", "/api/health"),
        ]:
            with self.subTest(path=path):
                self.assertEqual(self.client.request(method, path).status_code, 403)
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        self.assertEqual(self.client.get("/api/config", headers=self.headers).status_code, 200)

    def test_bad_origin_is_rejected_even_with_credentials(self):
        for method in ("OPTIONS", "POST", "GET", "PATCH", "DELETE"):
            for origin in ("null", "https://example.invalid", "http://localhost:9999"):
                self.assertEqual(
                    self.client.request(
                        method, "/api/config", headers={**self.headers, "Origin": origin}
                    ).status_code,
                    403,
                )
        self.assertEqual(
            self.client.get(
                "/api/config",
                headers=[*self.headers.items(), ("Origin", "null"), ("Origin", "http://127.0.0.1:47890")],
            ).status_code,
            403,
        )

    def test_ambiguous_hosts_and_forwarded_credentials_are_rejected(self):
        for host in ("localhost:80@other", "[::1]example.invalid", "127.0.0.1:65536"):
            self.assertEqual(
                self.client.get("/api/config", headers={**self.headers, "Host": host}).status_code, 403
            )
        self.assertEqual(
            self.client.get(
                "/api/config", headers={**self.headers, "Sec-Fetch-Site": "cross-site"}
            ).status_code,
            403,
        )

    def test_nonlocal_peer_cannot_bootstrap_or_borrow_a_token(self):
        client = TestClient(self.client.app, base_url="http://127.0.0.1:47890", client=("192.0.2.4", 12000))
        self.addCleanup(client.close)
        self.assertEqual(client.get("/").status_code, 403)
        self.assertEqual(client.get("/api/config", headers=self.headers).status_code, 403)
        self.assertFalse(config.is_allowed_local_origin("http://[::1]invalid:47890"))

    def test_approval_must_be_an_explicit_boolean(self):
        with patch(
            "gas.app.GameCraftMcpGateway.resolve_approval", new_callable=AsyncMock, return_value={"ok": True}
        ) as resolve:
            for body, expected in (({}, False), ({"approved": "false"}, False), ({"approved": True}, True)):
                response = self.client.post(
                    "/api/mcp-gateway/approve/sample", json=body, headers=self.headers
                )
                self.assertEqual(response.status_code, 200)
                resolve.assert_awaited_with("sample", expected)

    def test_no_development_ports_in_release(self):
        with patch.object(sys, "frozen", True, create=True), patch.dict(os.environ, GAMECRAFT_DEV="1"):
            client = self.make_client()
            self.assertFalse(config.is_allowed_local_origin("http://localhost:5173"))
            for verb in ("OPTIONS", "GET"):
                res = client.request(
                    verb,
                    "/api/config",
                    headers={
                        **self.headers,
                        "Origin": "http://localhost:5173",
                        "Access-Control-Request-Method": "GET",
                    },
                )
                self.assertEqual(res.status_code, 403)
                self.assertNotIn("access-control-allow-origin", res.headers)

    def test_bootstrap_and_workspace_isolation(self):
        index = self.client.get("/")
        self.assertIn("HttpOnly", index.headers["set-cookie"])
        self.assertIn("gc-auth-token", index.text)
        self.assertEqual(self.client.get("/api/config").status_code, 200)
        for name in ("page.html", "drawing.svg"):
            (self.project / name).write_text("<svg/>" if name.endswith(".svg") else "<html></html>")
        for path in (
            "/api/workspace/raw?path=page.html",
            "/api/workspace/raw?path=drawing.svg",
            "/api/workspace/thumb?path=drawing.svg",
            f"/api/workspace/site/{self.pid}/page.html",
        ):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn("sandbox", response.headers["content-security-policy"])
            self.assertNotIn("allow-same-origin", response.headers["content-security-policy"])
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def test_image_source_and_session_are_scoped(self):
        external = self.root / "outside.png"
        external.write_bytes(b"test")
        other = self.db.create_session("other")["id"]
        local = self.project / "local.png"
        local.write_bytes(b"test")
        with patch(
            "gas.app.ingest_gemini_web_image", new_callable=AsyncMock, return_value={"ok": True}
        ) as ingest:
            for body in ({"srcPath": str(external)}, {"srcPath": str(local), "sessionId": other}):
                res = self.client.post("/api/gemini-web/ingest-image", headers=self.headers, json=body)
                self.assertEqual(res.status_code, 403)
            ingest.assert_not_awaited()
            self.assertEqual(
                self.client.post(
                    "/api/gemini-web/ingest-image", headers=self.headers, json={"srcPath": str(local)}
                ).status_code,
                200,
            )
            ingest.assert_awaited_once()

    def test_probe_rejects_mixed_dns_and_redacts_failures(self):
        import asyncio

        answers = [(0, 0, 0, "", ("8.8.8.8", 443)), (0, 0, 0, "", ("192.168.0.12", 443))]
        with (
            patch.object(asyncio.BaseEventLoop, "getaddrinfo", new_callable=AsyncMock, return_value=answers),
            patch(
                "gas.app.probe_remote_provider",
                new_callable=AsyncMock,
                return_value={"ok": False, "error": "sample-secret"},
            ) as probe,
        ):
            response = self.client.post(
                "/api/providers/probe", headers=self.headers, json={"base_url": "https://sample.invalid"}
            )
            self.assertEqual(response.status_code, 403)
            probe.assert_not_awaited()
            response = self.client.post(
                "/api/providers/probe", headers=self.headers, json={"api_key": "sample-secret"}
            )
            self.assertNotIn("sample-secret", response.text)
            probe.assert_awaited_once()

    def test_probe_rejects_unsafe_targets_before_network(self):
        with patch(
            "gas.app.probe_remote_provider", new_callable=AsyncMock, return_value={"ok": True}
        ) as probe:
            for url in (
                "file:///tmp",
                "http://169.254.169.254",
                "http://user:pass@localhost:8000",
                "http://127.0.0.1:47890",
                "http://[::1]:47891",
            ):
                result = self.client.post(
                    "/api/providers/probe", headers=self.headers, json={"base_url": url}
                )
                self.assertIn(result.status_code, (400, 403))
            probe.assert_not_awaited()
            self.client.post(
                "/api/providers/probe", headers=self.headers, json={"base_url": "http://127.0.0.1:4000/v1"}
            )
            probe.assert_awaited_once()


class Confidentiality(unittest.TestCase):
    def test_config_nested_and_proxy_credentials_round_trip(self):
        real = {
            "engine": {
                "anthropicApiKey": "sk-secret-anthropic",
                "providers": {"gemini": {"apiKey": "AIza-secret-credential"}},
            },
            "network": {"proxyUrl": "http://person:secret-password@localhost:1080"},
            "activeProxy": "http://person:secret-password@localhost:1080",
            "effectiveProxy": "http://person:secret-password@localhost:1080",
            "providers": {"custom": {"accessToken": "secret-token"}},
        }
        masked = config._mask_config_secrets(real)
        self.assertNotIn("secret-", json.dumps(masked))
        self.assertNotIn("person", json.dumps(masked))
        self.assertEqual(config._preserve_masked_secrets(real, masked), real)

    def test_reorder_delete_and_duplicate_suffixes(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = config.ConfigStore(Path(root) / "config.json")
            keys = ["AIza-original-A1234", "AIza-original-B1234", "AIza-secret-C5678"]
            cfg.update({"engine": {"geminiApiKeys": keys}})
            masked = cfg.mask_for_ui()["engine"]["geminiApiKeys"]
            self.assertNotEqual(masked[0], masked[1])
            cfg.update({"engine": {"geminiApiKeys": [masked[2], masked[1]]}})
            self.assertEqual(cfg.load()["engine"]["geminiApiKeys"], [keys[2], keys[1]])
            with self.assertRaises(ValueError):
                cfg.update({"engine": {"geminiApiKeys": [masked[0]]}})
            self.assertEqual(cfg.load()["engine"]["geminiApiKeys"], [keys[2], keys[1]])

    def test_cli_never_forwards_local_token_to_other_hosts(self):
        with (
            patch.object(cli, "discover_server_token", return_value="fake"),
            patch.object(cli.urllib.request, "urlopen") as direct,
            patch.object(cli.urllib.request, "build_opener") as builder,
        ):
            result = cli._http_json("https://example.invalid", "GET", "/api/config")
            self.assertFalse(result["ok"])
            direct.assert_not_called()
            builder.assert_not_called()
            cli._http_json("http://127.0.0.1:47890", "GET", "/api/health")
            self.assertEqual(builder.call_args.args[0].proxies, {})

    def test_voice_offline_errors_do_not_echo_endpoint(self):
        url = "http://127.0.0.1/mcp-voice/sample-secret"
        with patch.object(voice_mcp_stdio.urllib.request, "build_opener") as make:
            make.return_value.open.side_effect = OSError(url)
            for method in ("initialize", "tools/call"):
                item = voice_mcp_stdio._forward_to_http(url, {"id": 1, "method": method})
                self.assertNotIn("sample-secret", json.dumps(item))
