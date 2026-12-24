"""Batch 2.9 usability sprint verification tests (P1-01 .. P1-05)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gas.agent.runtime import contracts, loop, scene, scene_luau, scripts, transactions
from gas.agent.runtime.contracts import Binding, Decision, digest
from gas.agent.runtime.journal import Journal


class _FakeConfigStore:
    def __init__(self, project_id: str, root: Path):
        self._project_id = project_id
        self._project = {"id": project_id, "name": "TestProj", "root": str(root)}

    def load(self):
        return {"activeProjectId": self._project_id}

    def get_project(self, pid: str):
        return dict(self._project) if pid == self._project_id else None


class _FakeRulesStore:
    def build_prompt_block(self, user_text="", workflow_domain=""):
        return "", []


class _FakePolicy:
    max_steps_per_turn = 10

    def check_turn_budget(self, step, tokens):
        return True, ""


class _FakePolicyStore:
    def load(self):
        return _FakePolicy()


class _FakeSteerBroker:
    def drain(self, sid):
        return []

    def has_pending(self, sid):
        return False


class _ScriptStudioBridge:
    """In-memory StudioBridge mock supporting script inspect/sync/undo and bind."""

    def __init__(self, *, studio_id="stu_1", place_name="TestPlace.rbxlx"):
        self.studio_id = studio_id
        self.place_name = place_name
        self.file_path = place_name
        self.identity = {"workspace": "ws_1", "place": "0", "universe": "0", "version": "1"}
        self.selection = ['["Workspace.PartA","id_a","dbg_a"]']
        self.scripts: dict[str, dict] = {
            "ServerScriptService.GateCheck": {
                "fullName": "ServerScriptService.GateCheck",
                "name": "GateCheck",
                "className": "Script",
                "isScript": True,
                "instanceHandle": "debug:gate_1",
                "instanceId": "debug:gate_1",
                "source": 'print("before")',
            }
        }
        self.list_calls = 0

    async def list_studios(self, **kwargs):
        self.list_calls += 1
        return [
            {
                "id": self.studio_id,
                "mode": "Edit",
                "reachable": True,
                "connected": True,
                "name": self.place_name,
                "file": self.file_path,
                "placeId": 0,
                "universeId": 0,
            }
        ]

    async def get_studio_state(self, studio_id=None):
        return {"studioId": studio_id or self.studio_id, "mode": "Edit", "isRunning": False}

    async def execute_luau(self, script: str, studio_id=None, timeout=25, datamodel_type="Edit"):
        # Extract JSON payload from `JSONDecode([===[...]===])`
        start = script.find("JSONDecode(")
        assert start != -1
        lb = script.find("[", start)
        eq_end = script.find("[", lb + 1)
        eq = script[lb + 1 : eq_end]
        end_tok = f"]{eq}]"
        end_idx = script.find(end_tok, eq_end + 1)
        payload = json.loads(script[eq_end + 1 : end_idx])
        req_id = payload["request"]
        op = payload["op"]

        if op == "bind":
            return {
                "ok": True,
                "request": req_id,
                "identity": dict(self.identity),
                "selection": list(self.selection),
            }
        if op == "overview":
            return {
                "ok": True,
                "request": req_id,
                "root": payload.get("root", "Workspace"),
                "totalInstances": 2,
                "classCounts": {"Part": 2},
                "items": [],
                "truncated": False,
            }
        if op == "inspect":
            sc = self.scripts.get(payload["studioPath"])
            if not sc:
                return {"ok": False, "request": req_id, "code": "NOT_FOUND", "error": "not found"}
            return {"ok": True, "request": req_id, "exists": True, "script": dict(sc), "isEditMode": True}
        if op == "sync":
            sc = self.scripts.get(payload["studioPath"])
            if not sc:
                return {"ok": False, "request": req_id, "code": "NOT_FOUND", "error": "not found"}
            if payload.get("expectedSource") is not None and sc["source"] != payload["expectedSource"]:
                return {"ok": False, "request": req_id, "code": "STUDIO_SOURCE_CONFLICT", "error": "conflict"}
            before = sc["source"]
            sc["source"] = payload["newSource"]
            return {
                "ok": True,
                "request": req_id,
                "created": False,
                "writeMethod": "ScriptEditorService",
                "beforeSource": before,
                "afterSource": sc["source"],
                "script": dict(sc),
                "isEditMode": True,
            }
        if op == "undo":
            sc = self.scripts.get(payload["studioPath"])
            if not sc:
                return {"ok": False, "request": req_id, "code": "NOT_FOUND", "error": "not found"}
            if payload.get("expectedCurrentSource") is not None and sc["source"] != payload["expectedCurrentSource"]:
                return {"ok": False, "request": req_id, "code": "UNDO_SOURCE_CONFLICT", "error": "modified after sync"}
            sc["source"] = payload["restoreSource"]
            return {
                "ok": True,
                "request": req_id,
                "removed": False,
                "writeMethod": "ScriptEditorService",
                "afterSource": sc["source"],
                "script": dict(sc),
                "isEditMode": True,
            }
        raise AssertionError(f"Unexpected op: {op}")


class _SceneMockBridge:
    """In-memory StudioBridge mock for P1-03 and P1-04 scene tests."""

    def __init__(self):
        self.studio_id = "stu_scene"
        self.target_meta_seq: list[dict] = [
            {"id": "stu_scene", "mode": "Edit", "reachable": True, "connected": True, "name": "QA.rbxlx", "file": "QA.rbxlx"}
        ]
        self._meta_idx = 0
        self.identity = {"workspace": "ws_scene", "place": "0", "universe": "0", "version": "1"}
        self.selection = ['["Workspace.BeaconModel","mdl_1","dbg_mdl"]']
        self.model_pivot = [0.0, 5.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
        self.part = {
            "id": "part_beacon",
            "instanceHandle": "debug:beacon_1",
            "path": "Workspace.BeaconModel.WestBeacon",
            "name": "WestBeacon",
            "className": "Part",
            "parent": "mdl_1",
            "meta": ["Part", "WestBeacon"],
            "locked": False,
            "position": [0.0, 5.0, 0.0],
            "frame": [0.0, 5.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
            "rotation": [0.0, 0.0, 0.0],
            "size": [4.0, 4.0, 4.0],
            "shape": "Block",
            "color": "#ff0000",
            "rgb": [1.0, 0.0, 0.0],
            "material": "Plastic",
            "variant": "",
            "transparency": 0.0,
            "reflectance": 0.0,
            "anchored": True,
            "canCollide": True,
            "canTouch": True,
            "canQuery": True,
            "castShadow": True,
            "collisionGroup": "Default",
            "massless": False,
            "pivot": [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
            "physics": "nil",
            "revision": "",
            "children": ['["Snap","Snap","dbg_snap","true"]'],
            "connections": [
                {"type": "Snap", "name": "Snap", "target": "TestFloor", "targetId": "floor_1", "targetPath": "Workspace.TestFloor"}
            ],
            "connectionCount": 1,
            "editableFields": ["color", "material", "transparency", "canCollide"],
            "transformConstraints": {
                "connected": True,
                "connectionCount": 1,
                "jointTypes": ["Snap"],
                "surfaceSnapOnly": True,
                "canDetachSurfaceSnaps": True,
            },
        }
        self.last_write_payload: dict | None = None

    async def list_studios(self, **kwargs):
        idx = min(self._meta_idx, len(self.target_meta_seq) - 1)
        self._meta_idx += 1
        return [dict(self.target_meta_seq[idx])]

    def _state(self):
        return {
            "parts": [json.loads(json.dumps(self.part))],
            "roots": list(self.selection),
            "modelPivot": list(self.model_pivot),
            "modelRootId": "mdl_1",
        }

    async def execute_luau(self, script: str, studio_id=None, timeout=25, datamodel_type="Edit"):
        start = script.find("JSONDecode(")
        lb = script.find("[", start)
        eq_end = script.find("[", lb + 1)
        eq = script[lb + 1 : eq_end]
        end_idx = script.find(f"]{eq}]", eq_end + 1)
        payload = json.loads(script[eq_end + 1 : end_idx])
        req_id = payload["request"]
        op = payload["op"]

        if op == "bind":
            return {"ok": True, "request": req_id, "identity": dict(self.identity), "selection": list(self.selection)}
        if op == "read":
            return {"ok": True, "request": req_id, "state": self._state(), "focus": [0, 5, 0]}
        if op == "write":
            self.last_write_payload = payload
            action = payload["action"]
            if action == "patch":
                detached = {}
                for c in payload["changes"]:
                    if c.get("detachSurfaceSnaps"):
                        detached[c["id"]] = [
                            {
                                "className": "Snap",
                                "name": "Snap",
                                "parentId": "part_beacon",
                                "part0Id": "part_beacon",
                                "part1Id": "floor_1",
                                "c0": [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                                "c1": [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                            }
                        ]
                        self.part["connections"] = []
                        self.part["connectionCount"] = 0
                        self.part["children"] = []
                        self.part["editableFields"] = ["position", "rotation", "size", "color", "material", "transparency", "canCollide"]
                        self.part["transformConstraints"] = {
                            "connected": False,
                            "connectionCount": 0,
                            "jointTypes": [],
                            "surfaceSnapOnly": False,
                            "canDetachSurfaceSnaps": False,
                        }
                    for k, v in c["set"].items():
                        self.part[k] = v
                        if k == "position":
                            self.part["frame"] = [v[0], v[1], v[2], *self.part["frame"][3:]]
                    self.part["revision"] = payload["token"]
                out = {"ok": True, "request": req_id, "sent": True}
                if detached:
                    out["detachedJoints"] = detached
                return out
            if action == "restore":
                for c in payload["changes"]:
                    self.part = json.loads(json.dumps(c["restore"]))
                return {"ok": True, "request": req_id, "sent": True}
            if action == "model_transform":
                self.model_pivot = list(payload["expectedPivot"])
                self.part["position"] = list(self.model_pivot[:3])
                self.part["frame"] = list(self.model_pivot)
                self.part["revision"] = payload["token"]
                return {"ok": True, "request": req_id, "sent": True}
            if action == "model_transform_restore":
                self.model_pivot = list(payload["restorePivot"])
                self.part["position"] = list(self.model_pivot[:3])
                self.part["frame"] = list(self.model_pivot)
                self.part["revision"] = (payload.get("restoreRevisions") or {}).get(self.part["id"], "")
                return {"ok": True, "request": req_id, "sent": True}
        if op == "verify":
            return {"ok": True, "request": req_id, "state": self._state(), "matched": True}
        raise AssertionError(f"Unexpected scene op: {op}")


class _SequenceClient:
    def __init__(self, responses: list[dict]):
        self._responses = list(responses)
        self.prompts: list[str] = []
        self.binding = Binding(provider="test_mock", model="mock-model", effort="low")

    def supports_images(self):
        return False

    async def ask(self, system: str, prompt: str, images=()):
        self.prompts.append(prompt)
        if not self._responses:
            raise AssertionError("No more mock responses")
        resp = self._responses.pop(0)
        return {"text": json.dumps(resp, ensure_ascii=False), "usage": {"inputTokens": 100, "outputTokens": 40, "totalTokens": 140}}


class _DummyDB:
    def __init__(self, data_dir: Path, project_id: str):
        self.path = data_dir / "gamecraft.db"
        self.project_id = project_id
        self.messages: list[dict] = []

    def get_session(self, sid):
        return {"id": sid, "project_id": self.project_id}

    def list_messages(self, _sid, limit=16):
        return list(self.messages[-limit:])

    def add_message(self, _sid, role, content, **kwargs):
        msg = {
            "id": f"m_{len(self.messages) + 1}",
            "role": role,
            "content": content,
            "tool_events": list(kwargs.get("tool_events") or []),
            "meta": kwargs.get("meta") or {},
        }
        self.messages.append(msg)
        return msg

    def update_session(self, _sid, **_kwargs):
        return None

    def get_session_memory(self, _sid):
        return None


def _make_journal(data_dir: Path) -> Journal:
    db_path = str(data_dir / "agent_journal.sqlite3")

    def _connect():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    return Journal(SimpleNamespace(_connect=_connect))


class Batch29UsabilitySprintTests(unittest.TestCase):
    def _make_agent(self, tmp: Path, bridge):
        data_dir = tmp / "data"
        proj_dir = tmp / "proj"
        data_dir.mkdir(parents=True, exist_ok=True)
        proj_dir.mkdir(parents=True, exist_ok=True)
        (proj_dir / "main.lua").write_text("print('hi')\n", encoding="utf-8")
        db = _DummyDB(data_dir, "proj_1")
        journal = _make_journal(data_dir)
        cfg = _FakeConfigStore("proj_1", proj_dir)
        agent = SimpleNamespace(
            db=db,
            journal=journal,
            config_store=cfg,
            rules_store=_FakeRulesStore(),
            policy_store=_FakePolicyStore(),
            steer_broker=_FakeSteerBroker(),
            studio_bridge=bridge,
            write_lock=asyncio.Lock(),
            running={},
            viewport_stream=None,
            control_plane=None,
            usage_ledger=SimpleNamespace(record_turn=lambda *a, **kw: None),
        )
        return agent, "sess_b29", data_dir, proj_dir

    # --- P1-01: Cross-restart script undo + selection-safe undo ---
    def test_p1_01_script_undo_persists_across_restart_and_selection_change(self):
        async def run():
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                bridge = _ScriptStudioBridge()
                agent1, sid, data_dir, proj_dir = self._make_agent(tmp, bridge)

                # Bind and run a script.sync via transactions.execute so journal records it
                bound = await scene.bind(bridge)
                scope = {
                    "studio": bound,
                    "projectBinding": digest(agent1.config_store.get_project("proj_1")),
                    "worker": False,
                    "binding": {},
                }
                rid, _ = agent1.journal.accept(sid, "proj_1", "req_sync_1", "fp_1", scope)
                ctx = {
                    "projectId": "proj_1",
                    "sessionId": sid,
                    "dataDir": data_dir,
                    "root": proj_dir,
                    "runId": rid,
                    "mode": "agent",
                    "origin": "chat",
                    "allowStudio": True,
                    "context_ok": lambda: True,
                    **bound,
                }
                ins = await scripts.invoke(agent1, "script.inspect", {"studioPath": "ServerScriptService.GateCheck"}, ctx)
                self.assertTrue(ins["ok"])
                d_sync = Decision(
                    kind="call",
                    tool="script.sync",
                    args={
                        "studioPath": "ServerScriptService.GateCheck",
                        "source": 'print("after")',
                        "expectedInstanceHandle": ins["data"]["instanceHandle"],
                        "expectedStudioSourceHash": ins["data"]["sourceHash"],
                    },
                    message="",
                )
                reg = {"script.sync": ("sync", scripts.invoke)}
                sync_res = await transactions.execute(agent1, ctx, d_sync, reg, 1)
                self.assertTrue(sync_res["ok"] and sync_res["verified"])
                self.assertEqual(bridge.scripts["ServerScriptService.GateCheck"]["source"], 'print("after")')
                agent1.journal.finish(rid, "completed", {"ok": True})

                # Simulate full backend restart: brand-new agent instance (empty _script_undo_tokens)
                # AND user clicked a different object in Studio (selection changed!)
                bridge.selection = ['["Workspace.OtherPart","id_other","dbg_other"]']
                agent2 = SimpleNamespace(
                    db=agent1.db,
                    journal=_make_journal(data_dir),
                    config_store=agent1.config_store,
                    studio_bridge=bridge,
                    write_lock=asyncio.Lock(),
                )
                undo_res = await transactions.undo(agent2, "proj_1", sid, rid)
                self.assertTrue(undo_res["ok"], undo_res)
                self.assertEqual(bridge.scripts["ServerScriptService.GateCheck"]["source"], 'print("before")')

                # Token must not be reusable after undo
                reuse = await scripts.invoke(
                    agent2,
                    "script.undo",
                    {"undoToken": sync_res["undoToken"]},
                    {**ctx, "studioId": bridge.studio_id},
                )
                self.assertFalse(reuse["ok"])
                self.assertEqual(reuse["code"], "INVALID_UNDO_TOKEN")

        asyncio.run(run())

    def test_p1_01_script_undo_refuses_project_switch_and_post_edit_conflict(self):
        async def run():
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                bridge = _ScriptStudioBridge()
                agent, sid, data_dir, proj_dir = self._make_agent(tmp, bridge)
                bound = await scene.bind(bridge)
                ctx = {
                    "projectId": "proj_1",
                    "sessionId": sid,
                    "dataDir": data_dir,
                    "root": proj_dir,
                    "runId": "run_test",
                    "allowStudio": True,
                    "context_ok": lambda: True,
                    **bound,
                }
                ins = await scripts.invoke(agent, "script.inspect", {"studioPath": "ServerScriptService.GateCheck"}, ctx)
                sync_res = await scripts.invoke(
                    agent,
                    "script.sync",
                    {
                        "studioPath": "ServerScriptService.GateCheck",
                        "source": 'print("v2")',
                        "expectedInstanceHandle": ins["data"]["instanceHandle"],
                        "expectedStudioSourceHash": ins["data"]["sourceHash"],
                    },
                    ctx,
                )
                self.assertTrue(sync_res["ok"])
                token = sync_res["undoToken"]

                # Simulate manual edit after sync -> UNDO_SOURCE_CONFLICT
                bridge.scripts["ServerScriptService.GateCheck"]["source"] = 'print("manual_edit")'
                conflict = await scripts.invoke(agent, "script.undo", {"undoToken": token}, ctx)
                self.assertFalse(conflict["ok"])
                self.assertEqual(conflict["code"], "UNDO_SOURCE_CONFLICT")

                # Simulate different Studio identity -> STUDIO_IDENTITY_CHANGED
                bad_ctx = {**ctx, "sceneIdentity": {"workspace": "ws_other", "place": "99", "universe": "99", "version": "1"}}
                switched = await scripts.invoke(agent, "script.undo", {"undoToken": token}, bad_ctx)
                self.assertFalse(switched["ok"])
                self.assertEqual(switched["code"], "STUDIO_IDENTITY_CHANGED")

        asyncio.run(run())

    # --- P1-02: Model Retry Recovery Status ---
    def test_p1_02_retry_recovery_clears_read_failure_and_schema_documents_bounds(self):
        self.assertIn("maxDepth 1..6", scene.SCHEMAS["scene.overview"])
        self.assertIn("maxItems 1..300", scene.SCHEMAS["scene.overview"])

        # Unit check on _clear_resolved_read_failures: clears exact queryKey, preserves other targets & write failures
        ctx_q = {"projectId": "proj_1", "studioId": "stu_1"}
        q_ov_bad = contracts.infer_read_query_key("scene.overview", {"maxDepth": 9}, ctx_q)
        q_ov_ok = contracts.infer_read_query_key("scene.overview", {"maxDepth": 3}, ctx_q)
        self.assertEqual(q_ov_bad, q_ov_ok)
        failures = [
            {"tool": "scene.overview", "target": "", "queryKey": q_ov_bad, "effect": "read", "summary": "maxDepth must be 1..6"},
            {"tool": "file.read", "target": "a.lua", "queryKey": contracts.infer_read_query_key("file.read", {"path": "a.lua"}, ctx_q), "effect": "read", "summary": "not found"},
            {"tool": "file.write", "target": "b.lua", "effect": "write", "summary": "conflict"},
        ]
        after = loop._clear_resolved_read_failures(failures, "scene.overview", "Workspace", query_key=q_ov_ok)
        self.assertEqual(len(after), 2)
        self.assertEqual([f["tool"] for f in after], ["file.read", "file.write"])

        # End-to-end loop test: step 1 invalid maxDepth=9 -> step 2 valid maxDepth=3 -> finish => status='completed'
        async def run():
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                bridge = _ScriptStudioBridge()
                agent, sid, data_dir, proj_dir = self._make_agent(tmp, bridge)
                client = _SequenceClient(
                    [
                        {"kind": "observe", "tool": "scene.overview", "args": {"maxDepth": 9}},
                        {"kind": "observe", "tool": "scene.overview", "args": {"maxDepth": 3}},
                        {"kind": "finish", "message": "已检查完成。", "outcome": "answer"},
                    ]
                )
                orig_resolve = loop.intake.resolve

                def _fake_resolve(ag, req):
                    ctx = {
                        "sessionId": sid,
                        "projectId": "proj_1",
                        "requestId": "req_p1_02",
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "previewOnly": False,
                        "allowStudio": True,
                        "root": proj_dir,
                        "dataDir": data_dir,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "instruction": req["user_text"],
                        "context_ok": lambda: True,
                    }
                    return ctx, client

                loop.intake.resolve = _fake_resolve
                try:
                    res = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "看看场景", "mode": "agent"},
                    )
                finally:
                    loop.intake.resolve = orig_resolve
                self.assertEqual(res["status"], "answered")
                self.assertEqual(res.get("unresolvedFailures") or [], [])

        asyncio.run(run())

    # --- P1-03: Studio Binding Metadata Completion Tolerance ---
    def test_p1_03_metadata_completion_allowed_but_real_switch_blocked(self):
        t_initial = {
            "studioId": "stu_1",
            "studioFile": "",
            "studioTarget": {"file": None, "name": None, "placeName": None, "placeId": 0, "universeId": 0},
            "sceneIdentity": {"workspace": "ws_1", "place": "0", "universe": "0", "version": "1"},
        }
        t_completed = {
            "studioId": "stu_1",
            "studioFile": "GameCraft-QA-Win.rbxlx",
            "studioTarget": {"file": "GameCraft-QA-Win.rbxlx", "name": "GameCraft-QA-Win.rbxlx", "placeName": "QA", "placeId": 0, "universeId": 0},
            "sceneIdentity": {"workspace": "ws_1", "place": "0", "universe": "0", "version": "1"},
        }
        self.assertTrue(scene.studio_binding_compatible(t_initial, t_completed))

        # Different file must fail
        t_switched_file = {
            **t_completed,
            "studioFile": "OtherGame.rbxlx",
            "studioTarget": {**t_completed["studioTarget"], "file": "OtherGame.rbxlx", "name": "OtherGame.rbxlx"},
        }
        self.assertFalse(scene.studio_binding_compatible(t_completed, t_switched_file))

        # Different studioId must fail
        t_switched_id = {**t_completed, "studioId": "stu_2"}
        self.assertFalse(scene.studio_binding_compatible(t_completed, t_switched_id))

        # Different sceneIdentity must fail
        t_switched_ws = {**t_completed, "sceneIdentity": {"workspace": "ws_2", "place": "0", "universe": "0", "version": "1"}}
        self.assertFalse(scene.studio_binding_compatible(t_completed, t_switched_ws))

        # Live bind() tolerates metadata completion between pre-bind and post-bind _target() calls
        async def run():
            bridge = _SceneMockBridge()
            bridge.target_meta_seq = [
                {"id": "stu_scene", "mode": "Edit", "reachable": True, "connected": True, "name": None, "placeName": None, "file": "QA.rbxlx"},
                {"id": "stu_scene", "mode": "Edit", "reachable": True, "connected": True, "name": "QA.rbxlx", "placeName": "QA", "file": "QA.rbxlx"},
            ]
            bound = await scene.bind(bridge)
            self.assertEqual(bound["studioId"], "stu_scene")
            self.assertEqual(bound["studioFile"], "QA.rbxlx")

        asyncio.run(run())

    # --- P1-04: Connected Parts Metadata, Detach Surface Snaps, & Model Pivot Transform ---
    def test_p1_04_connected_parts_detach_snaps_and_model_transform(self):
        # Verify Luau guardrails preserve mechanical joint protection & external joint check
        self.assertIn('return cls == "Snap" or cls == "Glue"', scene_luau.SCRIPT)
        self.assertIn("Cannot detach mechanical joint", scene_luau.SCRIPT)
        self.assertIn("outside model; refusing PivotTo", scene_luau.SCRIPT)

        async def run():
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                bridge = _SceneMockBridge()
                agent, sid, data_dir, proj_dir = self._make_agent(tmp, bridge)
                bound = await scene.bind(bridge)
                ctx = {
                    "projectId": "proj_1",
                    "sessionId": sid,
                    "dataDir": data_dir,
                    "root": proj_dir,
                    "runId": "run_scene_1",
                    "callId": "call_1",
                    "allowStudio": True,
                    "selection": [],
                    "context_ok": lambda: True,
                    **bound,
                }

                # 1. Inspect exposes connections, editableFields, transformConstraints, modelPivot
                ins = await scene.invoke(agent, "scene.inspect", {}, ctx)
                self.assertTrue(ins["ok"])
                p0 = ins["data"]["parts"][0]
                self.assertEqual(p0["connectionCount"], 1)
                self.assertEqual(p0["connections"][0]["type"], "Snap")
                self.assertEqual(p0["editableFields"], ["color", "material", "transparency", "canCollide"])
                self.assertTrue(p0["transformConstraints"]["surfaceSnapOnly"])
                self.assertTrue(p0["transformConstraints"]["canDetachSurfaceSnaps"])
                self.assertEqual(len(ins["data"]["modelPivot"]), 12)

                # 2. Patch with detachSurfaceSnaps=True succeeds and undo passes restoreJoints
                patch_res = await scene.invoke(
                    agent,
                    "scene.patch",
                    {
                        "changes": [
                            {
                                "id": p0["id"],
                                "fingerprint": p0["fingerprint"],
                                "set": {"position": [0.0, 9.0, 0.0]},
                                "detachSurfaceSnaps": True,
                            }
                        ]
                    },
                    ctx,
                )
                self.assertTrue(patch_res["ok"] and patch_res["verified"], patch_res)
                self.assertEqual(bridge.part["connectionCount"], 0)
                self.assertEqual(bridge.part["position"], [0.0, 9.0, 0.0])

                ctx["callId"] = "call_undo_1"
                undo_res = await scene.invoke(agent, "scene.undo", {"undoToken": patch_res["undoToken"]}, ctx)
                self.assertTrue(undo_res["ok"] and undo_res["verified"], undo_res)
                self.assertTrue(bridge.last_write_payload["changes"][0].get("restoreJoints"))
                self.assertEqual(bridge.part["connectionCount"], 1)
                self.assertEqual(bridge.part["position"], [0.0, 5.0, 0.0])

                # 3. Whole-Model PivotTo transform + undo
                ctx["callId"] = "call_mt_1"
                mt_res = await scene.invoke(
                    agent,
                    "scene.patch",
                    {"modelTransform": {"deltaPosition": [3.0, 2.0, -1.0]}},
                    ctx,
                )
                self.assertTrue(mt_res["ok"] and mt_res["verified"], mt_res)
                self.assertEqual(bridge.model_pivot[:3], [3.0, 7.0, -1.0])

                ctx["callId"] = "call_mt_undo"
                mt_undo = await scene.invoke(agent, "scene.undo", {"undoToken": mt_res["undoToken"]}, ctx)
                self.assertTrue(mt_undo["ok"] and mt_undo["verified"], mt_undo)
                self.assertEqual(bridge.model_pivot[:3], [0.0, 5.0, 0.0])

        asyncio.run(run())

    # --- P1-05: Prompt Compaction, Timing Telemetry, & Safe Parallel Read-Only Batching ---
    def test_p1_05_prompt_compaction_telemetry_and_parallel_read_batching(self):
        # 1. Decision contract validates observe.calls & rejects calls on non-observe
        dec = Decision.parse('{"kind":"observe","calls":[{"tool":"scene.overview","args":{}},{"tool":"file.list","args":{}}]}')
        self.assertEqual(len(dec.calls), 2)
        with self.assertRaises(ValueError):
            Decision.parse('{"kind":"call","calls":[{"tool":"scene.overview","args":{}}]}')

        # 2. Compact prompt drops empty defaults and trims history > 6
        raw_base = {
            "history": [{"id": i, "role": "user", "text": "x" * 1200, "references": {}} for i in range(10)],
            "focused": [],
            "files": [],
            "selections": [],
            "steering": [],
            "role": "",
            "feature": None,
            "localHighlight": None,
            "previewOnly": False,
            "readOnly": False,
            "editor": {},
            "tools": {"scene.overview": "schema"},
            "results": [],
            "user": "check",
        }
        compact, breakdown = loop._compact_prompt_payload(raw_base)
        self.assertNotIn("focused", compact)
        self.assertNotIn("localHighlight", compact)
        self.assertEqual(len(compact["history"]), 6)
        self.assertEqual(len(compact["history"][0]["text"]), 800)
        self.assertEqual(len(compact["history"][-1]["text"]), 1200)
        self.assertGreater(breakdown["totalChars"], breakdown["system"])

        # 3. End-to-end loop: batch 2 read tools in 1 model call + reject write inside observe.calls
        async def run():
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                bridge = _ScriptStudioBridge()
                agent, sid, data_dir, proj_dir = self._make_agent(tmp, bridge)
                client = _SequenceClient(
                    [
                        {
                            "kind": "observe",
                            "calls": [
                                {"tool": "scene.overview", "args": {"maxDepth": 2}},
                                {"tool": "project.list", "args": {}},
                            ],
                        },
                        {
                            "kind": "observe",
                            "calls": [{"tool": "project.write", "args": {"path": "x.lua", "content": "1"}}],
                        },
                        {"kind": "finish", "message": "观察完成。", "outcome": "answer"},
                    ]
                )
                orig_resolve = loop.intake.resolve

                def _fake_resolve(ag, req):
                    ctx = {
                        "sessionId": sid,
                        "projectId": "proj_1",
                        "requestId": "req_p1_05",
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "previewOnly": False,
                        "allowStudio": True,
                        "root": proj_dir,
                        "dataDir": data_dir,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "instruction": req["user_text"],
                        "context_ok": lambda: True,
                    }
                    return ctx, client

                loop.intake.resolve = _fake_resolve
                try:
                    res = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "并行检查工程与场景", "mode": "agent"},
                    )
                finally:
                    loop.intake.resolve = orig_resolve

                self.assertEqual(res["status"], "answered")
                # Both read tools ran in step 1; write tool in observe.calls was NOT executed
                tool_names = [e["tool"] for e in res["assistantMessage"]["tool_events"]]
                self.assertIn("scene.overview", tool_names)
                self.assertIn("project.list", tool_names)
                self.assertNotIn("project.write", tool_names)
                # Telemetry breakdown present
                metrics = res["workflow"]["metrics"]
                tb = metrics["timingBreakdown"]
                pp = metrics["promptProfile"]
                self.assertIn("modelTotalSec", tb)
                self.assertIn("toolTotalSec", tb)
                self.assertIn("hostOverheadSec", tb)
                self.assertEqual(pp["steps"], 3)
                self.assertGreater(pp["maxPromptChars"], 0)

        asyncio.run(run())

    # --- Batch 2.9.1 P1-A: External Attachment Constraints & Unresolved Endpoint Guard ---
    def test_b291_p1a_external_attachment_and_unresolved_constraint_guard(self):
        script = scene_luau.SCRIPT
        for token in (
            "local function attachmentPart(att)",
            "local function resolveJointEndpoints(j)",
            "local function resolveJointPartner(j, p)",
            "local function ownerModel(part)",
            "j.Attachment0, j.Attachment1",
            "externalConnectionCount=externalConnectionCount",
            "unresolvedConnectionCount=unresolvedConnectionCount",
            "hasExternalConnections=externalConnectionCount > 0",
            "hasUnresolvedConnections=unresolvedConnectionCount > 0",
            "Model has unresolved constraint endpoint",
            "Model has external constraint",
        ):
            self.assertIn(token, script)
        # describe() must receive memberSet computed across all roots before describing parts
        self.assertIn("table.insert(state.parts,describe(p, memberSet))", script)
        self.assertIn("originals[c.id]=describe(p, memberSet)", script)

        # Verify modelTransform refuses when Studio reports external HingeConstraint (zero displacement)
        async def run():
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                bridge = _SceneMockBridge()
                bridge.part["connections"] = [
                    {
                        "type": "HingeConstraint",
                        "name": "HingeConstraint",
                        "scope": "external",
                        "target": "ExternalAnchor",
                        "targetId": "ext_anchor",
                        "targetPath": "Workspace.ExternalAnchor",
                        "targetModelId": "",
                        "targetModelPath": "",
                    }
                ]
                bridge.part["transformConstraints"] = {
                    "connected": True,
                    "connectionCount": 1,
                    "jointTypes": ["HingeConstraint"],
                    "surfaceSnapOnly": False,
                    "canDetachSurfaceSnaps": False,
                    "externalConnectionCount": 1,
                    "unresolvedConnectionCount": 0,
                    "hasExternalConnections": True,
                    "hasUnresolvedConnections": False,
                }
                orig_exec = bridge.execute_luau

                async def _refuse_external(script_txt, studio_id=None, timeout=25, datamodel_type="Edit"):
                    start = script_txt.find("JSONDecode(")
                    lb = script_txt.find("[", start)
                    eq_end = script_txt.find("[", lb + 1)
                    eq = script_txt[lb + 1 : eq_end]
                    end_idx = script_txt.find(f"]{eq}]", eq_end + 1)
                    payload = json.loads(script_txt[eq_end + 1 : end_idx])
                    if payload.get("op") == "write" and payload.get("action") == "model_transform":
                        return {
                            "ok": False,
                            "request": payload["request"],
                            "error": "Model has external constraint (HingeConstraint -> Workspace.ExternalAnchor) outside model; refusing PivotTo",
                        }
                    return await orig_exec(script_txt, studio_id=studio_id, timeout=timeout, datamodel_type=datamodel_type)

                bridge.execute_luau = _refuse_external
                agent, sid, data_dir, proj_dir = self._make_agent(tmp, bridge)
                bound = await scene.bind(bridge)
                ctx = {
                    "projectId": "proj_1",
                    "sessionId": sid,
                    "dataDir": data_dir,
                    "root": proj_dir,
                    "runId": "run_b291_p1a",
                    "callId": "call_p1a",
                    "allowStudio": True,
                    "selection": [],
                    "context_ok": lambda: True,
                    **bound,
                }
                pivot_before = list(bridge.model_pivot)
                res = await scene.invoke(
                    agent,
                    "scene.patch",
                    {"modelTransform": {"deltaPosition": [4.0, 0.0, 0.0]}},
                    ctx,
                )
                self.assertFalse(res["ok"])
                self.assertIn("external constraint", res.get("summary", "").lower())
                self.assertEqual(bridge.model_pivot, pivot_before)

        asyncio.run(run())

    # --- Batch 2.9.1 P1-B: Precise Read-Failure Clearing Matrix ---
    def test_b291_p1b_precise_read_failure_clearing_matrix(self):
        ctx_q = {"projectId": "proj_1", "studioId": "stu_1"}

        # 1. Same Workspace scene.overview (maxDepth=9 -> maxDepth=3) clears
        q_ov9 = contracts.infer_read_query_key("scene.overview", {"maxDepth": 9}, ctx_q)
        q_ov3 = contracts.infer_read_query_key("scene.overview", {"maxDepth": 3}, ctx_q)
        self.assertEqual(q_ov9, q_ov3)
        f1 = [{"tool": "scene.overview", "target": "", "queryKey": q_ov9, "effect": "read", "summary": "bad maxDepth"}]
        self.assertEqual(loop._clear_resolved_read_failures(f1, "scene.overview", "Workspace", query_key=q_ov3), [])

        # 2. Model A fail -> Model A retry succeeds -> clears
        q_ma = contracts.infer_read_query_key("scene.inspect", {"modelId": "model_a"}, ctx_q)
        f2 = [{"tool": "scene.inspect", "target": "model_a", "queryKey": q_ma, "effect": "read", "summary": "timeout"}]
        self.assertEqual(loop._clear_resolved_read_failures(f2, "scene.inspect", "model_a", query_key=q_ma), [])

        # 3. Model A fail -> Model B succeeds -> preserves Model A
        q_mb = contracts.infer_read_query_key("scene.inspect", {"modelId": "model_b"}, ctx_q)
        f3 = [{"tool": "scene.inspect", "target": "model_a", "queryKey": q_ma, "effect": "read", "summary": "missing"}]
        kept3 = loop._clear_resolved_read_failures(f3, "scene.inspect", "model_b", query_key=q_mb)
        self.assertEqual(len(kept3), 1)
        self.assertEqual(kept3[0]["target"], "model_a")

        # 4. Specified modelId fail -> current selection scene.inspect({}) succeeds -> preserves specified modelId fail
        q_miss = contracts.infer_read_query_key("scene.inspect", {"modelId": "scene_missing_4fa7"}, ctx_q)
        q_sel = contracts.infer_read_query_key("scene.inspect", {}, ctx_q)
        self.assertNotEqual(q_miss, q_sel)
        f4 = [{"tool": "scene.inspect", "target": "scene_missing_4fa7", "queryKey": q_miss, "effect": "read", "summary": "Model not found"}]
        kept4 = loop._clear_resolved_read_failures(f4, "scene.inspect", "", query_key=q_sel)
        self.assertEqual(len(kept4), 1)
        self.assertEqual(kept4[0]["target"], "scene_missing_4fa7")
        # Legacy empty target without queryKey must NOT act as wildcard
        f4_legacy = [{"tool": "scene.inspect", "target": "scene_missing_4fa7", "effect": "read", "summary": "Model not found"}]
        self.assertEqual(len(loop._clear_resolved_read_failures(f4_legacy, "scene.inspect", "")), 1)

        # 5. Write failure -> any read succeeds -> preserves write failure
        f5 = [{"tool": "scene.patch", "target": "model_a", "effect": "modify", "summary": "write failed"}]
        kept5 = loop._clear_resolved_read_failures(f5, "scene.inspect", "model_a", query_key=q_ma)
        self.assertEqual(len(kept5), 1)

        # 6. End-to-end loop: repro29 P1-B (missing modelId fail + current selection inspect ok) & parallel 3-read with 1 fail
        async def run():
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                bridge = _SceneMockBridge()
                orig_exec = bridge.execute_luau

                async def _exec_with_missing_model(script_txt, studio_id=None, timeout=25, datamodel_type="Edit"):
                    start = script_txt.find("JSONDecode(")
                    lb = script_txt.find("[", start)
                    eq_end = script_txt.find("[", lb + 1)
                    eq = script_txt[lb + 1 : eq_end]
                    end_idx = script_txt.find(f"]{eq}]", eq_end + 1)
                    payload = json.loads(script_txt[eq_end + 1 : end_idx])
                    if payload.get("op") == "read" and (payload.get("scope") or {}).get("modelId") == "scene_missing_4fa7":
                        return {"ok": False, "request": payload["request"], "error": "Missing target"}
                    if payload.get("op") == "overview":
                        return {"ok": True, "request": payload["request"], "root": "Workspace", "totalInstances": 1, "classCounts": {"Part": 1}, "items": [], "truncated": False}
                    return await orig_exec(script_txt, studio_id=studio_id, timeout=timeout, datamodel_type=datamodel_type)

                bridge.execute_luau = _exec_with_missing_model
                agent, sid, data_dir, proj_dir = self._make_agent(tmp, bridge)
                client = _SequenceClient(
                    [
                        {"kind": "observe", "tool": "scene.inspect", "args": {"modelId": "scene_missing_4fa7"}},
                        {"kind": "observe", "tool": "scene.inspect", "args": {}},
                        {"kind": "finish", "message": "指定模型不存在，当前选中对象可读取。", "outcome": "answer"},
                    ]
                )
                orig_resolve = loop.intake.resolve

                def _fake_resolve(ag, req):
                    ctx = {
                        "sessionId": sid,
                        "projectId": "proj_1",
                        "requestId": req.get("request_id", "req_b291_p1b"),
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "previewOnly": False,
                        "allowStudio": True,
                        "root": proj_dir,
                        "dataDir": data_dir,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "instruction": req["user_text"],
                        "context_ok": lambda: True,
                    }
                    return ctx, client

                loop.intake.resolve = _fake_resolve
                try:
                    res = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "request_id": "req_b291_seq", "user_text": "检查 scene_missing_4fa7 和当前选中", "mode": "agent"},
                    )
                    unresolved = res["workflow"]["gate"]["unresolvedFailures"]
                    self.assertEqual(unresolved, ["scene_missing_4fa7"], res)
                    self.assertEqual(res["status"], "blocked")

                    # Parallel 3-target read with 1 failure preserves that failure independently
                    client._responses = [
                        {
                            "kind": "observe",
                            "calls": [
                                {"tool": "scene.inspect", "args": {"modelId": "scene_missing_4fa7"}},
                                {"tool": "scene.inspect", "args": {}},
                                {"tool": "scene.overview", "args": {"maxDepth": 2}},
                            ],
                        },
                        {"kind": "finish", "message": "并行检查完成，1项缺失。", "outcome": "answer"},
                    ]
                    res2 = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "request_id": "req_b291_par", "user_text": "并行检查三个目标", "mode": "agent"},
                    )
                    unresolved2 = res2["workflow"]["gate"]["unresolvedFailures"]
                    self.assertEqual(unresolved2, ["scene_missing_4fa7"], res2)
                    self.assertEqual(res2["status"], "blocked")
                finally:
                    loop.intake.resolve = orig_resolve

        asyncio.run(run())

    # --- Batch 2.9.2 P1-01: Model Transform Contract & Verified Write-Retry Recovery ---
    def test_b292_p1_01_model_transform_contract_and_verified_write_retry_recovery(self):
        schema = scene.SCHEMAS["scene.patch"]
        self.assertIn("NEVER pass modelRootId", schema)
        self.assertIn("modelTransformTarget.patchArgs", schema)

        # Negative tests on _reconcile_recovered_write_failures
        intent_up2 = contracts.infer_write_intent_digest("scene.patch", {"modelTransform": {"deltaPosition": [0, 2, 0]}})
        intent_up5 = contracts.infer_write_intent_digest("scene.patch", {"modelTransform": {"deltaPosition": [0, 5, 0]}})
        self.assertEqual(
            intent_up2,
            contracts.infer_write_intent_digest("scene.patch", {"modelId": "mdl_1", "modelTransform": {"deltaPosition": [0, 2, 0]}}),
        )
        self.assertNotEqual(intent_up2, intent_up5)

        base_fail = {
            "tool": "scene.patch",
            "target": "mdl_1",
            "writeIntentDigest": intent_up2,
            "effect": "modify",
            "status": "rejected",
            "mutated": False,
            "projectId": "proj_1",
            "studioId": "stu_scene",
            "summary": "missing modelId",
        }
        # 1) Different target -> preserved
        kept, rec = loop._reconcile_recovered_write_failures(
            [base_fail],
            tool_name="scene.patch",
            op_target="mdl_other",
            data={"modelRootId": "mdl_other"},
            write_intent_digest=intent_up2,
            project_id="proj_1",
            studio_id="stu_scene",
            call_id="c2",
            write_ok=True,
            write_mutated=True,
            write_verified=True,
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(rec, [])

        # 2) Different modification parameters -> preserved
        kept, rec = loop._reconcile_recovered_write_failures(
            [base_fail],
            tool_name="scene.patch",
            op_target="mdl_1",
            data={"modelRootId": "mdl_1"},
            write_intent_digest=intent_up5,
            project_id="proj_1",
            studio_id="stu_scene",
            call_id="c2",
            write_ok=True,
            write_mutated=True,
            write_verified=True,
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(rec, [])

        # 3) Unconfirmed prior write (status="unknown") -> preserved
        kept, rec = loop._reconcile_recovered_write_failures(
            [{**base_fail, "status": "unknown"}],
            tool_name="scene.patch",
            op_target="mdl_1",
            data={"modelRootId": "mdl_1"},
            write_intent_digest=intent_up2,
            project_id="proj_1",
            studio_id="stu_scene",
            call_id="c2",
            write_ok=True,
            write_mutated=True,
            write_verified=True,
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(rec, [])

        # 4) Empty target -> never wildcarded
        kept, rec = loop._reconcile_recovered_write_failures(
            [{**base_fail, "target": ""}],
            tool_name="scene.patch",
            op_target="mdl_1",
            data={"modelRootId": "mdl_1"},
            write_intent_digest=intent_up2,
            project_id="proj_1",
            studio_id="stu_scene",
            call_id="c2",
            write_ok=True,
            write_mutated=True,
            write_verified=True,
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(rec, [])

        self._check_model_transform_retry(include_failed_x=False)

    def test_retrying_y_does_not_erase_a_distinct_failed_x_move(self):
        self._check_model_transform_retry(include_failed_x=True)

    def _check_model_transform_retry(self, *, include_failed_x):
        # End-to-end loop: inspect exposes modelTransformTarget; step 1 wrong modelId fails -> step 2 selection retry succeeds -> completed + undoable
        async def run():
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                bridge = _SceneMockBridge()
                orig_exec = bridge.execute_luau

                async def _exec_reject_bad_model_id(script_txt, studio_id=None, timeout=25, datamodel_type="Edit"):
                    start = script_txt.find("JSONDecode(")
                    lb = script_txt.find("[", start)
                    eq_end = script_txt.find("[", lb + 1)
                    eq = script_txt[lb + 1 : eq_end]
                    end_idx = script_txt.find(f"]{eq}]", eq_end + 1)
                    payload = json.loads(script_txt[eq_end + 1 : end_idx])
                    if payload.get("op") == "read" and (payload.get("scope") or {}).get("modelId") == "mdl_1":
                        return {"ok": False, "request": payload["request"], "error": "未找到指定模型。"}
                    return await orig_exec(script_txt, studio_id=studio_id, timeout=timeout, datamodel_type=datamodel_type)

                bridge.execute_luau = _exec_reject_bad_model_id
                agent, sid, data_dir, proj_dir = self._make_agent(tmp, bridge)
                bound = await scene.bind(bridge)

                # Inspect returns structured modelTransformTarget distinct from modelRootId
                ins_ctx = {
                    "projectId": "proj_1",
                    "sessionId": sid,
                    "dataDir": data_dir,
                    "root": proj_dir,
                    "runId": "run_ins",
                    "allowStudio": True,
                    "selection": [],
                    "context_ok": lambda: True,
                    **bound,
                }
                ins = await scene.invoke(agent, "scene.inspect", {}, ins_ctx)
                self.assertTrue(ins["ok"])
                self.assertEqual(ins["data"]["modelRootId"], "mdl_1")
                self.assertEqual(ins["data"]["modelTransformTarget"], {"mode": "selection", "patchArgs": {}})

                other_calls = []
                if include_failed_x:
                    other_calls = [
                        {"kind": "observe", "tool": "scene.inspect", "args": {}},
                        {
                            "kind": "call",
                            "tool": "scene.patch",
                            "args": {"modelId": "mdl_1", "modelTransform": {"deltaPosition": [1, 0, 0]}},
                        },
                    ]
                client = _SequenceClient(
                    [
                        {"kind": "call", "tool": "scene.patch", "args": {"modelId": "mdl_1", "modelTransform": {"deltaPosition": [0, 2, 0]}}},
                        *other_calls,
                        {"kind": "call", "tool": "scene.patch", "args": {"modelTransform": {"deltaPosition": [0, 2, 0]}}},
                        {"kind": "finish", "message": "已将当前选中模型整体向上移动 2 格。", "outcome": "completed"},
                    ]
                )
                orig_resolve = loop.intake.resolve

                def _fake_resolve(ag, req):
                    ctx = {
                        "sessionId": sid,
                        "projectId": "proj_1",
                        "requestId": "req_b292_retry",
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "previewOnly": False,
                        "allowStudio": True,
                        "root": proj_dir,
                        "dataDir": data_dir,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "instruction": req["user_text"],
                        "context_ok": lambda: True,
                    }
                    return ctx, client

                loop.intake.resolve = _fake_resolve
                try:
                    res = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "把当前选中的模型整体抬高 2 格", "mode": "agent"},
                    )
                finally:
                    loop.intake.resolve = orig_resolve

                if include_failed_x:
                    self.assertEqual(res["status"], "partial", res["operationReceipt"])
                    self.assertFalse(res["ok"])
                    self.assertEqual(res["mutationStatus"], "partial")
                    self.assertEqual(res["workflow"]["gate"]["unresolvedFailures"], ["mdl_1"])
                else:
                    self.assertEqual(res["status"], "completed", res)
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["mutationStatus"], "verified")
                    self.assertEqual(res["workflow"]["gate"]["unresolvedFailures"], [])
                self.assertTrue(res["undoable"])
                self.assertEqual(res["operationReceipt"]["verifiedCount"], 1)
                # Reopen the journal to verify the next turn sees the same outcome as the receipt.
                task = Journal(agent.journal.db).list_tasks(sid, "proj_1")[0]
                self.assertEqual(len(task["completedOps"]), 1)
                self.assertEqual(
                    [op["writeIntentDigest"] for op in task["failedOps"]],
                    [contracts.infer_write_intent_digest("scene.patch", {"modelTransform": {"deltaPosition": [1, 0, 0]}})]
                    if include_failed_x else [],
                )
                self.assertEqual(
                    task["completedOps"][0]["recoveredCallIds"],
                    [res["operationReceipt"]["recoveredFailures"][0]["callId"]],
                )
                self.assertEqual(
                    res["operationReceipt"]["recoveredFailures"][0]["writeIntentDigest"],
                    contracts.infer_write_intent_digest("scene.patch", {"modelTransform": {"deltaPosition": [0, 2, 0]}}),
                )
                self.assertEqual(res["workflow"]["gate"]["recoveredFailureCount"], 1)
                self.assertEqual(res["operationReceipt"]["recoveredFailureCount"], 1)
                self.assertIn("已自动恢复 1 次失败尝试", res["operationReceipt"]["hostSummary"])
                self.assertEqual(bridge.model_pivot[:3], [0.0, 7.0, 0.0])

                # Undo restores original coordinates cleanly
                undo_res = await transactions.undo(agent, "proj_1", sid, res["runId"])
                self.assertTrue(undo_res["ok"], undo_res)
                self.assertEqual(bridge.model_pivot[:3], [0.0, 5.0, 0.0])

        asyncio.run(run())

    def test_task_recovery_requires_same_run_intent_and_proven_nonmutation(self):
        with tempfile.TemporaryDirectory() as td:
            agent, sid, _, _ = self._make_agent(Path(td), _SceneMockBridge())
            journal = agent.journal
            tid = journal.create_or_update_task(sid, "proj_1", title="retry")["id"]
            base = dict(runId="r", projectId="proj_1", studioId="s", target="same",
                        tool="scene.patch", writeIntentDigest="Y")
            failures = [
                {**base, "status": "rejected", "mutated": False, "callId": str(i), **delta}
                for i, delta in enumerate((
                    {}, {"writeIntentDigest": "X"}, {"runId": "older"}, {"mutated": True},
                    {"status": "unknown"}, {"status": "partial"}, {"studioId": "other"},
                    {"projectId": "other"}, {"tool": "scene.create"}, {"writeIntentDigest": ""},
                ))
            ]
            for failure in failures:
                journal.record_task_progress(tid, failed_op=failure, run_id="r")
            ids = [f["callId"] for f in failures]
            verified = dict(base, callId="ok", recoveredCallIds=ids)
            for _ in range(2):
                updated = journal.record_task_progress(tid, verified_op=verified, run_id="r")
                self.assertEqual(updated["failedOps"], failures[1:])
                self.assertEqual(updated["completedOps"], [verified])

    # --- Batch 2.9.2 P1-02: Complete Read-Query Identity Matrix ---
    def test_b292_p1_02_complete_read_query_identity_matrix(self):
        ctx_q = {"studioId": "QA", "projectId": "QA"}
        cases = [
            ("overview retry", "scene.overview", {"maxDepth": 7}, {"root": "Workspace", "maxDepth": 2}, False),
            ("selected vs model", "scene.inspect", {"modelId": "scene_missing_4fa7"}, {}, True),
            ("two visual candidates", "scene.resolve", {"observationId": "obs_A", "candidate": "01", "level": "part"}, {"observationId": "obs_A", "candidate": "02", "level": "part"}, True),
            ("same UV new frame", "scene.resolve", {"frameId": 4, "generation": 1, "uv": [0.4, 0.3]}, {"frameId": 5, "generation": 1, "uv": [0.4, 0.3]}, True),
            ("opposite rays", "scene.probe", {"kind": "raycast", "origin": [1, 3, 5], "direction": [1, 0, 0]}, {"kind": "raycast", "origin": [1, 3, 5], "direction": [-1, 0, 0]}, True),
            ("distinct script paths", "script.inspect", {"studioPath": "ServerScriptService.gatecheck"}, {"studioPath": "ServerScriptService.GateCheck"}, True),
            ("distinct workspace case", "scene.overview", {"root": "Workspace.westbeacon"}, {"root": "Workspace.WestBeacon"}, True),
        ]
        for label, tool, args_a, args_b, expect_diff in cases:
            ka = contracts.infer_read_query_key(tool, args_a, ctx_q)
            kb = contracts.infer_read_query_key(tool, args_b, ctx_q)
            if expect_diff:
                self.assertNotEqual(ka, kb, f"{label}: expected distinct keys, got {ka}")
            else:
                self.assertEqual(ka, kb, f"{label}: expected equal keys, got {ka} vs {kb}")

        # Case-sensitive script.inspect failure must NOT be cleared by differently-cased script path
        k_lower = contracts.infer_read_query_key("script.inspect", {"studioPath": "ServerScriptService.gatecheck"}, ctx_q)
        k_upper = contracts.infer_read_query_key("script.inspect", {"studioPath": "ServerScriptService.GateCheck"}, ctx_q)
        failures = [
            {
                "tool": "script.inspect",
                "target": "ServerScriptService.gatecheck",
                "queryKey": k_lower,
                "effect": "read",
                "summary": "not found",
            }
        ]
        kept = loop._clear_resolved_read_failures(
            failures, "script.inspect", "ServerScriptService.GateCheck", query_key=k_upper
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["target"], "ServerScriptService.gatecheck")
        # Even without queryKey fallback, exact case must not conflate Roblox paths
        kept_no_q = loop._clear_resolved_read_failures(
            [{"tool": "script.inspect", "target": "ServerScriptService.gatecheck", "effect": "read"}],
            "script.inspect",
            "ServerScriptService.GateCheck",
        )
        self.assertEqual(len(kept_no_q), 1)


if __name__ == "__main__":
    unittest.main()
