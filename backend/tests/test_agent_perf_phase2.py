"""Regression probes for long-running agent sessions and static catalog reuse."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gas.agent.runtime import context_budget, loop, tasks
from gas.agent.runtime.turn_transport import TurnTransport
from gas.agent.runtime.contracts import infer_read_query_key
from gas.agent.runtime.native_tool_schema import _compact_schema_to_json_schema


class TaskWindowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.task = dict(id="t", project="p", session="s", version=7, status="active",
                         failedOps=[dict(callId=f"f{i}", target="p.txt", summary="x"*300,
                                         errorCode="STALE", tool="project.patch", args={"raw":"SENSITIVE"},
                                         undoToken="SENSITIVE") for i in range(1000)],
                         completedOps=[dict(callId=f"c{i}", undoToken="SENSITIVE") for i in range(100)],
                         goals=[dict(id=f"g{i}", target=f"{i}.txt", effect="write",
                                     status="active" if i == 0 else "superseded") for i in range(100)])
        self.ctx = dict(projectId="p", sessionId="s")
        self.agent = SimpleNamespace(journal=SimpleNamespace(
            get_task=lambda tid, session, project: self.task if (tid,session,project)==("t","s","p") else None,
            get_active_task=lambda sid,pid: self.task))

    async def inspect(self, **args):
        return await tasks.invoke(self.agent, "task.inspect", args, self.ctx)

    async def test_bounded_projection_keeps_original_for_host_and_marks_omissions(self):
        view = loop._task_prompt_view(self.task)
        self.assertLess(len(json.dumps(view)), 11500)
        self.assertEqual(view["failedCount"], 1000)
        self.assertTrue(view["failedOpsTruncated"])
        self.assertTrue(view["goalsTruncated"])
        self.assertIn("g0", [g["id"] for g in view["goals"]])
        self.assertEqual(view["failedOps"][-1]["callId"], "f999")
        self.assertTrue(view["completedOps"][-1]["undoable"])
        self.assertNotIn("SENSITIVE", json.dumps(view))
        for res in (await self.inspect(), tasks._ok("done", self.task, "resume")):
            self.assertFalse(loop.summarize(res).get("truncated"))
            self.assertEqual(res["data"]["task"]["failedCount"], 1000)
            self.assertNotIn("SENSITIVE", json.dumps(res))
        self.assertEqual(len(self.task["failedOps"]), 1000)
        self.assertEqual(self.task["completedOps"][0]["undoToken"], "SENSITIVE")

    async def test_explicit_pages_survive_model_summary_without_gaps(self):
        for section, key in (("failedOps","callId"), ("completedOps","callId"), ("goals","id")):
            seen = []
            while True:
                page = loop.summarize(await self.inspect(taskId="t", section=section,
                                                         offset=len(seen), expectedVersion=7))
                self.assertTrue(page["ok"], page.get("summary"))
                self.assertNotIn("SENSITIVE", json.dumps(page))
                data = page["data"]
                seen.extend(r[key] for r in data["task"][section])
                if not data["hasMore"]:
                    break
                self.assertEqual(data["nextOffset"], len(seen))
                self.assertTrue(data["task"][section])
            self.assertEqual(seen, [row[key] for row in self.task[section]])
        schema = _compact_schema_to_json_schema(tasks.SCHEMAS["task.inspect"])
        self.assertTrue({"section","offset","expectedVersion"} <= schema["properties"].keys())

    async def test_nested_background_and_mixed_session_rows_are_not_forwarded(self):
        self.task["backgroundSummary"] = {"pendingItems": ["x"*300]*50, "custom": "SENSITIVE"}
        self.task["failedOps"][-1] = dict(sessionId="other", target="SENSITIVE")
        self.task["completedOps"][-1] = dict(projectId="other", target="SENSITIVE")
        for result in (loop._task_prompt_view(self.task), await self.inspect(),
                       await self.inspect(taskId="t", section="failedOps", offset=999, expectedVersion=7),
                       await self.inspect(taskId="t", section="completedOps", offset=99, expectedVersion=7)):
            self.assertNotIn("SENSITIVE", json.dumps(result))
            self.assertLess(len(json.dumps(result)), 12000)

    async def test_long_identifiers_are_never_prefixes_and_detail_can_restore(self):
        target = "path/" + "Y"*800
        self.task["failedOps"][-1]["target"] = target
        latest = loop._task_prompt_view(self.task)["failedOps"][-1]
        self.assertNotIn("target", latest)
        self.assertIn("target", latest["omittedFields"])
        result = await self.inspect(taskId="t", section="failedOps", offset=999, expectedVersion=7)
        self.assertEqual(result["data"]["task"]["failedOps"][0]["target"], target)

    def test_pages_are_separate_query_identities(self):
        args = dict(taskId="t", section="failedOps", offset=0, expectedVersion=7)
        keys = [infer_read_query_key("task.inspect", {**args, **change}, {})
                for change in ({}, {"offset":2}, {"section":"goals"}, {"taskId":"u"}, {"expectedVersion":8})]
        self.assertEqual(len(set(keys)), 5)

    async def test_stale_invalid_and_foreign_pages_never_disclose_content(self):
        args = dict(taskId="t", section="failedOps", offset=0, expectedVersion=7)
        for override in (dict(expectedVersion=6), dict(scope="project"), dict(taskId=""),
                         dict(section="other"), dict(offset=-1), dict(offset=True), dict(offset=1001)):
            self.assertFalse((await self.inspect(**{**args, **override}))["ok"])
        self.ctx["sessionId"] = "other"
        self.assertFalse((await self.inspect(**args))["ok"])


class CatalogTest(unittest.TestCase):
    def setUp(self):
        context_budget._verified_catalog.cache_clear()
        self.addCleanup(context_budget._verified_catalog.cache_clear)

    def test_cache_only_verified_descriptions_isolated_by_permission_and_schema(self):
        reg = {"qa.read": ("{path:string} read", object())}
        with patch.object(context_budget, "compact_tools_equivalent",
                          wraps=context_budget.compact_tools_equivalent) as verify:
            first = context_budget.render_public_catalog(reg)
            first.clear()
            self.assertIn("qa.read", context_budget.render_public_catalog({"qa.read": (reg["qa.read"][0], None)}))
            self.assertEqual(verify.call_count, 1)
            self.assertEqual(context_budget.render_public_catalog({}), {})
            self.assertIn("limit", context_budget.render_public_catalog({"qa.read": ("{limit:int} read", None)})["qa.read"])
            self.assertEqual(verify.call_count, 3)

    def test_unverified_catalog_cannot_be_cached(self):
        reg = {"qa.bad": ("{path:string} read", object())}
        with patch.object(context_budget, "compact_tools_equivalent",
                          return_value={"equivalent":False, "tools":{"qa.bad":"bad"}}) as verify:
            for _ in range(2):
                self.assertEqual(context_budget.render_public_catalog(reg)["qa.bad"], reg["qa.bad"][0])
            self.assertEqual(verify.call_count, 2)


class PlannerTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_share_unchanged_versioned_task_after_read(self):
        planner = TurnTransport("p", "s")
        task = dict(id="t", version=1, title="first", failedOps=["X"*4000])
        base = dict(user="same", tools={"project.list":"x"*15000}, task=task)
        await planner.prepare("sys", json.dumps(base), "binding")
        planner.process = SimpleNamespace(returncode=None)
        lead, delta, _ = await planner.prepare("sys", json.dumps(dict(base, results=[1])), "binding")
        self.assertIn("task", lead)
        self.assertNotIn("task", json.loads(delta))
        for new in (dict(task, title="different"), dict(task, version=2), {}, {}):
            _, delta, _ = await planner.prepare("sys", json.dumps(dict(base, task=new)), "binding")
            self.assertEqual(json.loads(delta)["task"], new)
