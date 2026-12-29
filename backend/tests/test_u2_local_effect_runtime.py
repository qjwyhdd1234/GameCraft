"""Unit tests for local layered VFX editor & timeline runtime (`effect.*`, P1-05 + b75d47c P0-B/P0-C/P1-A/P1-B)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gas.agent.runtime import effect
from gas.engines.asset_vfx_workbench import VfxWorkbenchManager


class TestLocalEffectRuntime(unittest.TestCase):
    def _ctx(self, data_dir: Path, project_id: str, **extra) -> dict:
        return {"projectId": project_id, "dataDir": str(data_dir), **extra}

    def test_frost_skill_lifecycle_reopen_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            ctx_a = self._ctx(data_dir, "proj_A")
            ctx_b = self._ctx(data_dir, "proj_B")

            # Create multi-layer frost skill preset in project A
            created = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {
                        "vfxId": "frost_nova_01",
                        "name": "Frost Nova",
                        "description": "Charge then shatter burst",
                        "layers": [
                            {"layerId": "charge_core", "name": "Charge Core", "type": "particle", "delaySec": 0.0, "params": {"rate": 16, "lifetime": 0.6, "color": "#88ddff"}},
                            {"layerId": "shatter_burst", "name": "Shatter Burst", "type": "particle", "delaySec": 0.6, "params": {"rate": 32, "lifetime": 0.5, "color": "#ffffff"}},
                            {"layerId": "tail_smoke", "name": "Tail Smoke", "type": "trail", "delaySec": 0.6, "params": {"duration": 1.4, "width": 0.8}},
                        ],
                        "timeline": {
                            "durationSec": 1.6,
                            "loop": False,
                            "fps": 30,
                            "phases": [
                                {"name": "charge", "startSec": 0.0, "endSec": 0.6},
                                {"name": "shatter", "startSec": 0.6, "endSec": 0.8},
                                {"name": "shockwave", "startSec": 0.8, "endSec": 1.6},
                            ],
                        },
                        "cues": [
                            {"timeSec": 0.0, "actionType": "emit", "layerId": "charge_core", "label": "蓄力"},
                            {"timeSec": 0.6, "actionType": "emit", "layerId": "shatter_burst", "label": "碎裂爆发"},
                            {"timeSec": 0.8, "actionType": "camera_shake", "label": "冲击波"},
                        ],
                    },
                    ctx_a,
                )
            )
            self.assertTrue(created["ok"], created)
            self.assertTrue(created["mutated"])
            self.assertTrue(str(created.get("undoToken") or "").startswith("effectundo:"))
            self.assertFalse(created["data"]["engineTriggered"])
            self.assertFalse(created["data"]["scriptModified"])
            self.assertEqual(created["data"]["vfxId"], "frost_nova_01")

            # Duplicate ID rejected without overwrite
            dup = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {
                        "vfxId": "frost_nova_01",
                        "name": "Duplicate Attempt",
                        "layers": [{"layerId": "x", "type": "particle", "params": {"rate": 99}}],
                    },
                    ctx_a,
                )
            )
            self.assertFalse(dup["ok"])
            self.assertEqual(dup["code"], "VFX_ID_CONFLICT")
            self.assertFalse(dup["mutated"])

            # Patch ONLY tail_smoke duration while preserving other layers verbatim
            patched = asyncio.run(
                effect.invoke(
                    None,
                    "effect.patch_layer",
                    {
                        "vfxId": "frost_nova_01",
                        "layerId": "tail_smoke",
                        "params": {"duration": 0.55},
                    },
                    ctx_a,
                )
            )
            self.assertTrue(patched["ok"], patched)
            self.assertTrue(patched["mutated"])
            self.assertTrue(str(patched.get("undoToken") or "").startswith("effectundo:"))
            self.assertIn("charge_core", patched["data"]["preservedLayerIds"])
            self.assertIn("shatter_burst", patched["data"]["preservedLayerIds"])
            self.assertEqual(patched["data"]["updatedLayer"]["params"]["duration"], 0.55)
            self.assertEqual(patched["data"]["updatedLayer"]["params"]["width"], 0.8)

            # Configure timeline & event binding metadata (no script edits / no fake engine trigger)
            tl = asyncio.run(
                effect.invoke(
                    None,
                    "effect.timeline",
                    {
                        "vfxId": "frost_nova_01",
                        "cues": [{"timeSec": 0.82, "actionType": "sfx_cue", "label": "冰裂音效"}],
                        "eventBindings": [{"eventType": "OnCast", "sourceTag": "frost_skill", "socketName": "Socket_Hand"}],
                    },
                    ctx_a,
                )
            )
            self.assertTrue(tl["ok"], tl)
            self.assertTrue(tl["mutated"])
            self.assertTrue(str(tl.get("undoToken") or "").startswith("effectundo:"))
            self.assertFalse(tl["data"]["engineTriggered"])
            self.assertFalse(tl["data"]["scriptModified"])
            self.assertEqual(len(tl["data"]["timeline"]["cues"]), 4)
            self.assertEqual(len(tl["data"]["eventBindings"]), 1)

            # Offline preview diagnostic (read-only)
            prev = asyncio.run(
                effect.invoke(
                    None,
                    "effect.preview",
                    {"vfxId": "frost_nova_01", "sampleCount": 9, "targetPlatform": "mobile"},
                    ctx_a,
                )
            )
            self.assertTrue(prev["ok"], prev)
            self.assertFalse(prev["mutated"])
            self.assertEqual(prev["data"]["previewFidelity"], "approximate_preview")
            self.assertEqual(prev["data"]["activeLayerCount"], 3)
            self.assertEqual(prev["data"]["durationSec"], 1.6)
            self.assertEqual(len(prev["data"]["frames"]), 9)
            self.assertAlmostEqual(prev["data"]["peakParticles"], 25.6, places=1)
            self.assertFalse(prev["data"]["engineTriggered"])

            # Reopen fresh VfxWorkbenchManager instance from disk and inspect
            reopened = VfxWorkbenchManager(data_dir)
            insp = asyncio.run(
                effect.invoke(
                    None,
                    "effect.inspect",
                    {"vfxId": "frost_nova_01"},
                    self._ctx(data_dir, "proj_A", vfxStore=reopened),
                )
            )
            self.assertTrue(insp["ok"], insp)
            layers_by_id = {ly["layerId"]: ly for ly in insp["data"]["preset"]["layers"]}
            self.assertEqual(layers_by_id["charge_core"]["params"]["rate"], 16)
            self.assertEqual(layers_by_id["shatter_burst"]["params"]["rate"], 32)
            self.assertEqual(layers_by_id["tail_smoke"]["params"]["duration"], 0.55)
            self.assertEqual(len(insp["data"]["preset"]["timeline"]["cues"]), 4)
            self.assertEqual(len(insp["data"]["preset"]["eventBindings"]), 1)

            # Strict cross-project isolation: project B cannot list, inspect, preview, patch, or edit timeline
            list_a = asyncio.run(effect.invoke(None, "effect.list", {}, ctx_a))
            list_b = asyncio.run(effect.invoke(None, "effect.list", {}, ctx_b))
            self.assertEqual(list_a["data"]["count"], 1)
            self.assertEqual(list_b["data"]["count"], 0)

            for tool, args in (
                ("effect.inspect", {"vfxId": "frost_nova_01"}),
                ("effect.preview", {"vfxId": "frost_nova_01"}),
                ("effect.patch_layer", {"vfxId": "frost_nova_01", "layerId": "charge_core", "params": {"rate": 999}}),
                ("effect.timeline", {"vfxId": "frost_nova_01", "durationSec": 9.0}),
            ):
                blocked = asyncio.run(effect.invoke(None, tool, args, ctx_b))
                self.assertFalse(blocked["ok"], (tool, blocked))
                self.assertEqual(blocked["code"], "WRONG_PROJECT", (tool, blocked))
                self.assertFalse(blocked["mutated"])

            # Verify project A preset remained untouched
            still_a = asyncio.run(effect.invoke(None, "effect.inspect", {"vfxId": "frost_nova_01"}, ctx_a))
            self.assertEqual(still_a["data"]["preset"]["layers"][0]["params"]["rate"], 16)
            self.assertEqual(still_a["data"]["preset"]["timeline"]["durationSec"], 1.6)

    def test_atomic_create_failure_leaves_no_residue_and_allows_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            ctx = self._ctx(data_dir, "proj_A")

            bad_cue = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {
                        "vfxId": "broken_fx",
                        "name": "Broken",
                        "layers": [{"layerId": "g", "type": "particle", "params": {"rate": 10}}],
                        "cues": [{"timeSec": 0.2, "actionType": "typo"}],
                    },
                    ctx,
                )
            )
            self.assertFalse(bad_cue["ok"])
            self.assertFalse(bad_cue["mutated"])
            self.assertEqual(bad_cue["code"], "INVALID_ARGUMENT")

            # Must not occupy broken_fx ID
            insp = asyncio.run(effect.invoke(None, "effect.inspect", {"vfxId": "broken_fx"}, ctx))
            self.assertFalse(insp["ok"])
            self.assertEqual(insp["code"], "NOT_FOUND")

            # Bad binding must also leave no residue
            bad_bind = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {
                        "vfxId": "broken_fx",
                        "name": "BrokenBind",
                        "layers": [{"layerId": "g", "type": "particle", "params": {"rate": 10}}],
                        "eventBindings": [{"eventType": "NotARealEvent"}],
                    },
                    ctx,
                )
            )
            self.assertFalse(bad_bind["ok"])
            self.assertEqual(bad_bind["code"], "INVALID_ARGUMENT")

            # Retry with exact same ID succeeds
            ok_retry = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {
                        "vfxId": "broken_fx",
                        "name": "Fixed",
                        "layers": [{"layerId": "g", "type": "particle", "params": {"rate": 10}}],
                        "cues": [{"timeSec": 0.2, "actionType": "sfx_cue", "label": "ok"}],
                    },
                    ctx,
                )
            )
            self.assertTrue(ok_retry["ok"], ok_retry)

    def test_timeline_strict_bool_atomic_replace_and_cas_race(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            ctx = self._ctx(data_dir, "proj_A")

            created = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {
                        "vfxId": "tl_fx",
                        "name": "TL",
                        "layers": [{"layerId": "glow", "type": "particle", "params": {"rate": 10}}],
                        "cues": [{"timeSec": 0.25, "actionType": "sfx_cue", "label": "original"}],
                    },
                    ctx,
                )
            )
            self.assertTrue(created["ok"])
            v0 = created["data"]["versionId"]

            # replaceCues=True with invalid cue must NOT clear original cue or bump version
            bad_replace = asyncio.run(
                effect.invoke(
                    None,
                    "effect.timeline",
                    {
                        "vfxId": "tl_fx",
                        "expectedVersion": v0,
                        "replaceCues": True,
                        "cues": [{"timeSec": 0.2, "actionType": "typo"}],
                    },
                    ctx,
                )
            )
            self.assertFalse(bad_replace["ok"])
            self.assertEqual(bad_replace["code"], "INVALID_ARGUMENT")
            after_bad = asyncio.run(effect.invoke(None, "effect.inspect", {"vfxId": "tl_fx"}, ctx))
            self.assertEqual(after_bad["data"]["versionId"], v0)
            self.assertEqual([c["label"] for c in after_bad["data"]["preset"]["timeline"]["cues"]], ["original"])

            # replaceCues=True with valid first cue + invalid binding must NOT mutate
            bad_tail = asyncio.run(
                effect.invoke(
                    None,
                    "effect.timeline",
                    {
                        "vfxId": "tl_fx",
                        "expectedVersion": v0,
                        "replaceCues": True,
                        "cues": [{"timeSec": 0.3, "actionType": "sfx_cue", "label": "new"}],
                        "eventBindings": [{"eventType": "BadEvent"}],
                    },
                    ctx,
                )
            )
            self.assertFalse(bad_tail["ok"])
            after_tail = asyncio.run(effect.invoke(None, "effect.inspect", {"vfxId": "tl_fx"}, ctx))
            self.assertEqual(after_tail["data"]["versionId"], v0)
            self.assertEqual([c["label"] for c in after_tail["data"]["preset"]["timeline"]["cues"]], ["original"])

            # String "false" must be hard-rejected without mutation
            str_false = asyncio.run(
                effect.invoke(
                    None,
                    "effect.timeline",
                    {
                        "vfxId": "tl_fx",
                        "expectedVersion": v0,
                        "replaceCues": "false",
                        "cues": [{"timeSec": 0.4, "actionType": "sfx_cue", "label": "add"}],
                    },
                    ctx,
                )
            )
            self.assertFalse(str_false["ok"])
            self.assertEqual(str_false["code"], "INVALID_ARGUMENT")
            after_str = asyncio.run(effect.invoke(None, "effect.inspect", {"vfxId": "tl_fx"}, ctx))
            self.assertEqual(after_str["data"]["versionId"], v0)
            self.assertEqual([c["label"] for c in after_str["data"]["preset"]["timeline"]["cues"]], ["original"])

            # True False appends; True True replaces
            app = asyncio.run(
                effect.invoke(
                    None,
                    "effect.timeline",
                    {
                        "vfxId": "tl_fx",
                        "expectedVersion": v0,
                        "replaceCues": False,
                        "cues": [{"timeSec": 0.5, "actionType": "sfx_cue", "label": "keep"}],
                    },
                    ctx,
                )
            )
            self.assertTrue(app["ok"], app)
            self.assertEqual([c["label"] for c in app["data"]["timeline"]["cues"]], ["original", "keep"])
            v1 = app["data"]["versionId"]

            # Lock-internal CAS race: interpose human edit saving 7.5s right before configure_timeline executes
            original = VfxWorkbenchManager.configure_timeline

            def interposed(mgr_self, vid, **kw):
                human = original(mgr_self, vid, project_id="proj_A", duration_sec=7.5)
                assert human["ok"], human
                return original(mgr_self, vid, **kw)

            with patch.object(VfxWorkbenchManager, "configure_timeline", interposed):
                stale = asyncio.run(
                    effect.invoke(
                        None,
                        "effect.timeline",
                        {"vfxId": "tl_fx", "expectedVersion": v1, "durationSec": 4.5},
                        ctx,
                    )
                )
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["code"], "VERSION_CONFLICT")
            final = asyncio.run(effect.invoke(None, "effect.inspect", {"vfxId": "tl_fx"}, ctx))
            self.assertEqual(final["data"]["preset"]["timeline"]["durationSec"], 7.5)

    def test_undo_chain_and_manual_conflict_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            ctx = self._ctx(data_dir, "proj_A")

            c = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {
                        "vfxId": "undo_fx",
                        "name": "UndoFX",
                        "layers": [
                            {"layerId": "l1", "type": "particle", "params": {"rate": 10}},
                            {"layerId": "l2", "type": "trail", "params": {"duration": 1.0}},
                        ],
                        "cues": [{"timeSec": 0.1, "actionType": "sfx_cue", "label": "c0"}],
                    },
                    ctx,
                )
            )
            self.assertTrue(c["ok"])
            tok_create = c["undoToken"]

            p = asyncio.run(
                effect.invoke(
                    None,
                    "effect.patch_layer",
                    {"vfxId": "undo_fx", "layerId": "l1", "params": {"rate": 25}},
                    ctx,
                )
            )
            self.assertTrue(p["ok"])
            tok_patch = p["undoToken"]

            t = asyncio.run(
                effect.invoke(
                    None,
                    "effect.timeline",
                    {"vfxId": "undo_fx", "durationSec": 5.0, "cues": [{"timeSec": 0.8, "actionType": "sfx_cue", "label": "c1"}]},
                    ctx,
                )
            )
            self.assertTrue(t["ok"])
            tok_tl = t["undoToken"]

            # Undo timeline -> restores duration & cues, keeps l1 rate=25 & l2 untouched
            u_tl = asyncio.run(effect.invoke(None, "effect.undo", {"undoToken": tok_tl}, ctx))
            self.assertTrue(u_tl["ok"], u_tl)
            s1 = asyncio.run(effect.invoke(None, "effect.inspect", {"vfxId": "undo_fx"}, ctx))
            self.assertEqual(s1["data"]["preset"]["timeline"]["durationSec"], 2.0)
            self.assertEqual([x["label"] for x in s1["data"]["preset"]["timeline"]["cues"]], ["c0"])
            self.assertEqual(s1["data"]["preset"]["layers"][0]["params"]["rate"], 25)
            self.assertEqual(s1["data"]["preset"]["layers"][1]["params"]["duration"], 1.0)

            # Old patch token now conflicts because undo timeline bumped versionId
            stale_u = asyncio.run(effect.invoke(None, "effect.undo", {"undoToken": tok_patch}, ctx))
            self.assertFalse(stale_u["ok"])
            self.assertEqual(stale_u["code"], "VERSION_CONFLICT")

            # Single-step undo on fresh create deletes preset cleanly
            c2 = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {"vfxId": "clean_del_fx", "name": "CleanDel", "layers": [{"layerId": "l1", "type": "particle", "params": {"rate": 5}}]},
                    ctx,
                )
            )
            self.assertTrue(c2["ok"])
            u_del = asyncio.run(effect.invoke(None, "effect.undo", {"undoToken": c2["undoToken"]}, ctx))
            self.assertTrue(u_del["ok"], u_del)
            gone = asyncio.run(effect.invoke(None, "effect.inspect", {"vfxId": "clean_del_fx"}, ctx))
            self.assertFalse(gone["ok"])
            self.assertEqual(gone["code"], "NOT_FOUND")

            # Create undo refuses to delete after manual edit changed version
            u_create_blocked = asyncio.run(effect.invoke(None, "effect.undo", {"undoToken": tok_create}, ctx))
            self.assertFalse(u_create_blocked["ok"])
            self.assertEqual(u_create_blocked["code"], "VERSION_CONFLICT")

    def test_commit_boundary_and_version_conflict_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            reject_ctx = self._ctx(
                data_dir,
                "proj_A",
                _checkCommitBoundary=lambda: {"ok": False, "code": "SCOPE_CHANGED", "error": "switched to proj_B"},
            )
            blocked = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {"vfxId": "late_vfx", "name": "Late", "layers": [{"type": "particle", "params": {"rate": 5}}]},
                    reject_ctx,
                )
            )
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["code"], "SCOPE_CHANGED")

            # Also verify callable context_ok returning False rejects cleanly
            ctx_false = self._ctx(data_dir, "proj_A", context_ok=lambda: False)
            blocked2 = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {"vfxId": "late_vfx2", "name": "Late2", "layers": [{"type": "particle", "params": {"rate": 5}}]},
                    ctx_false,
                )
            )
            self.assertFalse(blocked2["ok"])
            self.assertEqual(blocked2["code"], "SCOPE_CHANGED")

            ctx_a = self._ctx(data_dir, "proj_A")
            created = asyncio.run(
                effect.invoke(
                    None,
                    "effect.create",
                    {"vfxId": "ver_vfx", "name": "Ver", "layers": [{"layerId": "l1", "type": "particle", "params": {"rate": 5}}]},
                    ctx_a,
                )
            )
            self.assertTrue(created["ok"])

            conflict = asyncio.run(
                effect.invoke(
                    None,
                    "effect.patch_layer",
                    {"vfxId": "ver_vfx", "layerId": "l1", "expectedVersion": "999", "params": {"rate": 20}},
                    ctx_a,
                )
            )
            self.assertFalse(conflict["ok"])
            self.assertEqual(conflict["code"], "VERSION_CONFLICT")

            # baseVersion alias works identically to expectedVersion on patch_layer & timeline
            v_cur = created["data"]["versionId"]
            stale_alias = asyncio.run(
                effect.invoke(
                    None,
                    "effect.patch_layer",
                    {"vfxId": "ver_vfx", "layerId": "l1", "baseVersion": "stale_v", "params": {"rate": 18}},
                    ctx_a,
                )
            )
            self.assertFalse(stale_alias["ok"])
            self.assertEqual(stale_alias["code"], "VERSION_CONFLICT")

            conflicting_guards = asyncio.run(
                effect.invoke(
                    None,
                    "effect.patch_layer",
                    {
                        "vfxId": "ver_vfx",
                        "layerId": "l1",
                        "expectedVersion": v_cur,
                        "baseVersion": "other_v",
                        "params": {"rate": 18},
                    },
                    ctx_a,
                )
            )
            self.assertFalse(conflicting_guards["ok"])
            self.assertEqual(conflicting_guards["code"], "INVALID_ARGUMENT")

            ok_patch = asyncio.run(
                effect.invoke(
                    None,
                    "effect.patch_layer",
                    {"vfxId": "ver_vfx", "layerId": "l1", "baseVersion": v_cur, "params": {"rate": 16}},
                    ctx_a,
                )
            )
            self.assertTrue(ok_patch["ok"], ok_patch)
            v_after_patch = ok_patch["data"]["versionId"]

            stale_tl = asyncio.run(
                effect.invoke(
                    None,
                    "effect.timeline",
                    {"vfxId": "ver_vfx", "baseVersion": v_cur, "durationSec": 3.5},
                    ctx_a,
                )
            )
            self.assertFalse(stale_tl["ok"])
            self.assertEqual(stale_tl["code"], "VERSION_CONFLICT")

            ok_tl = asyncio.run(
                effect.invoke(
                    None,
                    "effect.timeline",
                    {"vfxId": "ver_vfx", "baseVersion": v_after_patch, "durationSec": 3.5},
                    ctx_a,
                )
            )
            self.assertTrue(ok_tl["ok"], ok_tl)
            self.assertEqual(ok_tl["data"]["timeline"]["durationSec"], 3.5)

    def test_contract_exports(self) -> None:
        expected = {"effect.list", "effect.inspect", "effect.create", "effect.patch_layer", "effect.timeline", "effect.preview"}
        self.assertEqual({n for n, _ in effect.TOOLS}, expected)
        self.assertEqual(set(effect.SCHEMAS.keys()), expected)
        self.assertEqual(set(effect.DETAILED_SCHEMAS.keys()), expected)
        self.assertEqual(set(effect.LABELS.keys()), expected)
        self.assertEqual(set(effect.EFFECTS.keys()), expected)
        self.assertEqual(effect.READS, frozenset({"effect.list", "effect.inspect", "effect.preview"}))
        self.assertTrue(callable(effect.undo))


if __name__ == "__main__":
    unittest.main()
