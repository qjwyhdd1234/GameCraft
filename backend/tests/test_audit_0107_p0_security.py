"""Comprehensive security, auth, concurrency, M4 decision & boundary tests for GameCraft 0.10.7 release gate."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx
from starlette.websockets import WebSocketDisconnect
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gas import cli
from gas.app import create_app
from gas.config import (
    ConfigStore,
    default_config,
    get_local_auth_token,
    is_allowed_local_origin,
    validate_ws_connection,
)
from gas.db import StudioDB
from gas.engines.adaptive_builder import CreativeCardManager
from gas.engines.blender_runner import run_blender_script
from gas.engines.studio_bridge import StudioBridge


class _DummyBridge(StudioBridge):
    async def list_studios(self, *args, **kwargs):
        return []


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Audit0107P0SecurityTests(unittest.TestCase):
    @patch.dict(os.environ, GAMECRAFT_DEV="1")
    def test_01_local_auth_helpers_and_origin_allowlist(self) -> None:
        tok1 = get_local_auth_token()
        tok2 = get_local_auth_token()
        self.assertTrue(len(tok1) >= 24)
        self.assertEqual(tok1, tok2)

        prev_auth_token = os.environ.get("GAMECRAFT_AUTH_TOKEN")
        try:
            os.environ["GAMECRAFT_AUTH_TOKEN"] = "override-token-xyz"
            self.assertEqual(get_local_auth_token(), "override-token-xyz")
        finally:
            if prev_auth_token is None:
                os.environ.pop("GAMECRAFT_AUTH_TOKEN", None)
            else:
                os.environ["GAMECRAFT_AUTH_TOKEN"] = prev_auth_token

        # Allowed origins
        self.assertTrue(is_allowed_local_origin("http://127.0.0.1:47890"))
        self.assertTrue(is_allowed_local_origin("http://localhost:47890"))
        self.assertTrue(is_allowed_local_origin("http://[::1]:47890"))
        self.assertTrue(is_allowed_local_origin("http://127.0.0.1:49123", server_port=49123))
        self.assertTrue(is_allowed_local_origin("http://localhost:5173"))
        self.assertTrue(is_allowed_local_origin("http://127.0.0.1:5174"))
        self.assertTrue(is_allowed_local_origin("http://localhost:5178"))
        with patch.dict(os.environ, GAMECRAFT_DEV="0"):
            self.assertFalse(is_allowed_local_origin("http://localhost:5178"))

        # Rejected origins
        self.assertFalse(is_allowed_local_origin("https://evil.example"))
        self.assertFalse(is_allowed_local_origin("http://localhost:9999"))
        self.assertFalse(is_allowed_local_origin("http://127.0.0.1:49124", server_port=49123))
        self.assertFalse(is_allowed_local_origin("null"))
        self.assertFalse(is_allowed_local_origin(""))
        self.assertFalse(is_allowed_local_origin("https://127.0.0.1:47890"))

        # validate_ws_connection rejects evil Origin even for testclient
        ws_evil = SimpleNamespace(
            headers={"origin": "https://evil.example"},
            query_params={},
            cookies={},
            client=SimpleNamespace(host="testclient"),
        )
        ok, reason = validate_ws_connection(ws_evil, server_port=47890)
        self.assertFalse(ok)
        self.assertEqual(reason, "origin_not_allowed")

        # Real socket requires token
        ws_notok = SimpleNamespace(
            headers={"origin": "http://127.0.0.1:47890"},
            query_params={},
            cookies={},
            client=SimpleNamespace(host="127.0.0.1"),
        )
        ok, reason = validate_ws_connection(ws_notok, server_port=47890)
        self.assertFalse(ok)
        self.assertEqual(reason, "missing_or_invalid_token")

        for kind, ws_good in [
            (
                "query",
                SimpleNamespace(
                    headers={},
                    query_params={"token": tok1},
                    cookies={},
                    client=SimpleNamespace(host="127.0.0.1"),
                ),
            ),
            (
                "header",
                SimpleNamespace(
                    headers={"x-gamecraft-token": tok1},
                    query_params={},
                    cookies={},
                    client=SimpleNamespace(host="127.0.0.1"),
                ),
            ),
            (
                "cookie",
                SimpleNamespace(
                    headers={},
                    query_params={},
                    cookies={"gc_token": tok1},
                    client=SimpleNamespace(host="127.0.0.1"),
                ),
            ),
        ]:
            ok, _ = validate_ws_connection(ws_good, server_port=47890)
            self.assertTrue(ok, f"expected valid ws auth via {kind}")

    def test_02_cswsh_blocked_all_ws_and_mcp_secrets_redacted(self) -> None:
        self.assertEqual(default_config()["mcpGateway"]["permissionMode"], "confirm_write")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj), name="P", kind="roblox")
            db = StudioDB(root / "studio.sqlite3")
            app = create_app(config_store=cfg, db=db, studio_bridge=_DummyBridge(), frontend_dist=root / "no_dist")
            client = TestClient(app)

            # All WS endpoints reject bad Origin BEFORE accept()
            for ws_path in [
                "/ws/events",
                "/ws/chat/sess_test",
                "/ws/voice-agent",
                "/ws/viewport-stream",
                "/ws/voice-live",
                "/ws/control",
            ]:
                for bad_origin in ("https://evil.example", "http://localhost:9999", "null"):
                    with self.assertRaises(WebSocketDisconnect, msg=f"{ws_path} accepted {bad_origin}") as ctx:
                        with client.websocket_connect(ws_path, headers={"Origin": bad_origin}):
                            pass
                    self.assertEqual(ctx.exception.code, 1008)

            # Default MCP status & /ws/events first frame MUST redact secret URLs
            gw = app.state.mcp_gateway if hasattr(app.state, "mcp_gateway") else None
            st = client.get("/api/mcp-gateway/status").json()
            self.assertTrue(st["ok"])
            self.assertTrue(st["hasSecretUrl"])
            self.assertEqual(st["permissionMode"], "confirm_write")
            for k in ("localEndpointUrl", "voiceLocalEndpointUrl", "publicEndpointUrl", "activeEndpointUrl"):
                val = str(st.get(k) or "")
                if val:
                    self.assertIn("<redacted>", val)
                    self.assertLess(len(val.split("/")[-1]), 20)

            with client.websocket_connect("/ws/events") as ws:
                frame = ws.receive_json()
                self.assertEqual(frame["type"], "mcp_gateway_status")
                gw_st = frame["gateway"]
                self.assertTrue(gw_st["hasSecretUrl"])
                self.assertIn("<redacted>", gw_st["localEndpointUrl"])
                self.assertIn("<redacted>", gw_st["voiceLocalEndpointUrl"])
                self.assertIn("<redacted>", gw_st["activeEndpointUrl"])

            # Token-gated /api/mcp-gateway/endpoints reveals real secret URLs
            revealed = client.get("/api/mcp-gateway/endpoints").json()
            self.assertTrue(revealed["ok"])
            self.assertNotIn("<redacted>", revealed["localEndpointUrl"])
            self.assertNotIn("<redacted>", revealed["voiceLocalEndpointUrl"])
            if gw is not None:
                self.assertIn(gw._secret, revealed["localEndpointUrl"])

    def test_03_host_whitelist_cors_index_token_and_masking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            dist = root / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("<!doctype html><html><head><title>GC</title></head><body>ok</body></html>", encoding="utf-8")

            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj), name="P", kind="roblox")
            cfg.update(
                {
                    "engine": {
                        "openaiApiKey": "sk-AUDIT-SECRET-CANARY-987654321",
                        "geminiApiKeys": ["AIzaSySecretKeyOne12345", "AIzaSySecretKeyTwo67890"],
                        "customProviders": [
                            {"id": "p1", "name": "Custom", "protocol": "openai", "baseUrl": "https://x.test/v1", "apiKey": "sk-CUSTOM-SECRET-ABCD"}
                        ],
                    },
                    "updater": {"token": "ghp_superSecretGithubToken9999"},
                    "network": {"clashSecret": "clash-secret-5566"},
                    "mcpGateway": {"namedTunnelToken": "cf-tunnel-token-7788"},
                }
            )
            db = StudioDB(root / "studio.sqlite3")
            app = create_app(config_store=cfg, db=db, studio_bridge=_DummyBridge(), frontend_dist=dist)
            client = TestClient(app)

            # DNS rebinding Host rejected
            r_bad_host = client.get("/api/config", headers={"Host": "evil.attacker.example:47890"})
            self.assertEqual(r_bad_host.status_code, 403)

            # Strict CORS preflight: reject localhost:9999 and evil.example with NO ACAO and NO ACAC
            for bad_origin in ("http://localhost:9999", "https://evil.example"):
                r_cors = client.options(
                    "/api/config",
                    headers={"Origin": bad_origin, "Access-Control-Request-Method": "GET"},
                )
                self.assertEqual(r_cors.status_code, 403)
                self.assertIsNone(r_cors.headers.get("access-control-allow-origin"))
                self.assertIsNone(r_cors.headers.get("access-control-allow-credentials"))

            # Allowed Vite origin works
            r_ok_cors = client.options(
                "/api/config",
                headers={"Origin": "http://localhost:5178", "Access-Control-Request-Method": "GET"},
            )
            self.assertEqual(r_ok_cors.status_code, 200)
            self.assertEqual(r_ok_cors.headers.get("access-control-allow-origin"), "http://localhost:5178")

            # Index serves cookie + meta tag
            tok = get_local_auth_token()
            r_idx = client.get("/")
            self.assertEqual(r_idx.status_code, 200)
            self.assertIn(f'<meta name="gc-auth-token" content="{tok}">', r_idx.text)
            set_cookie = r_idx.headers.get("set-cookie", "")
            self.assertIn(f"gc_token={tok}", set_cookie)
            self.assertIn("Path=/", set_cookie)
            self.assertIn("SameSite=strict", set_cookie.replace("Strict", "strict"))

            # mask_for_ui masks ALL secrets and PATCH preserves real secrets on masked placeholders
            masked = client.get("/api/config").json()
            self.assertEqual(masked["engine"]["openaiApiKey"], "sk-****4321")
            self.assertEqual(masked["engine"]["geminiApiKeys"], ["AIza****2345", "AIza****7890"])
            self.assertEqual(masked["engine"]["customProviders"][0]["apiKey"], "sk-****ABCD")
            self.assertEqual(masked["updater"]["token"], "ghp_****9999")
            self.assertEqual(masked["network"]["clashSecret"], "****5566")
            self.assertEqual(masked["mcpGateway"]["namedTunnelToken"], "****7788")

            r_patch = client.patch(
                "/api/config",
                json={
                    "engine": {
                        "openaiApiKey": masked["engine"]["openaiApiKey"],
                        "geminiApiKeys": masked["engine"]["geminiApiKeys"],
                        "customProviders": masked["engine"]["customProviders"],
                    },
                    "updater": {"token": masked["updater"]["token"]},
                    "network": {"clashSecret": masked["network"]["clashSecret"]},
                    "mcpGateway": {"namedTunnelToken": masked["mcpGateway"]["namedTunnelToken"]},
                },
            )
            self.assertEqual(r_patch.status_code, 200)
            # Response of PATCH must also be masked
            self.assertEqual(r_patch.json()["engine"]["openaiApiKey"], "sk-****4321")
            # Disk config MUST retain real secrets
            on_disk = cfg.load()
            self.assertEqual(on_disk["engine"]["openaiApiKey"], "sk-AUDIT-SECRET-CANARY-987654321")
            self.assertEqual(on_disk["engine"]["geminiApiKeys"], ["AIzaSySecretKeyOne12345", "AIzaSySecretKeyTwo67890"])
            self.assertEqual(on_disk["engine"]["customProviders"][0]["apiKey"], "sk-CUSTOM-SECRET-ABCD")
            self.assertEqual(on_disk["updater"]["token"], "ghp_superSecretGithubToken9999")
            self.assertEqual(on_disk["network"]["clashSecret"], "clash-secret-5566")
            self.assertEqual(on_disk["mcpGateway"]["namedTunnelToken"], "cf-tunnel-token-7788")

    def test_04_real_tcp_socket_token_enforcement_and_cli_header(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj), name="P", kind="roblox")
            cfg.update({"engine": {"openaiApiKey": "sk-LIVE-TCP-SECRET-8888"}})
            db = StudioDB(root / "studio.sqlite3")
            app = create_app(config_store=cfg, db=db, studio_bridge=_DummyBridge(), frontend_dist=root / "no_dist")

            port = _pick_free_port()
            uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
            server = uvicorn.Server(uv_cfg)
            th = threading.Thread(target=server.run, daemon=True)
            th.start()
            try:
                base = f"http://127.0.0.1:{port}"
                with httpx.Client(trust_env=False) as http:
                    for _ in range(80):
                        try:
                            r = http.get(f"{base}/api/health", timeout=0.5)
                            if r.status_code in (200, 404):
                                break
                        except Exception:
                            time.sleep(0.05)

                    # Unauthenticated protected HTTP endpoints rejected with 403
                    for method, path in [
                        ("GET", "/api/config"),
                        ("PATCH", "/api/config"),
                        ("GET", "/api/mcp-gateway/status"),
                        ("GET", "/api/mcp-gateway/endpoints"),
                        ("POST", "/api/studio/execute-luau"),
                        ("POST", "/api/control/command"),
                        ("GET", "/api/evolution/status"),
                        ("GET", "/api/updater/status"),
                        ("POST", "/api/checkpoints/cp1/restore"),
                    ]:
                        kwargs = {"json": {}} if method in ("POST", "PATCH") else {}
                        resp = http.request(method, f"{base}{path}", timeout=3.0, **kwargs)
                        self.assertEqual(resp.status_code, 403, f"{method} {path} should require token")

                    # Host: test or evil host rejected on real TCP socket
                    self.assertEqual(http.get(f"{base}/api/config", headers={"Host": "evil.attacker.example"}).status_code, 403)
                    self.assertEqual(http.get(f"{base}/api/config", headers={"Host": "test"}).status_code, 403)

                    # Valid token via header and cookie succeeds AND config is still masked
                    tok = get_local_auth_token()
                    r_hdr = http.get(f"{base}/api/config", headers={"X-GameCraft-Token": tok}, timeout=3.0)
                    self.assertEqual(r_hdr.status_code, 200)
                    self.assertEqual(r_hdr.json()["engine"]["openaiApiKey"], "sk-****8888")

                    r_ck = http.get(f"{base}/api/mcp-gateway/status", cookies={"gc_token": tok}, timeout=3.0)
                    self.assertEqual(r_ck.status_code, 200)
                    self.assertIn("<redacted>", r_ck.json()["localEndpointUrl"])

                # CLI reads server.json token and sends X-GameCraft-Token
                srv_json = root / "server.json"
                srv_json.write_text(json.dumps({"url": base, "port": port, "token": tok}), encoding="utf-8")
                with patch.object(cli, "SERVER_INFO_PATH", srv_json):
                    cli_res = cli._http_json(base, "GET", "/api/config", timeout=5.0)
                self.assertEqual(cli_res["engine"]["openaiApiKey"], "sk-****8888")
            finally:
                server.should_exit = True
                th.join(timeout=3.0)

    def test_05_checkpoint_restore_failure_returns_409(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj), name="P", kind="roblox")
            pid = cfg.get_project(None)["id"]
            db = StudioDB(root / "studio.sqlite3")
            cp = db.create_checkpoint(
                project_id=pid,
                session_id="",
                label="broken",
                meta={"projectRoot": str(proj.resolve())},
            )
            fake_orch = SimpleNamespace(
                checkpoints=SimpleNamespace(
                    create=AsyncMock(),
                    restore=AsyncMock(return_value={"ok": False, "error": "git_restore_failed", "notes": ["missing .git"]}),
                )
            )
            app = create_app(config_store=cfg, db=db, studio_bridge=_DummyBridge(), frontend_dist=root / "no_dist")
            # Override orchestrator inside closure via patch isn't needed if we create with mock
            with patch("gas.app.AgentOrchestrator", return_value=fake_orch):
                app2 = create_app(config_store=cfg, db=db, studio_bridge=_DummyBridge(), frontend_dist=root / "no_dist")
                client = TestClient(app2)
                r = client.post(f"/api/checkpoints/{cp['id']}/restore", json={"project_id": pid, "restore_place": False})
                self.assertEqual(r.status_code, 409)
                self.assertFalse(r.json()["ok"])
                self.assertEqual(r.json()["error"], "git_restore_failed")

    def test_06_config_store_concurrency_and_unknown_project_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = ConfigStore(root / "config.json")
            dirs = []
            for i in range(12):
                d = root / f"proj_{i:02d}"
                d.mkdir()
                dirs.append(d)

            errors: list[Exception] = []

            def _add(d: Path) -> None:
                try:
                    cfg.add_project(str(d), name=d.name, kind="roblox")
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_add, args=(d,)) for d in dirs]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            saved_names = {p["name"] for p in cfg.load()["projects"]}
            for d in dirs:
                self.assertIn(d.name, saved_names)

            # Unknown explicit project_id MUST return None (never fall back to projects[0])
            self.assertIsNone(cfg.get_project("proj_DOES_NOT_EXIST"))
            self.assertIsNotNone(cfg.get_project(None))

            db = StudioDB(root / "studio.sqlite3")
            app = create_app(config_store=cfg, db=db, studio_bridge=_DummyBridge(), frontend_dist=root / "no_dist")
            client = TestClient(app)
            self.assertEqual(client.get("/api/checkpoints?project_id=proj_DOES_NOT_EXIST").status_code, 404)
            self.assertEqual(client.get("/api/workspace/search?project_id=proj_DOES_NOT_EXIST").status_code, 404)

    def test_07_blender_traversal_and_workspace_search_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            outside = root / "outside"
            outside.mkdir()
            evil_py = outside / "evil.py"
            evil_py.write_text("print('PWN')", encoding="utf-8")
            evil_blend = outside / "evil.blend"
            evil_blend.write_bytes(b"BLENDER")
            secret_file = outside / "private_key.pem"
            secret_file.write_text("SECRET", encoding="utf-8")

            sym_py = proj / "sym.py"
            sym_py.symlink_to(evil_py)
            sym_blend = proj / "sym.blend"
            sym_blend.symlink_to(evil_blend)
            sym_dir = proj / "sym_dir"
            sym_dir.symlink_to(outside)
            sym_file = proj / "sym_key.pem"
            sym_file.symlink_to(secret_file)
            (proj / "safe.lua").write_text("-- ok", encoding="utf-8")

            with patch("gas.engines.blender_runner.find_blender_exe", return_value="/usr/bin/true"):
                for kw in [
                    {"script_path": "../outside/evil.py"},
                    {"script_path": "sym.py"},
                    {"code": "pass", "blend_file": "../outside/evil.blend"},
                    {"code": "pass", "blend_file": "sym.blend"},
                ]:
                    with self.assertRaises(PermissionError, msg=f"Expected PermissionError for {kw}"):
                        run_blender_script(proj, **kw)

            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj), name="P", kind="roblox")
            pid = cfg.get_project(None)["id"]
            db = StudioDB(root / "studio.sqlite3")
            app = create_app(config_store=cfg, db=db, studio_bridge=_DummyBridge(), frontend_dist=root / "no_dist")
            client = TestClient(app)
            res = client.get(f"/api/workspace/search?project_id={pid}&q=")
            self.assertEqual(res.status_code, 200)
            paths = [item["path"] for item in res.json()["items"]]
            self.assertIn("safe.lua", paths)
            self.assertFalse(any("private_key" in p or "sym_dir" in p or "sym_key" in p for p in paths))

    def test_08_m4_creative_card_decision_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj), name="P", kind="roblox")
            db = StudioDB(root / "studio.sqlite3")
            with patch("gas.config.APP_DATA_DIR", root):
                app = create_app(config_store=cfg, db=db, studio_bridge=_DummyBridge(), frontend_dist=root / "no_dist")
                client = TestClient(app)

                # 404 when card missing
                r404 = client.post("/api/m4/creative-card/no_such_proj/decision", json={"decision": "keep"})
                self.assertEqual(r404.status_code, 404)

                # Create card
                r_up = client.post(
                    "/api/m4/creative-card",
                    json={
                        "projectId": "m4_proj",
                        "playerRole": "护林员",
                        "coreLoop": "收集萤火",
                        "targetEmotion": "宁静",
                        "uniqueRule": "昼夜切换",
                        "mustPreserve": ["萤火灯笼"],
                    },
                )
                self.assertEqual(r_up.status_code, 200)

                # 400 invalid decision
                r400 = client.post("/api/m4/creative-card/m4_proj/decision", json={"decision": "destroy"})
                self.assertEqual(r400.status_code, 400)

                # keep
                r_keep = client.post(
                    "/api/m4/creative-card/m4_proj/decision",
                    json={"decision": "keep", "proposalSummary": "增加竞技场", "conflicts": ["萤火灯笼"]},
                )
                self.assertEqual(r_keep.status_code, 200)
                b_keep = r_keep.json()
                self.assertTrue(b_keep["ok"])
                self.assertEqual(b_keep["decision"], "keep")
                self.assertEqual(b_keep["record"]["conflicts"], ["萤火灯笼"])

                # update
                r_upd = client.post(
                    "/api/m4/creative-card/m4_proj/decision",
                    json={
                        "decision": "update",
                        "proposalSummary": "扩展夜间探索",
                        "updatedCard": {"coreLoop": "夜间寻光与护林", "mustPreserve": ["萤火灯笼", "木桥"]},
                    },
                )
                self.assertEqual(r_upd.status_code, 200)
                self.assertEqual(r_upd.json()["card"]["coreLoop"], "夜间寻光与护林")
                self.assertEqual(r_upd.json()["card"]["mustPreserve"], ["萤火灯笼", "木桥"])

                # branch
                r_br = client.post(
                    "/api/m4/creative-card/m4_proj/decision",
                    json={
                        "decision": "branch",
                        "branchName": "竞技模式分支",
                        "proposalSummary": "独立分支尝试竞速",
                        "updatedCard": {"targetEmotion": "紧张"},
                    },
                )
                self.assertEqual(r_br.status_code, 200)
                b_br = r_br.json()
                self.assertIn("branch", b_br)
                self.assertEqual(b_br["record"]["branchId"], b_br["branch"]["id"])
                self.assertEqual(b_br["branch"]["card"]["targetEmotion"], "紧张")
                # Base card remains unchanged on branch
                self.assertEqual(b_br["card"]["targetEmotion"], "宁静")

                # Verify persisted on disk
                raw_json = json.loads((root / "creative_cards.json").read_text(encoding="utf-8"))
                self.assertEqual(len(raw_json["decisions"]["m4_proj"]), 3)
                self.assertEqual(len(raw_json["branches"]["m4_proj"]), 1)


if __name__ == "__main__":
    unittest.main()
