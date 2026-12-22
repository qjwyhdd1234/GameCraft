"""R2.0 regression suite for playable_template.py safety fixes (P0-1, P0-2, P1-1).

Covers:
- P0-1: deploy_playable aborts with 0 deploy writes on baseline capture timeout, error dict,
  missing fields, mid-capture studio swap, and disk persistence failure; persists baseline,
  plannedLighting, targetProjectId, targetStudioId, deployOperationId BEFORE calling Studio;
  reconciles live Studio on crash/restart (deploying / execution_unknown) without blindly
  re-deploying or overwriting the original prePlaytestBaseline.
- P0-2: never-deployed session recover makes 0 Studio calls (never_deployed); generated
  build_recover_playtest_luau requires explicit GameCraftPlayableSessionId ownership proof
  for root and scripts (never deletes unproven same-name scripts even when root is missing);
  3-way Lighting merge restores untouched FogEnd while preserving manual ClockTime/FogColor
  edits and reporting preservedConflicts; clone project / Studio mismatch yields 0 writes.
- P1-1: recover_session strictly validates bridge ok + required readback fields; returns honest
  execution_unknown / failed / waiting_reconnect / partially_recovered / conflict_preserved;
  never records recovered or already_clean on bridge error; retries re-invoke bridge.
"""
from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from gas.engines.playable_template import (
    PLAYABLE_OWNER_ATTR,
    PLAYABLE_ROOT_NAME,
    PLAYABLE_SERVER_SCRIPT_NAME,
    PLAYABLE_VIEW_SCRIPT_NAME,
    PlaytestTuningManager,
    build_rainy_night_wayfinding_luau,
    build_recover_playtest_luau,
)


def _extract_json_str(script: str, pattern: str) -> Any:
    m = re.search(pattern, script)
    if not m:
        return None
    return json.loads(json.loads(m.group(1)))


class _StrictPlayableStudioDouble:
    """In-memory Studio double honoring ownership attrs and 3-way lighting checks."""

    def __init__(self, studio_id: str = "studio-A", mode: str = "Edit") -> None:
        self.studio_id = studio_id
        self.mode = mode
        self.calls: list[str] = []
        self.list_calls = 0
        self.root_present = False
        self.root_owner = ""
        self.server_script_present = False
        self.server_script_owner = ""
        self.server_script_modified = False
        self.view_script_present = False
        self.view_script_owner = ""
        self.lighting: dict[str, Any] = {
            "clockTime": 14.0,
            "fogStart": 0.0,
            "fogEnd": 500.0,
            "fogColor": [192, 200, 210],
        }
        self.capture_override: Any = None
        self.deploy_override: Any = None
        self.recover_override: Any = None
        self.on_deploy_callback = None
        self.swap_studio_after_capture: str | None = None

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        self.list_calls += 1
        if not self.studio_id:
            return []
        return [{"id": self.studio_id, "name": self.studio_id, "mode": self.mode}]

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 12.0) -> Any:
        if "hasPlayableRoot" in script and "stillHasRoot" not in script:
            self.calls.append("capture")
            if self.swap_studio_after_capture is not None:
                self.studio_id = self.swap_studio_after_capture
                self.swap_studio_after_capture = None
            if callable(self.capture_override):
                return self.capture_override()
            if isinstance(self.capture_override, Exception):
                raise self.capture_override
            if self.capture_override is not None:
                return self.capture_override
            return {
                "ok": True,
                "wsChildren": ["Baseplate", "Camera", "Terrain"] + ([PLAYABLE_ROOT_NAME] if self.root_present else []),
                "hasPlayableRoot": self.root_present,
                "hasServerScript": self.server_script_present,
                "hasViewScript": self.view_script_present,
                "rootOwner": self.root_owner,
                "serverScriptOwner": self.server_script_owner,
                "viewScriptOwner": self.view_script_owner,
                "lighting": dict(self.lighting),
            }

        if 'local rootName = "__GAS_PLAYABLE_RAINY_CAMP__"' in script:
            self.calls.append("deploy")
            if self.on_deploy_callback:
                self.on_deploy_callback()
            if isinstance(self.deploy_override, Exception):
                raise self.deploy_override
            if self.deploy_override is not None:
                return self.deploy_override
            m_sid = re.search(r'local sid = ("[^"]*")', script)
            sid = json.loads(m_sid.group(1)) if m_sid else ""
            m_fog = re.search(r'fogEnd=([0-9.]+)', script)
            fog_end = float(m_fog.group(1)) if m_fog else 78.0
            self.root_present = True
            self.root_owner = sid
            self.server_script_present = True
            self.server_script_owner = sid
            self.view_script_present = True
            self.view_script_owner = sid
            self.lighting = {
                "clockTime": 0.5,
                "fogStart": 12.0,
                "fogEnd": fog_end,
                "fogColor": [16, 22, 34],
            }
            return {
                "ok": True,
                "root": f"Workspace.{PLAYABLE_ROOT_NAME}",
                "postDeployLighting": dict(self.lighting),
                "ownedRootName": PLAYABLE_ROOT_NAME,
                "ownedScripts": [PLAYABLE_SERVER_SCRIPT_NAME, PLAYABLE_VIEW_SCRIPT_NAME],
            }

        if "stillHasRoot" in script:
            self.calls.append("recover")
            if isinstance(self.recover_override, Exception):
                raise self.recover_override
            if self.recover_override is not None:
                return self.recover_override
            m_sid = re.search(r'local sid = ("[^"]*")', script)
            sid = json.loads(m_sid.group(1)) if m_sid else ""
            bl = _extract_json_str(script, r'local bl = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)') or {}
            after_lt = _extract_json_str(script, r'local afterLt = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)')
            cleaned: list[str] = []
            skipped: list[str] = []
            preserved_conflicts: list[dict[str, Any]] = []
            lighting_audit: dict[str, Any] = {}
            script_audit: dict[str, Any] = {}
            root_removed = False
            foreign_root = False
            if not sid:
                return {
                    "ok": False,
                    "error": "empty_session_id",
                    "rootRemoved": False,
                    "stillHasRoot": self.root_present,
                    "cleaned": [],
                    "skipped": ["empty_session_id"],
                    "preservedConflicts": [],
                    "lightingAudit": {},
                    "scriptAudit": {},
                }
            if self.root_present:
                if self.root_owner == sid:
                    self.root_present = False
                    self.root_owner = ""
                    root_removed = True
                    cleaned.append(f"Workspace.{PLAYABLE_ROOT_NAME}")
                else:
                    foreign_root = True
                    skipped.append(f"Workspace.{PLAYABLE_ROOT_NAME}:session_mismatch")
                    preserved_conflicts.append({
                        "target": f"Workspace.{PLAYABLE_ROOT_NAME}",
                        "reason": "unproven_owner" if not self.root_owner else "ownership_mismatch",
                        "owner": self.root_owner,
                    })

            def _handle_script(present: bool, owner: str, modified: bool, preexisted: bool, label: str) -> bool:
                if not present:
                    script_audit[label] = {"action": "absent"}
                    return False
                if preexisted:
                    script_audit[label] = {"action": "preserved_preexisting"}
                    return True
                if foreign_root:
                    script_audit[label] = {"action": "skipped_foreign_session"}
                    return True
                if not owner or owner != sid:
                    reason = "unproven_owner" if not owner else "ownership_mismatch"
                    script_audit[label] = {"action": "preserved_conflict", "reason": reason, "owner": owner}
                    preserved_conflicts.append({"target": label, "reason": reason, "owner": owner})
                    return True
                if modified:
                    script_audit[label] = {"action": "preserved_manual_edit", "reason": "script_modified"}
                    preserved_conflicts.append({"target": label, "reason": "script_modified"})
                    return True
                cleaned.append(label)
                script_audit[label] = {"action": "removed"}
                return False

            self.server_script_present = _handle_script(
                self.server_script_present,
                self.server_script_owner,
                self.server_script_modified,
                bool(bl.get("hasServerScript")),
                f"ServerScriptService.{PLAYABLE_SERVER_SCRIPT_NAME}",
            )
            self.view_script_present = _handle_script(
                self.view_script_present,
                self.view_script_owner,
                False,
                bool(bl.get("hasViewScript")),
                f"StarterPlayerScripts.{PLAYABLE_VIEW_SCRIPT_NAME}",
            )

            before_lt = bl.get("lighting") if isinstance(bl.get("lighting"), dict) else {}
            for field in ("clockTime", "fogStart", "fogEnd"):
                bval = before_lt.get(field)
                aval = after_lt.get(field) if isinstance(after_lt, dict) else None
                cval = self.lighting.get(field)
                if foreign_root:
                    lighting_audit[field] = {"action": "skipped_foreign_session", "before": bval, "after": aval, "current": cval}
                elif bval is not None and abs(float(cval) - float(bval)) <= 1e-3:
                    lighting_audit[field] = {"action": "already_restored", "before": bval, "after": aval, "current": cval}
                elif aval is not None and abs(float(cval) - float(aval)) <= 1e-3:
                    self.lighting[field] = bval
                    lighting_audit[field] = {"action": "restored", "before": bval, "after": aval, "current": cval}
                else:
                    lighting_audit[field] = {"action": "preserved_manual_edit", "before": bval, "after": aval, "current": cval}
                    preserved_conflicts.append({
                        "target": f"Lighting.{field}",
                        "field": field,
                        "before": bval,
                        "after": aval,
                        "current": cval,
                        "reason": "missing_after_snapshot" if aval is None else "manual_edit",
                    })
            bcol = before_lt.get("fogColor")
            acol = after_lt.get("fogColor") if isinstance(after_lt, dict) else None
            ccol = self.lighting.get("fogColor")
            if foreign_root:
                lighting_audit["fogColor"] = {"action": "skipped_foreign_session", "before": bcol, "after": acol, "current": ccol}
            elif bcol and all(abs(int(ccol[i]) - int(bcol[i])) <= 1 for i in range(3)):
                lighting_audit["fogColor"] = {"action": "already_restored", "before": bcol, "after": acol, "current": ccol}
            elif acol and all(abs(int(ccol[i]) - int(acol[i])) <= 1 for i in range(3)):
                self.lighting["fogColor"] = list(bcol)
                lighting_audit["fogColor"] = {"action": "restored", "before": bcol, "after": acol, "current": ccol}
            else:
                lighting_audit["fogColor"] = {"action": "preserved_manual_edit", "before": bcol, "after": acol, "current": ccol}
                preserved_conflicts.append({
                    "target": "Lighting.FogColor",
                    "field": "fogColor",
                    "before": bcol,
                    "after": acol,
                    "current": ccol,
                    "reason": "missing_after_snapshot" if acol is None else "manual_edit",
                })
            return {
                "ok": len(skipped) == 0,
                "rootRemoved": root_removed,
                "stillHasRoot": self.root_present,
                "cleaned": cleaned,
                "skipped": skipped,
                "preservedConflicts": preserved_conflicts,
                "lightingAudit": lighting_audit,
                "scriptAudit": script_audit,
            }

        return {"ok": False, "error": "unexpected_luau"}


class TestR20PlayableRecoverySafety(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.mgr = PlaytestTuningManager(self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ── P0-1: Pre-persist verified baseline or abort with 0 writes ─────────

    async def test_p0_1_capture_timeout_aborts_with_zero_deploy_writes(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        bridge.capture_override = TimeoutError("baseline read timed out")
        sid = self.mgr.create_session(studio_id="studio-A", project_id="proj-A")["session"]["sessionId"]
        dep = await self.mgr.deploy_playable(bridge, sid, project_id="proj-A")
        self.assertFalse(dep["ok"])
        self.assertEqual(dep["deployStatus"], "aborted")
        self.assertEqual(dep["studioDeployCalls"], 0)
        self.assertEqual(bridge.calls, ["capture"])
        self.assertIsNone(self.mgr.get_session(sid).get("prePlaytestBaseline"))
        self.assertEqual(self.mgr.get_session(sid).get("deployStatus"), "aborted")

    async def test_p0_1_capture_error_and_missing_fields_abort_with_zero_writes(self) -> None:
        bad_payloads = [
            {"ok": False, "error": "permission_denied"},
            {"ok": True, "wsChildren": ["Terrain"]},  # missing flags & lighting
            {
                "ok": True,
                "wsChildren": ["Terrain"],
                "hasPlayableRoot": False,
                "hasServerScript": False,
                "hasViewScript": False,
                "lighting": {"clockTime": 14.0},  # missing fog fields
            },
        ]
        for payload in bad_payloads:
            bridge = _StrictPlayableStudioDouble("studio-A")
            bridge.capture_override = payload
            sid = self.mgr.create_session(studio_id="studio-A")["session"]["sessionId"]
            dep = await self.mgr.deploy_playable(bridge, sid)
            self.assertFalse(dep["ok"])
            self.assertEqual(dep["deployStatus"], "aborted")
            self.assertNotIn("deploy", bridge.calls)

    async def test_p0_1_mid_capture_studio_swap_aborts_with_zero_writes(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        bridge.swap_studio_after_capture = "studio-B"
        sid = self.mgr.create_session(studio_id="studio-A")["session"]["sessionId"]
        dep = await self.mgr.deploy_playable(bridge, sid)
        self.assertFalse(dep["ok"])
        self.assertEqual(dep["deployStatus"], "aborted")
        self.assertNotIn("deploy", bridge.calls)

    async def test_p0_1_baseline_persisted_before_deploy_luau_and_save_failure_aborts(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        sid = self.mgr.create_session(studio_id="studio-A", project_id="proj-A")["session"]["sessionId"]

        observed_on_disk: dict[str, Any] = {}

        def _inspect_disk() -> None:
            reloaded = PlaytestTuningManager(self.data_dir)
            s = reloaded.get_session(sid)
            assert s is not None
            observed_on_disk.update(s)

        bridge.on_deploy_callback = _inspect_disk
        dep = await self.mgr.deploy_playable(bridge, sid, project_id="proj-A")
        self.assertTrue(dep["ok"])
        self.assertEqual(observed_on_disk["deployStatus"], "deploying")
        self.assertEqual(observed_on_disk["targetProjectId"], "proj-A")
        self.assertEqual(observed_on_disk["targetStudioId"], "studio-A")
        self.assertTrue(bool(observed_on_disk.get("deployOperationId")))
        self.assertEqual(observed_on_disk["prePlaytestBaseline"]["lighting"]["clockTime"], 14.0)
        self.assertEqual(observed_on_disk["plannedLighting"]["clockTime"], 0.5)

        # Save failure before deploy MUST abort with 0 deploy writes
        bridge2 = _StrictPlayableStudioDouble("studio-A")
        sid2 = self.mgr.create_session(studio_id="studio-A")["session"]["sessionId"]
        orig_save = self.mgr._save
        save_calls = {"n": 0}

        def _boom_save() -> None:
            save_calls["n"] += 1
            raise OSError("disk full")

        self.mgr._save = _boom_save  # type: ignore[method-assign]
        try:
            dep2 = await self.mgr.deploy_playable(bridge2, sid2)
        finally:
            self.mgr._save = orig_save  # type: ignore[method-assign]
        self.assertFalse(dep2["ok"])
        self.assertEqual(dep2["deployStatus"], "aborted")
        self.assertEqual(dep2["studioDeployCalls"], 0)
        self.assertNotIn("deploy", bridge2.calls)
        self.assertGreaterEqual(save_calls["n"], 1)

    async def test_p0_1_crash_restart_reconciles_without_redeploy_or_baseline_overwrite(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        bridge.deploy_override = TimeoutError("lost deploy ack")
        sid = self.mgr.create_session(studio_id="studio-A", project_id="proj-A")["session"]["sessionId"]

        dep1 = await self.mgr.deploy_playable(bridge, sid, project_id="proj-A")
        self.assertFalse(dep1["ok"])
        self.assertEqual(dep1["deployStatus"], "execution_unknown")

        # Simulate crash: root actually landed in Studio with post-deploy lighting!
        bridge.deploy_override = None
        bridge.root_present = True
        bridge.root_owner = sid
        bridge.lighting = {"clockTime": 0.5, "fogStart": 12.0, "fogEnd": 78.0, "fogColor": [16, 22, 34]}
        bridge.calls.clear()

        reloaded = PlaytestTuningManager(self.data_dir)
        orig_ct = reloaded.get_session(sid)["prePlaytestBaseline"]["lighting"]["clockTime"]
        self.assertEqual(orig_ct, 14.0)

        dep2 = await reloaded.deploy_playable(bridge, sid, project_id="proj-A")
        self.assertTrue(dep2["ok"])
        self.assertTrue(dep2["reconciled"])
        self.assertFalse(dep2["redeployed"])
        self.assertEqual(dep2["studioDeployCalls"], 0)
        self.assertEqual(bridge.calls, ["capture"])
        # Original baseline MUST remain 14.0 (never overwritten with 0.5!)
        self.assertEqual(reloaded.get_session(sid)["prePlaytestBaseline"]["lighting"]["clockTime"], 14.0)
        self.assertEqual(reloaded.get_session(sid)["reconciledObservedLighting"]["clockTime"], 0.5)
        self.assertIsNone(reloaded.get_session(sid).get("postDeployLighting"))
        self.assertFalse(reloaded.get_session(sid).get("postDeployLightingConfirmed"))

    # ── P0-2: Never-deployed 0 writes, strict ownership proof, 3-way merge ──

    async def test_p0_2_never_deployed_session_makes_zero_studio_calls(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        sid = self.mgr.create_session(studio_id="studio-A")["session"]["sessionId"]
        rec = await self.mgr.recover_session(sid, bridge)
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["recoveryStatus"], "never_deployed")
        self.assertTrue(rec["readbackVerified"])
        self.assertEqual(rec["studioCalls"], 0)
        self.assertEqual(bridge.calls, [])

    def test_p0_2_generated_luau_enforces_ownership_and_three_way_checks(self) -> None:
        dep_luau = build_rainy_night_wayfinding_luau({}, "sess_1", op_id="op_1", revision=2)
        self.assertIn(f'SetAttribute("{PLAYABLE_OWNER_ATTR}", sid)', dep_luau)
        self.assertIn('local rootName = "__GAS_PLAYABLE_RAINY_CAMP__"', dep_luau)
        self.assertIn("existing_scene_conflict", dep_luau)

        rec_luau = build_recover_playtest_luau(
            "sess_1",
            baseline={
                "hasServerScript": False,
                "hasViewScript": False,
                "lighting": {"clockTime": 14.0, "fogStart": 0.0, "fogEnd": 500.0, "fogColor": [192, 200, 210]},
            },
            post_deploy_lighting={"clockTime": 0.5, "fogStart": 12.0, "fogEnd": 78.0, "fogColor": [16, 22, 34]},
        )
        # No wildcard empty-session deletion!
        self.assertNotIn('if sid == "" or rsid == sid', rec_luau)
        self.assertIn('error = "empty_session_id"', rec_luau)
        # Must check GameCraftPlayableSessionId on scripts, never delete by name alone
        self.assertIn(f'inst:GetAttribute("{PLAYABLE_OWNER_ATTR}")', rec_luau)
        self.assertIn("unproven_owner", rec_luau)
        self.assertIn("preserved_manual_edit", rec_luau)
        self.assertIn("lightingAudit", rec_luau)
        self.assertIn("preservedConflicts", rec_luau)
        self.assertIn("stillHasRoot", rec_luau)

    async def test_p0_2_missing_root_preserves_unproven_and_modified_scripts(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        sid = self.mgr.create_session(studio_id="studio-A")["session"]["sessionId"]
        dep = await self.mgr.deploy_playable(bridge, sid)
        self.assertTrue(dep["ok"])

        # Simulate root deleted externally, server script stripped of ownership attr, view script belongs to another session
        bridge.root_present = False
        bridge.root_owner = ""
        bridge.server_script_owner = ""
        bridge.view_script_owner = "other_session"

        rec = await self.mgr.recover_session(sid, bridge)
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["recoveryStatus"], "conflict_preserved")
        self.assertTrue(bridge.server_script_present)
        self.assertTrue(bridge.view_script_present)
        reasons = {c["target"]: c["reason"] for c in rec["preservedConflicts"]}
        self.assertEqual(reasons[f"ServerScriptService.{PLAYABLE_SERVER_SCRIPT_NAME}"], "unproven_owner")
        self.assertEqual(reasons[f"StarterPlayerScripts.{PLAYABLE_VIEW_SCRIPT_NAME}"], "ownership_mismatch")

    async def test_p0_2_three_way_lighting_restores_untouched_and_preserves_manual_edit(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        sid = self.mgr.create_session(studio_id="studio-A")["session"]["sessionId"]
        dep = await self.mgr.deploy_playable(bridge, sid)
        self.assertTrue(dep["ok"])

        # User manually changes ClockTime to 6.0 and FogColor, leaves FogStart/FogEnd untouched
        bridge.lighting["clockTime"] = 6.0
        bridge.lighting["fogColor"] = [255, 120, 40]

        rec = await self.mgr.recover_session(sid, bridge)
        self.assertTrue(rec["ok"])
        self.assertTrue(rec["readbackVerified"])
        self.assertEqual(rec["recoveryStatus"], "conflict_preserved")
        self.assertFalse(bridge.root_present)
        # Untouched fields restored to Before
        self.assertEqual(bridge.lighting["fogStart"], 0.0)
        self.assertEqual(bridge.lighting["fogEnd"], 500.0)
        # Manual edits preserved!
        self.assertEqual(bridge.lighting["clockTime"], 6.0)
        self.assertEqual(bridge.lighting["fogColor"], [255, 120, 40])
        self.assertEqual(rec["lightingAudit"]["clockTime"]["action"], "preserved_manual_edit")
        self.assertEqual(rec["lightingAudit"]["fogEnd"]["action"], "restored")

    async def test_p0_2_clone_project_and_studio_mismatch_make_zero_writes(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        sid = self.mgr.create_session(studio_id="studio-A", project_id="proj-A")["session"]["sessionId"]
        self.assertTrue((await self.mgr.deploy_playable(bridge, sid, project_id="proj-A"))["ok"])
        bridge.calls.clear()

        rec_proj = await self.mgr.recover_session(sid, bridge, project_id="proj-B-clone")
        self.assertFalse(rec_proj["ok"])
        self.assertEqual(rec_proj["recoveryStatus"], "failed")
        self.assertEqual(rec_proj["studioCalls"], 0)
        self.assertEqual(bridge.calls, [])

        bridge.studio_id = "studio-B-clone"
        rec_st = await self.mgr.recover_session(sid, bridge, project_id="proj-A")
        self.assertFalse(rec_st["ok"])
        self.assertEqual(rec_st["recoveryStatus"], "failed")
        self.assertEqual(rec_st["studioCalls"], 0)
        self.assertEqual(bridge.calls, [])

    # ── P1-1: Honest errors & real retry ───────────────────────────────────

    async def test_p1_1_error_dict_timeout_missing_fields_and_real_retry(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        sid = self.mgr.create_session(studio_id="studio-A")["session"]["sessionId"]
        self.assertTrue((await self.mgr.deploy_playable(bridge, sid))["ok"])

        # 1. Error dict timeout -> execution_unknown, NOT already_clean, NOT readbackVerified
        bridge.recover_override = {"ok": False, "error": "timeout"}
        r1 = await self.mgr.recover_session(sid, bridge)
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["recoveryStatus"], "execution_unknown")
        self.assertFalse(r1["readbackVerified"])
        self.assertNotEqual(self.mgr.get_session(sid).get("status"), "recovered")

        # 2. Missing readback fields -> execution_unknown & bridge MUST be re-called
        bridge.recover_override = {"ok": True}
        r2 = await self.mgr.recover_session(sid, bridge)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["recoveryStatus"], "execution_unknown")
        self.assertFalse(r2["readbackVerified"])
        self.assertEqual(bridge.calls.count("recover"), 2)

        # 3. Exception -> execution_unknown & bridge re-called
        bridge.recover_override = RuntimeError("bridge dropped")
        r3 = await self.mgr.recover_session(sid, bridge)
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["recoveryStatus"], "execution_unknown")
        self.assertEqual(bridge.calls.count("recover"), 3)

        # 4. Disconnected bridge -> waiting_reconnect
        r4 = await self.mgr.recover_session(sid, None)
        self.assertFalse(r4["ok"])
        self.assertEqual(r4["recoveryStatus"], "waiting_reconnect")
        self.assertFalse(r4["readbackVerified"])

        # 5. Reconnect succeeds -> actually cleans up and verifies readback
        bridge.recover_override = None
        r5 = await self.mgr.recover_session(sid, bridge)
        self.assertTrue(r5["ok"])
        self.assertEqual(r5["recoveryStatus"], "recovered")
        self.assertTrue(r5["readbackVerified"])
        self.assertFalse(bridge.root_present)
        self.assertEqual(bridge.lighting["clockTime"], 14.0)
        self.assertEqual(bridge.calls.count("recover"), 4)

    async def test_p1_1_leftover_root_reports_partially_recovered(self) -> None:
        bridge = _StrictPlayableStudioDouble("studio-A")
        sid = self.mgr.create_session(studio_id="studio-A")["session"]["sessionId"]
        self.assertTrue((await self.mgr.deploy_playable(bridge, sid))["ok"])

        bridge.recover_override = {
            "ok": False,
            "rootRemoved": False,
            "stillHasRoot": True,
            "cleaned": ["ServerScriptService.__GAS_RainyCampCore"],
            "skipped": ["Workspace.__GAS_PLAYABLE_RAINY_CAMP__:session_mismatch"],
            "preservedConflicts": [{"target": f"Workspace.{PLAYABLE_ROOT_NAME}", "reason": "ownership_mismatch"}],
            "lightingAudit": {},
        }
        rec = await self.mgr.recover_session(sid, bridge)
        self.assertFalse(rec["ok"])
        self.assertEqual(rec["recoveryStatus"], "partially_recovered")
        self.assertFalse(rec["readbackVerified"])
        self.assertNotEqual(self.mgr.get_session(sid).get("status"), "recovered")


if __name__ == "__main__":
    unittest.main()
