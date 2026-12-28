"""Platform and time boundaries. Uses real config storage, no remote model."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from gas.agent.runtime import context_budget, project, tools
from gas.agent.runtime.contracts import Decision
from gas.agent.runtime.loop import _compact_prompt_payload, serialize_model_payload, _receipt_window, _receipt_answer
from gas.agent.runtime.providers import Provider
from gas.config import ConfigStore


class WebProjectHandoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.source = self.base / "current"
        self.source.mkdir()
        self.file = self.source / "authored.lua"
        self.file.write_bytes(b"return 5\n")
        self.store = ConfigStore(self.base / "state" / "config.json")
        self.old = self.store.add_project(str(self.source), "Original", "roblox")
        self.pid = self.old["activeProjectId"]

    def test_separate_empty_folder_and_duplicate_activation_guard(self):
        new = self.store.new_web_project(self.pid)
        current = self.store.get_project()
        self.assertEqual(current["kind"], "web")
        self.assertEqual(self.store.get_project(self.pid), self.old["projects"][0])
        self.assertNotEqual(new["activeProjectId"], self.pid)
        self.assertEqual(list(Path(current["root"]).iterdir()), [])
        self.assertEqual(self.file.read_bytes(), b"return 5\n")
        self.assertEqual(list(self.source.iterdir()), [self.file])
        with self.assertRaises(ValueError):
            self.store.new_web_project(self.pid)
        self.assertEqual(len(list((self.base / "state/projects").iterdir())), 1)
        self.assertEqual(self.store.get_project(), current)

    def test_never_place_new_game_under_a_registered_root(self):
        active = self.store.add_project(str(self.base), "Parent", "roblox")
        with self.assertRaises(ValueError):
            self.store.new_web_project(active["activeProjectId"])
        self.assertFalse((self.base / "state/projects").exists())

    def test_engine_hint_only_in_clarification(self):
        note = {"kind": "clarify", "message": "切换平台？", "suggestedEngine": "web"}
        self.assertEqual(Decision.parse(json.dumps(note)).suggestedEngine, "web")
        for invalid in ("", "WEB", None, [], "shell"):
            with self.assertRaises(ValueError):
                Decision.parse(json.dumps(dict(note, suggestedEngine=invalid)))
        for kind in ("call", "finish", "observe", "propose"):
            with self.assertRaises(ValueError):
                Decision.parse(json.dumps(dict(note, kind=kind)))

    def test_catalog_and_file_boundaries_match_before_and_after_compaction(self):
        for engine in ("web", "roblox"):
            ctx = dict(engineKind=engine, mode="agent")
            reg = tools.registry(ctx)
            self.assertEqual("web.build" in reg, engine == "web")
            for ext in (".html", ".js", ".css", ".lua", ".luau", ".txt", ".exe"):
                enabled = ext in project.create_extensions(ctx)
                self.assertEqual(project._stage_allowed_ext("create", "main"+ext, ctx), enabled)
                self.assertEqual(ext in reg["project.create"][0], enabled)
            self.assertNotIn("project.create", tools.registry(dict(ctx, mode="ask")))
            defs = context_budget.compact_tools_equivalent(reg)["tools"]
            for user in ("网页版", "做个 Roblox 关卡", "不要动"):
                payload, _ = _compact_prompt_payload(dict(engineKind=engine, tools=defs, user=user))
                wire = json.loads(serialize_model_payload(payload))
                self.assertEqual((wire["engineKind"], wire["user"]), (engine, user))
                self.assertEqual(wire["tools"], defs)

    def test_cli_planning_respects_remaining_turn_deadline(self):
        client = Provider({}, "cli_codex", "gpt-6.3-astra", "xhigh")
        client.turn_deadline = time.monotonic() + 398
        self.assertGreater(client.planning_seconds(), 150)
        self.assertLess(client.planning_seconds(), 398)
        client.turn_deadline = time.monotonic() + 70
        self.assertLessEqual(client.planning_seconds(), 66)
        client.turn_deadline = time.monotonic() + 10
        with self.assertRaises(TimeoutError):
            client.planning_seconds()

    def test_real_initialization_emits_current_entry_and_count(self):
        import asyncio
        from gas.agent.runtime import web
        config = self.store.new_web_project(self.pid)
        pid = config["activeProjectId"]
        root = Path(self.store.get_project()["root"])
        events = []
        web.set_web_event_broadcaster(events.append)
        self.addCleanup(web.set_web_event_broadcaster, None)
        result = asyncio.run(web.invoke(None, "web.initialize", {}, {
            "projectId": pid, "root": root, "projectRoot": str(root), "engineKind": "web",
        }))
        self.assertTrue(result["ok"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["projectId"], pid)
        state = events[0]["state"]
        self.assertTrue(state["hasIndexHtml"])
        self.assertTrue((root / "index.html").is_file())
        self.assertEqual(state["fileCount"], len([p for p in root.rglob("*") if p.is_file()]))
        self.assertFalse(state["running"])

    def test_bounded_receipt_window_after_long_decision(self):
        # The real slow turn reached its next decision at 405.89s.
        writes = [{"tool": "project.commit_stage"}]
        for elapsed, ops, used, cli, allowed in [
            (405.89, writes, False, True, True), (405.89, [], False, True, False),
            (405.89, writes, True, True, False), (405.89, writes, False, False, False),
            (310, writes, False, True, False), (420, writes, False, True, False),
        ]:
            self.assertEqual(_receipt_window(elapsed, ops, used=used, cli=cli), allowed)
        for raw in (
            {"kind": "call", "tool": "project.create", "args": {}},
            {"kind": "observe", "calls": [{"tool": "project.list", "args": {}}]},
            {"kind": "clarify", "message": "more?"},
            {"kind": "finish", "message": "ok", "taskId": "different"},
        ):
            self.assertFalse(_receipt_answer(Decision.parse(json.dumps(raw))))
        self.assertTrue(_receipt_answer(Decision.parse('{"kind":"finish","message":"finished"}')))
