"""Unit tests for Stage 2B lightweight UI APIs (progress ledger, 2D/SFX assets + waveform, MCP servers)."""

from __future__ import annotations

import json
import math
import os
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gas.api_stage2_ui import create_stage2_ui_router
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.mcp_client.manager import McpClientManager
from gas.engines.sfx2d.store import SfxAssetStore
from gas.engines.sprite2d.store import Sprite2DAssetStore


def _write_pcm_wav(
    path: Path,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    sample_width: int = 2,
    duration_sec: float = 0.25,
    freq_hz: float = 440.0,
    amplitude: float = 0.8,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(round(sample_rate * duration_sec))
    frames = bytearray()
    for i in range(n_frames):
        env = 0.2 + 0.8 * (i / max(1, n_frames - 1))  # ramping envelope for varied peaks
        val = math.sin(2.0 * math.pi * freq_hz * i / sample_rate) * amplitude * env
        for _ch in range(channels):
            if sample_width == 1:
                u8 = max(0, min(255, int(round(128.0 + val * 127.0))))
                frames.append(u8)
            elif sample_width == 2:
                s16 = max(-32768, min(32767, int(round(val * 32767.0))))
                frames.extend(struct.pack("<h", s16))
            elif sample_width == 3:
                s24 = max(-8388608, min(8388607, int(round(val * 8388607.0))))
                frames.extend(int(s24).to_bytes(3, byteorder="little", signed=True))
            elif sample_width == 4:
                s32 = max(-2147483648, min(2147483647, int(round(val * 2147483647.0))))
                frames.extend(struct.pack("<i", s32))
            else:
                raise ValueError(f"Unsupported sample_width={sample_width}")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))


class Stage2BUIApisTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.proj_a = self.tmp / "proj_alpha"
        self.proj_b = self.tmp / "proj_beta"
        self.proj_a.mkdir(parents=True, exist_ok=True)
        self.proj_b.mkdir(parents=True, exist_ok=True)

        self.cfg_store = ConfigStore(self.data_dir / "config.json")
        self.cfg_store.add_project(str(self.proj_a), name="Alpha", kind="web")
        self.cfg_store.add_project(str(self.proj_b), name="Beta", kind="web")
        projects = self.cfg_store.load().get("projects") or []
        self.pid_a = next(p["id"] for p in projects if Path(p["root"]).resolve() == self.proj_a)
        self.pid_b = next(p["id"] for p in projects if Path(p["root"]).resolve() == self.proj_b)

        self.db = StudioDB(self.data_dir / "studio.sqlite3")
        self.app = create_app(config_store=self.cfg_store, db=self.db)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self._tmp.cleanup()

    def _make_router_client(self, mcp_manager: McpClientManager | None = None) -> TestClient:
        mini = FastAPI()
        mini.include_router(
            create_stage2_ui_router(
                self.cfg_store,
                data_dir=self.data_dir,
                mcp_manager=mcp_manager,
            )
        )
        return TestClient(mini)

    # ------------------------------------------------------------------
    # 1. Progress Ledger API tests
    # ------------------------------------------------------------------

    def test_progress_plan_read_filter_and_update(self) -> None:
        # Initially empty
        r0 = self.client.get("/api/stage2/progress", params={"project_id": self.pid_a})
        self.assertEqual(r0.status_code, 200)
        d0 = r0.json()
        self.assertTrue(d0["ok"])
        self.assertEqual(d0["projectId"], self.pid_a)
        self.assertEqual(d0["features"], [])
        self.assertEqual(d0["counts"]["total"], 0)

        # Plan 2 features with dependency
        plan_resp = self.client.post(
            "/api/stage2/progress/plan",
            json={
                "project_id": self.pid_a,
                "goal": "Ship Stage 2B UI",
                "features": [
                    {"id": "feat_core", "title": "Core loop", "priority": "P0", "category": "gameplay"},
                    {"id": "feat_sfx", "title": "Jump SFX", "priority": "P1", "category": "audio", "dependsOn": ["feat_core"]},
                ],
            },
        )
        self.assertEqual(plan_resp.status_code, 200)
        pd = plan_resp.json()
        self.assertTrue(pd["ok"])
        v1 = pd["versionId"]

        # Update feat_core to verified with concrete evidence
        upd_resp = self.client.post(
            "/api/stage2/progress/update",
            json={
                "project_id": self.pid_a,
                "featureId": "feat_core",
                "status": "verified",
                "baseVersion": v1,
                "evidence": {"testCommand": "pytest tests/test_core.py"},
                "note": "All core checks green",
            },
        )
        self.assertEqual(upd_resp.status_code, 200)
        ud = upd_resp.json()
        self.assertTrue(ud["ok"])
        self.assertEqual(ud["feature"]["status"], "verified")

        # Filter by status=verified
        rf = self.client.get("/api/stage2/progress", params={"project_id": self.pid_a, "status": "verified"})
        self.assertEqual(rf.status_code, 200)
        fd = rf.json()
        self.assertTrue(fd["ok"])
        self.assertEqual([f["id"] for f in fd["features"]], ["feat_core"])
        self.assertEqual(fd["nextReadyFeatureIds"], ["feat_sfx"])

    def test_progress_verified_without_evidence_rejected(self) -> None:
        p = self.client.post(
            "/api/stage2/progress/plan",
            json={
                "project_id": self.pid_a,
                "features": [{"id": "feat_gate", "title": "Evidence gate"}],
            },
        ).json()
        self.assertTrue(p["ok"])

        bad = self.client.post(
            "/api/stage2/progress/update",
            json={
                "project_id": self.pid_a,
                "featureId": "feat_gate",
                "status": "verified",
                "baseVersion": p["versionId"],
                "note": "trust me",
            },
        )
        self.assertEqual(bad.status_code, 200)
        bd = bad.json()
        self.assertFalse(bd["ok"])
        self.assertEqual(bd["code"], "VERIFICATION_EVIDENCE_REQUIRED")

    def test_progress_version_conflict_and_dependency_gate(self) -> None:
        p = self.client.post(
            "/api/stage2/progress/plan",
            json={
                "project_id": self.pid_a,
                "features": [
                    {"id": "dep_a", "title": "Base"},
                    {"id": "dep_b", "title": "Child", "dependsOn": ["dep_a"]},
                ],
            },
        ).json()
        v1 = p["versionId"]

        # Unmet dependency blocks verified
        unmet = self.client.post(
            "/api/stage2/progress/update",
            json={
                "project_id": self.pid_a,
                "featureId": "dep_b",
                "status": "verified",
                "baseVersion": v1,
                "evidence": {"artifactPath": "dist/game.js"},
            },
        ).json()
        self.assertFalse(unmet["ok"])
        self.assertEqual(unmet["code"], "DEPENDENCY_NOT_VERIFIED")

        # Advance version
        step = self.client.post(
            "/api/stage2/progress/update",
            json={
                "project_id": self.pid_a,
                "featureId": "dep_a",
                "status": "in_progress",
                "baseVersion": v1,
            },
        ).json()
        self.assertTrue(step["ok"])

        # Stale baseVersion returns VERSION_CONFLICT
        conflict = self.client.post(
            "/api/stage2/progress/update",
            json={
                "project_id": self.pid_a,
                "featureId": "dep_a",
                "status": "verified",
                "baseVersion": v1,
                "evidence": {"testCommand": "ok"},
            },
        ).json()
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["code"], "VERSION_CONFLICT")

    # ------------------------------------------------------------------
    # 2. Sprite & SFX Assets isolation + path sanitization tests
    # ------------------------------------------------------------------

    def test_assets_project_isolation_versions_and_no_abs_paths(self) -> None:
        sp_store = Sprite2DAssetStore(self.data_dir)
        sfx_store = SfxAssetStore(self.data_dir)

        s_a = sp_store.create_asset(
            project_id=self.pid_a,
            kind="sprite",
            title="Hero Idle",
            spec={"size": 16},
            export_dir=str(self.proj_a / "assets" / "sprites" / "hero"),
            output_paths={"atlas": str(self.proj_a / "assets" / "sprites" / "hero" / "atlas.png"), "leak": "/etc/passwd"},
            preview_path=str(self.proj_a / "assets" / "sprites" / "hero" / "preview.png"),
            generated_artifacts=[],
            snapshot_dir=str(self.tmp / "internal_snap"),
            qa_summary={"passed": True, "sourcePath": "/Users/secret/raw.png"},
        )
        sp_store.update_asset_version(
            s_a["assetId"],
            expected_version_id=s_a["versionId"],
            project_id=self.pid_a,
            title="Hero Idle v2",
            spec={"size": 16},
            export_dir="assets/sprites/hero",
            output_paths={"atlas": "assets/sprites/hero/atlas.png"},
            preview_path="assets/sprites/hero/preview.png",
            generated_artifacts=[],
            snapshot_dir=str(self.tmp / "internal_snap_v2"),
            qa_summary={"passed": True, "sourcePath": "/Users/secret/raw2.png"},
        )
        sp_store.create_asset(
            project_id=self.pid_b,
            kind="sprite",
            title="Beta Secret Sprite",
            spec={},
            export_dir="assets/beta",
            output_paths={},
            preview_path="assets/beta/p.png",
            generated_artifacts=[],
            snapshot_dir="snap_b",
            qa_summary={},
        )

        fx_a = sfx_store.create_asset(
            project_id=self.pid_a,
            title="Coin Ping",
            spec={"waveform": "sine"},
            export_dir="assets/sfx/coin",
            wav_paths=[str(self.proj_a / "assets" / "sfx" / "coin" / "coin_1.wav"), "/outside/secret.wav"],
            generated_artifacts=[],
            snapshot_dir=str(self.tmp / "sfx_snap"),
            qa_summary={"peakDb": -1.2, "debugFile": "/private/tmp/debug.log"},
        )
        sfx_store.update_asset(
            fx_a["assetId"],
            project_id=self.pid_a,
            expected_version_id=fx_a["versionId"],
            title="Coin Ping v2",
            spec={"waveform": "triangle"},
            export_dir="assets/sfx/coin",
            wav_paths=["assets/sfx/coin/coin_2.wav"],
            generated_artifacts=[],
            snapshot_dir=str(self.tmp / "sfx_snap_v2"),
            qa_summary={"peakDb": -0.8},
        )
        sfx_store.create_asset(
            project_id=self.pid_b,
            title="Beta Explosion",
            spec={},
            export_dir="assets/sfx/beta",
            wav_paths=["assets/sfx/beta/boom.wav"],
            generated_artifacts=[],
            snapshot_dir="snap_fx_b",
            qa_summary={},
        )

        resp = self.client.get("/api/stage2/assets", params={"project_id": self.pid_a})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["projectId"], self.pid_a)

        self.assertEqual(len(body["sprites"]), 1)
        sp = body["sprites"][0]
        self.assertEqual(sp["assetId"], s_a["assetId"])
        self.assertEqual(sp["revision"], 2)
        self.assertEqual(sp["exportDir"], "assets/sprites/hero")
        self.assertEqual(sp["previewPath"], "assets/sprites/hero/preview.png")
        self.assertEqual(sp["outputPaths"], {"atlas": "assets/sprites/hero/atlas.png"})
        self.assertEqual(sp["qa"].get("sourcePath"), "")
        self.assertEqual(len(sp["versions"]), 2)
        self.assertIn("savedAt", sp["versions"][0])
        self.assertIn("label", sp["versions"][0])
        self.assertNotIn("state", sp["versions"][0])
        self.assertNotIn("snapshotDir", sp)

        self.assertEqual(len(body["sfx"]), 1)
        fx = body["sfx"][0]
        self.assertEqual(fx["assetId"], fx_a["assetId"])
        self.assertEqual(fx["revision"], 2)
        self.assertEqual(fx["wavPaths"], ["assets/sfx/coin/coin_2.wav"])
        self.assertEqual(len(fx["versions"]), 2)
        self.assertIn("createdAt", fx["versions"][0])
        self.assertNotIn("state", fx["versions"][0])
        self.assertNotIn("snapshotDir", fx)

        # Ensure zero leakage of Beta assets or host absolute paths
        serialized = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("Beta Secret Sprite", serialized)
        self.assertNotIn("Beta Explosion", serialized)
        self.assertNotIn(str(self.proj_a), serialized)
        self.assertNotIn("/etc/passwd", serialized)
        self.assertNotIn("/Users/secret", serialized)

    # ------------------------------------------------------------------
    # 3. WAV Waveform & /api/workspace/raw audio MIME tests
    # ------------------------------------------------------------------

    def test_wav_waveform_16bit_pcm_and_bars_clamp(self) -> None:
        wav_file = self.proj_a / "assets" / "sfx" / "laser.wav"
        _write_pcm_wav(wav_file, sample_rate=22050, channels=1, sample_width=2, duration_sec=0.5, amplitude=0.9)

        resp = self.client.get(
            "/api/stage2/sfx/waveform",
            params={"project_id": self.pid_a, "path": "assets/sfx/laser.wav", "bars": 48},
        )
        self.assertEqual(resp.status_code, 200)
        d = resp.json()
        self.assertTrue(d["ok"])
        self.assertEqual(d["path"], "assets/sfx/laser.wav")
        self.assertEqual(d["sampleRate"], 22050)
        self.assertEqual(d["channels"], 1)
        self.assertEqual(d["sampleWidth"], 2)
        self.assertAlmostEqual(d["durationSec"], 0.5, places=3)
        self.assertEqual(d["frameCount"], 11025)
        self.assertGreater(d["fileSize"], 1000)
        self.assertEqual(len(d["peaks"]), 48)
        self.assertTrue(all(0.0 <= p <= 1.0 for p in d["peaks"]))
        self.assertGreater(d["peaks"][-1], d["peaks"][0])

        # Verify clamping to [16, 160]
        r_lo = self.client.get("/api/stage2/sfx/waveform", params={"project_id": self.pid_a, "path": "assets/sfx/laser.wav", "bars": 4})
        self.assertEqual(len(r_lo.json()["peaks"]), 16)
        r_hi = self.client.get("/api/stage2/sfx/waveform", params={"project_id": self.pid_a, "path": "assets/sfx/laser.wav", "bars": 999})
        self.assertEqual(len(r_hi.json()["peaks"]), 160)

    def test_wav_waveform_supports_8_24_32_bit_pcm(self) -> None:
        for sw in (1, 3, 4):
            rel = f"assets/sfx/test_{sw * 8}bit.wav"
            _write_pcm_wav(self.proj_a / rel, sample_rate=8000, channels=2, sample_width=sw, duration_sec=0.1, amplitude=0.75)
            r = self.client.get("/api/stage2/sfx/waveform", params={"project_id": self.pid_a, "path": rel, "bars": 20})
            self.assertEqual(r.status_code, 200, f"failed for {sw * 8}-bit")
            d = r.json()
            self.assertEqual(d["sampleWidth"], sw)
            self.assertEqual(d["channels"], 2)
            self.assertEqual(len(d["peaks"]), 20)
            self.assertGreater(max(d["peaks"]), 0.5)

    def test_wav_waveform_rejects_traversal_symlink_and_non_wav(self) -> None:
        outside_wav = self.tmp / "outside.wav"
        _write_pcm_wav(outside_wav, sample_rate=8000, duration_sec=0.1)

        # Parent traversal
        r_trav = self.client.get(
            "/api/stage2/sfx/waveform",
            params={"project_id": self.pid_a, "path": "../outside.wav"},
        )
        self.assertIn(r_trav.status_code, (400, 403))

        # Absolute path
        r_abs = self.client.get(
            "/api/stage2/sfx/waveform",
            params={"project_id": self.pid_a, "path": str(outside_wav)},
        )
        self.assertIn(r_abs.status_code, (400, 403))

        # Symlink escaping project root
        link_path = self.proj_a / "escape.wav"
        try:
            os.symlink(outside_wav, link_path)
            r_sym = self.client.get(
                "/api/stage2/sfx/waveform",
                params={"project_id": self.pid_a, "path": "escape.wav"},
            )
            self.assertIn(r_sym.status_code, (400, 403))
        except OSError:
            pass

        # Non-WAV extension
        txt = self.proj_a / "notes.txt"
        txt.write_text("hello", encoding="utf-8")
        r_txt = self.client.get(
            "/api/stage2/sfx/waveform",
            params={"project_id": self.pid_a, "path": "notes.txt"},
        )
        self.assertEqual(r_txt.status_code, 400)

    def test_workspace_raw_audio_mime_types(self) -> None:
        _write_pcm_wav(self.proj_a / "a.wav", sample_rate=8000, duration_sec=0.05)
        (self.proj_a / "b.mp3").write_bytes(b"ID3fake-mp3")
        (self.proj_a / "c.ogg").write_bytes(b"OggSfake-ogg")

        expectations = {
            "a.wav": "audio/wav",
            "b.mp3": "audio/mpeg",
            "c.ogg": "audio/ogg",
        }
        for rel, expected_mime in expectations.items():
            r = self.client.get("/api/workspace/raw", params={"project_id": self.pid_a, "path": rel})
            self.assertEqual(r.status_code, 200, rel)
            self.assertTrue(r.headers.get("content-type", "").startswith(expected_mime), f"{rel}: {r.headers.get('content-type')}")

    # ------------------------------------------------------------------
    # 4. External MCP Server CRUD, Secret Preservation & Tool Probe tests
    # ------------------------------------------------------------------

    def test_mcp_upsert_list_redaction_and_preserve_secrets(self) -> None:
        secret_token = "sk-super-secret-token-987654"
        new_token = "sk-rotated-token-112233"

        # Create project-scoped stdio server
        r1 = self.client.post(
            "/api/stage2/mcp-servers/upsert",
            json={
                "project_id": self.pid_a,
                "scope": "project",
                "serverId": "blender-mcp",
                "transport": "stdio",
                "command": "/usr/local/bin/blender-mcp",
                "args": ["--stdio", "--port", "9000"],
                "description": "Blender helper",
                "env": {"API_TOKEN": secret_token, "CUSTOM_FLAG": "keep-me-secret"},
            },
        )
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertTrue(d1["ok"])
        self.assertEqual(d1["server"]["command"], "/usr/local/bin/blender-mcp")
        self.assertEqual(d1["server"]["args"], ["--stdio", "--port", "9000"])
        self.assertEqual(d1["server"]["envKeys"], ["API_TOKEN", "CUSTOM_FLAG"])
        self.assertTrue(d1["server"]["hasSecrets"])
        self.assertEqual(d1["server"]["source"], "project")
        self.assertNotIn(secret_token, json.dumps(d1))
        self.assertNotIn("keep-me-secret", json.dumps(d1))

        # Verify GET never leaks secret values AND isolates proj_b
        gl_a = self.client.get("/api/stage2/mcp-servers", params={"project_id": self.pid_a}).json()
        self.assertTrue(gl_a["ok"])
        self.assertEqual(len(gl_a["servers"]), 1)
        self.assertNotIn(secret_token, json.dumps(gl_a))
        self.assertNotIn("keep-me-secret", json.dumps(gl_a))
        self.assertNotIn("env", gl_a["servers"][0])

        gl_b = self.client.get("/api/stage2/mcp-servers", params={"project_id": self.pid_b}).json()
        self.assertEqual(gl_b["servers"], [])

        # Update with preserveExistingSecrets=True: blank/redacted retains old, removeEnvKeys deletes
        r2 = self.client.post(
            "/api/stage2/mcp-servers/upsert",
            json={
                "project_id": self.pid_a,
                "scope": "project",
                "serverId": "blender-mcp",
                "transport": "stdio",
                "command": "/usr/local/bin/blender-mcp",
                "args": ["--stdio"],
                "env": {"API_TOKEN": "[REDACTED]", "EXTRA_KEY": "added-val"},
                "removeEnvKeys": ["CUSTOM_FLAG"],
                "preserveExistingSecrets": True,
            },
        )
        self.assertEqual(r2.status_code, 200)
        cfg_file = self.proj_a / ".gamecraft" / "mcp_servers.json"
        saved_doc = json.loads(cfg_file.read_text(encoding="utf-8"))
        saved_env = saved_doc["mcpServers"]["blender-mcp"]["env"]
        self.assertEqual(saved_env["API_TOKEN"], secret_token)
        self.assertEqual(saved_env["EXTRA_KEY"], "added-val")
        self.assertNotIn("CUSTOM_FLAG", saved_env)

        # Rotate API_TOKEN with new non-empty value
        r3 = self.client.post(
            "/api/stage2/mcp-servers/upsert",
            json={
                "project_id": self.pid_a,
                "scope": "project",
                "serverId": "blender-mcp",
                "transport": "stdio",
                "command": "/usr/local/bin/blender-mcp",
                "env": {"API_TOKEN": new_token},
                "preserveExistingSecrets": True,
            },
        )
        self.assertEqual(r3.status_code, 200)
        saved_doc2 = json.loads(cfg_file.read_text(encoding="utf-8"))
        self.assertEqual(saved_doc2["mcpServers"]["blender-mcp"]["env"]["API_TOKEN"], new_token)

    def test_mcp_global_scope_http_url_sanitization_and_delete(self) -> None:
        hdr_secret = "Bearer super-secret-bearer-xyz"
        r = self.client.post(
            "/api/stage2/mcp-servers/upsert",
            json={
                "project_id": self.pid_a,
                "scope": "global",
                "serverId": "remote-assets",
                "transport": "http",
                "url": "https://user:pass@mcp.example.com/v1/rpc?mode=fast&api_key=query-secret-1234",
                "headers": {"Authorization": hdr_secret},
            },
        )
        self.assertEqual(r.status_code, 200)
        srv = r.json()["server"]
        self.assertEqual(srv["source"], "global")
        self.assertEqual(srv["headerKeys"], ["Authorization"])
        self.assertTrue(srv["hasSecrets"])
        self.assertEqual(srv["url"], "https://mcp.example.com/v1/rpc?mode=fast")
        self.assertNotIn("query-secret-1234", json.dumps(srv))
        self.assertNotIn(hdr_secret, json.dumps(srv))
        self.assertNotIn("user:pass", json.dumps(srv))

        # Visible in both projects because scope=global
        list_b = self.client.get("/api/stage2/mcp-servers", params={"project_id": self.pid_b}).json()
        self.assertEqual([s["serverId"] for s in list_b["servers"]], ["remote-assets"])

        # Delete global server
        rd = self.client.delete(
            "/api/stage2/mcp-servers/remote-assets",
            params={"scope": "global", "project_id": self.pid_a},
        )
        self.assertEqual(rd.status_code, 200)
        self.assertTrue(rd.json()["ok"])

        # Deleting again returns 404 NOT_FOUND
        rd2 = self.client.delete(
            "/api/stage2/mcp-servers/remote-assets",
            params={"scope": "global", "project_id": self.pid_a},
        )
        self.assertEqual(rd2.status_code, 404)
        self.assertEqual(rd2.json()["code"], "NOT_FOUND")

    def test_mcp_probe_tools_success_and_error_redaction(self) -> None:
        mock_mgr = McpClientManager()
        mock_tools: list[dict[str, Any]] = [
            {"serverId": "probe-svc", "name": "search_assets", "description": "Search", "annotations": {"readOnly": True}}
        ]
        mock_mgr.list_tools = AsyncMock(return_value=mock_tools)  # type: ignore[method-assign]
        mock_mgr.close_server = AsyncMock(return_value=None)  # type: ignore[method-assign]

        rc = self._make_router_client(mcp_manager=mock_mgr)
        secret_key = "tok-probe-secret-abcdef12345"
        up = rc.post(
            "/api/stage2/mcp-servers/upsert",
            json={
                "project_id": self.pid_a,
                "scope": "project",
                "serverId": "probe-svc",
                "transport": "http",
                "url": "https://mcp.example.com/tools?token=url-secret-999888",
                "headers": {"X-API-Key": secret_key},
            },
        )
        self.assertEqual(up.status_code, 200)

        # Success path
        ok_resp = rc.post("/api/stage2/mcp-servers/probe-svc/tools", json={"project_id": self.pid_a, "refresh": True})
        self.assertEqual(ok_resp.status_code, 200)
        od = ok_resp.json()
        self.assertTrue(od["ok"])
        self.assertEqual(od["serverId"], "probe-svc")
        self.assertEqual(od["tools"][0]["name"], "search_assets")

        # Error path must redact header secret AND URL query secret
        mock_mgr.list_tools = AsyncMock(  # type: ignore[method-assign]
            side_effect=RuntimeError(f"auth failed for key={secret_key} and q=url-secret-999888")
        )
        err_resp = rc.post("/api/stage2/mcp-servers/probe-svc/tools", json={"project_id": self.pid_a, "refresh": True})
        self.assertEqual(err_resp.status_code, 200)
        ed = err_resp.json()
        self.assertFalse(ed["ok"])
        self.assertEqual(ed["serverId"], "probe-svc")
        self.assertNotIn(secret_key, ed["error"])
        self.assertNotIn("url-secret-999888", ed["error"])
        self.assertIn("[REDACTED]", ed["error"])

    def test_mcp_upsert_invalid_server_id_and_config_rejected(self) -> None:
        r_id = self.client.post(
            "/api/stage2/mcp-servers/upsert",
            json={
                "project_id": self.pid_a,
                "scope": "project",
                "serverId": "../bad id",
                "transport": "stdio",
                "command": "echo",
            },
        )
        self.assertEqual(r_id.status_code, 400)

        # Invalid URL for http transport
        r_url = self.client.post(
            "/api/stage2/mcp-servers/upsert",
            json={
                "project_id": self.pid_a,
                "scope": "project",
                "serverId": "bad-http",
                "transport": "http",
                "url": "ftp://not-http.example.com",
            },
        )
        self.assertEqual(r_url.status_code, 400)

        # Escaping relative cwd for stdio transport
        r_cwd = self.client.post(
            "/api/stage2/mcp-servers/upsert",
            json={
                "project_id": self.pid_a,
                "scope": "project",
                "serverId": "bad-cwd",
                "transport": "stdio",
                "command": "node",
                "cwd": "../../outside",
            },
        )
        self.assertEqual(r_cwd.status_code, 400)


if __name__ == "__main__":
    unittest.main()
