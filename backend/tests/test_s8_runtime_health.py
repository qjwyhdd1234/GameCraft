"""S8. Bound replay without evicting the live observation, task or permissions."""
import json
from types import SimpleNamespace
import unittest

from gas.agent.runtime import loop
from gas.agent.runtime.turn_transport import TurnTransport
from gas.agent.runtime_policy import AgentRuntimePolicy


def batch(n):
    return [dict(tool="project.read_range", ok=True, path="level.txt", version="v1",
                 startLine=i, endLine=i, nextCursor=str(i+1), content=str(i)+"r"*12000)
            for i in range(n)]


def render(rows, batch_size=4, provider="cli_agy"):
    base=dict(results=rows, user="从这里继续，不覆盖文件。", tools={"project.read_range":"{}"},
              steering=["确认后再写"], files=["map.txt"], lockedObjects=["settings"])
    return loop._budget_step_payload(dict(base),base,AgentRuntimePolicy().clamp(),
        SimpleNamespace(provider=provider,model="gemini-4-neon-xhigh"),latest_batch_size=batch_size)


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    def test_bound_replay(self):
        for provider in ("cli_agy","cli_codex"):
            rows=batch(46)
            out=render(rows,provider=provider)
            p=out["payload"]
            self.assertLess(len(json.dumps(p)),120000)
            self.assertEqual(p["results"][-4:],rows[-4:])
            self.assertEqual(len(rows[0]["content"]),12001)
            for k in ("path","version","startLine","endLine","nextCursor"):
                self.assertEqual(p["results"][0][k],rows[0][k])
            self.assertEqual(p["lockedObjects"],["settings"])
            self.assertEqual(p["steering"],["确认后再写"])
            self.assertTrue(out["budget"]["compactionActions"])
    def test_small_request_and_receipts_intact(self):
        rows=batch(4)
        self.assertEqual(render(rows)["payload"]["results"],rows)
        proof=[dict(tool="project.create",ok=True,mutated=True,verified=True,version="v2",path="t"),
               dict(tool="project.read",ok=False,errorCode="permission",summary="not allowed"),
               dict(tool="project.search",stale=True,modifiedExternally=True)]
        self.assertEqual(render(proof+batch(24))["payload"]["results"][:3],proof)
    async def test_incremental_archival_never_echoes_previous_pages(self):
        tr=TurnTransport("p","s")
        before=batch(10)
        await tr.prepare("sys",json.dumps({"tools":{},"results":before}),"agy")
        tr.process=SimpleNamespace(returncode=None)
        now=render(batch(11))["payload"]["results"]
        _,body,_=await tr.prepare("sys",json.dumps({"tools":{},"results":now}),"agy")
        out=json.loads(body)
        self.assertIn("resultsUpdates",out)
        self.assertLess(len(body),20000)
        self.assertEqual(out["resultsDelta"],now[-1:])
        self.assertNotIn("results",out)
    def test_error_reuse_restricted_to_side_effect_free_local_reads(self):
        self.assertTrue(loop._keep_read_planner("project.read_range",dict(ok=False,errorCode="NOT_FOUND",mutated=False)))
        self.assertFalse(loop._keep_read_planner("project.read",dict(ok=False,errorCode="ACCESS_DENIED",mutated=False)))
        for tool,r in [("scene.inspect",{}),("project.patch",{}),("project.read",{"mutated":True}),
                       ("project.read",{"status":"unknown"}),("project.read",{"requiresApproval":True})]:
            self.assertFalse(loop._keep_read_planner(tool,dict({"ok":False},**r)))
