"""R2.3 tests: gate misclassification fix, skill routing fix, workbench-first guidance, Gemini 503 retry, app.py:3109."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.domain_workflows import classify_workflow_domain, select_turn_subtopic_skills
from gas.agent.models import GeminiAPIAdapter
from gas.agent.workflow import infer_verification_contract
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines.studio_bridge import StudioBridge


class _FakeUserLuauResultBridge(StudioBridge):
    async def list_studios(self, *args, **kwargs):
        return [{"id": "st_1", "name": "123.rbxl", "mode": "Edit"}]

    async def execute_luau(self, script: str, **kwargs):
        if "USER_OK_FALSE" in script:
            return {"ok": False, "error": "not_found"}
        if "BRIDGE_FAIL" in script:
            return {"ok": False, "error": "Target is not reachable", "errorCode": "studio_unreachable"}
        return {"ok": True}


class TestR23GateRoutingRetry(unittest.TestCase):
    def test_gate_classification_for_static_light_and_color_revert(self) -> None:
        t1 = "左边那栋房子的窗户颜色太冷了，帮我换成暖黄色。蓝色屋顶是我自己调的，别动。另一栋也别动。然后在门口加一点提灯的光效，但不要影响我之后移动房子。"
        t2 = "窗户颜色还是原来那个好看，帮我改回去，灯留着。"

        d1 = classify_workflow_domain(t1)
        g1 = infer_verification_contract(
            t1,
            mode="agent",
            studio_touched=True,
            code_touched_files=[],
            model_touched=False,
            has_picks=False,
            workflow_domain=d1["domain"],
        )
        self.assertNotEqual(g1["required"], "motion", f"Static lantern light must not force motion gate: {d1} / {g1}")
        self.assertEqual(g1["required"], "visual")

        d2 = classify_workflow_domain(t2)
        g2 = infer_verification_contract(
            t2,
            mode="agent",
            studio_touched=True,
            code_touched_files=[],
            model_touched=False,
            has_picks=False,
            workflow_domain=d2["domain"],
        )
        self.assertNotEqual(g2["required"], "gameplay", f"1-color revert must not force gameplay gate: {d2} / {g2}")
        self.assertEqual(g2["required"], "visual")

        # Real motion & gameplay requests MUST still trigger motion / gameplay
        g_mot = infer_verification_contract(
            "给角色做一段走路动画并循环播放",
            mode="agent",
            studio_touched=True,
            code_touched_files=[],
            model_touched=True,
            has_picks=False,
            workflow_domain="animation_vfx",
        )
        self.assertEqual(g_mot["required"], "motion")

        g_gp = infer_verification_contract(
            "实现背包购买 RemoteEvent 并修复服务端扣款逻辑",
            mode="agent",
            studio_touched=True,
            code_touched_files=["src/shop.server.luau"],
            model_touched=False,
            has_picks=False,
            workflow_domain="gameplay_system",
        )
        self.assertEqual(g_gp["required"], "gameplay")

    def test_skill_routing_drops_weapons_gear_and_recalls_lighting(self) -> None:
        t1 = "左边那栋房子的窗户颜色太冷了，帮我换成暖黄色。蓝色屋顶是我自己调的，别动。另一栋也别动。然后在门口加一点提灯的光效，但不要影响我之后移动房子。"
        d1 = classify_workflow_domain(t1)
        picked = select_turn_subtopic_skills(d1["domain"], d1["subTrack"], t1)
        skill_ids = [s["id"] for items in picked.values() for s in items]
        self.assertNotIn("weapons_gear", skill_ids, f"weapons_gear must not trigger on lantern light: {skill_ids}")
        self.assertIn("interior_architectural_lighting", skill_ids, f"Expected lighting skill, got: {skill_ids}")

        # Actual weapon request must still recall weapons_gear
        dw = classify_workflow_domain("帮我做一把发光的大剑武器")
        pw = select_turn_subtopic_skills(dw["domain"], dw["subTrack"], "帮我做一把发光的大剑武器")
        w_ids = [s["id"] for items in pw.values() for s in items]
        self.assertIn("weapons_gear", w_ids)

    def test_gemini_503_bounded_retry_succeeds_on_recovery(self) -> None:
        adapter = GeminiAPIAdapter(api_keys=["fake-key-1"], model="gemini-3-flash-preview")
        calls = {"n": 0}

        class _FakeResp:
            def __init__(self, code: int, body: dict[str, Any] | None = None, text: str = "") -> None:
                self.status_code = code
                self._body = body or {}
                self.text = text
                self.headers: dict[str, str] = {}

            def json(self) -> dict[str, Any]:
                return self._body

        async def _fake_post(*_a, **_kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return _FakeResp(503, text="UNAVAILABLE")
            return _FakeResp(200, body={"candidates": [{"content": {"parts": [{"text": "recovered"}]}}]})

        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=None)
        fake_client.post = AsyncMock(side_effect=_fake_post)

        with patch("gas.agent.models.create_async_http_client", return_value=fake_client), patch(
            "gas.agent.models.asyncio.sleep", new=AsyncMock(return_value=None)
        ):
            res = asyncio.run(adapter.generate(system_prompt="s", contents=[{"role": "user", "parts": [{"text": "hi"}]}]))

        self.assertEqual(calls["n"], 2)
        self.assertIn("candidates", res)

    def test_app_execute_luau_preserves_user_ok_false_vs_bridge_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": td, "kind": "roblox"}],
                    "engine": {"provider": "cli_agy"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            app = create_app(config_store=cfg, db=db, studio_bridge=_FakeUserLuauResultBridge())
            client = TestClient(app, client=("127.0.0.1", 50000))
            hdr = {"Host": "127.0.0.1:47890", "X-GameCraft-Token": get_local_auth_token()}

            r_user = client.post("/api/studio/execute-luau", headers=hdr, json={"script": "-- USER_OK_FALSE"})
            self.assertEqual(r_user.status_code, 200)
            self.assertTrue(r_user.json()["ok"], "User Luau {ok=false} must stay under HTTP ok=True")
            self.assertFalse(r_user.json()["result"]["ok"])

            r_br = client.post("/api/studio/execute-luau", headers=hdr, json={"script": "-- BRIDGE_FAIL"})
            self.assertEqual(r_br.status_code, 200)
            self.assertFalse(r_br.json()["ok"])
            self.assertEqual(r_br.json()["errorCode"], "studio_unreachable")


if __name__ == "__main__":
    unittest.main()
