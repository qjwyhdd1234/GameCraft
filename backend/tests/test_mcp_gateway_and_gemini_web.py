"""Tests for GameCraft built-in /mcp gateway, Gemini Web sync, cli_gemini, and Electron shell safety."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gas.agent.models import discover_gemini_cli_models
from gas.agent.telemetry import normalize_usage
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.mcp_gateway import (
    GameCraftMcpGateway,
    build_session_handoff_brief,
    ingest_gemini_web_image,
    is_allowed_google_redirect,
)
from gas.engines.studio_bridge import StudioBridge


def _make_png_bytes(color=(60, 140, 210)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(buf, format="PNG")
    return buf.getvalue()


class _FakeStudioBridge(StudioBridge):
    async def list_studios(self, *args, **kwargs):
        return []


class McpGatewayAndGeminiWebTests(unittest.TestCase):
    def test_01_isolated_mcp_asgi_secret_auth_tools_and_timeline_reflow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj_dir = root / "my_game"
            proj_dir.mkdir(parents=True, exist_ok=True)
            (proj_dir / "src").mkdir(parents=True, exist_ok=True)
            (proj_dir / "src" / "main.luau").write_text("local speed = 16\nprint(speed)\n", encoding="utf-8")

            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj_dir), name="MyGame", kind="roblox")
            # Default permissionMode is now "confirm_write"; opt into "auto" for this unattended tool reflow test.
            cfg.update({"mcpGateway": {"permissionMode": "auto"}})
            db = StudioDB(root / "studio.sqlite3")
            sess = db.create_session("MyGame", title="东湾地图制作", provider="cli_agy")
            events: list[dict] = []

            async def _bc(ev):
                events.append(ev)

            gw = GameCraftMcpGateway(
                db=db,
                config_store=cfg,
                studio_bridge=_FakeStudioBridge(),
                broadcast=_bc,
            )
            gw.set_active_session(sess["id"])
            asgi = gw._build_asgi_app()
            client = TestClient(asgi)

            # 1) Isolation & secret-url enforcement
            self.assertEqual(client.get("/healthz").status_code, 200)
            self.assertEqual(client.get("/api/config").status_code, 404)
            self.assertEqual(client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code, 404)
            self.assertEqual(client.post("/mcp/wrong_secret", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code, 404)

            ep = f"/mcp/{gw._secret}"
            # 2) Initialize & tools/list
            r_init = client.post(ep, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
            self.assertEqual(r_init.status_code, 200)
            self.assertEqual(r_init.json()["result"]["protocolVersion"], "2025-03-26")

            r_list = client.post(ep, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tools = r_list.json()["result"]["tools"]
            names = {t["name"] for t in tools}
            self.assertEqual(len(names), len(tools))
            self.assertTrue(all(name.startswith("gamecraft_") for name in names))
            for prefix in ("gamecraft", "dreamcraft"):
                readback = client.post(ep, json={
                    "jsonrpc": "2.0", "id": 20, "method": "tools/call",
                    "params": {"name": f"{prefix}_read_file", "arguments": {"path": "src/main.luau"}},
                }).json()["result"]
                self.assertFalse(readback.get("isError"))
                self.assertIn("local speed = 16", str(readback["content"]))
            self.assertIn("gamecraft_get_session_brief", names)
            self.assertIn("gamecraft_studio_capture_multi_angle", names)
            self.assertIn("gamecraft_sync_progress", names)
            by_name = {t["name"]: t for t in tools}
            for t in tools:
                ann = t.get("annotations")
                self.assertIsInstance(ann, dict, f"missing annotations on {t['name']}")
                for k in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                    self.assertIn(k, ann, f"missing {k} on {t['name']}")
                self.assertFalse(ann["openWorldHint"])
            for ro_name in (
                "gamecraft_get_session_brief",
                "gamecraft_list_files",
                "gamecraft_read_file",
                "gamecraft_search_files",
                "gamecraft_studio_status",
                "gamecraft_studio_capture",
                "gamecraft_studio_capture_multi_angle",
                "gamecraft_studio_isolate_inspect",
                "gamecraft_mesh_qa",
                "gamecraft_live_tune_scan",
            ):
                self.assertTrue(by_name[ro_name]["annotations"]["readOnlyHint"])
                self.assertFalse(by_name[ro_name]["annotations"]["destructiveHint"])
            for wr_name in ("gamecraft_write_file", "gamecraft_edit_file", "gamecraft_execute_luau", "gamecraft_run_command"):
                self.assertFalse(by_name[wr_name]["annotations"]["readOnlyHint"])

            # 3) Brief + Read + Search + Write + Edit + Sync progress
            r_brief = client.post(ep, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "gamecraft_get_session_brief", "arguments": {}}})
            self.assertFalse(r_brief.json()["result"]["isError"])
            self.assertIn("MyGame", r_brief.json()["result"]["content"][0]["text"])

            r_search = client.post(ep, json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "gamecraft_search_files", "arguments": {"query": "speed"}}})
            self.assertIn("src/main.luau", r_search.json()["result"]["content"][0]["text"])

            r_write = client.post(ep, json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "gamecraft_write_file", "arguments": {"path": "src/new_helper.luau", "content": "return { Ok = true }\n"}}})
            self.assertFalse(r_write.json()["result"]["isError"])
            self.assertTrue((proj_dir / "src" / "new_helper.luau").is_file())

            r_sync = client.post(ep, json={"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "gamecraft_sync_progress", "arguments": {"summary": "已完成辅助模块编写", "modified_files": ["src/new_helper.luau"]}}})
            self.assertFalse(r_sync.json()["result"]["isError"])

            # Verify automatic reflow into unified session timeline & shared memory!
            msgs = db.list_messages(sess["id"])
            self.assertTrue(any("Gemini 网页 · 已同步执行" in m["content"] for m in msgs))
            mem = db.get_session_memory(sess["id"])
            self.assertIn("src/new_helper.luau", (mem.get("facts") or {}).get("touchedFiles") or [])
            self.assertTrue(any(ev.get("type") == "session_synced" for ev in events))

    def test_02_oauth_redirect_allowlist_and_pkce(self) -> None:
        self.assertTrue(is_allowed_google_redirect("https://oauth-redirect.googleusercontent.com/r/gemini-prod"))
        self.assertFalse(is_allowed_google_redirect("https://evil.example.com/r/steal"))
        self.assertFalse(is_allowed_google_redirect("http://oauth-redirect.googleusercontent.com/r/insecure"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj_dir = root / "p"
            proj_dir.mkdir()
            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj_dir), name="P", kind="roblox")
            cfg.update({"mcpGateway": {"authMode": "oauth"}})
            db = StudioDB(root / "studio.sqlite3")
            oauth_file = root / "oauth_state.json"
            tunnel_file = root / "tunnel_state.json"
            gw = GameCraftMcpGateway(
                db=db,
                config_store=cfg,
                studio_bridge=_FakeStudioBridge(),
                oauth_state_path=oauth_file,
                tunnel_state_path=tunnel_file,
            )
            client = TestClient(gw._build_asgi_app())

            # Unauthenticated /mcp in oauth mode returns 401 with WWW-Authenticate discovery pointer
            r401 = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            self.assertEqual(r401.status_code, 401)
            self.assertIn("oauth-protected-resource", r401.headers.get("www-authenticate", ""))

            # Reject evil redirect_uri on Dynamic Client Registration
            r_bad = client.post("/oauth/register", json={"client_name": "Bad", "redirect_uris": ["https://evil.example/cb"]})
            self.assertEqual(r_bad.status_code, 400)

            # Register valid Google callback + PKCE S256
            r_reg = client.post("/oauth/register", json={"client_name": "Gemini Web", "redirect_uris": ["https://oauth-redirect.googleusercontent.com/r/test"]})
            self.assertEqual(r_reg.status_code, 201)
            cid = r_reg.json()["client_id"]

            verifier = "verifier_string_1234567890_abcdefghijklmnopqrstuvwxyz"
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
            r_auth = client.get(
                "/oauth/authorize",
                params={
                    "client_id": cid,
                    "redirect_uri": "https://oauth-redirect.googleusercontent.com/r/test",
                    "state": "st123",
                    "code_challenge": challenge,
                },
                follow_redirects=False,
            )
            self.assertEqual(r_auth.status_code, 302)
            ticket = r_auth.headers["location"].split("ticket=")[-1]
            asyncio.run(gw.resolve_approval(ticket, True))

            r_cb = client.get(f"/oauth/authorize?ticket={ticket}", follow_redirects=False)
            self.assertEqual(r_cb.status_code, 302)
            loc = r_cb.headers["location"]
            self.assertIn("code=", loc)
            code = loc.split("code=")[1].split("&")[0]

            r_tok = client.post("/oauth/token", json={"grant_type": "authorization_code", "code": code, "code_verifier": verifier})
            self.assertEqual(r_tok.status_code, 200)
            access_token = r_tok.json()["access_token"]

            r_ok = client.post(
                "/mcp",
                headers={"Authorization": f"Bearer {access_token}"},
                json={"jsonrpc": "2.0", "id": 9, "method": "ping"},
            )
            self.assertEqual(r_ok.status_code, 200)

            # Verify OAuth client & tokens survive gateway restart via disk persistence!
            self.assertTrue(oauth_file.is_file())
            gw2 = GameCraftMcpGateway(
                db=db,
                config_store=cfg,
                studio_bridge=_FakeStudioBridge(),
                oauth_state_path=oauth_file,
                tunnel_state_path=tunnel_file,
            )
            client2 = TestClient(gw2._build_asgi_app())
            r_ok2 = client2.post(
                "/mcp",
                headers={"Authorization": f"Bearer {access_token}"},
                json={"jsonrpc": "2.0", "id": 10, "method": "ping"},
            )
            self.assertEqual(r_ok2.status_code, 200)

            # Verify detached tunnel daemon state adoption & keep_daemon preserve behavior
            from gas.engines.mcp_gateway import CloudflaredManager

            t_mgr = CloudflaredManager(state_path=tunnel_file, log_path=root / "tunnel.log")
            t_mgr._write_daemon_state(
                {
                    "pid": 999999,
                    "origin": "https://persist-demo.trycloudflare.com",
                    "mode": "quick",
                    "metricsPort": 54321,
                    "mcpPort": 47891,
                    "startedAt": 1700000000,
                }
            )
            with patch("gas.engines.mcp_gateway._is_cloudflared_pid_alive", return_value=True), patch(
                "gas.engines.mcp_gateway._probe_cloudflared_ready", return_value=True
            ):
                self.assertTrue(t_mgr.has_live_daemon(47891))
                self.assertTrue(t_mgr.adopt_existing(47891, desired_mode="quick"))
                st_ad = t_mgr.status()
                self.assertTrue(st_ad["running"])
                self.assertTrue(st_ad["adopted"])
                self.assertEqual(st_ad["origin"], "https://persist-demo.trycloudflare.com")
                # Closing GameCraft with keep_daemon=True keeps state file intact for next launch!
                t_mgr.stop(keep_daemon=True)
                self.assertTrue(tunnel_file.is_file())
                # Explicit disconnect clears state file
                with patch("gas.engines.mcp_gateway._terminate_cloudflared_pid") as mock_kill:
                    t_mgr.stop(keep_daemon=False)
                    self.assertFalse(tunnel_file.is_file())
                    mock_kill.assert_called_once_with(999999)

    def test_03_gemini_web_image_ingest_session_url_binding_and_cli_gemini(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj_dir = root / "game_demo"
            proj_dir.mkdir(parents=True, exist_ok=True)
            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj_dir), name="GameDemo", kind="roblox")
            db = StudioDB(root / "studio.sqlite3")
            sess = db.create_session("GameDemo", title="角色建模", provider="cli_gemini")

            # 1) 1:1 session gemini_web_url binding
            url = "https://gemini.google.com/app/abcdef123456"
            updated = db.update_session(sess["id"], gemini_web_url=url)
            self.assertIsNotNone(updated)
            self.assertEqual(updated["gemini_web_url"], url)

            # 2) Image auto-ingest from Gemini Web base64 -> Canvas snapshot + timeline card
            b64 = base64.b64encode(_make_png_bytes()).decode("ascii")
            snap_tmp = root / "_snaps"
            events: list[dict] = []

            async def _bc(ev):
                events.append(ev)

            with patch("gas.engines.mcp_gateway.SNAPSHOTS_DIR", snap_tmp):
                res = asyncio.run(
                    ingest_gemini_web_image(
                        db,
                        cfg,
                        project_id="GameDemo",
                        session_id=sess["id"],
                        data_b64=b64,
                        filename="knight_concept.png",
                        note="测试效果图",
                        broadcast=_bc,
                    )
                )
            self.assertTrue(res["ok"])
            self.assertTrue(res["relPath"].startswith("docs/design/gemini_web_refs/"))
            self.assertTrue((proj_dir / res["relPath"]).is_file())
            self.assertTrue(any(ev.get("type") == "snapshot_created" for ev in events))
            self.assertTrue(any(ev.get("type") == "session_synced" for ev in events))

            # 3) Session handoff brief includes bound URL & synced context
            brief = build_session_handoff_brief(db, cfg, session_id=sess["id"], project_id="GameDemo")
            self.assertEqual(brief["geminiWebUrl"], url)
            self.assertIn("GameDemo", brief["handoffText"])

            # 4) FastAPI endpoints smoke (catalog includes cli_gemini, gateway status, PATCH gemini_web_url)
            app = create_app(config_store=cfg, db=db, studio_bridge=_FakeStudioBridge())
            client = TestClient(app)
            cat = client.get("/api/models/catalog").json()
            providers = {g["provider"] for g in cat.get("groups") or []}
            self.assertIn("cli_gemini", providers)
            self.assertGreaterEqual(len(discover_gemini_cli_models()), 4)

            gw_st = client.get("/api/mcp-gateway/status").json()
            self.assertTrue(gw_st["ok"])
            self.assertEqual(gw_st["authMode"], "secret_url")

            # 5) cli_gemini usage telemetry normalization
            u = normalize_usage({"input_tokens": 5000, "cached": 3000, "output_tokens": 800}, source="cli_gemini")
            self.assertEqual(u["inputTokens"], 5000)
            self.assertEqual(u["cacheReadTokens"], 3000)
            self.assertEqual(u["uncachedInputTokens"], 2000)
            self.assertEqual(u["outputTokens"], 800)

            # 6) Native Chrome single-window embed geometry & API
            from gas.engines.gemini_dock import compute_embed_window_geometry, compute_split_rects

            left_r, right_r = compute_split_rects(0, 0, 1920, 1040, 0.38)
            self.assertEqual(left_r[0], 0)
            self.assertEqual(left_r[2] + right_r[2], 1920)
            self.assertEqual(right_r[0], left_r[2])
            self.assertEqual(left_r[3], 1040)
            self.assertEqual(right_r[3], 1040)

            outer, rgn = compute_embed_window_geometry(100, 120, 540, 760, dpi=96, pad_left=8, pad_right=8, pad_bottom=8, is_tabbed=False)
            self.assertEqual(outer, (92, 89, 556, 799))
            self.assertEqual(rgn, (8, 31, 548, 791))

            outer_bm, rgn_bm = compute_embed_window_geometry(100, 120, 540, 760, dpi=96, pad_left=8, pad_right=8, pad_bottom=8, is_tabbed=True, top_crop_override=121)
            self.assertEqual(outer_bm, (92, -1, 556, 889))
            self.assertEqual(rgn_bm, (8, 121, 548, 881))

            embed_st = client.get("/api/gemini-embed/status").json()
            self.assertTrue(embed_st["ok"])
            self.assertIn("embedded", embed_st)
            self.assertIn("existingCandidateTitle", embed_st)

            dock_st = client.get("/api/gemini-dock/status").json()
            self.assertTrue(dock_st["ok"])
            self.assertIn("available", dock_st)

            # 7) Windows Unicode clipboard round-trip (zero Chinese mojibake)
            import os as _os
            if _os.name == "nt":
                import ctypes
                from ctypes import wintypes
                from gas.engines.mcp_gateway import copy_handoff_to_os_clipboard

                sample = "GameCraft进度同步：续接主线 · Cloud v34 → VFX\n坐标 Vector3(12, 5, -8) ✨"
                cb = copy_handoff_to_os_clipboard("", sample, copy_mode="text")
                self.assertTrue(cb["copiedText"])
                u32 = ctypes.windll.user32
                k32 = ctypes.windll.kernel32
                u32.GetClipboardData.restype = wintypes.HANDLE
                k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
                k32.GlobalLock.restype = ctypes.c_void_p
                k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
                if u32.OpenClipboard(None):
                    try:
                        h = u32.GetClipboardData(13)
                        p = k32.GlobalLock(h)
                        got = ctypes.wstring_at(p)
                        k32.GlobalUnlock(h)
                    finally:
                        u32.CloseClipboard()
                    self.assertEqual(got.replace("\r\n", "\n"), sample)

                # Native Win32 CF_DIB clipboard image copy (<50ms, no PowerShell needed)
                img_file = proj_dir / "docs" / "design" / "canvas_sample.png"
                img_file.parent.mkdir(parents=True, exist_ok=True)
                img_file.write_bytes(_make_png_bytes())
                cb_img = copy_handoff_to_os_clipboard(str(img_file), "", copy_mode="image")
                self.assertTrue(cb_img["copiedImage"])
                self.assertTrue(bool(u32.IsClipboardFormatAvailable(8)))  # CF_DIB

                # Relative imagePath resolves cleanly inside project root & blocks traversal
                r_rel = client.post(
                    "/api/gemini-web/stage-handoff",
                    json={
                        "projectId": "GameDemo",
                        "sessionId": sess["id"],
                        "imagePath": "docs/design/canvas_sample.png",
                        "copyToClipboard": False,
                    },
                ).json()
                self.assertEqual(Path(r_rel["primaryImagePath"]).resolve(), img_file.resolve())

                outside = root / "secret_outside.png"
                outside.write_bytes(_make_png_bytes())
                r_bad = client.post(
                    "/api/gemini-web/stage-handoff",
                    json={
                        "projectId": "GameDemo",
                        "sessionId": sess["id"],
                        "imagePath": "../secret_outside.png",
                        "copyToClipboard": False,
                    },
                ).json()
                self.assertNotEqual(str(Path(r_bad.get("primaryImagePath") or "").resolve()), str(outside.resolve()))


if __name__ == "__main__":
    unittest.main()
