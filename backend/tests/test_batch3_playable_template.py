from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import tempfile
import unittest

from backend.gas.engines.playable_template import (
    DEFAULT_RAINY_CAMP_PARAMS,
    PlaytestTuningManager,
    build_playable_scoping_questions,
    build_rainy_night_wayfinding_luau,
)


class _FakeRobloxPlayableBridge:
    def __init__(self, studio_id: str = "studio-play-1") -> None:
        self.studio_id = studio_id
        self.connected_studios = [{"id": studio_id, "name": "PlayableCamp"}]
        self.deployed = False
        self.attrs: dict = {}

    async def list_studios(self, poll_attempts: int = 1, poll_delay: float = 0.06) -> list[dict[str, str]]:
        return list(self.connected_studios)

    async def execute_luau(self, luau: str, studio_id: str | None = None, timeout: float = 16.0) -> dict:
        if "hasPlayableRoot" in luau and "stillHasRoot" not in luau:
            return {
                "ok": True,
                "wsChildren": ["Baseplate", "Camera", "Terrain"] + (["__GAS_PLAYABLE_RAINY_CAMP__"] if self.deployed else []),
                "hasPlayableRoot": self.deployed,
                "hasServerScript": self.deployed,
                "hasViewScript": self.deployed,
                "rootOwner": "",
                "serverScriptOwner": "",
                "viewScriptOwner": "",
                "lighting": {"clockTime": 14.0, "fogStart": 0.0, "fogEnd": 500.0, "fogColor": [192, 200, 210]},
            }
        if 'local rootName = "__GAS_PLAYABLE_RAINY_CAMP__"' in luau:
            self.deployed = True
            self.attrs = dict(DEFAULT_RAINY_CAMP_PARAMS)
            for k in ("walkSpeed", "jumpPower", "cameraFov", "fogEnd", "beaconRange", "lostHintDelaySec", "campfireBrightness"):
                m = re.search(rf'{k}=([0-9.]+)', luau)
                if m:
                    self.attrs[k] = float(m.group(1))
            return {
                "ok": True,
                "root": "Workspace.__GAS_PLAYABLE_RAINY_CAMP__",
                "spawn": "WayfindingSpawn",
                "campfire": "CampfireGoal",
                "prompt": "LightCampfirePrompt",
                "postDeployLighting": {
                    "clockTime": 0.5,
                    "fogStart": 12.0,
                    "fogEnd": float(self.attrs["fogEnd"]),
                    "fogColor": [16, 22, 34],
                },
            }
        if "local patch = HttpService:JSONDecode(" in luau:
            if not self.deployed:
                return {"ok": False, "error": "Playable root not found"}
            m = re.search(r'local patch = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            patch = json.loads(json.loads(m.group(1))) if m else {}
            self.attrs.update(patch)
            return {"ok": True, "applied": patch}
        if "local attrs = {}" in luau:
            if not self.deployed:
                return {"ok": False, "error": "Playable root not found"}
            return {"ok": True, "attrs": dict(self.attrs)}
        return {"ok": False, "error": "Unknown Luau"}


class TestBatch3PlayableTemplateAndTuning(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.bridge = _FakeRobloxPlayableBridge()
        self.mgr = PlaytestTuningManager(self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_scoping_questions_and_playable_luau_core_loop(self) -> None:
        qs = build_playable_scoping_questions("雨夜找路点燃火堆")
        self.assertEqual([q["key"] for q in qs], ["guidanceStyle", "movementFeel", "lostHintDelaySec"])
        luau = build_rainy_night_wayfinding_luau({"walkSpeed": 19.5, "lostHintDelaySec": 12})
        for token in ("__GAS_PLAYABLE_RAINY_CAMP__", "SpawnLocation", "CampfireGoal", "AudioBeacon", "ProximityPrompt", "LightCampfirePrompt", "__GAS_RainyCampCore"):
            self.assertIn(token, luau)

    def test_02_deploy_split_immediate_vs_deferred_and_feel_compare(self) -> None:
        sess = self.mgr.create_session(choices={"movementFeel": "grounded", "lostHintDelaySec": 12})["session"]
        sid = sess["sessionId"]
        dep = asyncio.run(self.mgr.deploy_playable(self.bridge, sid))
        self.assertTrue(dep["ok"])
        self.assertEqual(self.bridge.attrs["walkSpeed"], 14.0)
        tuned = asyncio.run(self.mgr.tune_live_feel(self.bridge, sid, {
            "jumpPower": 56.0, "fogEnd": 92.0, "guidanceStyle": "lantern_trail", "spawnPos": [0.0, 1.0, 85.0],
        }))
        self.assertTrue(tuned["ok"])
        self.assertEqual(set(tuned["appliedImmediately"].keys()), {"jumpPower", "fogEnd"})
        self.assertEqual(set(tuned["deferredNextRound"].keys()), {"guidanceStyle", "spawnPos"})
        self.assertEqual(self.bridge.attrs["jumpPower"], 56.0)
        comp = asyncio.run(self.mgr.compare_feel_variant(self.bridge, sid, "explorer"))
        self.assertTrue(comp["ok"])
        self.assertEqual(self.bridge.attrs["cameraFov"], 76.0)

    def test_03_selective_commit_writes_only_chosen_params_and_discard_reverts_rest(self) -> None:
        sess = self.mgr.create_session(choices={"movementFeel": "responsive"})["session"]
        sid = sess["sessionId"]
        self.assertTrue(asyncio.run(self.mgr.deploy_playable(self.bridge, sid))["ok"])
        self.assertTrue(asyncio.run(self.mgr.tune_live_feel(self.bridge, sid, {
            "jumpPower": 60.0, "cameraFov": 78.0, "fogEnd": 120.0,
        }))["ok"])
        comm = self.mgr.commit_selected_params(sid, ["jumpPower", "cameraFov"])
        self.assertTrue(comm["ok"])
        self.assertEqual(comm["committedKeys"], ["jumpPower", "cameraFov"])
        self.assertIn("fogEnd", comm["discardedTrialKeys"])
        luau_out = Path(comm["configPath"]).read_text(encoding="utf-8")
        self.assertIn("jumpPower = 60.0", luau_out)
        self.assertIn("cameraFov = 78.0", luau_out)
        self.assertIn("fogEnd = 78.0", luau_out)
        reloaded = PlaytestTuningManager(self.data_dir)
        disc = asyncio.run(reloaded.discard_uncommitted(self.bridge, sid))
        self.assertTrue(disc["ok"])
        self.assertEqual(self.bridge.attrs["jumpPower"], 60.0)
        self.assertEqual(self.bridge.attrs["fogEnd"], 78.0)
        obs = reloaded.record_observation(sid, understood_goal_sec=11.5, completed=True, retries=1, notes="听见营地音效后很快找到火堆")
        self.assertTrue(obs["ok"] and obs["totalObservations"] == 1)


if __name__ == "__main__":
    unittest.main()
