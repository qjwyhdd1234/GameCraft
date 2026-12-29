"""Exercise real local outputs and host goal matching with scripted model decisions."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_r5_r7_main_chain_runtime import _make_agent, _ScriptedNativeAdapter
from test_sprite2d_p0_gates import _knight_spec


class AssetCompletion(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent, _, _, self.pid, _, self.sid, _, self.root, _ = _make_agent(Path(tmp.name))
        adapter = _ScriptedNativeAdapter([
            [dict(type="tool_call", callId="load", name="tools__load", args=dict(domain="sprite2d")),
             dict(type="completed")],
            [dict(type="tool_call", callId="make", name="tools__call",
                  args=dict(tool="sprite.render_spec", argsJson=json.dumps(_knight_spec()))), dict(type="completed")],
            [dict(type="text", text="ok"), dict(type="completed")],
        ])
        await self.agent.run_turn(session_id=self.sid, user_text="make", mode="agent", allow_studio=False,
                                  tool_mode="native", provider_adapter=adapter)
        self.asset = adapter.submitted_results[-1].data
        self.path = self.root / self.asset["previewPath"]

    async def act(self, tool, args, goals):
        replies = iter([dict(kind="call", tool=tool, args=args, goals=goals, goalId=goals[0]["id"]),
                        dict(kind="finish", outcome="completed", message="done")])

        async def decide(*a, **kw):
            return dict(ok=True, text=json.dumps(next(replies)), reported_model="codex-test")

        with patch("gas.agent.models.run_local_cli_turn", new=decide):
            result = await self.agent.run_turn(session_id=self.sid, user_text=goals[0]["id"],
                    mode="agent", allow_studio=False, provider_override="cli_codex", model_override="codex-test")
        return result["status"], result.get("hostSummary")

    async def test_edit(self):
        old = self.path.read_bytes()
        aid = self.asset["assetId"]
        state, reason = await self.act("sprite.render_spec",
            dict(assetId=aid, baseVersion=self.asset["versionId"], palette={"plume":"#ffd700"}),
            [dict(id="color", target=aid, effect="modify")])
        self.assertNotEqual(self.path.read_bytes(), old)
        self.assertEqual(state, "completed", reason)

    async def test_undo(self):
        op = self.agent.journal.list_recent_operations(self.sid, self.pid, undoable_only=True)[0]["operationId"]
        state, reason = await self.act("operation.undo", dict(scope="operation", operationId=op),
                                     [dict(id="restore", target=op, effect="undo")])
        self.assertFalse(self.path.exists())
        self.assertEqual(state, "completed", reason)

    async def test_verify_still_missing(self):
        aid = self.asset["assetId"]
        state, reason = await self.act("sprite.render_spec",
            dict(assetId=aid, baseVersion=self.asset["versionId"], palette={"plume":"#ffd700"}),
            [dict(id="color", target=aid, effect="modify"), dict(id="preview",target="web", effect="verify")])
        self.assertEqual(state, "partial", reason)

    async def test_sprite_qa_cannot_satisfy_verify_goal(self):
        aid = self.asset["assetId"]
        sheet_rel = self.asset["outputPaths"]["atlasPath"]
        replies = iter([
            dict(
                kind="call",
                tool="sprite.render_spec",
                args=dict(assetId=aid, baseVersion=self.asset["versionId"], palette={"plume": "#ffd700"}),
                goals=[
                    dict(id="color", target=sheet_rel, effect="modify"),
                    dict(id="v_browser", target=sheet_rel, effect="verify"),
                ],
                goalId="color",
            ),
            dict(kind="call", tool="sprite.qa", args=dict(path=sheet_rel), goalId="v_browser"),
            dict(kind="finish", outcome="completed", message="done"),
        ])

        async def decide(*a, **kw):
            return dict(ok=True, text=json.dumps(next(replies)), reported_model="agy-test")

        with patch("gas.agent.models.run_local_cli_turn", new=decide):
            result = await self.agent.run_turn(
                session_id=self.sid,
                user_text="recolor and verify",
                mode="agent",
                allow_studio=False,
                provider_override="cli_agy",
                model_override="agy-test",
            )
        self.assertEqual(result["status"], "partial", result.get("hostSummary"))
        self.assertEqual(result["goalCoverage"], "incomplete")


class CliAgySpriteCompletionBoundaries(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent, _, _, self.pid, _, self.sid, _, self.root, _ = _make_agent(Path(tmp.name))
        (self.root / "index.html").write_text(
            '<!doctype html><html><body><div id="x">0</div></body></html>',
            encoding="utf-8",
        )

    async def _run_agy(self, script: list[dict], user_text: str):
        it = iter(script)

        async def decide(*a, **kw):
            return dict(ok=True, text=json.dumps(next(it)), reported_model="agy-test")

        with patch("gas.agent.models.run_local_cli_turn", new=decide):
            return await self.agent.run_turn(
                session_id=self.sid,
                user_text=user_text,
                mode="agent",
                allow_studio=False,
                provider_override="cli_agy",
                model_override="agy-test",
            )

    async def test_cli_agy_three_turn_retry_recolor_undo_all_completed(self):
        # Turn 1: initial sprite.render_spec fails INVALID_ARGUMENT -> retried same exportDir succeeds
        # -> project.patch index.html -> web.build -> web.verify (stubbed interaction_verified).
        bad_spec = dict(_knight_spec(), exportDir="assets/knight", frames=[{"name": "idle_0", "offsets": {"missing_layer": [0, 1]}}])
        good_spec = dict(_knight_spec(), exportDir="assets/knight")
        fake_verify_res = {
            "ok": True,
            "verified": True,
            "mutated": False,
            "status": "verified",
            "verifiedLevel": "interaction_verified",
            "entry": "index.html",
            "observedTarget": {"kind": "dom", "target": "#x", "matched": True},
            "artifactId": "web_test_art",
            "artifactDigest": "dig_test",
            "sourceRevision": "",
            "summary": "真实浏览器交互验证通过（interaction_verified）",
        }
        orig_web_invoke = None

        from gas.agent.runtime import project as proj_rt, web as web_rt
        from gas.engines.web.builder import _compute_source_revision

        orig_web_invoke = web_rt.invoke
        html_path = self.root / "index.html"
        html_ver = proj_rt._version(html_path.stat(), html_path.read_text(encoding="utf-8"))

        async def _stub_web_invoke(agent, name, args, ctx):
            if name == "web.verify":
                rev = _compute_source_revision(self.root)
                payload = {**fake_verify_res, "sourceRevision": rev, "data": {**fake_verify_res, "sourceRevision": rev}}
                return payload
            return await orig_web_invoke(agent, name, args, ctx)

        with patch("gas.agent.runtime.web.invoke", new=_stub_web_invoke):
            r1 = await self._run_agy(
                [
                    dict(
                        kind="call",
                        tool="sprite.render_spec",
                        args=bad_spec,
                        goals=[
                            dict(id="g_spr", target="assets/knight/sheet.png", effect="create"),
                            dict(id="g_html", target="index.html", effect="modify"),
                            dict(id="g_bld", target="index.html", effect="build"),
                            dict(id="g_ver", target="index.html", effect="verify"),
                        ],
                        goalId="g_spr",
                    ),
                    dict(kind="call", tool="sprite.render_spec", args=good_spec, goalId="g_spr"),
                    dict(
                        kind="call",
                        tool="project.patch",
                        args=dict(
                            path="index.html",
                            baseVersion=html_ver,
                            oldText='<div id="x">0</div>',
                            newText='<div id="x">1</div><img src="assets/knight/sheet.png">',
                        ),
                        goalId="g_html",
                    ),
                    dict(kind="call", tool="web.build", args={}, goalId="g_bld"),
                    dict(kind="call", tool="web.verify", args={"inputKey": "ArrowRight"}, goalId="g_ver"),
                    dict(kind="finish", outcome="completed", message="done turn 1"),
                ],
                "做像素骑士并验证",
            )
            self.assertEqual(r1["status"], "completed", (r1.get("hostSummary"), r1.get("reason"), r1.get("unsatisfiedGoals"), r1.get("unresolvedFailures")))
            tasks = self.agent.journal.list_tasks(self.sid, self.pid)
            self.assertTrue(tasks)
            self.assertEqual(tasks[0]["failedOps"], [])

            sheet_path = self.root / "assets" / "knight" / "sheet.png"
            v1_bytes = sheet_path.read_bytes()
            ops_t1 = self.agent.journal.list_recent_operations(self.sid, self.pid, undoable_only=True)
            spr_op = next(o for o in ops_t1 if o["tool"] == "sprite.render_spec")
            aid = spr_op["target"]
            from gas.engines.sprite2d import Sprite2DAssetStore
            store = Sprite2DAssetStore(self.agent.db.path.parent)
            v1_id = store.get_asset(aid)["versionId"]

            # Turn 2: in-place recolor targeting path assets/knight/sheet.png + build + verify -> completed
            r2 = await self._run_agy(
                [
                    dict(
                        kind="call",
                        tool="sprite.render_spec",
                        args=dict(assetId=aid, baseVersion=v1_id, palette={"plume": "#ffd700"}),
                        goals=[
                            dict(id="g_rec", target="assets/knight/sheet.png", effect="modify"),
                            dict(id="g_ver2", target="web", effect="verify"),
                        ],
                        goalId="g_rec",
                    ),
                    dict(kind="call", tool="web.build", args={}),
                    dict(kind="call", tool="web.verify", args={"inputKey": "ArrowRight"}, goalId="g_ver2"),
                    dict(kind="finish", outcome="completed", message="done turn 2"),
                ],
                "把头盔羽饰改亮金色",
            )
            self.assertEqual(r2["status"], "completed", (r2.get("hostSummary"), r2.get("reason"), r2.get("unsatisfiedGoals"), r2.get("unresolvedFailures")))
            self.assertNotEqual(sheet_path.read_bytes(), v1_bytes)

            # Turn 3: operation.undo targeting assets/knight/sheet.png + sprite.qa check + web.build + web.verify -> completed
            ops_t2 = self.agent.journal.list_recent_operations(self.sid, self.pid, undoable_only=True)
            recolor_op = next(o for o in ops_t2 if o["tool"] == "sprite.render_spec")["operationId"]
            r3 = await self._run_agy(
                [
                    dict(
                        kind="call",
                        tool="operation.undo",
                        args=dict(scope="operation", operationId=recolor_op),
                        goals=[
                            dict(id="g_undo", target="assets/knight/sheet.png", effect="undo"),
                            dict(id="g_qa", target="assets/knight/sheet.png", effect="check"),
                            dict(id="g_ver3", target="index.html", effect="verify"),
                        ],
                        goalId="g_undo",
                    ),
                    dict(kind="call", tool="sprite.qa", args=dict(path="assets/knight/sheet.png"), goalId="g_qa"),
                    dict(kind="call", tool="web.build", args={}),
                    dict(kind="call", tool="web.verify", args={"inputKey": "ArrowRight"}, goalId="g_ver3"),
                    dict(kind="finish", outcome="completed", message="done turn 3"),
                ],
                "撤回改色并复验",
            )
            self.assertEqual(r3["status"], "completed", (r3.get("hostSummary"), r3.get("reason"), r3.get("unsatisfiedGoals"), r3.get("unresolvedFailures")))
            self.assertEqual(sheet_path.read_bytes(), v1_bytes)

    async def test_cli_agy_qa_candidate_retry_and_deferred_create_completed(self):
        # Empty transparent frame triggers QA_FAILED with candidateId; retry with valid layers via symbolic create goal succeeds.
        empty_spec = {
            "title": "KnightHero",
            "width": 16,
            "height": 16,
            "palette": {"steel": "#8b9bb4"},
            "layers": [{"name": "body", "ops": []}],
        }
        good_spec = dict(_knight_spec(), title="KnightHero")
        r = await self._run_agy(
            [
                dict(
                    kind="call",
                    tool="sprite.render_spec",
                    args=empty_spec,
                    goals=[dict(id="g_make", target="knight_sprite", effect="create")],
                    goalId="g_make",
                ),
                dict(kind="call", tool="sprite.render_spec", args=good_spec, goalId="g_make"),
                dict(kind="finish", outcome="completed", message="created knight"),
            ],
            "做一个像素骑士",
        )
        self.assertEqual(r["status"], "completed", (r.get("hostSummary"), r.get("reason"), r.get("unsatisfiedGoals"), r.get("unresolvedFailures")))
        self.assertEqual(self.agent.journal.list_tasks(self.sid, self.pid)[0]["failedOps"], [])

    async def test_unrelated_sprite_failure_not_cleared_by_different_sprite(self):
        bad_a = dict(_knight_spec(), title="SpriteA", exportDir="assets/a", frames=[{"name": "f0", "offsets": {"nope": [1, 0]}}])
        good_b = dict(_knight_spec(), title="SpriteB", exportDir="assets/b")
        r = await self._run_agy(
            [
                dict(kind="call", tool="sprite.render_spec", args=bad_a),
                dict(kind="call", tool="sprite.render_spec", args=good_b),
                dict(kind="finish", outcome="completed", message="done"),
            ],
            "做 A 和 B 两个精灵",
        )
        self.assertEqual(r["status"], "partial", r.get("hostSummary"))
        self.assertEqual(len(self.agent.journal.list_tasks(self.sid, self.pid)[0]["failedOps"]), 1)
        self.assertEqual(self.agent.journal.list_tasks(self.sid, self.pid)[0]["failedOps"][0]["target"], "assets/a")
