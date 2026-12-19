"""Stage 4 regression tests: GLB preflight, Open Cloud dedup/resume, error diagnosis, Roblox adapter."""
from __future__ import annotations

import asyncio
import json
import struct
import tempfile
import unittest
from unittest.mock import AsyncMock
from pathlib import Path
from typing import Any

from backend.gas.engines.glb_preflight import classify_modeling_error, inspect_glb_preflight
from backend.gas.engines.open_cloud import (
    OpenCloudAssetCache,
    resume_pending_operation,
    upload_and_insert_asset,
)
from backend.gas.engines.adapters.roblox.adapter import RobloxEngineAdapter


def _write_synthetic_glb(
    path: Path,
    *,
    triangles: int = 2,
    min_xyz=(0.0, 0.0, 0.0),
    max_xyz=(1.0, 2.0, 1.0),
) -> Path:
    gltf = {
        "asset": {"version": "2.0"},
        "meshes": [{"name": "TestMesh", "primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "accessors": [
            {"componentType": 5126, "count": max(3, triangles), "type": "VEC3", "min": list(min_xyz), "max": list(max_xyz)},
            {"componentType": 5125, "count": triangles * 3, "type": "SCALAR"},
        ],
    }
    raw_json = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    raw_json += b" " * ((-len(raw_json)) % 4)
    total_len = 12 + 8 + len(raw_json)
    path.write_bytes(struct.pack("<III", 0x46546C67, 2, total_len) + struct.pack("<II", len(raw_json), 0x4E4F534A) + raw_json)
    return path


class _FakeStudioBridge:
    def __init__(self, *, done_on_poll: bool = True) -> None:
        self.invokes: list[tuple[str, str]] = []
        self.inserts: list[int] = []
        self.done_on_poll = done_on_poll

    async def execute_luau(self, code: str, **_: Any) -> dict[str, Any]:
        return {"ok": True, "output": "user:123456"}

    async def open_cloud_invoke(self, *, endpoint: str, method: str = "GET", **_: Any) -> dict[str, Any]:
        self.invokes.append((method, endpoint))
        if method == "POST" and "/assets" in endpoint:
            return {"path": "operations/op_test_123"}
        if method == "GET" and "/operations/" in endpoint:
            if self.done_on_poll:
                return {"done": True, "response": {"assetId": "987654321"}}
            return {"done": False}
        return {"ok": True}

    async def insert_asset(self, asset_id: int, **_: Any) -> dict[str, Any]:
        self.inserts.append(int(asset_id))
        return {"ok": True, "inserted": True, "assetId": int(asset_id)}


class TestModelingAndOpenCloud(unittest.TestCase):
    def test_concurrent_resumes_and_terminal_failure(self) -> None:
        async def run(directory):
            cache = OpenCloudAssetCache(directory)
            cache.record_pending("first", {"sha256": "a", "displayName": "sample"})
            bridge = _FakeStudioBridge()
            original = bridge.open_cloud_invoke
            async def delayed(**kwargs):
                await asyncio.sleep(0.01)
                return await original(**kwargs)
            bridge.open_cloud_invoke = delayed
            async def resume():
                return await resume_pending_operation(bridge, "first", cache_dir=directory)
            await asyncio.gather(resume(), resume())
            result = await resume()
            self.assertTrue(result["alreadyInserted"])
            self.assertEqual(len(bridge.inserts), 1)
            self.assertEqual(cache.get_operation("first")["status"], "inserted")
            cache.record_pending("second", {"sha256": "b"})
            bridge.open_cloud_invoke = AsyncMock(return_value={"done": True, "error": {"message": "rejected"}})
            for attempt in range(2):
                failure = await resume_pending_operation(bridge, "second", cache_dir=directory)
                self.assertFalse(failure["ok"])
                self.assertFalse(failure["pending"])
                self.assertEqual(failure["status"], "failed")
            self.assertIsNone(cache.get_pending("second"))
            self.assertEqual(bridge.open_cloud_invoke.await_count, 1)

        with tempfile.TemporaryDirectory() as folder:
            asyncio.run(run(Path(folder)))

    def test_glb_preflight_valid_overbudget_and_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ok_glb = _write_synthetic_glb(d / "ok.glb", triangles=12)
            r_ok = inspect_glb_preflight(ok_glb)
            self.assertTrue(r_ok["passed"], r_ok)
            self.assertEqual(r_ok["metrics"]["triangleCount"], 12)

            hi_glb = _write_synthetic_glb(d / "hi.glb", triangles=25000)
            r_hi = inspect_glb_preflight(hi_glb)
            self.assertFalse(r_hi["passed"])
            self.assertTrue(any("20000" in x or "tri" in x.lower() or "面" in x for x in r_hi.get("errors", [])))

            bad = d / "corrupt.glb"
            bad.write_bytes(b"NOT_A_GLB")
            self.assertFalse(inspect_glb_preflight(bad)["passed"])

    def test_open_cloud_preflight_dedup_and_resume(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                d = Path(td)
                cache_dir = d / "oc_cache"
                hi_glb = _write_synthetic_glb(d / "heavy.glb", triangles=25000)
                bridge = _FakeStudioBridge(done_on_poll=True)

                r_blk = await upload_and_insert_asset(bridge, hi_glb, creator_user_id="123456", cache_dir=cache_dir)
                self.assertFalse(r_blk["ok"])
                self.assertEqual(bridge.invokes, [])

                ok_glb = _write_synthetic_glb(d / "prop.glb", triangles=40)
                r1 = await upload_and_insert_asset(bridge, ok_glb, creator_user_id="123456", cache_dir=cache_dir, poll_timeout_sec=2.0)
                self.assertTrue(r1["ok"], r1)
                self.assertEqual(str(r1.get("assetId")), "987654321")
                resumed = await resume_pending_operation(bridge, r1["operationId"], cache_dir=cache_dir)
                self.assertTrue(resumed["alreadyInserted"])
                self.assertEqual(len(bridge.inserts), 1)
                self.assertEqual(sum(1 for m, _ in bridge.invokes if m == "POST"), 1)

                r2 = await upload_and_insert_asset(bridge, ok_glb, creator_user_id="123456", cache_dir=cache_dir, poll_timeout_sec=2.0)
                self.assertTrue(r2["ok"], r2)
                self.assertTrue(r2.get("cacheHit"))
                self.assertEqual(sum(1 for m, _ in bridge.invokes if m == "POST"), 1)

                slow_glb = _write_synthetic_glb(d / "slow.glb", triangles=60)
                b_slow = _FakeStudioBridge(done_on_poll=False)
                r_to = await upload_and_insert_asset(b_slow, slow_glb, creator_user_id="123456", cache_dir=cache_dir, poll_timeout_sec=0.1)
                self.assertTrue(r_to.get("pending") or not r_to.get("ok"))
                self.assertEqual(r_to.get("operationId"), "op_test_123")
                cache = OpenCloudAssetCache(cache_dir)
                self.assertIsNotNone(cache.get_pending("op_test_123"))

                b_slow.done_on_poll = True
                r_res = await resume_pending_operation(b_slow, "op_test_123", insert_into_scene=True, cache_dir=cache_dir)
                self.assertTrue(r_res["ok"], r_res)
                self.assertEqual(str(r_res.get("assetId")), "987654321")
                self.assertIsNone(cache.get_pending("op_test_123"))
                self.assertIsNotNone(cache.lookup(cache.sha256_file(slow_glb), scope="user:123456:Model"))

        asyncio.run(_run())

    def test_classify_modeling_error(self) -> None:
        d1 = classify_modeling_error(127, "", "command not found: sculta", engine="sculta")
        self.assertEqual(d1["errorKind"], "missing_binary")
        self.assertTrue(d1["fixHint"])

        d2 = classify_modeling_error(1, "", "SyntaxError: invalid syntax at line 3", engine="blender")
        self.assertEqual(d2["errorKind"], "syntax_error")

        d3 = classify_modeling_error(1, "", "AttributeError: 'PrincipledBSDF' has no attribute 'Subsurface'", engine="blender")
        self.assertEqual(d3["errorKind"], "api_compat_error")

        d4 = classify_modeling_error(-1, "", "TimeoutExpired after 90s", engine="sculta")
        self.assertEqual(d4["errorKind"], "timeout")

        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "missing.glb"
            d5 = classify_modeling_error(0, "done", "", engine="sculta", expected_outputs=[missing])
            self.assertEqual(d5["errorKind"], "empty_output")

    def test_roblox_adapter_import_asset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            adapter = RobloxEngineAdapter()
            hi = _write_synthetic_glb(d / "hi.glb", triangles=25000)
            r_blk = adapter.import_asset(hi, d)
            self.assertFalse(r_blk["ok"])
            self.assertEqual(r_blk.get("stage"), "preflight")

            ok = _write_synthetic_glb(d / "ok.glb", triangles=24)
            r_ok = adapter.import_asset(ok, d, creator_user_id="123456")
            self.assertFalse(r_ok["ok"], r_ok)
            self.assertFalse(r_ok.get("executed"))
            self.assertEqual(r_ok.get("status"), "upload_required")
            self.assertTrue(r_ok.get("readyForUpload"))

            cache = OpenCloudAssetCache(d / ".gas" / "open_cloud")
            cache.record_uploaded(cache.sha256_file(ok), {"assetId": "555111", "fileName": "ok.glb", "displayName": "ok"}, scope="user:123456:Model")
            r_hit = adapter.import_asset(ok, d, creator_user_id="123456")
            self.assertTrue(r_hit["ok"])
            self.assertTrue(r_hit.get("cacheHit"))
            self.assertEqual(r_hit.get("assetId"), "555111")


if __name__ == "__main__":
    unittest.main()
