"""Batch 3.0 Round 2.1 regression tests: A0 build identity pinning, A3 budget/context control,
scene.overview targetAcquisition guidance, and exploratory read failure propagation."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from gas import app as app_mod
from gas.agent.runtime import loop as loop_mod, scene as scene_mod
from gas.agent.runtime.contracts import Binding
from gas.agent.runtime.journal import Journal
from gas.agent.runtime_policy import AgentRuntimePolicy
from gas.config import ConfigStore
from gas.db import StudioDB


class _FakeRulesStore:
    def build_prompt_block(self, **_kw):
        return "", []


class _FakeSteerBroker:
    def drain(self, _sid):
        return []

    def has_pending(self, _sid):
        return False


class _FakeUsageLedger:
    def record_turn(self, *_a, **_kw):
        return None


class _FakeClient:
    def __init__(self, responses: list[dict], *, tokens_per_call: int = 500):
        self.responses = list(responses)
        self.prompts: list[dict] = []
        self.tokens_per_call = tokens_per_call
        self.binding = Binding(provider="cli_antigravity", model="gemini-helium-high", effort="high")

    def supports_images(self) -> bool:
        return True

    async def ask(self, system: str, prompt: str, images=()):
        self.prompts.append(json.loads(prompt))
        if not self.responses:
            text = json.dumps({"kind": "finish", "message": "done", "outcome": "answer"})
        else:
            text = json.dumps(self.responses.pop(0), ensure_ascii=False)
        return {
            "text": text,
            "usage": {
                "input_tokens": self.tokens_per_call // 2,
                "output_tokens": self.tokens_per_call // 2,
                "total_tokens": self.tokens_per_call,
            },
            "resolved_model": "gemini-helium-high",
        }


class _FakePolicyStore:
    def __init__(self, policy: AgentRuntimePolicy):
        self._policy = policy

    def load(self) -> AgentRuntimePolicy:
        return self._policy


class _FakeStudioBridge:
    def __init__(self, overview_payload: dict | None = None):
        self.overview_payload = overview_payload or {
            "ok": True,
            "root": "Workspace",
            "totalInstances": 4,
            "items": [{"name": "Lantern", "className": "Model", "path": "Workspace.Lantern"}],
        }

    async def list_studios(self, **_kw):
        return [
            {
                "id": "studio-test-1",
                "mode": "Edit",
                "file": "QA.rbxlx",
                "name": "QA",
                "placeName": "QA",
                "connected": True,
                "reachable": True,
                "lastSeen": 9999999999,
            }
        ]

    async def execute_luau(self, script: str, **_kw):
        m = re.search(r"JSONDecode\(\[=*\[(.*?)\]=*\]\)", script, re.S)
        assert m is not None, f"unexpected script: {script[:120]}"
        payload = json.loads(m.group(1))
        req = payload["request"]
        if payload.get("op") == "bind":
            return {"ok": True, "request": req, "identity": {"place": "QA", "token": "id1"}, "selection": []}
        if payload.get("op") == "overview":
            return {**self.overview_payload, "request": req}
        return {"ok": True, "request": req}


def _make_agent(tmp: Path, policy: AgentRuntimePolicy | None = None):
    db = StudioDB(tmp / "db.sqlite3")
    proj_dir = tmp / "proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "main.lua").write_text("print('hi')\n", encoding="utf-8")
    proj = {"id": "proj_test_1", "name": "TestProj", "path": str(proj_dir)}
    cfg = SimpleNamespace(get_project=lambda _pid: proj)
    sess = db.create_session(proj["id"], title="t")
    journal = Journal(db)
    agent = SimpleNamespace(
        data_dir=tmp,
        db=db,
        config_store=cfg,
        journal=journal,
        rules_store=_FakeRulesStore(),
        policy_store=_FakePolicyStore(policy or AgentRuntimePolicy()),
        usage_ledger=_FakeUsageLedger(),
        steer_broker=_FakeSteerBroker(),
        studio_bridge=_FakeStudioBridge(),
        running={},
    )
    return agent, proj["id"], sess["id"]


class TestR21ReliabilityAndBudget(unittest.TestCase):
    def test_a0_running_build_identity_pinned_on_same_version_replace(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            build_info = tmp / "build_info.json"
            build_info.write_text(
                json.dumps({"gitSha": "aaaa111", "gitDirty": False, "buildTime": "2026-12-24T00:00:00Z"}),
                encoding="utf-8",
            )
            (tmp / "version.json").write_text(
                json.dumps({"version": app_mod.__version__}),
                encoding="utf-8",
            )
            orig_stat = os.stat
            cur_fake = {"stat": SimpleNamespace(st_ino=1001, st_size=50000)}

            def _selective_stat(path, *a, **kw):
                if str(path) == str(sys.executable):
                    return cur_fake["stat"]
                return orig_stat(path, *a, **kw)

            with (
                patch.object(sys, "_MEIPASS", str(tmp), create=True),
                patch("gas.app.os.stat", side_effect=_selective_stat),
                patch("gas.app.bundle_root", return_value=tmp),
                patch("gas.app.plistlib.load", return_value={"CFBundleShortVersionString": app_mod.__version__}),
            ):
                app = app_mod.create_app()
                client = TestClient(app)
                h1 = client.get("/api/health").json()
                self.assertEqual(h1["buildSha"], "aaaa111")
                self.assertEqual(h1["diskBuildSha"], "aaaa111")
                self.assertEqual(h1["executableInode"], 1001)
                self.assertEqual(h1["diskExecutableInode"], 1001)
                self.assertTrue(bool(h1.get("startedAt")))
                self.assertFalse(h1["versionMismatch"])
                self.assertFalse(h1["restartRecommended"])

                # Simulate same-version overwrite on disk (new gitSha and new binary inode/size)
                build_info.write_text(
                    json.dumps({"gitSha": "bbbb222", "gitDirty": False, "buildTime": "2026-12-24T01:00:00Z"}),
                    encoding="utf-8",
                )
                cur_fake["stat"] = SimpleNamespace(st_ino=2002, st_size=50500)
                h2 = client.get("/api/health").json()
                self.assertEqual(h2["buildSha"], "aaaa111")
                self.assertEqual(h2["diskBuildSha"], "bbbb222")
                self.assertEqual(h2["executableInode"], 1001)
                self.assertEqual(h2["diskExecutableInode"], 2002)
                self.assertEqual(h2["executableSize"], 50000)
                self.assertEqual(h2["diskExecutableSize"], 50500)
                self.assertTrue(h2["versionMismatch"])
                self.assertTrue(h2["restartRecommended"])
                self.assertIn("aaaa111", str(h2["versionDiagnostic"]))
                self.assertIn("bbbb222", str(h2["versionDiagnostic"]))

    def test_scene_overview_attaches_target_acquisition_guidance(self):
        bridge = _FakeStudioBridge()
        ctx = {
            "projectId": "p1",
            "sessionId": "s1",
            "studioId": "studio-test-1",
            "studioFile": "QA.rbxlx",
            "studioTarget": {"file": "QA.rbxlx", "name": "QA", "placeName": "QA", "placeId": None, "universeId": None},
            "sceneIdentity": {"place": "QA", "token": "id1"},
            "sceneSelection": [],
            "selection": [],
            "context_ok": lambda: True,
        }
        sc = scene_mod._Scene(bridge, ctx)
        res = asyncio.run(sc.overview({"root": "Workspace"}))
        self.assertTrue(res["ok"])
        ta = res["data"].get("targetAcquisition")
        self.assertIsInstance(ta, dict)
        self.assertTrue(ta["readOnly"])
        self.assertFalse(ta["issuesTargetRef"])
        self.assertGreaterEqual(len(ta["methods"]), 2)
        self.assertGreaterEqual(len(ta["rules"]), 3)

    def test_summarize_and_compact_prompt_control_tool_result_bloat(self):
        huge = {
            "ok": True,
            "summary": "big overview",
            "data": {
                "targetAcquisition": {"readOnly": True, "issuesTargetRef": False},
                "items": [{"name": f"Part_{i}", "payload": "x" * 200} for i in range(120)],
            },
        }
        s = loop_mod.summarize(huge)
        self.assertTrue(s.get("truncated"))
        self.assertLessEqual(len(s.get("excerpt", "")), 6000)
        self.assertEqual(s["data"]["targetAcquisition"]["issuesTargetRef"], False)

        results = [{"tool": "scene.overview", "ok": True, "summary": f"r{i}", "data": {"blob": "y" * 2000}} for i in range(6)]
        compact, _bd = loop_mod._compact_prompt_payload({"results": results, "user": "hi"})
        self.assertTrue(compact["results"][0].get("compacted"))
        self.assertNotIn("blob", compact["results"][0].get("data", {}))
        self.assertFalse(compact["results"][-1].get("compacted", False))
        self.assertIn("blob", compact["results"][-1]["data"])

    def test_a3_budget_awareness_read_dedup_and_invalidation(self):
        with tempfile.TemporaryDirectory() as td:
            agent, pid, sid = _make_agent(Path(td))
            call_counts = {"read": 0, "list": 0, "write": 0}

            async def fake_execute(_agent, ctx, dec, _registry, _step):
                ctx["callId"] = f"call_{call_counts['read']}_{call_counts['list']}_{call_counts['write']}"
                if dec.tool == "project.read":
                    call_counts["read"] += 1
                    return {"ok": True, "verified": True, "mutated": False, "summary": "read main.lua", "content": "print(1)", "data": {"path": "main.lua"}}
                if dec.tool == "project.list":
                    call_counts["list"] += 1
                    return {"ok": True, "verified": True, "mutated": False, "summary": "listed", "data": {"files": ["main.lua"]}}
                if dec.tool == "project.write":
                    call_counts["write"] += 1
                    return {
                        "ok": True,
                        "verified": True,
                        "mutated": True,
                        "summary": "wrote main.lua",
                        "target": "main.lua",
                        "effect": "modify",
                        "undoToken": "u1",
                        "data": {"path": "main.lua"},
                    }
                return {"ok": True, "verified": True, "mutated": False, "summary": "ok"}

            client = _FakeClient(
                [
                    {"kind": "observe", "tool": "project.read", "args": {"path": "main.lua"}},
                    {"kind": "observe", "tool": "project.read", "args": {"path": "main.lua"}},  # should hit in-turn cache
                    {"kind": "observe", "tool": "project.list", "args": {}},  # live directory listing never cached
                    {"kind": "observe", "tool": "project.list", "args": {}},
                    {"kind": "call", "tool": "project.write", "args": {"path": "main.lua", "content": "print(2)"}},
                    {"kind": "observe", "tool": "project.read", "args": {"path": "main.lua"}},  # cache invalidated after write
                    {"kind": "finish", "message": "done", "outcome": "completed"},
                ]
            )

            def fake_resolve(_agent, req):
                return (
                    {
                        "projectId": pid,
                        "sessionId": sid,
                        "requestId": req["request_id"],
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "allowStudio": False,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "dataDir": str(agent.data_dir),
                        "context_ok": lambda: True,
                    },
                    client,
                )

            with (
                patch("gas.agent.runtime.intake.resolve", side_effect=fake_resolve),
                patch("gas.agent.runtime.transactions.execute", side_effect=fake_execute),
                patch(
                    "gas.agent.runtime.tools.registry",
                    return_value={"project.read": ("read", None), "project.list": ("list", None), "project.write": ("write", None)},
                ),
            ):
                res = asyncio.run(loop_mod.run(agent, {"user_text": "check and edit", "request_id": "req-dedup"}))

            self.assertEqual(res["status"], "completed")
            # 1st read executes, 2nd hits cache, write invalidates, 3rd read executes => 2 actual calls
            self.assertEqual(call_counts["read"], 2)
            # project.list is intentionally non-cacheable (A2 freshness contract)
            self.assertEqual(call_counts["list"], 2)
            self.assertEqual(call_counts["write"], 1)
            # Budget awareness injected into every model prompt
            self.assertIn("budget", client.prompts[0])
            self.assertEqual(client.prompts[0]["budget"]["step"], 1)
            self.assertEqual(client.prompts[0]["budget"]["maxSteps"], 16)

    def test_cache_distinguishes_file_ranges(self):
        self._check_paging_cache(False)

    def test_cache_distinguishes_scene_pages_in_batches(self):
        self._check_paging_cache(True)

    def _check_paging_cache(self, batch):
        with tempfile.TemporaryDirectory() as td:
            agent, pid, sid = _make_agent(Path(td))
            tool = "scene.inspect" if batch else "project.read_range"
            first = {"view": "parts"} if batch else {"path": "main.lua", "startLine": 1, "endLine": 1}
            second = {**first, "cursor": "page-2"} if batch else {**first, "startLine": 2, "endLine": 2}
            calls = []

            def observe(args):
                item = {"tool": tool, "args": args}
                if batch:
                    return {"kind": "observe", "calls": [item, {"tool": "project.list", "args": {}}]}
                return {"kind": "observe", **item}

            client = _FakeClient(
                [
                    observe(first),
                    observe(second),
                    observe(second),
                    {"kind": "finish", "message": "done", "outcome": "answer"},
                ]
            )
            ctx = dict(
                projectId=pid,
                sessionId=sid,
                requestId="req-pages",
                mode="agent",
                origin="chat",
                worker=False,
                allowStudio=batch,
                selection=[],
                selectionDetails=[],
                focusedPartPaths=[],
                modelContext={},
                dataDir=str(agent.data_dir),
                context_ok=lambda: True,
            )
            registry = {tool: ("read", None), "project.list": ("list", None)}

            async def execute(_agent, context, dec, _registry, _step):
                if dec.tool == tool:
                    calls.append(dec.args)
                return dict(
                    ok=True,
                    verified=True,
                    mutated=False,
                    summary="next-page" if dec.args == second else "initial-page",
                )

            with (
                patch("gas.agent.runtime.intake.resolve", return_value=(ctx, client)),
                patch("gas.agent.runtime.tools.registry", return_value=registry),
                patch("gas.agent.runtime.transactions.execute", side_effect=execute),
            ):
                asyncio.run(loop_mod.run(agent, {"user_text": "read both", "request_id": "req-pages"}))
            summaries = [
                [r["summary"] for r in p["results"] if r.get("tool") == tool][-1]
                for p in client.prompts[1:]
            ]
            self.assertIn("next-page", summaries[1], summaries)
            self.assertIn("next-page", summaries[2], summaries)
            self.assertEqual(calls, [first, second])

    def test_a3_structured_budget_exhaustion_without_fabricated_reply(self):
        with tempfile.TemporaryDirectory() as td:
            policy = AgentRuntimePolicy(max_steps_per_turn=2, max_tokens_per_turn=250000)
            agent, pid, sid = _make_agent(Path(td), policy=policy)

            async def fake_execute(_agent, ctx, dec, _registry, _step):
                ctx["callId"] = "c1"
                return {"ok": True, "verified": True, "mutated": False, "summary": "inspected script", "target": "ScriptA"}

            client = _FakeClient(
                [
                    {"kind": "observe", "tool": "script.inspect", "args": {"path": "ServerScriptService.ScriptA"}},
                    {"kind": "observe", "tool": "script.inspect", "args": {"path": "ServerScriptService.ScriptB"}},
                ]
            )

            def fake_resolve(_agent, req):
                return (
                    {
                        "projectId": pid,
                        "sessionId": sid,
                        "requestId": req["request_id"],
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "allowStudio": False,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "dataDir": str(agent.data_dir),
                        "context_ok": lambda: True,
                    },
                    client,
                )

            with (
                patch("gas.agent.runtime.intake.resolve", side_effect=fake_resolve),
                patch("gas.agent.runtime.transactions.execute", side_effect=fake_execute),
                patch("gas.agent.runtime.tools.registry", return_value={"script.inspect": ("inspect", None)}),
            ):
                res = asyncio.run(loop_mod.run(agent, {"user_text": "debug", "request_id": "req-budget"}))

            self.assertEqual(res["status"], "blocked")
            self.assertIsNone(res["assistantMessage"])
            self.assertIsNotNone(res["systemMessage"])
            br = res["operationReceipt"].get("budgetReport")
            self.assertIsInstance(br, dict)
            self.assertEqual(br["stopReason"], "step_budget")
            self.assertTrue(bool(br["checkedItems"]))
            self.assertIn("playtest.control", br["nextStep"])

    def test_exploratory_read_failure_propagation_four_run_turn_cases(self):
        async def _run_case(req_id: str, decisions: list[dict], tool_outcomes: list[dict]):
            with tempfile.TemporaryDirectory() as td:
                agent, pid, sid = _make_agent(Path(td))
                idx = {"n": 0}

                async def fake_execute(_agent, ctx, dec, _registry, _step):
                    i = idx["n"]
                    idx["n"] += 1
                    ctx["callId"] = f"c_{req_id}_{i}"
                    return dict(tool_outcomes[i])

                client = _FakeClient(decisions)

                def fake_resolve(_agent, req):
                    return (
                        {
                            "projectId": pid,
                            "sessionId": sid,
                            "requestId": req["request_id"],
                            "mode": "agent",
                            "origin": "chat",
                            "worker": False,
                            "allowStudio": False,
                            "selection": [],
                            "selectionDetails": [],
                            "focusedPartPaths": [],
                            "modelContext": {},
                            "dataDir": str(agent.data_dir),
                            "context_ok": lambda: True,
                        },
                        client,
                    )

                reg = {
                    "scene.capture": ("cap", None),
                    "scene.inspect": ("ins", None),
                    "scene.patch": ("patch", None),
                    "playtest.output": ("out", None),
                    "project.read": ("read", None),
                }
                with (
                    patch("gas.agent.runtime.intake.resolve", side_effect=fake_resolve),
                    patch("gas.agent.runtime.transactions.execute", side_effect=fake_execute),
                    patch("gas.agent.runtime.tools.registry", return_value=reg),
                ):
                    return await loop_mod.run(agent, {"user_text": f"case {req_id}", "request_id": req_id})

        # (a) Same read failure retried and succeeded -> answered
        res_a = asyncio.run(
            _run_case(
                "case-a",
                [
                    {"kind": "observe", "tool": "project.read", "args": {"path": "main.lua"}},
                    {"kind": "observe", "tool": "project.read", "args": {"path": "main.lua"}},
                    {"kind": "finish", "message": "ok", "outcome": "answer"},
                ],
                [
                    {"ok": False, "verified": False, "mutated": False, "summary": "transient fail"},
                    {"ok": True, "verified": True, "mutated": False, "summary": "read ok"},
                ],
            )
        )
        self.assertEqual(res_a["status"], "answered")

        # (b) Exploratory NO_LIVE_FRAME capture superseded by verified inspect + verified patch -> completed with warning
        res_b = asyncio.run(
            _run_case(
                "case-b",
                [
                    {"kind": "observe", "tool": "scene.capture", "args": {"useLiveFrame": True}},
                    {"kind": "observe", "tool": "scene.inspect", "args": {}},
                    {"kind": "call", "tool": "scene.patch", "args": {"changes": [{"id": "p1", "fingerprint": "s1", "set": {"color": "#FF0000"}}]}},
                    {"kind": "finish", "message": "updated", "outcome": "completed"},
                ],
                [
                    {"ok": False, "verified": False, "mutated": False, "errorCode": "NO_LIVE_FRAME", "summary": "no live frame"},
                    {"ok": True, "verified": True, "mutated": False, "summary": "inspected"},
                    {"ok": True, "verified": True, "mutated": True, "undoToken": "scene_1", "target": "p1", "effect": "modify", "summary": "patched", "data": {"changedIds": ["p1"]}},
                ],
            )
        )
        self.assertEqual(res_b["status"], "completed")
        self.assertTrue(bool(res_b["operationReceipt"].get("warnings")))

        # (c) Un-superseded required verification (playtest.output) fails after write -> partial
        res_c = asyncio.run(
            _run_case(
                "case-c",
                [
                    {"kind": "call", "tool": "scene.patch", "args": {"changes": [{"id": "p1", "fingerprint": "s1", "set": {"color": "#FF0000"}}]}},
                    {"kind": "observe", "tool": "playtest.output", "args": {}},
                    {"kind": "finish", "message": "done", "outcome": "completed"},
                ],
                [
                    {"ok": True, "verified": True, "mutated": True, "undoToken": "scene_2", "target": "p1", "effect": "modify", "summary": "patched", "data": {"changedIds": ["p1"]}},
                    {"ok": False, "verified": False, "mutated": False, "summary": "output baseline missing"},
                ],
            )
        )
        self.assertEqual(res_c["status"], "partial")

        # (d) Pure read-only failure without writes -> blocked
        res_d = asyncio.run(
            _run_case(
                "case-d",
                [
                    {"kind": "observe", "tool": "project.read", "args": {"path": "missing.lua"}},
                    {"kind": "finish", "message": "failed", "outcome": "answer"},
                ],
                [
                    {"ok": False, "verified": False, "mutated": False, "summary": "not found"},
                ],
            )
        )
        self.assertEqual(res_d["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
