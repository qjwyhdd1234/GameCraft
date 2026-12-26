"""Batch C tests: scene.place_model, evidence.compare, selective single-step undo, and cross-session continuity."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gas.agent.basic_models import save_model
from gas.agent.creator_workbench_tools import AssetWorkbenchManager, workbench_service
from gas.agent.runtime import evidence, project as project_tools, scene, tasks, tools, transactions
from gas.agent.runtime.contracts import digest
from gas.agent.runtime.journal import Journal
from gas.db import StudioDB


def _make_png(width: int, height: int, payload: bytes) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\rIHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x02\x00\x00\x00"
        + payload
    )


class _FakeStudioBridge:
    """In-memory Studio bridge simulating bind, read, write(create/remove), verify, and capture."""

    def __init__(self, *, studio_id: str = "studio_c1", file_name: str = "Demo.rbxl"):
        self.studio_id = studio_id
        self.file_name = file_name
        self.identity = "place_demo_c1"
        self.models: dict[str, dict] = {}
        self.next_png: bytes = _make_png(64, 64, b"frame-initial")
        self.calls: list[dict] = []

    async def list_studios(self, **kwargs):
        return [
            {
                "id": self.studio_id,
                "mode": "Edit",
                "reachable": True,
                "connected": True,
                "file": self.file_name,
                "name": "Demo",
                "placeName": "Demo",
                "placeId": 1001,
                "universeId": 2002,
            }
        ]

    @staticmethod
    def _decode_query(script: str) -> dict:
        m = re.search(r"JSONDecode\(\[(=*)\[(.*?)\]\1\]\)", script, re.S)
        if not m:
            raise AssertionError("Failed to decode Luau JSON payload")
        return json.loads(m.group(2))

    async def execute_luau(self, script: str, *, studio_id: str, datamodel_type: str = "Edit", timeout: int = 25):
        q = self._decode_query(script)
        self.calls.append(q)
        req = q["request"]
        op = q["op"]
        if op == "bind":
            return {"ok": True, "request": req, "identity": self.identity, "selection": []}
        if op == "read":
            model_id = (q.get("scope") or {}).get("modelId")
            if model_id and model_id in self.models:
                m = self.models[model_id]
                return {"ok": True, "request": req, "state": {"model": m["model"], "parts": list(m["parts"]), "roots": []}}
            return {"ok": True, "request": req, "state": {"model": None, "parts": [], "roots": []}}
        if op == "write":
            action = q.get("action")
            if action == "create":
                token = q["token"]
                parts = []
                for idx, p in enumerate(q["parts"]):
                    parts.append(
                        {
                            "id": f"{token}_{idx + 1}",
                            "name": p["name"],
                            "className": "Part",
                            "path": f"Workspace.{q['name']}.{p['name']}",
                            "position": p["position"],
                            "size": p["size"],
                            "rotation": p.get("rotation", [0, 0, 0]),
                            "color": p.get("color", "#A3A2A5"),
                            "material": p.get("material", "Plastic"),
                            "transparency": p.get("transparency", 0),
                            "canCollide": p.get("canCollide", True),
                            "shape": p.get("shape", "Block"),
                            "anchored": True,
                            "locked": False,
                        }
                    )
                self.models[token] = {"model": {"id": token, "name": q["name"]}, "parts": parts}
                return {"ok": True, "request": req}
            if action == "remove":
                model_id = (q.get("scope") or {}).get("modelId")
                self.models.pop(model_id, None)
                return {"ok": True, "request": req}
            return {"ok": False, "request": req, "error": f"Unsupported action: {action}"}
        if op == "verify":
            action = q.get("action")
            model_id = (q.get("scope") or {}).get("modelId")
            if action == "create":
                m = self.models.get(model_id)
                if not m:
                    return {"ok": True, "request": req, "matched": False, "state": {"model": None, "parts": [], "roots": []}}
                return {
                    "ok": True,
                    "request": req,
                    "matched": True,
                    "state": {"model": m["model"], "parts": list(m["parts"]), "roots": []},
                }
            if action == "remove":
                exists = model_id in self.models
                return {
                    "ok": True,
                    "request": req,
                    "matched": not exists,
                    "state": {"model": None, "parts": [], "roots": []},
                }
        return {"ok": False, "request": req, "error": f"Unknown op: {op}"}

    async def capture_edit_viewport(self) -> bytes:
        return self.next_png


class _FakeConfigStore:
    def __init__(self, project_id: str, root: Path):
        self._active = project_id
        self._projects = {project_id: {"id": project_id, "name": "Demo", "root": str(root)}}

    def load(self):
        return {"activeProjectId": self._active}

    def get_project(self, pid: str):
        return self._projects.get(pid)


class TestBatchCDeliveryLoop(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.project_root = self.tmp / "project"
        self.project_root.mkdir(parents=True, exist_ok=True)
        self.db = StudioDB(self.data_dir / "studio.db")
        self.journal = Journal(self.db)
        self.project_id = "proj_demo_c"
        self.session_id = self.db.create_session(self.project_id, "Day 1")["id"]
        self.bridge = _FakeStudioBridge()
        self.config_store = _FakeConfigStore(self.project_id, self.project_root)
        self.agent = SimpleNamespace(
            db=self.db,
            journal=self.journal,
            studio_bridge=self.bridge,
            config_store=self.config_store,
            write_lock=asyncio.Lock(),
            get_active_session=lambda: self.session_id,
        )

    def tearDown(self):
        self._tmp.cleanup()

    async def _make_ctx(self, *, run_id: str = "run_c1", call_id: str = "call_c1", session_id: str | None = None, project_id: str | None = None):
        bound = await scene.bind(self.bridge)
        return {
            "projectId": project_id or self.project_id,
            "sessionId": session_id or self.session_id,
            "runId": run_id,
            "callId": call_id,
            "dataDir": self.data_dir,
            "root": self.project_root,
            "allowStudio": True,
            "mode": "agent",
            "selection": [],
            "context_ok": lambda: True,
            **bound,
        }

    def test_catalog_registers_batch_c_tools_with_read_write_isolation(self):
        ctx_full = {"mode": "agent", "allowStudio": True, "studioId": "st_1", "worker": False}
        reg_full = tools.registry(ctx_full)
        self.assertIn("scene.place_model", reg_full)
        self.assertIn("evidence.compare", reg_full)

        ctx_ro = {"mode": "ask", "allowStudio": True, "studioId": "st_1", "worker": False}
        reg_ro = tools.registry(ctx_ro)
        self.assertNotIn("scene.place_model", reg_ro)
        self.assertIn("evidence.compare", reg_ro)

        ctx_unbound = {"mode": "agent", "allowStudio": True, "studioId": "", "worker": False}
        reg_unbound = tools.registry(ctx_unbound)
        self.assertNotIn("scene.place_model", reg_unbound)
        self.assertIn("evidence.compare", reg_unbound)

    async def test_scene_place_model_transform_drift_and_project_isolation(self):
        store = workbench_service(AssetWorkbenchManager, self.data_dir)
        draft = save_model(
            "石灯笼",
            [
                {"name": "Base", "shape": "block", "pos": [0, 1, 0], "size": [2, 2, 2], "color": "#808080"},
                {"name": "Lantern", "shape": "cylinder", "pos": [1, 3, 0], "size": [1, 1, 1], "color": "#FFD166"},
            ],
            {"projectId": self.project_id},
            manager=store,
        )

        ctx = await self._make_ctx(run_id="run_place", call_id="call_place_1")
        res = await scene.invoke(
            self.agent,
            "scene.place_model",
            {
                "draftId": draft["draftId"],
                "versionId": draft["versionId"],
                "name": "庭院石灯笼",
                "position": [10, 0, -5],
                "rotation": [0, 90, 0],
                "scale": 2.0,
            },
            ctx,
        )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["verified"])
        self.assertTrue(res["mutated"])
        self.assertTrue(res["placedInStudio"])
        self.assertTrue(ctx["placedInStudio"])
        self.assertEqual(ctx["placedModel"]["draftId"], draft["draftId"])
        self.assertTrue(str(res.get("undoToken", "")).startswith("scene_"))

        # Verify transformed part coordinates (scale=2, ry=90 deg, offset=[10,0,-5])
        parts = {p["name"]: p for p in res["data"]["parts"]}
        self.assertEqual(parts["Base"]["size"], [4.0, 4.0, 4.0])
        self.assertEqual(parts["Base"]["position"], [10.0, 2.0, -5.0])
        # Lantern local pos [1,3,0] * 2 => [2,6,0], rotate Y +90 deg => [0,6,-2], + [10,0,-5] => [10,6,-7]
        self.assertEqual(parts["Lantern"]["position"], [10.0, 6.0, -7.0])
        self.assertEqual(parts["Lantern"]["shape"], "Cylinder")

        # Version drift rejection
        ctx_drift = await self._make_ctx(run_id="run_place", call_id="call_place_2")
        bad_ver = await scene.invoke(
            self.agent,
            "scene.place_model",
            {"draftId": draft["draftId"], "versionId": "v_wrong_999"},
            ctx_drift,
        )
        self.assertFalse(bad_ver["ok"])
        self.assertIn("版本已变化", bad_ver["summary"])

        # Cross-project rejection
        ctx_other = await self._make_ctx(run_id="run_place", call_id="call_place_3", project_id="proj_other")
        bad_proj = await scene.invoke(
            self.agent,
            "scene.place_model",
            {"draftId": draft["draftId"], "versionId": draft["versionId"]},
            ctx_other,
        )
        self.assertFalse(bad_proj["ok"])
        self.assertIn("不属于当前工程", bad_proj["summary"])

    async def test_evidence_compare_before_after_and_isolation(self):
        ctx = await self._make_ctx(run_id="run_ev", call_id="call_ev_1")
        self.bridge.next_png = _make_png(128, 72, b"before-scene-bytes")
        cap_before = await scene.invoke(self.agent, "scene.capture", {"label": "before"}, ctx)
        self.assertTrue(cap_before["ok"])
        ev_before = cap_before["data"]["evidenceId"]

        self.bridge.next_png = _make_png(128, 72, b"after-scene-bytes-with-lantern")
        cap_after = await scene.invoke(self.agent, "scene.capture", {"label": "after"}, ctx)
        self.assertTrue(cap_after["ok"])
        ev_after = cap_after["data"]["evidenceId"]

        self.bridge.next_png = _make_png(128, 72, b"before-scene-bytes")
        cap_same = await scene.invoke(self.agent, "scene.capture", {"label": "same"}, ctx)
        ev_same = cap_same["data"]["evidenceId"]

        cmp_diff = await evidence.invoke(
            self.agent,
            "evidence.compare",
            {"beforeEvidenceId": ev_before, "afterEvidenceId": ev_after},
            ctx,
        )
        self.assertTrue(cmp_diff["ok"])
        self.assertTrue(cmp_diff["data"]["changed"])
        self.assertFalse(cmp_diff["data"]["identical"])
        self.assertTrue(cmp_diff["data"]["sameDimensions"])
        self.assertGreater(cmp_diff["data"]["bytesDelta"], 0)

        cmp_same = await evidence.invoke(
            self.agent,
            "evidence.compare",
            {"beforeEvidenceId": ev_before, "afterEvidenceId": ev_same},
            ctx,
        )
        self.assertTrue(cmp_same["ok"])
        self.assertFalse(cmp_same["data"]["changed"])
        self.assertTrue(cmp_same["data"]["identical"])
        self.assertEqual(cmp_same["data"]["bytesDelta"], 0)

        # Cross-session rejection
        ctx_other_sess = await self._make_ctx(session_id="sess_other")
        cmp_denied = await evidence.invoke(
            self.agent,
            "evidence.compare",
            {"beforeEvidenceId": ev_before, "afterEvidenceId": ev_after},
            ctx_other_sess,
        )
        self.assertFalse(cmp_denied["ok"])
        self.assertIn("another session", cmp_denied["error"])

    async def test_single_step_selective_undo_preserves_other_writes_and_saved_drafts(self):
        store = workbench_service(AssetWorkbenchManager, self.data_dir)
        draft = save_model(
            "路灯",
            [{"name": "Pole", "shape": "cylinder", "pos": [0, 3, 0], "size": [0.5, 6, 0.5], "color": "#333333"}],
            {"projectId": self.project_id},
            manager=store,
        )
        bound = await scene.bind(self.bridge)
        active = self.config_store.get_project(self.project_id)
        scope = {"projectBinding": digest(active), "studio": bound, "worker": False}
        run_id, _ = self.journal.accept(self.session_id, self.project_id, "req_mixed_1", "hash_1", scope)

        # Op 1: create project file (in existing directory)
        (self.project_root / "scripts").mkdir(parents=True, exist_ok=True)
        ctx_file = await self._make_ctx(run_id=run_id, call_id="call_file_1")
        op_file = self.journal.reserve(run_id, "project.create", "fp_file_1", 1)
        ctx_file["callId"] = op_file
        res_file = await project_tools.invoke(
            self.agent,
            "project.create",
            {"path": "scripts/lamp.luau", "content": "-- lamp controller\nreturn true\n"},
            ctx_file,
        )
        self.assertTrue(res_file["ok"], res_file)
        self.journal.mark(op_file, "verified", res_file)

        # Op 2: place model in Studio
        ctx_scene = await self._make_ctx(run_id=run_id, call_id="call_scene_1")
        op_scene = self.journal.reserve(run_id, "scene.place_model", "fp_scene_1", 2)
        ctx_scene["callId"] = op_scene
        res_scene = await scene.invoke(
            self.agent,
            "scene.place_model",
            {"draftId": draft["draftId"], "versionId": draft["versionId"], "position": [4, 0, 4]},
            ctx_scene,
        )
        self.assertTrue(res_scene["ok"], res_scene)
        self.journal.mark(op_scene, "verified", res_scene)
        self.journal.finish(run_id, "completed", {"runId": run_id, "status": "completed", "ok": True})

        self.assertTrue((self.project_root / "scripts/lamp.luau").is_file())
        self.assertEqual(len(self.bridge.models), 1)

        # Selective single-step undo ONLY for scene.place_model
        undo_res = await transactions.undo(
            self.agent, self.project_id, self.session_id, run_id, operation_id=op_scene
        )
        self.assertTrue(undo_res["ok"], undo_res)
        self.assertTrue(undo_res.get("partialUndo"))
        self.assertEqual(undo_res.get("remainingCount"), 1)
        self.assertEqual(undo_res["undone"], [op_scene])
        # Studio model removed, file still intact, saved draft still intact!
        self.assertEqual(len(self.bridge.models), 0)
        self.assertTrue((self.project_root / "scripts/lamp.luau").is_file())
        store.reload_state()
        self.assertIsNotNone(store.get_draft(draft["draftId"]))

        # Re-undoing the same step must fail
        with self.assertRaises(ValueError):
            await transactions.undo(
                self.agent, self.project_id, self.session_id, run_id, operation_id=op_scene
            )

        # Now undo the remaining file op -> completes run undo
        undo_res2 = await transactions.undo(
            self.agent, self.project_id, self.session_id, run_id, operation_id=op_file
        )
        self.assertTrue(undo_res2["ok"], undo_res2)
        self.assertFalse(undo_res2.get("partialUndo", False))
        self.assertFalse((self.project_root / "scripts/lamp.luau").exists())

    async def test_cross_day_cross_session_project_continuity(self):
        # Day 1: create task, save draft, capture screenshot evidence
        day1_sid = self.session_id
        ctx_day1 = await self._make_ctx(session_id=day1_sid)
        created = await tasks.invoke(
            self.agent,
            "task.create",
            {"title": "完善主街广场", "goals": [{"id": "g1", "target": "庭院石灯笼", "effect": "create"}]},
            ctx_day1,
        )
        self.assertTrue(created["ok"])
        tid = created["data"]["task"]["id"]

        store = workbench_service(AssetWorkbenchManager, self.data_dir)
        draft = save_model(
            "广场喷泉",
            [{"name": "Basin", "shape": "cylinder", "pos": [0, 1, 0], "size": [4, 2, 4], "color": "#CCCCCC"}],
            {"projectId": self.project_id},
            manager=store,
        )
        evidence.save_screenshot_evidence(
            self.data_dir,
            self.project_id,
            day1_sid,
            "run_day1",
            _make_png(32, 32, b"day1-snap"),
            label="day1_plaza",
        )

        # Day 2: new session, same project
        day2_sid = self.db.create_session(self.project_id, "Day 2")["id"]
        ctx_day2 = await self._make_ctx(session_id=day2_sid)

        # Default session-scoped resume still rejects cross-session resume
        denied_default = await tasks.invoke(self.agent, "task.resume", {"taskId": tid}, ctx_day2)
        self.assertFalse(denied_default["ok"])

        day1_before = self.journal.get_task(tid, session=day1_sid, project=self.project_id)
        self.assertIsNotNone(day1_before)

        # Project-scoped inspect returns strict cross-session whitelist view + continuationRef (no foreign handles)
        insp = await tasks.invoke(self.agent, "task.inspect", {"scope": "project"}, ctx_day2)
        self.assertTrue(insp["ok"], insp)
        insp_json = json.dumps(insp, ensure_ascii=False)
        self.assertNotIn(tid, insp_json)
        self.assertNotIn(day1_sid, insp_json)
        self.assertNotIn("run_day1", insp_json)
        cross_task = insp["data"]["task"]
        self.assertEqual(cross_task["title"], "完善主街广场")
        self.assertTrue(cross_task["crossSession"])
        self.assertTrue(cross_task["canContinue"])
        self.assertFalse(cross_task["undoable"])
        self.assertFalse(cross_task["inheritsApprovals"])
        self.assertEqual(cross_task["pendingCount"], 1)
        cref = cross_task["continuationRef"]
        self.assertTrue(isinstance(cref, str) and cref.startswith("cont_"))

        cont = insp["data"]["continuity"]
        self.assertEqual(cont["projectId"], self.project_id)
        self.assertTrue(any(d["draftId"] == draft["draftId"] for d in cont["recentDrafts"]))
        day1_ev = [e for e in cont["recentEvidence"] if e["label"] == "day1_plaza"]
        self.assertEqual(len(day1_ev), 1)
        self.assertEqual(day1_ev[0]["accessStatus"], "requires_rebind")
        self.assertTrue(day1_ev[0]["rebindRequired"])
        self.assertNotIn("evidenceId", day1_ev[0])
        self.assertNotIn("sessionId", day1_ev[0])

        # Project-scoped continuation creates a brand-new independent task in Day 2; Day 1 keeps ownership & version
        resumed = await tasks.invoke(
            self.agent, "task.resume", {"scope": "project", "continuationRef": cref}, ctx_day2
        )
        self.assertTrue(resumed["ok"], resumed)
        new_task = resumed["data"]["task"]
        self.assertNotEqual(new_task["id"], tid)
        self.assertEqual(new_task["session"], day2_sid)
        self.assertEqual(new_task["status"], "active")
        self.assertEqual(new_task["completedOps"], [])
        self.assertEqual(new_task["failedOps"], [])
        self.assertEqual(new_task["lastRunId"], "")
        self.assertTrue(resumed["data"]["continued"])
        self.assertTrue(resumed["data"]["sourcePreserved"])
        self.assertFalse(resumed["data"]["inheritsApprovals"])
        self.assertFalse(resumed["data"]["inheritsVerifiedOps"])
        self.assertNotIn("resumedFromSession", resumed["data"])

        # Original Day 1 task ownership, status, and version remain completely unchanged
        day1_after = self.journal.get_task(tid, session=day1_sid, project=self.project_id)
        self.assertIsNotNone(day1_after)
        self.assertEqual(day1_after["session"], day1_sid)
        self.assertEqual(day1_after["status"], day1_before["status"])
        self.assertEqual(day1_after["version"], day1_before["version"])
        self.assertEqual(day1_after["updatedAt"], day1_before["updatedAt"])

        # Repeating the continuation request is idempotent
        resumed_again = await tasks.invoke(
            self.agent, "task.resume", {"scope": "project", "continuationRef": cref}, ctx_day2
        )
        self.assertTrue(resumed_again["ok"], resumed_again)
        self.assertTrue(resumed_again["data"]["idempotent"])
        self.assertEqual(resumed_again["data"]["task"]["id"], new_task["id"])

        # Returning to Day 1 session still sees original task with its own ID
        day1_insp = await tasks.invoke(self.agent, "task.inspect", {"taskId": tid}, ctx_day1)
        self.assertTrue(day1_insp["ok"])
        self.assertEqual(day1_insp["data"]["task"]["id"], tid)
        self.assertEqual(day1_insp["data"]["task"]["session"], day1_sid)

        # Cross-project resume must ALWAYS be rejected even with scope='project' or continuationRef
        other_sid = self.db.create_session("proj_other", "Other")["id"]
        ctx_other = await self._make_ctx(session_id=other_sid, project_id="proj_other")
        denied_proj = await tasks.invoke(
            self.agent,
            "task.resume",
            {"taskId": tid, "scope": "project"},
            ctx_other,
        )
        self.assertFalse(denied_proj["ok"])
        denied_ref_proj = await tasks.invoke(
            self.agent,
            "task.resume",
            {"continuationRef": cref, "scope": "project"},
            ctx_other,
        )
        self.assertFalse(denied_ref_proj["ok"])


if __name__ == "__main__":
    unittest.main()
