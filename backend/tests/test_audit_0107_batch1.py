"""Regression tests for GameCraft 0.10.7 Batch 1 (#01-#08, P0 audit fixes)."""
from __future__ import annotations

import asyncio
import json
import math
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, List

from unittest.mock import AsyncMock, patch

from mcp.types import TextContent

from backend.gas.agent import workflow as wf_mod
from backend.gas.agent.workflow import CheckpointManager
from backend.gas.db import StudioDB
from backend.gas.engines.asset_vfx_workbench import (
    AssetWorkbenchManager,
    VfxWorkbenchManager,
    _extract_bridge_json,
    build_apply_material_luau,
)
from backend.gas.engines.map_editor import (
    MapEditorEngine,
    _validate_terrain_voxel_snapshot,
    build_apply_atmosphere_luau,
    build_terrain_sculpt_luau,
)
from backend.gas.engines.studio_bridge import StudioBridge, decode_text_result
from backend.gas.engines.voice_adapter import VoiceAdapterEngine


class _MockStageBridge:
    """Minimal controllable Studio bridge for modeling stage-parts & rollback tests."""

    def __init__(self, studio_id: str = "studio_A") -> None:
        self.studio_id = studio_id
        self.parts: List[Dict[str, Any]] = [
            {
                "name": "Trunk",
                "className": "Part",
                "shape": "block",
                "pos": [0.0, 2.0, 0.0],
                "rot": [0.0, 0.0, 0.0],
                "size": [1.0, 4.0, 1.0],
                "color": "#6b4423",
                "transparency": 0.0,
            }
        ]
        self.pivot = [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]
        self.object_id = "gc_tree_1"
        self.path = "Workspace.Tree1"
        self.corrupt_writeback = False
        self.corrupt_rollback = False
        self.calls: List[str] = []

    async def list_studios(self, **_kwargs: Any) -> List[Dict[str, Any]]:
        return [{"id": self.studio_id, "mode": "Edit"}]

    def current_snapshot(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "objectId": self.object_id,
            "name": "Tree1",
            "path": self.path,
            "className": "Model",
            "pivot": list(self.pivot),
            "parts": json.loads(json.dumps(self.parts)),
            "sockets": [],
            "isSingleMesh": False,
        }

    async def execute_luau(self, code: str, studio_id: str = "", timeout: float = 12.0) -> Dict[str, Any]:
        self.calls.append(code)
        if "editableCapability" in code:
            return self.current_snapshot()
        # Extract JSON spec from _stage_parts_command
        marker = "HttpService:JSONDecode("
        idx = code.find(marker)
        if idx == -1:
            return {"ok": False, "error": "unknown_luau"}
        start = idx + len(marker)
        # Find closing )\n
        end = code.find(")\n", start)
        raw_str = json.loads(code[start:end])
        spec = json.loads(raw_str)
        prev = self.current_snapshot()
        if spec.get("restore"):
            if self.corrupt_rollback:
                # Return ok=True but after does NOT match prev_snap!
                bad_after = self.current_snapshot()
                bad_after["parts"][0]["color"] = "#ff00ff"
                return {"ok": True, "previous": prev, "after": bad_after, "pivotPreserved": True}
            self.parts = json.loads(json.dumps(spec.get("parts") or []))
            return {"ok": True, "previous": prev, "after": self.current_snapshot(), "pivotPreserved": True}
        # Normal writeback
        self.parts = json.loads(json.dumps(spec.get("parts") or []))
        after = self.current_snapshot()
        if self.corrupt_writeback:
            after["parts"][0]["color"] = "#000000"
        return {"ok": True, "previous": prev, "after": after, "pivotPreserved": True}


class _MockMapBridge:
    """Minimal Studio bridge for MapEditorEngine opSeq tests."""

    def __init__(self, studio_id: str = "studio_map_1") -> None:
        self.studio_id = studio_id
        self.live_objects: Dict[str, Dict[str, Any]] = {}

    async def list_studios(self, **_kwargs: Any) -> List[Dict[str, Any]]:
        return [{"id": self.studio_id, "mode": "Edit"}]

    async def execute_luau(self, code: str, studio_id: str = "", timeout: float = 12.0) -> Dict[str, Any]:
        if "Terrain:ReadVoxels" in code and "Terrain:WriteVoxels" not in code:
            # Parse Region3 bounds from code
            import re
            m = re.search(
                r"Vector3\.new\((-?\d+),\s*(-?\d+),\s*(-?\d+)\),\s*Vector3\.new\((-?\d+),\s*(-?\d+),\s*(-?\d+)\)",
                code,
            )
            assert m is not None
            rmin = [int(m.group(1)), int(m.group(2)), int(m.group(3))]
            rmax = [int(m.group(4)), int(m.group(5)), int(m.group(6))]
            sz = [(rmax[i] - rmin[i]) // 4 for i in range(3)]
            vol = sz[0] * sz[1] * sz[2]
            return {
                "ok": True,
                "min": rmin,
                "max": rmax,
                "size": sz,
                "resolution": 4,
                "palette": ["Grass"],
                "runs": [[1, 1000, vol]],
            }
        if "Terrain:FillBall" in code or "Terrain:WriteVoxels" in code:
            return {"ok": True, "op": "raise", "restored": True}
        if "local instances = HttpService:JSONDecode(" in code:
            m_start = code.find("local instances = HttpService:JSONDecode(") + len("local instances = HttpService:JSONDecode(")
            m_end = code.find(")\n", m_start)
            insts = json.loads(json.loads(code[m_start:m_end]))
            placed = []
            for it in insts:
                oid = it["objectId"]
                rec = {
                    "objectId": oid,
                    "assetId": it["assetId"],
                    "name": it.get("name") or oid,
                    "path": f"Workspace.__GAS_MAP_WORLD__.default.{oid}",
                    "pos": it.get("pos") or [0, 0, 0],
                    "rotY": 0,
                    "layer": it.get("layer") or "default",
                    "locked": False,
                    "fingerprint": f"fp_{oid}",
                }
                self.live_objects[oid] = rec
                placed.append(rec)
            return {"ok": True, "placed": placed, "blocked": 0}
        if "return \"@@GAS_JSON@@\" .. HttpService:JSONEncode({ok=true,objects=found})" in code:
            return {"ok": True, "objects": dict(self.live_objects)}
        return {"ok": True}


class TestAudit0107Batch1(unittest.TestCase):
    """P0 audit fixes #01-#08."""

    def test_01_non_git_checkpoint_backup_and_restore(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                proj = Path(td) / "plain_proj"
                data = Path(td) / "data"
                data.mkdir(parents=True)
                (proj / "src" / "sub").mkdir(parents=True)
                f1 = proj / "src" / "main.lua"
                f2 = proj / "src" / "sub" / "helper.lua"
                f1.write_text("print('v1')\n", encoding="utf-8")
                f2.write_text("return 1\n", encoding="utf-8")

                db = StudioDB(data / "studio.sqlite3")
                with patch.object(wf_mod, "CHECKPOINTS_DIR", data / "checkpoints"):
                    cm = CheckpointManager(db)
                    cp = await cm.create(project_id="p_plain", project_root=proj, label="plain_before", save_studio=False)
                    self.assertEqual(cp["meta"]["backupMode"], "plain_files")
                    self.assertGreaterEqual(cp["meta"]["backedFileCount"], 2)

                    # Mutate and delete files
                    f1.write_text("print('corrupted')\n", encoding="utf-8")
                    f2.unlink()

                    res = await cm.restore(cp["id"], proj, restore_place=False)
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(f1.read_text(encoding="utf-8"), "print('v1')\n")
                    self.assertEqual(f2.read_text(encoding="utf-8"), "return 1\n")

        asyncio.run(_run())

    def test_02_git_recursive_untracked_checkpoint_backup_and_restore(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                proj = Path(td) / "git_proj"
                data = Path(td) / "data"
                data.mkdir(parents=True)
                proj.mkdir(parents=True)
                subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
                subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=proj, check=True, capture_output=True)
                subprocess.run(["git", "config", "user.name", "Test"], cwd=proj, check=True, capture_output=True)

                tracked = proj / "init.lua"
                tracked.write_text("-- init\n", encoding="utf-8")
                subprocess.run(["git", "add", "init.lua"], cwd=proj, check=True, capture_output=True)
                subprocess.run(["git", "commit", "-m", "init"], cwd=proj, check=True, capture_output=True)

                # Add nested untracked directory file
                nested = proj / "new_dir" / "deep" / "untracked.lua"
                nested.parent.mkdir(parents=True)
                nested.write_text("local x = 42\n", encoding="utf-8")

                db = StudioDB(data / "studio.sqlite3")
                with patch.object(wf_mod, "CHECKPOINTS_DIR", data / "checkpoints"):
                    cm = CheckpointManager(db)
                    cp = await cm.create(project_id="p_git", project_root=proj, label="git_with_nested_untracked", save_studio=False)
                    self.assertEqual(cp["meta"]["backupMode"], "git")
                    self.assertIn("new_dir/deep/untracked.lua", cp["meta"].get("backedFiles") or [])

                    # Mutate tracked and delete nested untracked
                    tracked.write_text("-- broken\n", encoding="utf-8")
                    nested.unlink()

                    res = await cm.restore(cp["id"], proj, restore_place=False)
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(tracked.read_text(encoding="utf-8"), "-- init\n")
                    self.assertTrue(nested.exists())
                    self.assertEqual(nested.read_text(encoding="utf-8"), "local x = 42\n")

        asyncio.run(_run())

    def test_03_checkpoint_restore_fails_honestly_when_backup_missing_or_git_broken(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                import shutil
                proj = Path(td) / "plain_proj2"
                data = Path(td) / "data"
                data.mkdir(parents=True)
                proj.mkdir(parents=True)
                (proj / "a.lua").write_text("ok", encoding="utf-8")

                db = StudioDB(data / "studio.sqlite3")
                with patch.object(wf_mod, "CHECKPOINTS_DIR", data / "checkpoints"):
                    cm = CheckpointManager(db)
                    cp = await cm.create(project_id="p_miss", project_root=proj, label="cp_missing", save_studio=False)
                    backup_dir = Path(cp["backup_dir"])
                    if backup_dir.exists():
                        shutil.rmtree(backup_dir)

                    res = await cm.restore(cp["id"], proj, restore_place=False)
                    self.assertFalse(res["ok"])
                    self.assertIn(res.get("error"), ("backup_files_missing", "no_restorable_backup"))

                    # Git repo whose .git directory is missing at restore time must return ok=False
                    gproj = Path(td) / "git_broken"
                    gproj.mkdir(parents=True)
                    subprocess.run(["git", "init"], cwd=gproj, check=True, capture_output=True)
                    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=gproj, check=True, capture_output=True)
                    subprocess.run(["git", "config", "user.name", "T"], cwd=gproj, check=True, capture_output=True)
                    (gproj / "g.lua").write_text("v1", encoding="utf-8")
                    subprocess.run(["git", "add", "g.lua"], cwd=gproj, check=True, capture_output=True)
                    subprocess.run(["git", "commit", "-m", "init"], cwd=gproj, check=True, capture_output=True)
                    gcp = await cm.create(project_id="p_gbroken", project_root=gproj, label="g_before", save_studio=False)
                    (gproj / ".git").rename(gproj / ".git-bak")
                    (gproj / "g.lua").write_text("v2", encoding="utf-8")
                    gres = await cm.restore(gcp["id"], gproj, restore_place=False)
                    self.assertFalse(gres["ok"])
                    self.assertEqual(gres.get("error"), "git_restore_failed")

        asyncio.run(_run())

    def test_04_05_modeling_6field_drift_studio_binding_and_baseline_version(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                mgr = AssetWorkbenchManager(Path(td))
                bridge = _MockStageBridge(studio_id="studio_A")

                # 1. Record initial baseline (v1)
                snap1 = bridge.current_snapshot()
                bl1 = mgr.record_studio_baseline(snap1, studio_id="studio_A")
                self.assertTrue(bl1.startswith("bl_"))

                # 2. Studio manually edits size, pos, rot, transparency, shape -> reload (v2)
                bridge.parts[0]["size"] = [2.0, 5.0, 2.0]
                bridge.parts[0]["pos"] = [1.5, 2.5, 0.0]
                bridge.parts[0]["rot"] = [0.0, 0.5, 0.0]
                bridge.parts[0]["transparency"] = 0.3
                bridge.parts[0]["shape"] = "cylinder"
                snap2 = bridge.current_snapshot()
                bl2 = mgr.record_studio_baseline(snap2, studio_id="studio_A")
                self.assertNotEqual(bl1, bl2)

                # 3. Stale draft reverting size (without passing baseline_version_id) must be blocked by 6-field drift
                stale_parts = json.loads(json.dumps(snap2["parts"]))
                stale_parts[0]["size"] = [1.0, 4.0, 1.0]
                res_drift = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=stale_parts,
                )
                self.assertFalse(res_drift["ok"])
                self.assertIn("size", res_drift["error"])

                # 4. Stale baseline_version_id (two_drafts) must be blocked
                res_ver = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=snap2["parts"],
                    baseline_version_id=bl1,
                    expected_studio_id="studio_A",
                )
                self.assertFalse(res_ver["ok"])
                self.assertEqual(res_ver["error"], "baseline_version_mismatch")

                # 5. Studio mismatch must be blocked
                bridge.studio_id = "studio_B"
                res_studio = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=snap2["parts"],
                    baseline_version_id=bl2,
                    expected_studio_id="studio_A",
                )
                self.assertFalse(res_studio["ok"])
                self.assertEqual(res_studio["error"], "studio_mismatch")

                # 6. Consecutive normal writebacks (repeat) on studio_A succeed and advance baselineVersionId
                bridge.studio_id = "studio_A"
                edit1 = json.loads(json.dumps(snap2["parts"]))
                edit1[0]["color"] = "#228833"
                r1 = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=edit1,
                    baseline_version_id=bl2,
                    expected_studio_id="studio_A",
                )
                self.assertTrue(r1["ok"], r1)
                bl3 = r1["baselineVersionId"]
                self.assertNotEqual(bl3, bl2)

                edit2 = json.loads(json.dumps(r1["after"]["parts"]))
                edit2[0]["color"] = "#33aa44"
                r2 = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=edit2,
                    baseline_version_id=bl3,
                    expected_studio_id="studio_A",
                )
                self.assertTrue(r2["ok"], r2)

        asyncio.run(_run())

    def test_06_auto_rollback_verifies_after_matches_previous(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                mgr = AssetWorkbenchManager(Path(td))
                bridge = _MockStageBridge(studio_id="studio_A")
                snap = bridge.current_snapshot()
                bl = mgr.record_studio_baseline(snap, studio_id="studio_A")

                # Case A: writeback readback fails AND rollback after does NOT match prev_snap
                bridge.corrupt_writeback = True
                bridge.corrupt_rollback = True
                edit = json.loads(json.dumps(snap["parts"]))
                edit[0]["color"] = "#123456"
                res_bad_rb = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=edit,
                    baseline_version_id=bl,
                    expected_studio_id="studio_A",
                )
                self.assertFalse(res_bad_rb["ok"])
                self.assertFalse(res_bad_rb["rolledBack"])
                self.assertEqual(res_bad_rb["rollbackStatus"], "rollback_mismatch")
                self.assertEqual(res_bad_rb["rollbackError"], "rollback_after_mismatch")

                # Case B: writeback readback fails AND rollback after matches prev_snap
                bridge.corrupt_rollback = False
                res_ok_rb = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=edit,
                    baseline_version_id=bl,
                    expected_studio_id="studio_A",
                )
                self.assertFalse(res_ok_rb["ok"])
                self.assertTrue(res_ok_rb["rolledBack"])
                self.assertEqual(res_ok_rb["rollbackStatus"], "restored")

        asyncio.run(_run())

    def test_07_map_unified_monotonic_op_seq(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                eng = MapEditorEngine(Path(td))
                bridge = _MockMapBridge()

                b1 = await eng.place_asset(bridge, asset_id="camp_tent", pos=[10, 0, 10])
                self.assertTrue(b1["ok"], b1)
                t1 = await eng.sculpt_terrain(bridge, op="raise", center=[0, 0, 0], radius=8, height=4)
                self.assertTrue(t1["ok"], t1)
                b2 = await eng.place_asset(bridge, asset_id="camp_street_lamp", pos=[20, 0, 20])
                self.assertTrue(b2["ok"], b2)
                t2 = await eng.sculpt_terrain(bridge, op="raise", center=[32, 0, 32], radius=8, height=4)
                self.assertTrue(t2["ok"], t2)

                seqs = [
                    b1["batch"]["opSeq"],
                    t1["terrainOp"]["opSeq"],
                    b2["batch"]["opSeq"],
                    t2["terrainOp"]["opSeq"],
                ]
                self.assertEqual(seqs, [1, 2, 3, 4])

                st = eng.snapshot_state()
                self.assertEqual(st["batches"][0]["opSeq"], 3)
                self.assertEqual(st["terrainHistory"][0]["opSeq"], 4)

        asyncio.run(_run())

    def test_08_voice_high_risk_gated_before_shortcuts(self) -> None:
        async def _run() -> None:
            class _DummyCfg:
                def load(self) -> Dict[str, Any]:
                    return {"voiceAgent": {"policy": "copilot_auto"}}
                def get_project(self, _pid: Any = None) -> Dict[str, Any]:
                    return {"id": "p1", "name": "Lab", "root": "/tmp"}

            class _DummyDB:
                def get_session(self, sid: str) -> Dict[str, Any]:
                    return {"id": sid, "project_id": "p1"}
                def list_sessions(self, pid: str, limit: int = 1) -> List[Dict[str, Any]]:
                    return [{"id": "s1", "project_id": pid}]

            class _DummyCP:
                def __init__(self) -> None:
                    self.ui_state: Dict[str, Any] = {
                        "openPanels": ["creator_workbench", "creator_workbench:workbench"],
                        "creatorWorkbench": {"open": True, "activeEditor": "workbench"},
                    }
                    self.calls: List[str] = []
                async def dispatch_command(self, action: str, payload: Dict[str, Any], **_kw: Any) -> Dict[str, Any]:
                    self.calls.append(action)
                    if action == "agent.stage_snapshot":
                        return {
                            "ok": True,
                            "result": {
                                "ok": True,
                                "editor": "workbench",
                                "revision": "rev1",
                                "project": "p1",
                                "session": "s1",
                                "parts": [],
                            },
                        }
                    return {"ok": True, "result": {"ok": True}}

            async def _noop(_ev: Dict[str, Any]) -> None:
                return None

            from unittest.mock import AsyncMock, MagicMock
            orch = MagicMock()
            orch.run_turn = AsyncMock(return_value={"ok": True, "reply": "等待模型判定。", "mutated": False})
            adapter = VoiceAdapterEngine(
                db=_DummyDB(),
                config_store=_DummyCfg(),
                studio_bridge=None,
                orchestrator=orch,
                broadcast=_noop,
                get_active_session=lambda: "s1",
            )
            cp = _DummyCP()
            adapter.control_plane = cp

            # Batch 4 (N02/N16): utterance bypasses local shortcuts and enters orchestrator.run_turn verbatim without direct UI mutation.
            res = await adapter._tool_dispatch(
                {"instruction": "来个木屋并清空整个场景"},
                caller="voice",
            )
            for t in list(adapter._job_tasks.values()):
                await t
            self.assertTrue(res.get("ok"), res)
            self.assertEqual(res.get("mode"), "async_job")
            self.assertNotIn("ui.workbench_action", cp.calls)
            orch.run_turn.assert_awaited_once()
            self.assertEqual(orch.run_turn.await_args.kwargs["user_text"], "来个木屋并清空整个场景")

        asyncio.run(_run())

    def test_09_checkpoint_manifest_partial_zero_byte_symlink_and_truncation(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                proj = Path(td) / "plain_integrity"
                data = Path(td) / "data"
                outside = Path(td) / "outside_secret.txt"
                outside.write_text("TOP_SECRET", encoding="utf-8")
                proj.mkdir(parents=True)
                data.mkdir(parents=True)
                fa = proj / "a.lua"
                fb = proj / "b.lua"
                fc = proj / "c.lua"
                fa.write_text("alpha", encoding="utf-8")
                fb.write_text("bravo", encoding="utf-8")
                fc.write_text("charlie", encoding="utf-8")
                big = proj / "big.bin"
                big.write_bytes(b"X" * (513 * 1024))
                sym = proj / "escape.txt"
                sym.symlink_to(outside)

                db = StudioDB(data / "studio.sqlite3")
                with patch.object(wf_mod, "CHECKPOINTS_DIR", data / "checkpoints"):
                    cm = CheckpointManager(db)
                    cp = await cm.create(project_id="p_int", project_root=proj, label="integrity", save_studio=False)
                    meta = cp["meta"]
                    self.assertTrue(meta["truncated"])
                    self.assertEqual(len(meta["manifest"]), 3)
                    reasons = {s["path"]: s["reason"] for s in meta["skippedFiles"]}
                    self.assertEqual(reasons.get("big.bin"), "too_large")
                    self.assertEqual(reasons.get("escape.txt"), "symlink")

                    # Mutate project files
                    fa.write_text("NEW_A", encoding="utf-8")
                    fb.write_text("NEW_B", encoding="utf-8")
                    fc.write_text("NEW_C", encoding="utf-8")

                    bfiles = Path(cp["backup_dir"]) / "files"
                    # Case 1: 0-byte truncation of backup a.lua -> must fail honestly and NOT overwrite fa
                    orig_a_bytes = (bfiles / "a.lua").read_bytes()
                    (bfiles / "a.lua").write_bytes(b"")
                    res_corrupt = await cm.restore(cp["id"], proj, restore_place=False)
                    self.assertFalse(res_corrupt["ok"])
                    self.assertEqual(res_corrupt["error"], "backup_corrupted")
                    self.assertEqual(len(res_corrupt["corruptedFiles"]), 1)
                    self.assertEqual(fa.read_text(encoding="utf-8"), "NEW_A")
                    (bfiles / "a.lua").write_bytes(orig_a_bytes)

                    # Case 2: Partial 1/3 survival (delete b.lua and c.lua) -> must fail honestly
                    orig_b_bytes = (bfiles / "b.lua").read_bytes()
                    orig_c_bytes = (bfiles / "c.lua").read_bytes()
                    (bfiles / "b.lua").unlink()
                    (bfiles / "c.lua").unlink()
                    res_partial = await cm.restore(cp["id"], proj, restore_place=False)
                    self.assertFalse(res_partial["ok"])
                    self.assertEqual(res_partial["error"], "backup_files_missing")
                    self.assertEqual(sorted(res_partial["missingFiles"]), ["b.lua", "c.lua"])
                    self.assertEqual(res_partial["integrityStatus"], "partial")
                    self.assertEqual(fa.read_text(encoding="utf-8"), "NEW_A")
                    (bfiles / "b.lua").write_bytes(orig_b_bytes)
                    (bfiles / "c.lua").write_bytes(orig_c_bytes)

                    # Case 3: Symlink injected into backup dir -> must fail honestly
                    (bfiles / "a.lua").unlink()
                    (bfiles / "a.lua").symlink_to(outside)
                    res_sym = await cm.restore(cp["id"], proj, restore_place=False)
                    self.assertFalse(res_sym["ok"])
                    self.assertEqual(res_sym["error"], "backup_corrupted")
                    self.assertEqual(res_sym["corruptedFiles"][0]["reason"], "symlink")

        asyncio.run(_run())

    def test_10_workbench_atomic_concurrent_writes_and_corrupt_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            aw = AssetWorkbenchManager(d)
            errors: List[Exception] = []

            def _worker(idx: int) -> None:
                try:
                    aw.create_asset_draft(name=f"Prop_{idx}", category="props", dimensions=[1.0, 1.0, 1.0])
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(24)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            disk_data = json.loads(aw.path.read_text(encoding="utf-8"))
            self.assertEqual(len(disk_data["drafts"]), 24)

            # Corrupt JSON on disk must be backed up as .corrupt.<ts> instead of silently wiped
            aw.path.write_text("{corrupt json", encoding="utf-8")
            with self.assertLogs("backend.gas.engines.asset_vfx_workbench", level="WARNING"):
                aw2 = AssetWorkbenchManager(d)
            self.assertEqual(aw2.list_drafts(), [])
            corrupt_backups = list(d.glob("asset_workbench.json.corrupt.*"))
            self.assertEqual(len(corrupt_backups), 1)
            self.assertEqual(corrupt_backups[0].read_text(encoding="utf-8"), "{corrupt json")

            # VfxWorkbenchManager concurrent atomic writes + corrupt backup
            vw = VfxWorkbenchManager(d)
            v_errors: List[Exception] = []

            def _vworker(idx: int) -> None:
                try:
                    vw.create_vfx_preset(name=f"FX_{idx}", layers=[{"layerId": "l1", "type": "particle", "params": {"rate": 5.0}}])
                except Exception as exc:
                    v_errors.append(exc)

            vthreads = [threading.Thread(target=_vworker, args=(i,)) for i in range(16)]
            for t in vthreads:
                t.start()
            for t in vthreads:
                t.join()
            self.assertEqual(v_errors, [])
            vdisk = json.loads(vw.path.read_text(encoding="utf-8"))
            self.assertEqual(len(vdisk["presets"]), 17)  # 16 + default wind_lantern_flame

            vw.path.write_text("not-json!!!", encoding="utf-8")
            with self.assertLogs("backend.gas.engines.asset_vfx_workbench", level="WARNING"):
                _ = VfxWorkbenchManager(d)
            self.assertEqual(len(list(d.glob("vfx_workbench.json.corrupt.*"))), 1)

    def test_11_modeling_8field_parent_rename_third_value_drift_and_precheck_fail_closed(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                mgr = AssetWorkbenchManager(Path(td))
                bridge = _MockStageBridge(studio_id="studio_A")
                bridge.parts[0]["material"] = "Wood"
                bridge.parts[0]["parent"] = "Tree1"

                snap1 = bridge.current_snapshot()
                bl1 = mgr.record_studio_baseline(snap1, studio_id="studio_A")

                # Third-value overwrite without baseline_version_id must be blocked!
                bridge.parts[0]["color"] = "#1188ee"
                snap2 = bridge.current_snapshot()
                bl2 = mgr.record_studio_baseline(snap2, studio_id="studio_A")
                third_parts = json.loads(json.dumps(snap1["parts"]))
                third_parts[0]["color"] = "#9900ff"
                r_third = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=third_parts,
                )
                self.assertFalse(r_third["ok"])
                self.assertEqual(r_third["error"], "baseline_version_mismatch")

                # material and parent fields are tracked in _part_changed_fields
                p_changed = mgr._part_changed_fields(
                    {"color": "#ffffff", "size": [1, 1, 1], "pos": [0, 0, 0], "rot": [0, 0, 0], "transparency": 0, "shape": "block", "material": "Wood", "parent": "A"},
                    {"color": "#ffffff", "size": [1, 1, 1], "pos": [0, 0, 0], "rot": [0, 0, 0], "transparency": 0, "shape": "block", "material": "Metal", "parent": "B"},
                )
                self.assertIn("material", p_changed)
                self.assertIn("parent", p_changed)

                # Rename part in baseline -> structuralDrift blocks draft without latest baseline_version_id
                renamed_snap = json.loads(json.dumps(snap2))
                renamed_snap["parts"][0]["name"] = "RenamedTrunk"
                mgr.record_studio_baseline(renamed_snap, studio_id="studio_A")
                r_rename = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=snap2["parts"],
                    allow_delete_unlisted=True,
                )
                self.assertFalse(r_rename["ok"])
                self.assertEqual(r_rename["error"], "baseline_version_mismatch")
                self.assertIn("structuralDrift", r_rename)

                # Precheck exception must fail-closed instead of silently passing
                mgr2 = AssetWorkbenchManager(Path(td) / "precheck")
                bridge2 = _MockStageBridge(studio_id="studio_A")

                async def _boom(code: str, studio_id: str = "", timeout: float = 12.0) -> Dict[str, Any]:
                    if "editableCapability" in code:
                        raise RuntimeError("studio_network_blip")
                    return {"ok": True}

                bridge2.execute_luau = _boom  # type: ignore[method-assign]
                r_pre = await mgr2.apply_stage_parts_in_place(
                    bridge2,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=bridge2.parts,
                )
                self.assertFalse(r_pre["ok"])
                self.assertIn("预检失败", r_pre["error"])
                self.assertNotEqual(bl1, bl2)

        asyncio.run(_run())

    def test_12_modeling_rot_missing_readback_rollback_persistence_and_validation(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                mgr = AssetWorkbenchManager(Path(td))
                bridge = _MockStageBridge(studio_id="studio_A")
                snap = bridge.current_snapshot()
                bl = mgr.record_studio_baseline(snap, studio_id="studio_A")

                # NaN / Inf / bad hex color rejected before touching Studio
                nan_parts = json.loads(json.dumps(snap["parts"]))
                nan_parts[0]["size"] = [float("nan"), 1.0, 1.0]
                self.assertFalse((await mgr.apply_stage_parts_in_place(bridge, target_object_id="gc_tree_1", parts=nan_parts, baseline_version_id=bl))["ok"])
                bad_hex_parts = json.loads(json.dumps(snap["parts"]))
                bad_hex_parts[0]["color"] = "#zzzzzz"
                self.assertFalse((await mgr.apply_stage_parts_in_place(bridge, target_object_id="gc_tree_1", parts=bad_hex_parts, baseline_version_id=bl))["ok"])
                self.assertFalse((await mgr.apply_stage_parts_in_place(bridge, target_object_id="gc_tree_1", parts=snap["parts"], tint_hex="#gggggg", baseline_version_id=bl))["ok"])

                # _snapshot_parts_match checks objectId, pivot, and sockets
                base_s = {"objectId": "o1", "path": "Workspace.A", "pivot": [0, 0, 0], "sockets": [{"name": "s1", "offset": [0, 1, 0]}], "parts": snap["parts"]}
                self.assertTrue(mgr._snapshot_parts_match(base_s, json.loads(json.dumps(base_s))))
                self.assertFalse(mgr._snapshot_parts_match(base_s, {**base_s, "objectId": "OTHER"}))
                self.assertFalse(mgr._snapshot_parts_match(base_s, {**base_s, "pivot": [9, 9, 9]}))
                self.assertFalse(mgr._snapshot_parts_match(base_s, {**base_s, "sockets": []}))

                # rot mismatch + rollback mismatch -> persisted recovery record in replacements!
                orig_exec = bridge.execute_luau

                async def _rot_mismatch_exec(code: str, studio_id: str = "", timeout: float = 12.0) -> Dict[str, Any]:
                    out = await orig_exec(code, studio_id=studio_id, timeout=timeout)
                    if "HttpService:JSONDecode(" in code and '"restore": true' not in code and '"restore":true' not in code:
                        out["after"]["parts"][0]["rot"] = [1.57, 0.0, 0.0]
                    elif '"restore": true' in code or '"restore":true' in code:
                        out["after"]["objectId"] = "WRONG_OID"
                    return out

                bridge.execute_luau = _rot_mismatch_exec  # type: ignore[method-assign]
                edit = json.loads(json.dumps(snap["parts"]))
                edit[0]["rot"] = [0.0, 0.5, 0.0]
                res = await mgr.apply_stage_parts_in_place(
                    bridge,
                    target_object_id="gc_tree_1",
                    target_path="Workspace.Tree1",
                    parts=edit,
                    baseline_version_id=bl,
                    expected_studio_id="studio_A",
                )
                self.assertFalse(res["ok"])
                self.assertIn("旋转", res["error"])
                self.assertFalse(res["rolledBack"])
                self.assertEqual(res["rollbackStatus"], "rollback_mismatch")
                self.assertGreaterEqual(len(mgr._state.get("replacements") or []), 1)
                rec = mgr._state["replacements"][-1]
                self.assertEqual(rec["status"], "rollback_mismatch")
                self.assertEqual(rec["previous"]["objectId"], "gc_tree_1")

                # Missing pos / transparency / shape must be caught as readback mismatch
                for drop_key in ("pos", "transparency", "shape"):
                    async def _drop_exec(code: str, studio_id: str = "", timeout: float = 12.0, _k: str = drop_key) -> Dict[str, Any]:
                        out = await orig_exec(code, studio_id=studio_id, timeout=timeout)
                        if "HttpService:JSONDecode(" in code and '"restore": true' not in code and '"restore":true' not in code:
                            out["after"]["parts"][0].pop(_k, None)
                        return out

                    bridge.execute_luau = _drop_exec  # type: ignore[method-assign]
                    r_drop = await mgr.apply_stage_parts_in_place(
                        bridge,
                        target_object_id="gc_tree_1",
                        target_path="Workspace.Tree1",
                        parts=snap["parts"],
                        baseline_version_id=bl,
                        expected_studio_id="studio_A",
                    )
                    self.assertFalse(r_drop["ok"], f"missing {drop_key} should fail readback")

        asyncio.run(_run())

    def test_13_pbr_material_live_sync_protocol_and_async_execute_luau(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                aw = AssetWorkbenchManager(Path(td))
                draft = aw.create_asset_draft(name="Lantern", category="props", dimensions=[1.0, 2.0, 1.0])
                did = draft["draftId"]

                luau = build_apply_material_luau("oid_1", {"robloxMaterial": "Metal", "baseColor": "#a8b2bd", "roughness": 0.3, "metallic": 0.9})
                self.assertIn("@@GAS_JSON@@", luau)
                self.assertIn("@@END_GAS_JSON@@", luau)
                self.assertNotIn("GC_BRIDGE_JSON:", luau)

                # Async live sync uses bridge.execute_luau and reports ok/failure honestly
                ok_bridge = AsyncMock()
                ok_bridge.list_studios.return_value = [{"id": "s1", "mode": "Edit"}]
                ok_bridge.execute_luau.return_value = '@@GAS_JSON@@{"ok":true,"updatedParts":2}@@END_GAS_JSON@@'
                res_ok = await aw.update_material_profile_async(did, studio=ok_bridge, object_id="oid_1", base_color="#112233", roughness=0.4)
                self.assertTrue(res_ok["ok"])
                self.assertTrue(res_ok["liveApplied"])
                self.assertEqual(res_ok["updatedParts"], 2)

                fail_bridge = AsyncMock()
                fail_bridge.list_studios.return_value = [{"id": "s1", "mode": "Edit"}]
                fail_bridge.execute_luau.return_value = '@@GAS_JSON@@{"ok":false,"error":"target_not_found"}@@END_GAS_JSON@@'
                res_fail = await aw.update_material_profile_async(did, studio=fail_bridge, object_id="oid_missing", base_color="#445566")
                self.assertTrue(res_fail["ok"])
                self.assertFalse(res_fail["liveApplied"])
                self.assertEqual(res_fail["liveSyncError"], "target_not_found")

                # Reject NaN roughness & bad hex color
                self.assertFalse(aw.update_material_profile(did, roughness=float("nan"))["ok"])
                self.assertFalse(aw.update_material_profile(did, base_color="#zzzzzz")["ok"])

        asyncio.run(_run())

    def test_14_vfx_nan_rejection_and_readback_mismatch_cleanup_rollback(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                vw = VfxWorkbenchManager(Path(td))

                # NaN intensity rejected in create, update, attach, and audit_vfx_budget
                with self.assertRaises(ValueError):
                    vw.create_vfx_preset(name="BadFX", layers=[{"layerId": "l1", "type": "particle", "params": {"intensity": float("nan")}}])
                self.assertFalse(vw.update_vfx_layer("wind_lantern_flame", "layer_sparks", {"params": {"intensity": float("nan")}})["ok"])

                bad_layers = json.loads(json.dumps(vw.get_preset("wind_lantern_flame")["layers"]))
                bad_layers[1]["params"]["intensity"] = float("nan")
                bridge = AsyncMock()
                bridge.list_studios.return_value = [{"id": "s1", "mode": "Edit"}]
                r_nan = await vw.attach_vfx_to_socket(bridge, vfx_id="wind_lantern_flame", target_object_id="lamp_1", layers=bad_layers)
                self.assertFalse(r_nan["ok"])
                self.assertIn("non_finite", r_nan["error"])
                self.assertEqual(bridge.execute_luau.await_count, 0)

                # Corrupt budget check directly in memory -> audit must return ok=False instead of clamping NaN to 0
                vw._state["presets"]["wind_lantern_flame"]["layers"][1]["params"]["rate"] = math.nan
                audit = vw.audit_vfx_budget("wind_lantern_flame")
                self.assertFalse(audit["ok"])
                self.assertIn("non_finite", audit["error"])
                vw._state["presets"]["wind_lantern_flame"]["layers"][1]["params"]["rate"] = 12.0

                # Readback mismatch (opacity_mismatch / wrong_socket / missing_intensity) triggers cleanup Luau call
                req_layers = json.loads(json.dumps(vw.get_preset("wind_lantern_flame")["layers"]))
                req_layers[2]["params"]["intensity"] = 2.0
                calls: List[str] = []

                async def _mismatch_exec(code: str, studio_id: str = "", timeout: float = 12.0) -> Dict[str, Any]:
                    calls.append(code)
                    if "removed = removed + 1" in code:
                        return {"ok": True, "removed": 2}
                    return {
                        "ok": True,
                        "targetObjectId": "lamp_1",
                        "socketName": "lantern_flame",
                        "vfxId": "wind_lantern_flame",
                        "mountedLayers": [
                            {"layerId": "layer_light", "brightness": 2.2, "range": 16.0, "color": "#ffb347"},
                            {"layerId": "layer_sparks", "rate": 12.0},
                            {"layerId": "layer_smoke", "rate": 8.0, "opacity": 0.99},  # mismatch + missing intensity
                        ],
                    }

                bridge2 = AsyncMock()
                bridge2.list_studios.return_value = [{"id": "s1", "mode": "Edit"}]
                bridge2.execute_luau.side_effect = _mismatch_exec
                r_mm = await vw.attach_vfx_to_socket(bridge2, vfx_id="wind_lantern_flame", target_object_id="lamp_1", layers=req_layers)
                self.assertFalse(r_mm["ok"])
                self.assertEqual(r_mm["error"], "mount_readback_mismatch")
                self.assertTrue(r_mm["rolledBack"])
                self.assertEqual(r_mm["rollbackStatus"], "removed")
                self.assertEqual(len(calls), 2)
                self.assertIn("removed = removed + 1", calls[1])

        asyncio.run(_run())

    def test_15_map_3step_mixed_undo_project_isolation_legacy_backfill_and_injection(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                eng = MapEditorEngine(Path(td))
                bridge = _MockMapBridge()

                # Seed a legacy batch WITHOUT opSeq (old Unix timestamp)
                eng._state["batches"].append({
                    "batchId": "legacy_b0",
                    "studioId": bridge.studio_id,
                    "kind": "place_asset",
                    "label": "legacy",
                    "status": "committed",
                    "objectIds": [],
                    "committedObjects": {},
                    "meta": {"projectId": "proj_A"},
                    "createdAt": 1760000000,
                })
                eng._save()

                # Execute 3 consecutive mixed ops: terrain1 -> batch1 -> terrain2
                t1 = await eng.sculpt_terrain(bridge, op="raise", center=[0, 0, 0], radius=8, height=4, project_id="proj_A")
                b1 = await eng.place_asset(bridge, asset_id="camp_tent", pos=[10, 0, 10])
                t2 = await eng.sculpt_terrain(bridge, op="raise", center=[32, 0, 32], radius=8, height=4, project_id="proj_A")
                self.assertTrue(t1["ok"] and b1["ok"] and t2["ok"])
                self.assertLess(1, t1["terrainOp"]["opSeq"])
                self.assertLess(t1["terrainOp"]["opSeq"], b1["batch"]["opSeq"])
                self.assertLess(b1["batch"]["opSeq"], t2["terrainOp"]["opSeq"])

                # Cross-project terrain undo must be rejected
                r_cross = await eng.undo_terrain_op(bridge, t2["terrainOp"]["opId"], project_id="proj_B")
                self.assertFalse(r_cross["ok"])
                self.assertEqual(r_cross["error"], "project_mismatch")

                # Real 3-step consecutive mixed undo: t2 -> b1 -> t1
                u1 = await eng.undo_terrain_op(bridge, t2["terrainOp"]["opId"], project_id="proj_A")
                self.assertTrue(u1["ok"], u1)
                orig_exec = bridge.execute_luau

                async def _undo_exec(code: str, studio_id: str = "", timeout: float = 12.0) -> Dict[str, Any]:
                    if "objects=found" in code:
                        return {"ok": True, "objects": dict(bridge.live_objects)}
                    if "removed" in code and "Destroy()" in code:
                        removed = list(bridge.live_objects.keys())
                        bridge.live_objects.clear()
                        return {"ok": True, "removed": removed}
                    return await orig_exec(code, studio_id=studio_id, timeout=timeout)

                bridge.execute_luau = _undo_exec  # type: ignore[method-assign]
                u2 = await eng.undo_last_batch(bridge, b1["batchId"])
                self.assertTrue(u2["ok"], u2)
                u3 = await eng.undo_terrain_op(bridge, t1["terrainOp"]["opId"], project_id="proj_A")
                self.assertTrue(u3["ok"], u3)

                # Luau injection defenses (all 3 sites)
                with self.assertRaises(ValueError):
                    build_terrain_sculpt_luau({"op": 'raise"}); os.execute("id") --', "center": [0, 0, 0]})
                with self.assertRaises(ValueError):
                    build_terrain_sculpt_luau({"op": "paint_biome", "previousMaterial": 'Grass); os.execute("id") --'}, revert=True)
                atmo = build_apply_atmosphere_luau({"id": 'x"}) .. tostring(os.execute("id")) --'})
                self.assertNotIn('preset = "x"})', atmo)
                self.assertIn('preset = "x\\"})', atmo)

                # Resolution strict type check rejects float 4.5, string "4", and bool True
                for bad_res in (4.5, "4", True):
                    ok, reason = _validate_terrain_voxel_snapshot(
                        {"ok": True, "resolution": bad_res, "min": [0, 0, 0], "max": [4, 4, 4], "size": [1, 1, 1], "palette": ["Grass"], "runs": [[1, 1000, 1]]},
                        [0, 0, 0],
                        [4, 4, 4],
                        1,
                    )
                    self.assertFalse(ok, f"resolution={bad_res!r} should be rejected")
                    self.assertIn("invalid_resolution", reason)

                # _execute_batch handles Lua empty table [] as {} cleanly
                bridge_empty = _MockMapBridge()

                async def _empty_rb(code: str, studio_id: str = "", timeout: float = 12.0) -> Dict[str, Any]:
                    if "objects=found" in code:
                        return {"ok": True, "objects": []}
                    return {"ok": True}

                bridge_empty.execute_luau = _empty_rb  # type: ignore[method-assign]
                r_emp = await eng.place_asset(bridge_empty, asset_id="camp_tent", pos=[5, 0, 5])
                self.assertFalse(r_emp["ok"])
                self.assertIn("missingObjectIds", r_emp)

        asyncio.run(_run())

    def test_16_studio_bridge_is_error_and_decode_text_result_hardening(self) -> None:
        async def _run() -> None:
            class _FakeRes:
                def __init__(self, text: str, is_error: bool = False) -> None:
                    self.content = [TextContent(type="text", text=text)]
                    self.isError = is_error

            br = StudioBridge(command_finder=lambda: ("fake", []))
            br._cached_studios = (9e18, [{"id": "s1", "mode": "Edit"}])

            async def _fake_call_raw(_tool: str, _args: Dict[str, Any], timeout: float = 45.0) -> _FakeRes:
                return _FakeRes('{"ok": true, "replaced": []}', is_error=True)

            br.call_raw = _fake_call_raw  # type: ignore[method-assign]
            out = await br.execute_luau("x=1", studio_id="s1")
            self.assertIsInstance(out, dict)
            self.assertFalse(out["ok"])
            self.assertTrue(out["isError"])
            self.assertIn("[Luau Error]", out["error"])

            # Double @@GAS_JSON@@ marker must decode cleanly (non-greedy)
            double_res = _FakeRes('log @@GAS_JSON@@{"ok":false,"n":1}@@END_GAS_JSON@@ mid @@GAS_JSON@@{"ok":true,"n":2}@@END_GAS_JSON@@ tail')
            self.assertEqual(decode_text_result(double_res), {"ok": True, "n": 2})

            # Outer ok:false must NOT be swallowed by inner output {"ok":true}
            outer_err = _FakeRes('{"ok":false,"error":"outer_fail","output":"{\\"ok\\":true,\\"inner\\":1}"}')
            decoded_outer = decode_text_result(outer_err)
            self.assertFalse(decoded_outer["ok"])
            self.assertEqual(decoded_outer["error"], "outer_fail")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
