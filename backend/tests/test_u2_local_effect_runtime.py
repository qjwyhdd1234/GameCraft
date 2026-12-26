"""Unit tests for local layered VFX editor & timeline runtime (`effect.*`, P1-05)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest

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

    def test_contract_exports(self) -> None:
        expected = {"effect.list", "effect.inspect", "effect.create", "effect.patch_layer", "effect.timeline", "effect.preview"}
        self.assertEqual({n for n, _ in effect.TOOLS}, expected)
        self.assertEqual(set(effect.SCHEMAS.keys()), expected)
        self.assertEqual(set(effect.DETAILED_SCHEMAS.keys()), expected)
        self.assertEqual(set(effect.LABELS.keys()), expected)
        self.assertEqual(set(effect.EFFECTS.keys()), expected)
        self.assertEqual(effect.READS, frozenset({"effect.list", "effect.inspect", "effect.preview"}))


if __name__ == "__main__":
    unittest.main()
