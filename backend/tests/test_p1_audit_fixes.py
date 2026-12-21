from __future__ import annotations

import inspect
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from starlette.requests import Request

from gas.agent.domain_workflows import build_domain_workflow_prompt, classify_workflow_domain
from gas.agent.knowledge import _kw_matches_text, _match_skill_snippets
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.evolution_watchdog import EvolutionWatchdog
from gas.engines.mcp_gateway import DreamcraftMcpGateway, copy_handoff_to_os_clipboard


class TestP1AuditFixes(unittest.TestCase):
    def test_mcp_gateway_cors_rejects_evil_prefix(self):
        from gas.config import ConfigStore
        from gas.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            cfg = ConfigStore(tmp_path / "config.json")
            db = StudioDB(tmp_path / "studio.db")
            gw = DreamcraftMcpGateway(
                config_store=cfg,
                db=db,
                studio_bridge=None,  # type: ignore[arg-type]
                tunnel_state_path=tmp_path / "tunnel.json",
                tunnel_log_path=tmp_path / "tunnel.log",
                oauth_state_path=tmp_path / "oauth.json",
            )

            def _make_req(origin: str) -> Request:
                scope = {
                    "type": "http",
                    "method": "GET",
                    "path": "/mcp",
                    "headers": [(b"origin", origin.encode("utf-8"))],
                }
                return Request(scope)

            ok_hdrs = gw._cors_headers(_make_req("https://gemini.google.com"))
            self.assertEqual(ok_hdrs.get("Access-Control-Allow-Origin"), "https://gemini.google.com")

            evil_hdrs = gw._cors_headers(_make_req("https://gemini.google.com.evil.com"))
            self.assertNotIn("Access-Control-Allow-Origin", evil_hdrs)

    def test_mcp_gateway_applescript_uses_argv(self):
        src = inspect.getsource(copy_handoff_to_os_clipboard)
        self.assertIn("on run argv", src)
        self.assertIn('"--", str(img_p)', src)

    def test_serve_asset_uses_parents_check(self):
        import gas.app as app_mod

        src = Path(app_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("if (cur == base or base in cur.parents) and cur.is_file():", src)
        self.assertNotIn("if str(cur).startswith(str(base)) and cur.is_file():", src)

    def test_evolution_watchdog_blocks_sibling_prefix(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            proj = tmp_path / "proj"
            proj.mkdir()
            secret_dir = tmp_path / "proj_secret"
            secret_dir.mkdir()
            (secret_dir / "leak.txt").write_text("top-secret", encoding="utf-8")

            wd = EvolutionWatchdog(proj, tmp_path / "data")
            with self.assertRaises(PermissionError):
                wd.create_snapshot("test", ["../proj_secret/leak.txt"])

            snap = wd.create_snapshot("empty", [])
            sid = snap.get("snapshot_id") or snap.get("id")
            added = wd.ensure_files_snapshotted(sid, ["../proj_secret/leak.txt"])
            self.assertEqual(added, [])

    def test_voice_hot_duplex_bystander_logic(self):
        import gas.engines.voice_realtime as vr_mod

        src = Path(vr_mod.__file__).read_text(encoding="utf-8")
        self.assertIn('elif spk == "other":', src)
        self.assertNotIn('if spk != "owner":', src)

    def test_rig_integrity_detects_multi_node_cycles(self):
        with tempfile.TemporaryDirectory() as td:
            mgr = AssetWorkbenchManager(Path(td) / "assets.json")
            did = mgr.create_asset_draft(name="TestRig", dimensions=[1.0, 2.0, 1.0])["draftId"]

            # 2-node cycle A -> B -> A
            res2 = mgr.configure_rig_and_sockets(
                did,
                rig_type="CustomSkinned",
                bones=[
                    {"name": "BoneA", "parent": "BoneB"},
                    {"name": "BoneB", "parent": "BoneA"},
                ],
            )
            self.assertTrue(res2["ok"])
            self.assertFalse(res2["validation"]["ok"])
            self.assertTrue(any(e.startswith("bone_hierarchy_cycle:") for e in res2["validation"]["errors"]))

            # 3-node cycle A -> B -> C -> A
            res3 = mgr.configure_rig_and_sockets(
                did,
                rig_type="CustomSkinned",
                bones=[
                    {"name": "BoneA", "parent": "BoneB"},
                    {"name": "BoneB", "parent": "BoneC"},
                    {"name": "BoneC", "parent": "BoneA"},
                ],
            )
            self.assertFalse(res3["validation"]["ok"])
            self.assertTrue(any(e.startswith("bone_hierarchy_cycle:") for e in res3["validation"]["errors"]))

    def test_workbench_malformed_inputs_return_error(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            amgr = AssetWorkbenchManager(tmp_path / "assets.json")
            did = amgr.create_asset_draft(name="Sword", dimensions=[0.5, 1.5, 0.2])["draftId"]

            bad_mat = amgr.update_material_profile(did, metallic="not_a_number")  # type: ignore[arg-type]
            self.assertFalse(bad_mat["ok"])

            bad_rig = amgr.configure_rig_and_sockets(did, bones=["not_a_dict"])  # type: ignore[list-item]
            self.assertFalse(bad_rig["ok"])

            vmgr = VfxWorkbenchManager(tmp_path / "vfx.json")
            vid = vmgr.create_vfx_preset(name="Slash", layers=[{"type": "particle", "params": {"rate": 10}}])["vfxId"]

            bad_tl = vmgr.configure_timeline(vid, duration_sec="bad")  # type: ignore[arg-type]
            self.assertFalse(bad_tl["ok"])

            bad_cue = vmgr.add_timeline_cue(vid, time_sec="bad", action_type="emit")  # type: ignore[arg-type]
            self.assertFalse(bad_cue["ok"])

            bad_ev = vmgr.bind_event_trigger(vid, event_type="OnHit", pool_size="bad")  # type: ignore[arg-type]
            self.assertFalse(bad_ev["ok"])

    def test_vfx_budget_clamps_negative_rate_and_lifetime(self):
        with tempfile.TemporaryDirectory() as td:
            vmgr = VfxWorkbenchManager(Path(td) / "vfx.json")
            vid = vmgr.create_vfx_preset(name="Fire", layers=[{"type": "particle", "params": {"rate": 10}}])["vfxId"]
            vmgr._state["presets"][vid]["layers"] = [
                {"id": "l1", "type": "particle", "enabled": True, "params": {"rate": 50.0, "lifetime": 1.0}},
                {"id": "l2", "type": "particle", "enabled": True, "params": {"rate": -100.0, "lifetime": 1.0}},
                {"id": "l3", "type": "particle", "enabled": True, "params": {"rate": 10.0, "lifetime": -5.0}},
            ]
            audit = vmgr.audit_vfx_budget(vid, target_platform="mobile")
            self.assertEqual(audit["estimatedActiveParticles"], 50.0)
            self.assertFalse(audit["ok"])

    def test_smalltalk_bypass_and_negation_word_boundary(self):
        info = classify_workflow_domain("你好，今天怎么样？")
        self.assertTrue(info.get("skipWorkflowPrompt"))
        self.assertEqual(build_domain_workflow_prompt(info, user_text="你好，今天怎么样？"), "")

        self.assertFalse(_kw_matches_text("ui", "build a tower"))
        self.assertFalse(_kw_matches_text("rig", "trigger an event"))
        self.assertFalse(_kw_matches_text("ai", "rain particle"))
        self.assertTrue(_kw_matches_text("ui", "fix ui layout"))

        snips = _match_skill_snippets("不要UI，不要弹窗，只聊聊天", engine_kind="roblox_studio")
        self.assertFalse(any("ui" in name.lower() for name, _ in snips))

    def test_cold_import_skips_heavy_modules(self):
        code = (
            "import sys; import gas.app; "
            "heavy = [m for m in ('cv2', 'onnxruntime') if m in sys.modules]; "
            "print(','.join(heavy))"
        )
        cp = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(cp.stdout.strip(), "", f"Unexpected eager imports: {cp.stdout.strip()}")

        import gas.engines.mcp_gateway as mg

        src = Path(mg.__file__).read_text(encoding="utf-8")
        self.assertNotIn("\nimport uvicorn\n", src)


if __name__ == "__main__":
    unittest.main()
