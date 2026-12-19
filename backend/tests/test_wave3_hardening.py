"""Wave 3 hardening regression tests (GLB bounds, Open Cloud scope, Win proc tree, Voice/Viewport guards)."""
from __future__ import annotations

import json, os, struct, subprocess, sys, tempfile, time, unittest
from pathlib import Path

from gas.engines.glb_preflight import inspect_glb_preflight
from gas.engines.op_registry import terminate_process_tree
from gas.engines.open_cloud import OpenCloudAssetCache


def _make_glb(gltf_obj: dict, *, declared_len: int | None = None, fake_clen: int | None = None, bin_tail: bytes = b"") -> bytes:
    jbytes = json.dumps(gltf_obj).encode("utf-8")
    pad = (4 - (len(jbytes) % 4)) % 4
    jbytes += b" " * pad
    clen = fake_clen if fake_clen is not None else len(jbytes)
    total = declared_len if declared_len is not None else (12 + 8 + len(jbytes) + len(bin_tail))
    return struct.pack("<4sII", b"glTF", 2, total) + struct.pack("<I4s", clen, b"JSON") + jbytes + bin_tail


class TestWave3Hardening(unittest.TestCase):
    def test_glb_boundary_and_primitive_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            # 1. Truncated declared_len
            f_trunc = p / "trunc.glb"
            f_trunc.write_bytes(_make_glb({"asset": {"version": "2.0"}}, declared_len=99999))
            r1 = inspect_glb_preflight(f_trunc)
            self.assertFalse(r1["passed"])
            self.assertTrue(any("截断" in e or "越界" in e for e in r1["errors"]))

            # 2. Huge corrupt clen (OOM guard)
            f_oom = p / "oom.glb"
            f_oom.write_bytes(_make_glb({"asset": {"version": "2.0"}}, fake_clen=0x7FFFFFFF))
            r2 = inspect_glb_preflight(f_oom)
            self.assertFalse(r2["passed"])
            self.assertTrue(any("非法" in e or "超出" in e for e in r2["errors"]))

            # 3. Truncated BIN chunk
            f_bin = p / "badbin.glb"
            bad_bin_hdr = struct.pack("<I4s", 5000, b"BIN\x00") + b"\x00" * 4
            f_bin.write_bytes(_make_glb({"asset": {"version": "2.0"}}, bin_tail=bad_bin_hdr))
            r3 = inspect_glb_preflight(f_bin)
            self.assertFalse(r3["passed"])
            self.assertTrue(any("BIN" in e for e in r3["errors"]))

            # 4. Primitive modes: STRIP(5, cnt=5 -> 3) + FAN(6, cnt=4 -> 2) + LINES(1, cnt=10 -> 0) = 5 tris
            gltf = {
                "asset": {"version": "2.0"},
                "accessors": [{"count": 5}, {"count": 4}, {"count": 10}],
                "meshes": [{"primitives": [
                    {"attributes": {"POSITION": 0}, "mode": 5},
                    {"attributes": {"POSITION": 1}, "mode": 6},
                    {"attributes": {"POSITION": 2}, "mode": 1},
                ]}],
            }
            f_modes = p / "modes.glb"
            f_modes.write_bytes(_make_glb(gltf))
            r4 = inspect_glb_preflight(f_modes)
            self.assertTrue(r4["passed"], r4["errors"])
            self.assertEqual(r4["metrics"]["triangleCount"], 5)

    def test_open_cloud_cache_creator_scope_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            c = OpenCloudAssetCache(cache_dir=Path(td))
            sha = "abc123def456"
            c.record_uploaded(sha, {"assetId": "1001", "assetType": "Model"}, scope="user:111:Model")
            self.assertEqual(c.lookup(sha, scope="user:111:Model")["assetId"], "1001")
            self.assertIsNone(c.lookup(sha, scope="user:222:Model"))
            self.assertIsNone(c.lookup(sha, scope="user:111:Decal"))
            c.record_uploaded(sha, {"assetId": "2002", "assetType": "Model"}, scope="user:222:Model")
            self.assertEqual(c.lookup(sha, scope="user:111:Model")["assetId"], "1001")
            self.assertEqual(c.lookup(sha, scope="user:222:Model")["assetId"], "2002")

    def test_windows_process_tree_cleanup_kills_child(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pid_file = Path(td) / "child.pid"
            script = f"import subprocess,sys,time; from pathlib import Path; c=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); Path({str(pid_file)!r}).write_text(str(c.pid)); time.sleep(60)"
            parent = subprocess.Popen([sys.executable, "-c", script])
            deadline = time.monotonic() + 5.0
            while not pid_file.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(pid_file.is_file(), "child pid not written")
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            terminate_process_tree(parent, timeout=3.0)
            parent.wait(timeout=3.0)
            self.assertIsNotNone(parent.poll())
            if os.name == "nt":
                q = subprocess.run(["tasklist", "/FI", f"PID eq {child_pid}", "/NH"], capture_output=True, text=True)
                self.assertNotIn(str(child_pid), q.stdout)

    def test_frontend_voice_and_viewport_lifecycle_guards(self) -> None:
        repo = Path(__file__).resolve().parents[2]
        nv = (repo / "frontend" / "src" / "hooks" / "useNativeVoice.ts").read_text(encoding="utf-8")
        self.assertIn("sessionGenRef", nv)
        self.assertIn("unmountedRef", nv)
        self.assertIn("gen !== sessionGenRef.current", nv)
        lv = (repo / "frontend" / "src" / "components" / "LiveStudioViewport.tsx").read_text(encoding="utf-8")
        self.assertIn("onToastRef", lv)
        self.assertIn("wsRef.current !== ws", lv)
        self.assertIn("}, []);", lv)


    def test_app_degraded_mode_endpoints_return_503(self) -> None:
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        import gas.app as gas_app

        with patch.object(gas_app, "AgentOrchestrator", side_effect=RuntimeError("sim init fail")):
            app = gas_app.create_app()
        client = TestClient(app)
        h = client.get("/api/health").json()
        self.assertTrue(h.get("degradedMode"))
        self.assertEqual(client.post("/api/sessions/s1/steer", json={"message": "hi"}).status_code, 503)
        self.assertEqual(client.post("/api/checkpoints", json={"session_id": "s1"}).status_code, 503)
        self.assertEqual(client.post("/api/checkpoints/cp1/restore", json={"session_id": "s1"}).status_code, 503)
        s_resp = client.post("/api/sessions", json={"title": "degraded-check"})
        if s_resp.status_code == 200 and s_resp.json().get("id"):
            sid = s_resp.json()["id"]
            wf = client.get(f"/api/sessions/{sid}/workflow")
            self.assertEqual(wf.status_code, 200)
            self.assertEqual(wf.json().get("pendingSteers"), [])

    def test_worktree_merge_conflict_and_clean_apply(self) -> None:
        from gas.engines.evolution_runner import EvolutionRunner
        from gas.engines.evolution_watchdog import EvolutionWatchdog

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            def git(*args: str) -> None:
                subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)
            git("init")
            git("config", "user.email", "t@e.com")
            git("config", "user.name", "t")
            (repo / "a.py").write_text("v1\n", encoding="utf-8")
            git("add", "a.py")
            git("commit", "-m", "init")

            wt = Path(td) / "wt1"
            git("worktree", "add", "--detach", str(wt), "HEAD")
            try:
                (wt / "a.py").write_text("evo\n", encoding="utf-8")
                (repo / "a.py").write_text("user_edit\n", encoding="utf-8")
                runner = EvolutionRunner(repo, EvolutionWatchdog(repo, repo / ".evo"), None)
                ok, err = runner._merge_worktree_changes(wt)
                self.assertFalse(ok)
                self.assertIn("conflict", err.lower())
                self.assertEqual((repo / "a.py").read_text(encoding="utf-8"), "user_edit\n")
                (wt / "a.py").write_text("v1\n", encoding="utf-8")
                (wt / "added.py").write_text("ok = 1\n", encoding="utf-8")
                ok2, err2 = runner._merge_worktree_changes(wt)
                self.assertTrue(ok2, err2)
                self.assertEqual((repo / "added.py").read_text(encoding="utf-8"), "ok = 1\n")
            finally:
                subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=str(repo), capture_output=True)

    def test_responses_and_anthropic_max_429_retries(self) -> None:
        import asyncio
        from unittest.mock import patch
        import gas.agent.models as m

        class FakeResp:
            status_code = 429
            headers = {"retry-after": "30"}
            text = "rate limited"

        calls = {"n": 0}
        class FakeClient:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def post(self, *a, **kw):
                calls["n"] += 1
                return FakeResp()

        with patch.object(m, "create_async_http_client", lambda **kw: FakeClient()):
            # 1) OpenAIResponsesAdapter: short cooldown fails fast when max_429_retries=0, waits & calls when =1
            r = m.OpenAIResponsesAdapter(api_key="k1", base_url="https://example.test/v1", model="gpt-5")
            rb = f"openai_resp:{r.base_url}:{r.model}"
            m._KEY_COOLDOWNS.clear()
            m._KEY_COOLDOWNS[m._key_fp(rb, "k1")] = time.monotonic() + 0.08
            calls["n"] = 0
            with self.assertRaises(RuntimeError):
                asyncio.run(r.respond(instructions="sys", input_items=[], stream=False, max_429_retries=0))
            self.assertEqual(calls["n"], 0)

            m._KEY_COOLDOWNS[m._key_fp(rb, "k1")] = time.monotonic() + 0.08
            calls["n"] = 0
            with self.assertRaises(RuntimeError):
                asyncio.run(r.respond(instructions="sys", input_items=[], stream=False, max_429_retries=1))
            self.assertEqual(calls["n"], 1)

            # 2) AnthropicAPIAdapter: same max_429_retries gating & cooldown exclusion
            a = m.AnthropicAPIAdapter(api_key="k1", base_url="https://example.test/v1", model="claude-test")
            ab = f"anthropic:{a.base_url}:{a.model}"
            m._KEY_COOLDOWNS.clear()
            m._KEY_COOLDOWNS[m._key_fp(ab, "k1")] = time.monotonic() + 0.08
            calls["n"] = 0
            with self.assertRaises(RuntimeError):
                asyncio.run(a.messages(system_prompt="sys", messages=[{"role": "user", "content": "hi"}], stream=False, max_429_retries=0))
            self.assertEqual(calls["n"], 0)

            m._KEY_COOLDOWNS[m._key_fp(ab, "k1")] = time.monotonic() + 0.08
            calls["n"] = 0
            with self.assertRaises(RuntimeError):
                asyncio.run(a.messages(system_prompt="sys", messages=[{"role": "user", "content": "hi"}], stream=False, max_429_retries=1))
            self.assertEqual(calls["n"], 1)

    def test_round2_wave3_engines_3d_cloud_voice(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock, Mock, patch
        from gas.engines.adapters.registry import EngineRegistry
        from gas.engines.adapters.base import EngineAdapter, EngineCapabilities
        from gas.engines import open_cloud as oc
        from gas.engines import glb_preflight as gl
        from gas.engines.voice_realtime import VoiceRealtimeEngine
        from gas.engines import voice_realtime as vr

        # P1-09 & P1-10: failing active plugin doesn't crash catalog; adapter honesty
        class _BadEng(EngineAdapter):
            engine_id = "bad_test"
            display_name = "Bad"
            def capabilities(self): return EngineCapabilities()
            def detect_status(self): return {"installed": True, "connected": False, "ready": True}
        reg = EngineRegistry(auto_discover=False)
        r = reg.get_active()
        self.assertFalse(r.list_scene(Path(".")).get("executed"))
        self.assertFalse(r.run_qa("model", Path(".")).get("executed"))
        e = _BadEng()
        reg.register(e)
        reg.set_active(e.engine_id)
        with patch.object(e, "voice_manifest", side_effect=ValueError("boom")):
            cat = reg.voice_capabilities_catalog()
            self.assertIn(e.engine_id, cat["disabledEngines"])

        # P1-11 & P2-03: creator-scoped dedup parity
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root / "a.fbx"
            f.write_bytes(b"mesh")
            c = oc.OpenCloudAssetCache(root)
            sha = c.sha256_file(f)
            c.record_uploaded(sha, {"assetId": "111"}, scope="user:1:Model")
            c.record_uploaded(sha, {"assetId": "222"}, scope="user:2:Model")
            res2 = r.import_asset(f, root, cache_dir=root, creator_user_id="2")
            self.assertEqual(res2.get("assetId"), "222")
            res_unk = r.import_asset(f, root, cache_dir=root)
            self.assertFalse(res_unk.get("cacheHit"))
            self.assertFalse(res_unk.get("executed"))

        # P1-14: error classification distinguishes input file & script errors from banner
        self.assertEqual(gl.classify_modeling_error(1, stderr="FileNotFoundError: missing input.png")["errorKind"], "missing_input_file")
        self.assertEqual(gl.classify_modeling_error(1, stdout="Blender 5.2.0\n", stderr="ValueError: bad radius")["errorKind"], "script_error")

        # P1-16: wake & onboarding stay local-only by default (0 cloud HTTP calls)
        with tempfile.TemporaryDirectory() as td:
            v = VoiceRealtimeEngine.__new__(VoiceRealtimeEngine)
            v.config_store = Mock(); v.config_store.load.return_value = {}
            v._model_paths = lambda: {"asr_model": Path(td) / "absent.onnx"}
            v.get_settings = lambda: {}
            v._active_key_idx = 0; v._asr_model_cooldowns = {}
            http = AsyncMock(); http.__aenter__.return_value = http
            with patch.object(vr, "_get_all_gemini_keys_and_base", return_value=(["k"], "https://example.invalid")), patch.object(vr, "create_async_http_client", return_value=http):
                asyncio.run(v.probe_wake_pcm(bytes(6400)))
                asyncio.run(v.onboarding_listen_pcm(bytes(6400)))
                self.assertEqual(http.post.await_count, 0)


if __name__ == "__main__":
    unittest.main()
