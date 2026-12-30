"""W1-C3 gateway regressions. All HTTP stays in-process, including simulated tunnel traffic."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gas.engines import mcp_gateway as gateway


_CALLBACK = "https://oauth-redirect.googleusercontent.com/r/fixture"
_OTHER_CALLBACK = "https://oauth-redirect.googleusercontent.com/a/other"
_VERIFIER = "S256-fixture_" + "a" * 43
_CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(_VERIFIER.encode("ascii")).digest()).rstrip(b"=").decode()
_PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.object(gateway, "_SECRET_FILE", self.root / "secret.json"))
        self.settings = {"authMode": "oauth", "permissionMode": "confirm_write"}
        self.config = Mock()
        self.config.load.return_value = {"mcpGateway": self.settings}
        self.config.get_project.return_value = {"id": "fixture", "root": str(self.root)}
        self.tunnel = {"running": False, "origin": ""}
        self.gw = self.new_gateway()
        self.http = self.client(self.gw)
        self.secret = f"/mcp/{self.gw._secret}"
        self.voice = f"/mcp-voice/{self.gw._secret}"

    def new_gateway(self):
        gw = gateway.GameCraftMcpGateway(
            db=Mock(), config_store=self.config, studio_bridge=Mock(),
            oauth_state_path=self.root / "oauth.json",
            tunnel_state_path=self.root / "tunnel.json",
            tunnel_log_path=self.root / "tunnel.log",
        )
        gw.tunnel.status = Mock(return_value=self.tunnel)
        gw.set_active_session("session")
        return gw

    def client(self, gw, peer="127.0.0.1", host="127.0.0.1:47891"):
        transport = httpx.ASGITransport(app=gw._build_asgi_app(), client=(peer, 40200))
        client = httpx.AsyncClient(transport=transport, base_url=f"http://{host}", trust_env=False)
        self.addAsyncCleanup(client.aclose)
        return client

    async def register(self, method=None):
        body = {"redirect_uris": [_CALLBACK]}
        if method is not None:
            body["token_endpoint_auth_method"] = method
        response = await self.http.post("/oauth/register", json=body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def authorize_params(self, client):
        return {
            "client_id": client["client_id"], "redirect_uri": _CALLBACK,
            "state": "state&return", "response_type": "code",
            "code_challenge": _CHALLENGE, "code_challenge_method": "S256",
        }

    async def begin(self, client, *, legacy=False):
        params = self.authorize_params(client)
        if legacy:
            del params["code_challenge_method"], params["response_type"]
        response = await self.http.get("/oauth/authorize", params=params)
        self.assertEqual(response.status_code, 302, response.text)
        return parse_qs(urlsplit(response.headers["location"]).query)["ticket"][0]

    async def poll(self, ticket):
        return await self.http.get("/oauth/authorize", params={"ticket": ticket})

    async def grant(self, client, *, legacy=False):
        ticket = await self.begin(client, legacy=legacy)
        await self.gw.resolve_approval(ticket, True)
        response = await self.poll(ticket)
        self.assertEqual(response.status_code, 302)
        location = response.headers["location"]
        self.assertEqual(location.split("?")[0], _CALLBACK)
        query = parse_qs(urlsplit(location).query)
        self.assertEqual(query["state"], ["state&return"])
        return {"grant_type": "authorization_code", "code": query["code"][0], "code_verifier": _VERIFIER}

    async def test_auth_modes_are_exclusive_including_preflight(self):
        metadata = await self.http.get("/.well-known/oauth-authorization-server")
        self.assertEqual(metadata.json()["code_challenge_methods_supported"], ["S256"])
        response = await self.http.post("/mcp", json=_PING)
        self.assertEqual(response.status_code, 401)
        self.assertIn("/.well-known/oauth-protected-resource", response.headers["www-authenticate"])
        self.assertFalse(self.gw.status(include_secrets=True)["voiceLocalEndpointUrl"])
        for mode in ("oauth", "unknown", ""):
            self.settings["authMode"] = mode
            for path in (self.secret, self.voice):
                with self.subTest(mode=mode, path=path.split("/")[1]):
                    self.assertEqual((await self.http.post(path, json=_PING)).status_code, 404)
                    self.assertEqual((await self.http.options(path)).status_code, 404)
        self.settings["authMode"] = "secret_url"
        self.assertEqual((await self.http.get("/healthz")).status_code, 200)
        for path in (self.secret, self.voice):
            self.assertEqual((await self.http.post(path, json=_PING)).json()["result"], {})
            self.assertEqual((await self.http.post(path + "x", json=_PING)).status_code, 404)
        for path in ("/mcp", "/oauth/register", "/oauth/token", "/oauth/revoke"):
            self.assertEqual((await self.http.post(path, json={})).status_code, 404)
        for path in ("/.well-known/oauth-protected-resource", "/oauth/authorize"):
            self.assertEqual((await self.http.get(path)).status_code, 404)
        self.assertNotIn(self.gw._secret, str(self.gw.status()))

    async def test_voice_requires_direct_loopback_even_with_an_active_tunnel(self):
        self.settings["authMode"] = "secret_url"
        forwarded = {"host": "tunnel.example", "cf-connecting-ip": "192.0.2.10"}
        self.assertEqual((await self.http.post(self.secret, headers=forwarded, json=_PING)).status_code, 404)
        self.tunnel.update(running=True, origin="https://tunnel.example")
        self.assertEqual((await self.http.post(self.secret, headers=forwarded, json=_PING)).status_code, 200)
        for headers in (
            forwarded, {"host": "tunnel.example"}, {"forwarded": "for=127.0.0.1"},
            {"x-forwarded-for": "127.0.0.1"}, {"cf-ray": "fixture"},
            {"x-forwarded-proto": "https"}, {"origin": "https://tunnel.example"},
        ):
            with self.subTest(headers=headers):
                response = await self.http.post(self.voice, json=_PING, headers=headers)
                self.assertEqual(response.status_code, 404)
        remote = self.client(self.gw, peer="192.0.2.1")
        self.assertEqual((await remote.post(self.voice, json=_PING)).status_code, 404)
        local = self.client(self.gw, peer="::1", host="[::1]:47891")
        self.assertEqual((await local.post(self.voice, json=_PING)).status_code, 200)
        self.settings["authMode"] = "oauth"
        self.assertEqual((await self.http.post(self.secret, headers=forwarded, json=_PING)).status_code, 404)

    async def test_authorization_requires_exact_registered_callback_and_s256(self):
        invalid = await self.http.post("/oauth/register", json={
            "redirect_uris": [_CALLBACK], "token_endpoint_auth_method": "unknown",
        })
        self.assertEqual(invalid.status_code, 400)
        client = await self.register()
        for change in (
            {"redirect_uri": _OTHER_CALLBACK}, {"redirect_uri": _CALLBACK + "?new=1"},
            {"code_challenge": None}, {"code_challenge": "short"}, {"code_challenge_method": "plain"},
            {"response_type": "token"}, {"client_id": "unregistered"}, {"ticket": "unknown"},
        ):
            with self.subTest(change=change):
                params = {**self.authorize_params(client), **change}
                response = await self.http.get("/oauth/authorize", params={k: v for k, v in params.items() if v is not None})
                self.assertEqual(response.status_code, 400)
        self.assertFalse(self.gw.status()["pendingApprovals"])

    async def test_pairing_decision_and_callback_are_single_use(self):
        client = await self.register()
        for approved in (True, False):
            ticket = await self.begin(client)
            self.assertEqual((await self.poll(ticket)).status_code, 200)
            self.assertEqual(len(self.gw.status()["pendingApprovals"]), 1)
            await self.gw.resolve_approval(ticket, approved)
            with self.assertRaises(KeyError):
                await self.gw.resolve_approval(ticket, not approved)
            response = await self.poll(ticket)
            self.assertEqual(response.status_code, 302)
            query = parse_qs(urlsplit(response.headers["location"]).query)
            self.assertEqual("code" in query, approved)
            if not approved:
                self.assertEqual(query["error"], ["access_denied"])
            self.assertEqual((await self.poll(ticket)).status_code, 400)
        self.assertFalse(self.gw._approvals)
        self.assertFalse(self.gw._approval_futures)
        self.assertEqual(len(self.gw._oauth_codes), 1)

    async def test_expired_and_non_pairing_tickets_are_not_accepted(self):
        client = await self.register()
        for resolved in (True, False):
            ticket = await self.begin(client)
            if resolved:
                await self.gw.resolve_approval(ticket, True)
            self.gw._approvals[ticket]["createdAt"] -= gateway._OAUTH_TICKET_TTL
            self.assertEqual((await self.poll(ticket)).status_code, 400)
            with self.assertRaises(KeyError):
                await self.gw.resolve_approval(ticket, True)
        self.gw._approvals["fixture"] = {"kind": "tool_write", "resolved": True, "approved": True}
        self.assertEqual((await self.poll("fixture")).status_code, 400)
        self.assertIn("fixture", self.gw._approvals)
        self.assertFalse(self.gw._oauth_codes)

    async def test_switching_away_from_oauth_discards_pending_pairings_and_codes(self):
        client = await self.register()
        grant = await self.grant(client)
        pending = await self.begin(client)
        approved = await self.begin(client)
        await self.gw.resolve_approval(approved, True)
        self.settings["authMode"] = "secret_url"
        self.assertFalse(self.gw.status()["pendingApprovals"])
        with self.assertRaises(KeyError):
            await self.gw.resolve_approval(pending, True)
        self.settings["authMode"] = "oauth"
        self.assertEqual((await self.poll(approved)).status_code, 400)
        self.assertEqual((await self.http.post("/oauth/token", json=grant)).status_code, 400)

    async def test_public_client_pkce_exchange_refresh_and_replay(self):
        client = await self.register()
        other = await self.register()
        grant = await self.grant(client, legacy=True)
        for change in (
            {"client_id": other["client_id"]}, {"redirect_uri": _OTHER_CALLBACK},
            {"code_verifier": "z" * 43}, {"code_verifier": "无" * 43}, {"code_verifier": ""},
            {"client_id": client["client_id"], "client_secret": "wrong"},
        ):
            with self.subTest(change=change):
                response = await self.http.post("/oauth/token", json={**grant, **change})
                self.assertIn(response.status_code, (400, 401))
                self.assertFalse(self.gw._oauth_tokens)
        tokens = (await self.http.post("/oauth/token", json=grant)).json()
        self.assertEqual((await self.http.post("/oauth/token", json=grant)).status_code, 400)
        refresh = tokens["refresh_token"]
        for bearer in (refresh, "rf:" + refresh):
            response = await self.http.post("/mcp", json=_PING, headers={"authorization": f"Bearer {bearer}"})
            self.assertEqual(response.status_code, 401)
        form = {"grant_type": "refresh_token", "refresh_token": refresh}
        wrong = await self.http.post("/oauth/token", data={**form, "client_id": other["client_id"]})
        self.assertEqual(wrong.status_code, 401)
        renewed = (await self.http.post("/oauth/token", data=form)).json()
        self.assertEqual(renewed["refresh_token"], refresh)
        self.assertNotEqual(renewed["access_token"], tokens["access_token"])
        headers = {"authorization": f"Bearer {renewed['access_token']}"}
        self.assertEqual((await self.http.post("/mcp", json=_PING, headers=headers)).status_code, 200)

    async def test_confidential_client_auth_is_bound_to_exchange_refresh_and_revocation(self):
        for method in ("client_secret_post", "client_secret_basic"):
            with self.subTest(method=method):
                client = await self.register(method)
                cid, secret = client["client_id"], client["client_secret"]
                basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
                post_auth = {"client_id": cid, "client_secret": secret}
                basic_headers = {"authorization": f"Basic {basic}"}
                use_basic = method == "client_secret_basic"
                auth = {} if use_basic else post_auth
                headers = basic_headers if use_basic else {}
                grant = {**await self.grant(client), "redirect_uri": _CALLBACK}
                for bad_form, bad_headers in (
                    ({"client_id": cid}, {}),
                    ({"client_id": cid, "client_secret": "wrong"}, {}),
                    ({}, {"authorization": "Basic invalid"}),
                    (post_auth, basic_headers),
                    (post_auth if use_basic else {}, {} if use_basic else basic_headers),
                ):
                    bad = await self.http.post("/oauth/token", data={**grant, **bad_form}, headers=bad_headers)
                    self.assertEqual(bad.status_code, 401)
                response = await self.http.post("/oauth/token", data={**grant, **auth}, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                refresh = response.json()["refresh_token"]
                form = {"grant_type": "refresh_token", "refresh_token": refresh}
                # Reload the registry from the isolated state file, including the auth method.
                restarted = self.client(self.new_gateway())
                self.assertEqual((await restarted.post("/oauth/token", data=form)).status_code, 401)
                renewed = await restarted.post("/oauth/token", data={**form, **auth}, headers=headers)
                self.assertEqual(renewed.json()["refresh_token"], refresh)
                revoke = {"token": refresh}
                self.assertEqual((await restarted.post("/oauth/revoke", data=revoke)).status_code, 401)
                allowed = await restarted.post("/oauth/revoke", data={**revoke, **auth}, headers=headers)
                self.assertEqual(allowed.status_code, 200)
                revoked = await restarted.post("/oauth/token", data={**form, **auth}, headers=headers)
                self.assertEqual(revoked.status_code, 400)

    async def test_registration_capacity_preserves_paired_client_across_restart(self):
        with patch.object(gateway, "_OAUTH_CLIENT_LIMIT", 1):
            client = await self.register("none")
            grant = await self.grant(client)
            response = await self.http.post("/oauth/token", json={**grant, "client_id": client["client_id"]})
            headers = {"authorization": f"Bearer {response.json()['access_token']}"}
            full = await self.http.post("/oauth/register", json={"redirect_uris": [_OTHER_CALLBACK]})
            self.assertEqual(full.status_code, 429)
            self.assertEqual(list(self.gw._oauth_clients), [client["client_id"]])
            restored = self.client(self.new_gateway())
            self.assertEqual((await restored.post("/mcp", json=_PING, headers=headers)).status_code, 200)

    async def test_legacy_pairing_keeps_access_without_downgrading_client_auth(self):
        client = await self.register("client_secret_post")
        credentials = {key: client[key] for key in ("client_id", "client_secret")}
        grant = await self.grant(client)
        tokens = (await self.http.post("/oauth/token", json={**grant, **credentials})).json()
        # Older builds persisted the secret, but not the requested method.
        del self.gw._oauth_clients[client["client_id"]]["token_endpoint_auth_method"]
        self.gw._save_oauth_state()
        restored = self.client(self.new_gateway())
        headers = {"authorization": f"Bearer {tokens['access_token']}"}
        self.assertEqual((await restored.post("/mcp", json=_PING, headers=headers)).status_code, 200)
        refresh = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}
        self.assertEqual((await restored.post("/oauth/token", json=refresh)).status_code, 401)
        response = await restored.post("/oauth/token", json={**refresh, **credentials})
        self.assertEqual(response.status_code, 200)

    async def test_playtest_requires_write_confirmation_before_dispatch_including_legacy_alias(self):
        self.settings["authMode"] = "secret_url"
        args = {"client_test_luau": "return true"}
        tool = "gamecraft_playtest_verify"
        executor = Mock(latest_snapshot_payload=None, code_touched_files=[])
        executor.execute = AsyncMock(return_value={"ok": True})
        self.enterContext(patch("gas.agent.tools.LocalToolExecutor", return_value=executor))
        self.enterContext(patch.object(self.gw, "_schedule_reflow"))
        approvals = []

        async def decide(event):
            if event["type"] == "mcp_approval_request":
                item = event["approval"]
                approvals.append(item["kind"])
                await self.gw.resolve_approval(item["id"], len(approvals) == 3)

        self.gw.set_broadcast(decide)
        for name in (tool, "dreamcraft_playtest_verify", tool):
            msg = {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": name, "arguments": args}}
            result = (await self.http.post(self.secret, json=msg)).json()["result"]
            if len(approvals) < 3:
                self.assertTrue(result["isError"])
                executor.execute.assert_not_awaited()
            else:
                self.assertFalse(result["isError"])
        self.assertEqual(approvals, ["tool_write"] * 3)
        executor.execute.assert_awaited_once_with("studio_verify_gameplay", args)
        self.assertFalse(self.gw._approvals)
        self.assertFalse(self.gw._approval_futures)
