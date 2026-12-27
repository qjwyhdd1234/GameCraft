"""Batch 3.1 modeling preflight, version/manual-edit protection, and capability isolation tests."""
from __future__ import annotations

import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gas.agent.runtime import editors
from gas.engines.asset_vfx_workbench import (
    STUDIO_PLACEMENT_MAX_PARTS,
    AssetWorkbenchManager,
    compute_studio_placement_preflight,
)


def _part(name: str, *, shape: str = "block", x: float = 0.0, y: float = 1.0, z: float = 0.0, color: str = "#4488CC") -> dict:
    return {
        "name": name,
        "shape": shape,
        "pos": [x, y, z],
        "size": [1.0, 2.0, 1.0],
        "color": color,
    }


def _make_ctx(data_dir: Path, *, project_id: str = "proj_a", session_id: str = "sess_a", control=None, model_frames: bool = False) -> dict:
    return {
        "dataDir": data_dir,
        "projectId": project_id,
        "sessionId": session_id,
        "studioId": "",
        "studioFile": "",
        "runId": "run_b31",
        "turnId": "turn_b31",
        "callId": "call_b31",
        "taskId": "task_b31",
        "operationId": "op_b31",
        "modelFrames": model_frames,
        "control": control,
        "context_ok": lambda: True,
    }


class _FakeControl:
    def __init__(self, project_id: str, session_id: str, parts: list[dict], *, fail_bind: bool = False, revision: str = "rev_1") -> None:
        self.project_id = project_id
        self.session_id = session_id
        self.parts = copy.deepcopy(parts)
        self.title = "CanvasModel"
        self.revision = revision
        self.draft_id = None
        self.version_id = None
        self.fail_bind = fail_bind
        self.ui_state = {"connected": True}

    async def dispatch_command(self, action: str, payload: dict, **kwargs) -> dict:
        if action == "agent.stage_snapshot":
            return {
                "ok": True,
                "result": {
                    "ok": True,
                    "editor": "workbench",
                    "project": self.project_id,
                    "session": self.session_id,
                    "title": self.title,
                    "revision": self.revision,
                    "parts": copy.deepcopy(self.parts),
                    "dirty": False,
                    "draftId": self.draft_id,
                    "versionId": self.version_id,
                },
            }
        if action == "agent.bind_draft":
            if self.fail_bind:
                return {"ok": False, "result": {"ok": False, "error": "preview socket disconnected"}}
            self.draft_id = payload["draftId"]
            self.version_id = payload["versionId"]
            self.revision = "rev_bound"
            return {"ok": True, "result": {"ok": True, "revision": self.revision}}
        raise AssertionError(f"unexpected action: {action}")


class TestBatch31ModelingPreflight(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gas-b31-model-")
        self.data_dir = Path(self._tmp.name).resolve()
        self._env = patch.dict(
            os.environ,
            {
                "GAMECRAFT_DATA_DIR": str(self.data_dir),
                "GAME_AGENT_STUDIO_DATA_DIR": str(self.data_dir),
                "DREAMCRAFT_DATA_DIR": str(self.data_dir),
            },
        )
        self._env.start()
        self._cfg_patch = patch("gas.config.APP_DATA_DIR", self.data_dir)
        self._cfg_patch.start()
        self.aw = AssetWorkbenchManager(self.data_dir)

    def tearDown(self) -> None:
        self._cfg_patch.stop()
        self._env.stop()
        self._tmp.cleanup()

    def test_preflight_helper_matrix(self) -> None:
        self.assertEqual(STUDIO_PLACEMENT_MAX_PARTS, 96)
        ok_shapes = ["block", "box", "cube", "ball", "sphere", "cylinder", "wedge", "cornerwedge"]
        pf_ok = compute_studio_placement_preflight([_part(f"S{i}", shape=s, x=i * 1.5) for i, s in enumerate(ok_shapes)])
        self.assertEqual(
            pf_ok,
            {
                "compatible": True,
                "maxParts": 96,
                "partCount": len(ok_shapes),
                "exceedsPartLimit": False,
                "unsupportedShapes": [],
                "warnings": [],
                "reason": "",
            },
        )

        # 96 parts is compatible with advisory writeback warning (>64).
        pf_96 = compute_studio_placement_preflight([_part(f"P{i}", x=i * 1.2) for i in range(96)])
        self.assertTrue(pf_96["compatible"])
        self.assertFalse(pf_96["exceedsPartLimit"])
        self.assertEqual(pf_96["partCount"], 96)
        self.assertIn("workbench_writeback_limit:96>64", pf_96["warnings"])

        # 97 parts exceeds Studio limit without mutating input.
        parts_97 = [_part(f"P{i}", x=i * 1.2) for i in range(97)]
        snap_97 = copy.deepcopy(parts_97)
        pf_97 = compute_studio_placement_preflight(parts_97)
        self.assertEqual(parts_97, snap_97)
        self.assertFalse(pf_97["compatible"])
        self.assertTrue(pf_97["exceedsPartLimit"])
        self.assertEqual(pf_97["partCount"], 97)
        self.assertIn("96", pf_97["reason"])

        # Cone & unknown shapes are reported and preserved.
        cone_parts = [_part("Base", shape="block"), _part("Spire", shape="cone", y=3.0), _part("Odd", shape="torus", x=2.0)]
        snap_cone = copy.deepcopy(cone_parts)
        pf_cone = compute_studio_placement_preflight(cone_parts)
        self.assertEqual(cone_parts, snap_cone)
        self.assertFalse(pf_cone["compatible"])
        self.assertEqual(pf_cone["unsupportedShapes"], ["cone", "torus"])
        self.assertIn("Spire(cone)", pf_cone["reason"])
        self.assertIn("Odd(torus)", pf_cone["reason"])

        # Empty & duplicate names.
        pf_empty = compute_studio_placement_preflight([])
        self.assertFalse(pf_empty["compatible"])
        self.assertIn("no_parts", pf_empty["warnings"])

        pf_dup = compute_studio_placement_preflight([_part("Same"), _part("Same", x=2.0)])
        self.assertTrue(pf_dup["compatible"])
        self.assertTrue(any(w.startswith("duplicate_part_names:") for w in pf_dup["warnings"]))

    async def test_model_tools_expose_preflight_and_preserve_cone_and_over_96(self) -> None:
        # 1) Create draft with 97 parts: saved completely, never truncated, preflight warns.
        ctx_97 = _make_ctx(self.data_dir)
        parts_97 = [_part(f"Seg{i}", x=i * 1.2) for i in range(97)]
        res_97 = await editors.invoke(None, "model.create", {"title": "LongBridge", "parts": parts_97}, ctx_97)
        self.assertTrue(res_97["ok"], res_97)
        self.assertTrue(res_97["localSaved"])
        self.assertFalse(res_97["previewRendered"])
        self.assertFalse(res_97["studioApplied"])
        self.assertFalse(res_97["placedInStudio"])
        pf_97 = res_97["studioPlacementPreflight"]
        self.assertFalse(pf_97["compatible"])
        self.assertTrue(pf_97["exceedsPartLimit"])
        self.assertEqual(pf_97["partCount"], 97)
        self.assertIn("97", res_97["summary"])
        self.assertEqual(res_97["data"]["partCount"], 97)
        self.assertEqual(res_97["data"]["studioPlacementPreflight"], pf_97)
        self.assertEqual(res_97["data"]["draftRevision"], 1)

        did_97 = res_97["draftId"]
        vid_97 = res_97["draftVersionId"]
        stored_97 = editors.workbench_service(AssetWorkbenchManager, self.data_dir).get_draft(did_97)
        self.assertEqual(len(stored_97["parts"]), 97)
        self.assertEqual(stored_97["studioPlacementPreflight"], pf_97)

        # 2) Create draft with cone: preserved verbatim, preflight reports unsupportedShapes=["cone"].
        ctx_cone = _make_ctx(self.data_dir)
        cone_parts = [_part("Pillar", shape="cylinder"), _part("Cap", shape="cone", y=2.5)]
        res_cone = await editors.invoke(None, "model.create", {"title": "Spire", "parts": cone_parts}, ctx_cone)
        self.assertTrue(res_cone["ok"], res_cone)
        self.assertEqual(res_cone["studioPlacementPreflight"]["unsupportedShapes"], ["cone"])
        self.assertFalse(res_cone["studioPlacementPreflight"]["compatible"])
        self.assertIn("Cap(cone)", res_cone["summary"])
        self.assertTrue(res_cone["localSaved"])
        self.assertFalse(res_cone["previewRendered"])
        self.assertFalse(res_cone["studioApplied"])

        did_cone = res_cone["draftId"]
        vid_cone = res_cone["draftVersionId"]
        list_res = await editors.invoke(None, "model.list", {"limit": 10}, ctx_cone)
        self.assertTrue(list_res["ok"])
        by_id = {d["draftId"]: d for d in list_res["data"]["drafts"]}
        self.assertEqual(by_id[did_97]["studioPlacementPreflight"]["exceedsPartLimit"], True)
        self.assertEqual(by_id[did_cone]["studioPlacementPreflight"]["unsupportedShapes"], ["cone"])
        self.assertFalse(by_id[did_cone]["studioApplied"])

        insp_res = await editors.invoke(None, "model.inspect", {"draftId": did_cone, "versionId": vid_cone}, ctx_cone)
        self.assertTrue(insp_res["ok"])
        self.assertEqual(insp_res["data"]["parts"][1]["shape"], "cone")
        self.assertEqual(insp_res["data"]["studioPlacementPreflight"]["unsupportedShapes"], ["cone"])
        self.assertTrue(insp_res["data"]["localSaved"])
        self.assertFalse(insp_res["data"]["studioApplied"])

        # Reopen fresh context verifies preflight & delivery flags.
        reopen_ctx = _make_ctx(self.data_dir)
        reopen_res = await editors.invoke(None, "model.reopen", {"draftId": did_97, "versionId": vid_97}, reopen_ctx)
        self.assertTrue(reopen_res["ok"])
        self.assertEqual(reopen_res["data"]["studioPlacementPreflight"]["partCount"], 97)
        self.assertFalse(reopen_res["data"]["studioApplied"])

        # Canvas snapshot view (model.inspect without draftId) also carries preflight.
        ctrl = _FakeControl("proj_a", "sess_a", cone_parts)
        canvas_ctx = _make_ctx(self.data_dir, control=ctrl)
        canvas_insp = await editors.invoke(None, "model.inspect", {}, canvas_ctx)
        self.assertTrue(canvas_insp["ok"])
        self.assertEqual(canvas_insp["data"]["studioPlacementPreflight"]["unsupportedShapes"], ["cone"])

        # Partial bind failure keeps localSaved=True, previewRendered=False, studioApplied=False.
        fail_ctrl = _FakeControl("proj_a", "sess_a", cone_parts, fail_bind=True)
        fail_ctrl.title = "SpireFailBind"
        fail_ctx = _make_ctx(self.data_dir, control=fail_ctrl, model_frames=True)

        async def _emit(ev: dict):
            rev = "rev_1" if ev["step"] == 0 else "rev_2"
            fail_ctrl.revision = rev
            return {
                "ok": True,
                "contractVersion": ev.get("contractVersion", "2"),
                "frameId": ev["frameId"],
                "requestId": ev["requestId"],
                "runId": ev["runId"],
                "turnId": ev["turnId"],
                "callId": ev["callId"],
                "projectId": ev["projectId"],
                "sessionId": ev["sessionId"],
                "step": ev["step"],
                "seq": ev["seq"],
                "draftId": ev["draftId"],
                "editor": ev.get("editor", "workbench"),
                "draftVersion": ev.get("draftVersion", ""),
                "contentDigest": ev["contentDigest"],
                "renderRevision": rev,
                "revision": rev,
            }

        fail_ctx["emit"] = _emit
        fail_res = await editors.invoke(None, "model.create", {"title": "SpireFailBind", "parts": cone_parts}, fail_ctx)
        self.assertEqual(fail_res["status"], "partial")
        self.assertIn("preview socket disconnected", fail_res["summary"])
        self.assertTrue(fail_res["localSaved"])
        self.assertFalse(fail_res["previewRendered"])
        self.assertFalse(fail_res["studioApplied"])
        self.assertEqual(fail_res["studioPlacementPreflight"]["unsupportedShapes"], ["cone"])

    async def test_versioning_manual_overlay_protection_and_historical_inspect(self) -> None:
        svc = editors.workbench_service(AssetWorkbenchManager, self.data_dir)
        ctx = _make_ctx(self.data_dir)

        created = await editors.invoke(
            None,
            "model.create",
            {"title": "Tower", "parts": [_part("Body", shape="block", color="#888888")]},
            ctx,
        )
        self.assertTrue(created["ok"])
        did = created["draftId"]
        v0 = created["draftVersionId"]
        self.assertEqual(created["data"]["draftRevision"], 1)

        # User applies manual overlay (recolor Body + add a cone spire).
        ov1 = svc.set_manual_overlay(
            did,
            {
                "overrides": {"Body": {"color": "#112233"}},
                "added": [_part("ManualCone", shape="cone", y=3.0)],
                "removed": [],
            },
        )
        self.assertTrue(ov1["ok"])
        self.assertTrue(ov1["hasChanges"])
        self.assertEqual(ov1["revision"], 2)
        self.assertNotEqual(ov1["versionId"], v0)
        self.assertEqual(ov1["previousVersionId"], v0)
        self.assertFalse(ov1["studioPlacementPreflight"]["compatible"])
        self.assertEqual(ov1["studioPlacementPreflight"]["unsupportedShapes"], ["cone"])
        self.assertTrue(ov1["draft"]["localSaved"])
        self.assertFalse(ov1["draft"]["previewRendered"])
        self.assertFalse(ov1["draft"]["studioApplied"])

        # Pre-manual-edit baseline v0 must have been auto-snapshotted!
        vers = svc.list_versions(did)
        self.assertTrue(vers["ok"])
        self.assertTrue(vers["hasManualChanges"])
        self.assertEqual(vers["currentRevision"], 2)
        self.assertEqual(len(vers["manualEditHistory"]), 1)
        self.assertTrue(any(v["versionId"] == v0 for v in vers["versions"]))
        v0_summary = next(v for v in vers["versions"] if v["versionId"] == v0)
        self.assertTrue(v0_summary["studioPlacementPreflight"]["compatible"])

        # Stale model.patch referencing v0 MUST be rejected to protect manual edits!
        stale_patch = await editors.invoke(
            None,
            "model.patch",
            {
                "draftId": did,
                "versionId": v0,
                "baseRevision": v0,
                "edits": [{"index": 0, "name": "Body", "color": "#ff0000"}],
            },
            ctx,
        )
        self.assertFalse(stale_patch["ok"])
        self.assertIn("人工修改", stale_patch["summary"])
        self.assertIn(ov1["versionId"], stale_patch["summary"])
        self.assertIn("revision=2", stale_patch["summary"])

        # Non-existent versionId on model.reopen MUST be rejected with current version & manual note.
        stale_reopen = await editors.invoke(None, "model.reopen", {"draftId": did, "versionId": "ver_missing"}, _make_ctx(self.data_dir))
        self.assertFalse(stale_reopen["ok"])
        self.assertIn(ov1["versionId"], stale_reopen["summary"])
        self.assertIn("人工修改", stale_reopen["summary"])

        # Historical versionId (v0) on model.reopen opens as read-only preview snapshot WITHOUT rolling back active v2/manual overlay!
        hist_reopen_ctx = _make_ctx(self.data_dir)
        hist_reopen = await editors.invoke(None, "model.reopen", {"draftId": did, "versionId": v0}, hist_reopen_ctx)
        self.assertTrue(hist_reopen["ok"], hist_reopen)
        self.assertTrue(hist_reopen["data"]["isHistoricalVersion"])
        self.assertTrue(hist_reopen["data"]["readOnly"])
        self.assertEqual(hist_reopen["data"]["versionId"], v0)
        self.assertEqual(hist_reopen["data"]["currentVersionId"], ov1["versionId"])
        self.assertEqual(hist_reopen["data"]["currentRevision"], 2)
        self.assertTrue(hist_reopen["data"]["studioPlacementPreflight"]["compatible"])
        self.assertTrue(hist_reopen["data"]["localSaved"])
        self.assertFalse(hist_reopen["data"]["previewRendered"])
        self.assertFalse(hist_reopen["data"]["studioApplied"])
        self.assertEqual(hist_reopen["data"]["parts"][0]["color"], "#888888")
        # Must NOT bind ctx["modelDraft"] or mutate active draft/manual overlay.
        self.assertNotIn("modelDraft", hist_reopen_ctx)
        self.assertNotIn("_draftVersions", hist_reopen_ctx)
        still_active = svc.get_draft(did)
        self.assertEqual(still_active["versionId"], ov1["versionId"])
        self.assertEqual(still_active["revision"], 2)
        self.assertTrue(still_active["hasManualChanges"])
        self.assertEqual(still_active["parts"][0]["color"], "#112233")

        # Cross-project historical reopen MUST be rejected.
        cross_reopen = await editors.invoke(
            None, "model.reopen", {"draftId": did, "versionId": v0}, _make_ctx(self.data_dir, project_id="proj_other")
        )
        self.assertFalse(cross_reopen["ok"])
        self.assertIn("不属于当前工程", cross_reopen["summary"])

        # Reopening v0 while another model step is active in the same turn is rejected.
        busy_ctx = _make_ctx(self.data_dir)
        busy_ctx["_modelStep"] = 1
        busy_reopen = await editors.invoke(None, "model.reopen", {"draftId": did, "versionId": v0}, busy_ctx)
        self.assertFalse(busy_reopen["ok"])
        self.assertIn("其他模型", busy_reopen["summary"])

        # Read-only model.inspect on old versionId returns historical snapshot without mutating active draft!
        hist_insp = await editors.invoke(None, "model.inspect", {"draftId": did, "versionId": v0}, ctx)
        self.assertTrue(hist_insp["ok"], hist_insp)
        self.assertTrue(hist_insp["data"]["isHistoricalVersion"])
        self.assertEqual(hist_insp["data"]["versionId"], v0)
        self.assertEqual(hist_insp["data"]["currentVersionId"], ov1["versionId"])
        self.assertEqual(hist_insp["data"]["currentRevision"], 2)
        self.assertTrue(hist_insp["data"]["studioPlacementPreflight"]["compatible"])
        self.assertEqual(hist_insp["data"]["parts"][0]["color"], "#888888")

        # model.inspect on active draft (without versionId) exposes versionChanged & manualOverlaySummary.
        cur_insp = await editors.invoke(None, "model.inspect", {"draftId": did}, ctx)
        self.assertTrue(cur_insp["ok"])
        self.assertTrue(cur_insp["data"]["versionChanged"])
        self.assertEqual(cur_insp["data"]["previousKnownVersionId"], v0)
        self.assertEqual(cur_insp["data"]["draftRevision"], 2)
        self.assertTrue(cur_insp["data"]["hasManualChanges"])
        self.assertEqual(cur_insp["data"]["manualOverlaySummary"], {"addedCount": 1, "overrideCount": 1, "removedCount": 0})
        self.assertEqual(cur_insp["data"]["studioPlacementPreflight"]["unsupportedShapes"], ["cone"])

        # Second non-merge overlay uses preserved baseParts (ManualCone removed cleanly, Body recolored).
        ov2 = svc.set_manual_overlay(did, {"overrides": {"Body": {"color": "#334455"}}, "added": [], "removed": []}, merge=False)
        self.assertTrue(ov2["ok"])
        self.assertEqual(ov2["revision"], 3)
        self.assertEqual(len(ov2["parts"]), 1)
        self.assertEqual(ov2["parts"][0]["color"], "#334455")
        self.assertTrue(ov2["studioPlacementPreflight"]["compatible"])

        # restore_version refuses while unpersisted manual edits exist unless force=True.
        blocked_restore = svc.restore_version(did, v0, force=False)
        self.assertFalse(blocked_restore["ok"])
        self.assertEqual(blocked_restore["error"], "unsaved_manual_changes")

        # clear_manual_overlay reverts to baseParts and bumps revision; second clear is idempotent.
        cleared = svc.clear_manual_overlay(did)
        self.assertTrue(cleared["ok"])
        self.assertFalse(cleared["hasChanges"])
        self.assertEqual(cleared["revision"], 4)
        self.assertEqual(cleared["draft"]["parts"][0]["color"], "#888888")
        cleared_again = svc.clear_manual_overlay(did)
        self.assertEqual(cleared_again["revision"], 4)

        # save_version commits new immutable version v2, diff works, restore_version bumps revision & clears studioApplied.
        v2 = svc.save_version(
            did,
            label="v2_rebuilt",
            parts=[_part("Body", shape="block", color="#abcdef")],
            expected_version_id=cleared["versionId"],
        )
        self.assertTrue(v2["ok"])
        self.assertEqual(v2["revision"], 5)
        diff = svc.diff_versions(did, v0, v2["versionId"])
        self.assertTrue(diff["ok"])
        self.assertIn("parts", diff["changedFields"])

        restored = svc.restore_version(did, v0)
        self.assertTrue(restored["ok"])
        self.assertEqual(restored["revision"], 6)
        self.assertEqual(restored["previousVersionId"], v2["versionId"])
        self.assertFalse(restored["draft"]["studioApplied"])
        self.assertEqual(restored["draft"]["parts"][0]["color"], "#888888")

    def test_cross_project_historical_inspect_rejected(self) -> None:
        svc = editors.workbench_service(AssetWorkbenchManager, self.data_dir)
        d = svc.create_asset_draft(
            name="PrivateProp",
            dimensions=[1, 2, 1],
            parts=[_part("P0")],
            project_id="proj_other",
        )
        v0 = d["versionId"]
        svc.save_version(d["draftId"], parts=[_part("P0", color="#ff00ff")], expected_version_id=v0)

        async def _run():
            ctx = _make_ctx(self.data_dir, project_id="proj_mine")
            r = await editors.invoke(None, "model.inspect", {"draftId": d["draftId"], "versionId": v0}, ctx)
            self.assertFalse(r["ok"])
            self.assertIn("不属于当前工程", r["summary"])

        import asyncio
        asyncio.run(_run())

    def test_audit_quality_reports_studio_placement_warning(self) -> None:
        d = self.aw.create_asset_draft(
            name="ConeHat",
            dimensions=[2, 2, 2],
            parts=[_part("Hat", shape="cone")],
        )
        audit = self.aw.audit_asset_quality(d["draftId"])
        self.assertEqual(audit["studioPlacementPreflight"]["unsupportedShapes"], ["cone"])
        self.assertTrue(any(i["code"] == "studio_placement" for i in audit["issues"]))

    def test_capability_isolation_and_roundtrip_script_stripping(self) -> None:
        # Missing blender + no cloud permission -> truthfully unavailable, local drafts preserved.
        with patch("gas.engines.blender_runner.find_blender_exe", side_effect=FileNotFoundError("no blender")):
            caps = AssetWorkbenchManager.probe_modeling_capabilities(allow_cloud=False, has_studio_bridge=False)
        self.assertTrue(caps["localDraft"]["available"])
        self.assertTrue(caps["localImport"]["available"])
        self.assertFalse(caps["localImport"]["executeEmbeddedScripts"])
        self.assertFalse(caps["cloudAssets"]["available"])
        self.assertTrue(caps["cloudAssets"]["localDraftPreserved"])
        self.assertFalse(caps["externalTools"]["blender"]["available"])
        self.assertTrue(caps["externalTools"]["blender"]["localDraftPreserved"])

        caps_cloud = AssetWorkbenchManager.probe_modeling_capabilities(allow_cloud=True, has_studio_bridge=True)
        self.assertTrue(caps_cloud["cloudAssets"]["available"])

        # Roundtrip import strips embedded scripts, detects checksum mismatch, preserves cone, honors locks/manual edits.
        base = self.aw.create_asset_draft(
            name="SafeProp",
            dimensions=[2, 2, 2],
            parts=[_part("ConeTop", shape="cone")],
        )
        pkg = self.aw.export_roundtrip_package(base["draftId"])
        pkg["hooks"] = {"onImport": "os.system('echo pwned')"}
        pkg["draft"]["scripts"] = ["print('evil')"]
        pkg["draft"]["parts"][0]["luau"] = "workspace:ClearAllChildren()"

        bad_schema = dict(pkg, schemaVersion="unknown.v99")
        self.assertEqual(self.aw.import_roundtrip_package(bad_schema)["error"], "unsupported_schema_version")

        imp = self.aw.import_roundtrip_package(pkg, overwrite_draft_id="draft_safe_copy")
        self.assertTrue(imp["ok"], imp)
        self.assertFalse(imp["scriptsExecuted"])
        self.assertFalse(imp["checksumValid"])
        self.assertTrue(any("hooks" in s for s in imp["strippedScripts"]))
        self.assertTrue(any("scripts" in s for s in imp["strippedScripts"]))
        self.assertTrue(any("luau" in s for s in imp["strippedScripts"]))
        self.assertNotIn("scripts", imp["draft"])
        self.assertNotIn("luau", imp["draft"]["parts"][0])
        self.assertEqual(imp["draft"]["source"], "local_import")
        self.assertTrue(imp["draft"]["localSaved"])
        self.assertFalse(imp["draft"]["previewRendered"])
        self.assertFalse(imp["draft"]["studioApplied"])
        self.assertEqual(imp["studioPlacementPreflight"]["unsupportedShapes"], ["cone"])

        # Overwrite blocked when target draft has unpersisted manual overlay or is locked.
        self.aw.set_manual_overlay("draft_safe_copy", {"overrides": {"ConeTop": {"color": "#00ff00"}}})
        blocked_ov = self.aw.import_roundtrip_package(pkg, overwrite_draft_id="draft_safe_copy")
        self.assertFalse(blocked_ov["ok"])
        self.assertEqual(blocked_ov["error"], "unsaved_manual_changes")

        self.aw.clear_manual_overlay("draft_safe_copy")
        self.aw.set_version_lock("draft_safe_copy", True, reason="approved")
        blocked_lock = self.aw.import_roundtrip_package(pkg, overwrite_draft_id="draft_safe_copy")
        self.assertFalse(blocked_lock["ok"])
        self.assertEqual(blocked_lock["error"], "version_locked")


    async def test_promote_historical_version_isolated_and_rejects_missing(self) -> None:
        from gas.engines.creation_flow import CreationFlowManager
        from gas.engines.map_editor import MapEditorEngine

        aw = AssetWorkbenchManager(self.data_dir)
        me = MapEditorEngine(self.data_dir)
        cf = CreationFlowManager(self.data_dir)

        v1_draft = aw.create_asset_draft(
            name="Brazier",
            dimensions=[2, 2, 2],
            parts=[_part("base", color="#aa4433")],
            project_id="proj_a",
        )
        did, v1_id = v1_draft["draftId"], v1_draft["versionId"]
        ov = aw.set_manual_overlay(did, {"overrides": {"base": {"color": "#16a34a"}}})
        self.assertTrue(ov["ok"])
        v2_id = ov["versionId"]
        self.assertNotEqual(v1_id, v2_id)

        # Register current v2 first to verify historical v1 never overwrites wb_<did>.
        r_cur = await cf.promote_asset_to_map(
            draft_id=did,
            map_editor=me,
            asset_wb=aw,
            mode="register",
            draft_version_id=v2_id,
        )
        self.assertTrue(r_cur["ok"], r_cur)
        self.assertEqual(r_cur["assetId"], f"wb_{did}")

        # Missing versionId must stay rejected as stale_draft_version.
        r_bad = await cf.promote_asset_to_map(
            draft_id=did,
            map_editor=me,
            asset_wb=aw,
            mode="place",
            position=[0, 0, 0],
            draft_version_id="ver_missing",
        )
        self.assertFalse(r_bad["ok"])
        self.assertEqual(r_bad["error"], "stale_draft_version")

        # Explicit historical v1 promotes as versioned asset without mutating v2 or overwriting wb_<did>.
        r_hist = await cf.promote_asset_to_map(
            draft_id=did,
            map_editor=me,
            asset_wb=aw,
            mode="place",
            position=[3, 0, 4],
            draft_version_id=v1_id,
        )
        self.assertTrue(r_hist["ok"], r_hist)
        self.assertEqual(r_hist["draftVersionId"], v1_id)
        self.assertEqual(r_hist["assetId"], f"wb_{did}__{v1_id}")
        self.assertEqual(len(r_hist["placedObjectIds"]), 1)
        oid = r_hist["placedObjectIds"][0]
        placed = me._state["objects"][oid]
        self.assertEqual(placed["draftVersionId"], v1_id)
        self.assertEqual(placed["parts"][0]["color"], "#aa4433")

        # Current library asset wb_<did> still holds v2 geometry and active draft v2/manual overlay remain intact.
        cur_lib = me.library.get_asset(f"wb_{did}")
        self.assertEqual(cur_lib["parts"][0]["color"], "#16a34a")
        self.assertEqual(cf._state["draftToAsset"][did], f"wb_{did}")
        active = aw.get_draft(did)
        self.assertEqual(active["versionId"], v2_id)
        self.assertTrue(active["hasManualChanges"])
        self.assertEqual(active["parts"][0]["color"], "#16a34a")


if __name__ == "__main__":
    unittest.main()
