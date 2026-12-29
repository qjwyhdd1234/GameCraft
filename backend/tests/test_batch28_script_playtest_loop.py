"""Batch 2.8 regression tests: AI-native script check/inspect/sync/undo and playtest control/output."""

from __future__ import annotations

import hashlib
import json
import re
import sys
import tempfile
import unittest
from unittest.mock import patch as patch_env
from pathlib import Path
from types import SimpleNamespace

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import sqlite3
from gas.agent.runtime import authz, contracts, loop, playtest, scripts, tools  # noqa: E402
from gas.agent.runtime.journal import Journal  # noqa: E402
from gas.agent.workflow import SteerBroker  # noqa: E402


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _FakeStudioScriptBridge:
    """In-memory Roblox Studio simulator for Batch 2.8 script & playtest safety tests."""

    def __init__(self, *, studio_id: str = "studio_b28", file_name: str = "TestPlace.rbxl") -> None:
        self.studio_id = studio_id
        self.file_name = file_name
        self.identity = {
            "workspace": "ws_b28_001",
            "place": "12345",
            "universe": "67890",
            "version": "1",
        }
        self.is_playing = False
        self.console_lines: list[str] = []
        self.console_error: Exception | None = None
        self.play_calls: list[bool] = []
        self.write_count = 0
        self.destroyed_paths: list[str] = []
        self.objects: dict[str, dict] = {
            "ServerScriptService.Main": {
                "fullName": "ServerScriptService.Main",
                "name": "Main",
                "className": "Script",
                "instanceHandle": "debug:h_main_1",
                "instanceId": "gc_main_1",
                "source": "print('hello v1')\n",
            },
            "ServerScriptService.DoorFolder": {
                "fullName": "ServerScriptService.DoorFolder",
                "name": "DoorFolder",
                "className": "Folder",
                "instanceHandle": "debug:h_folder_1",
                "instanceId": "gc_folder_1",
                "source": None,
            },
            "ServerScriptService.ClientOnly": {
                "fullName": "ServerScriptService.ClientOnly",
                "name": "ClientOnly",
                "className": "LocalScript",
                "instanceHandle": "debug:h_local_1",
                "instanceId": "gc_local_1",
                "source": "print('client')\n",
            },
        }
        self._handle_seq = 100
        self.on_play_start = None

    async def list_studios(self, **_kwargs):
        return [
            {
                "id": self.studio_id,
                "file": self.file_name,
                "name": self.file_name,
                "active": True,
                "reachable": True,
                "mode": "Play" if self.is_playing else "Edit",
            }
        ]

    async def resolve_studio_id(self, studio_id=None):
        return studio_id or self.studio_id

    async def get_studio_state(self, studio_id=None):
        if self.is_playing:
            return {
                "studio_id": self.studio_id,
                "isPlaying": True,
                "isEditMode": False,
                "datamodels": [{"type": "Edit"}, {"type": "Server"}, {"type": "Client"}],
            }
        return {
            "studio_id": self.studio_id,
            "isPlaying": False,
            "isEditMode": True,
            "datamodels": [{"type": "Edit"}],
        }

    async def start_stop_play(self, is_start: bool, studio_id=None):
        self.play_calls.append(bool(is_start))
        self.is_playing = bool(is_start)
        if is_start and callable(self.on_play_start):
            self.on_play_start(self)
        return {"ok": True, "is_start": bool(is_start)}

    async def get_console_output(self, studio_id=None):
        if self.console_error is not None:
            raise self.console_error
        return {"lines": list(self.console_lines)}

    def _extract_query(self, script_text: str) -> dict:
        # Match _luau_long_quote payload: JSONDecode([=[...]=]) or [[...]]
        m = re.search(r"JSONDecode\(\[(=*)\[(.*?)\]\1\]\)", script_text, flags=re.S)
        if not m:
            raise AssertionError("Could not parse Luau JSON payload")
        return json.loads(m.group(2))

    async def execute_luau(self, script: str, studio_id=None, timeout=25, datamodel_type="Edit"):
        q = self._extract_query(script)
        req_id = q.get("request", "")

        def _wrap(obj: dict) -> dict:
            obj["request"] = req_id
            return obj

        # Handle scene.bind() Luau program as well
        if q.get("op") == "bind":
            return _wrap({"ok": True, "identity": dict(self.identity), "selection": []})

        if self.is_playing:
            return _wrap(
                {
                    "ok": False,
                    "code": "STUDIO_NOT_IN_EDIT_MODE",
                    "error": "Studio is not in Edit mode",
                    "isEditMode": False,
                    "isRunning": True,
                }
            )
        if q.get("identity") and q["identity"] != self.identity:
            return _wrap(
                {
                    "ok": False,
                    "code": "STUDIO_IDENTITY_CHANGED",
                    "error": "Studio project identity changed",
                    "identity": dict(self.identity),
                }
            )

        op = q.get("op")
        path = str(q.get("studioPath") or "").removeprefix("game.")
        exp_h = str(q.get("expectedHandle") or "")
        exp_i = str(q.get("expectedId") or "")
        obj = self.objects.get(path)

        if op == "inspect":
            if obj is None:
                return _wrap({"ok": False, "code": "NOT_FOUND", "error": f"Script not found at {path}"})
            if exp_h and obj["instanceHandle"] != exp_h:
                return _wrap({"ok": False, "code": "INSTANCE_IDENTITY_MISMATCH", "error": "Handle mismatch"})
            if exp_i and obj["instanceId"] != exp_i:
                return _wrap({"ok": False, "code": "INSTANCE_IDENTITY_MISMATCH", "error": "ID mismatch"})
            is_sc = obj["className"] in ("Script", "LocalScript", "ModuleScript")
            return _wrap(
                {
                    "ok": True,
                    "exists": True,
                    "isEditMode": True,
                    "identity": dict(self.identity),
                    "script": {**obj, "isScript": is_sc},
                }
            )

        if op == "sync":
            sync_mode = str(q.get("syncMode") or "")
            target_cls = str(q.get("className") or "")
            if sync_mode == "create":
                if obj is not None:
                    return _wrap(
                        {
                            "ok": False,
                            "code": "TARGET_EXISTS",
                            "error": "Object already exists at target path; refusing concurrent create overwrite",
                        }
                    )
                if not q.get("createIfMissing"):
                    return _wrap({"ok": False, "code": "NOT_FOUND", "error": "Not found"})
                self._handle_seq += 1
                new_obj = {
                    "fullName": path,
                    "name": path.split(".")[-1],
                    "className": target_cls,
                    "instanceHandle": f"debug:h_new_{self._handle_seq}",
                    "instanceId": f"gc_new_{self._handle_seq}",
                    "source": str(q.get("newSource") or ""),
                }
                self.objects[path] = new_obj
                self.write_count += 1
                return _wrap(
                    {
                        "ok": True,
                        "created": True,
                        "writeMethod": "ScriptEditorService",
                        "beforeSource": "",
                        "afterSource": new_obj["source"],
                        "script": {**new_obj, "isScript": True},
                        "identity": dict(self.identity),
                        "isEditMode": True,
                    }
                )

            if sync_mode == "update" and obj is None:
                return _wrap({"ok": False, "code": "NOT_FOUND", "error": "Target missing for update"})

            if obj is not None:
                if exp_h and obj["instanceHandle"] != exp_h:
                    return _wrap({"ok": False, "code": "INSTANCE_IDENTITY_MISMATCH", "error": "Handle mismatch"})
                if exp_i and obj["instanceId"] != exp_i:
                    return _wrap({"ok": False, "code": "INSTANCE_IDENTITY_MISMATCH", "error": "ID mismatch"})
                if obj["className"] not in ("Script", "LocalScript", "ModuleScript"):
                    return _wrap(
                        {
                            "ok": False,
                            "code": "CLASS_MISMATCH",
                            "error": f"Target is {obj['className']}, not a script",
                        }
                    )
                if target_cls and obj["className"] != target_cls:
                    return _wrap(
                        {
                            "ok": False,
                            "code": "CLASS_MISMATCH",
                            "error": f"Class mismatch {obj['className']} ~= {target_cls}",
                        }
                    )
                if q.get("expectedSource") is not None and obj["source"] != q["expectedSource"]:
                    return _wrap(
                        {
                            "ok": False,
                            "code": "STUDIO_SOURCE_CONFLICT",
                            "error": "Studio script source changed before write",
                        }
                    )
                before_src = obj["source"]
                obj["source"] = str(q.get("newSource") or "")
                self.write_count += 1
                return _wrap(
                    {
                        "ok": True,
                        "created": False,
                        "writeMethod": "ScriptEditorService",
                        "beforeSource": before_src,
                        "afterSource": obj["source"],
                        "script": {**obj, "isScript": True},
                        "identity": dict(self.identity),
                        "isEditMode": True,
                    }
                )
            return _wrap({"ok": False, "code": "NOT_FOUND", "error": "Not found"})

        if op == "undo":
            if q.get("removeCreated") and not exp_h and not exp_i:
                return _wrap({"ok": False, "code": "MISSING_INSTANCE_IDENTITY", "error": "Missing handle/id"})
            if obj is None:
                return _wrap({"ok": False, "code": "NOT_FOUND", "error": "Missing target for undo"})
            if exp_h and obj["instanceHandle"] != exp_h:
                return _wrap({"ok": False, "code": "INSTANCE_IDENTITY_MISMATCH", "error": "Handle mismatch"})
            if q.get("expectedCurrentSource") is not None and obj["source"] != q["expectedCurrentSource"]:
                return _wrap(
                    {
                        "ok": False,
                        "code": "UNDO_SOURCE_CONFLICT",
                        "error": "Studio script modified after sync",
                    }
                )
            if q.get("removeCreated"):
                if obj.get("children"):
                    return _wrap({"ok": False, "code": "UNDO_CHILD_CONFLICT", "error": "Script has children"})
                self.objects.pop(path, None)
                self.destroyed_paths.append(path)
                self.write_count += 1
                return _wrap({"ok": True, "removed": True, "fullName": path, "isEditMode": True})
            obj["source"] = str(q.get("restoreSource") or "")
            self.write_count += 1
            return _wrap(
                {
                    "ok": True,
                    "removed": False,
                    "writeMethod": "ScriptEditorService",
                    "afterSource": obj["source"],
                    "script": {**obj, "isScript": True},
                    "isEditMode": True,
                }
            )

        return _wrap({"ok": False, "code": "UNKNOWN_OP", "error": f"Unknown op {op}"})


class _ScriptedModelClient:
    def __init__(self, responses: list[dict | str]) -> None:
        self._responses = list(responses)
        self.binding = contracts.Binding(provider="mock", model="mock-b28", effort="medium")
        self.calls = 0

    def supports_images(self) -> bool:
        return False

    async def ask(self, system: str, prompt: str, images=()):
        self.calls += 1
        if not self._responses:
            return {"text": json.dumps({"kind": "finish", "message": "done"})}
        nxt = self._responses.pop(0)
        text = nxt if isinstance(nxt, str) else json.dumps(nxt, ensure_ascii=False)
        return {"text": text, "usage": {"inputTokens": 100, "outputTokens": 40, "totalTokens": 140}}


class Batch28ScriptAndPlaytestLoopTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.proj_root = self.tmp_path / "project"
        (self.proj_root / "src" / "server").mkdir(parents=True, exist_ok=True)
        self.main_local = self.proj_root / "src" / "server" / "Main.server.luau"
        self.main_local.write_text("print('hello v2')\n", encoding="utf-8")
        self.bridge = _FakeStudioScriptBridge()
        self.agent = SimpleNamespace(studio_bridge=self.bridge)
        self.ctx = {
            "projectId": "proj_b28",
            "sessionId": "sess_b28",
            "runId": "run_b28_1",
            "root": self.proj_root,
            "mode": "agent",
            "allowStudio": True,
            "studioId": self.bridge.studio_id,
            "studioFile": self.bridge.file_name,
            "sceneIdentity": dict(self.bridge.identity),
            "context_ok": lambda: True,
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_tool_catalog_visibility_and_no_legacy_sync_wrapper(self) -> None:
        # 1. With Studio bound -> all 6 tools exposed including script.undo
        reg = tools.registry(self.ctx)
        for name in (
            "script.check",
            "script.inspect",
            "script.sync",
            "script.undo",
            "playtest.control",
            "playtest.output",
        ):
            self.assertIn(name, reg, f"{name} must be exposed when Studio is bound")

        # 2. Without Studio -> script.check still available, Studio tools unavailable
        ctx_no_studio = dict(self.ctx, studioId="", allowStudio=False)
        reg_no = tools.registry(ctx_no_studio)
        self.assertIn("script.check", reg_no)
        self.assertNotIn("script.sync", reg_no)
        self.assertNotIn("playtest.control", reg_no)

        # 3. Read-only mode -> only read tools exposed
        ctx_ro = dict(self.ctx, mode="plan")
        reg_ro = tools.registry(ctx_ro)
        self.assertIn("script.check", reg_ro)
        self.assertIn("script.inspect", reg_ro)
        self.assertIn("playtest.output", reg_ro)
        self.assertNotIn("script.sync", reg_ro)
        self.assertNotIn("script.undo", reg_ro)
        self.assertNotIn("playtest.control", reg_ro)

        # 4. Hard redline: scripts.py must NEVER import or wrap legacy build_luau_sync_script
        scripts_src = (BACKEND_DIR / "gas" / "agent" / "runtime" / "scripts.py").read_text(encoding="utf-8")
        self.assertNotIn("build_luau_sync_script", scripts_src)

    async def test_script_check_returns_structured_report(self) -> None:
        res = await scripts.invoke(
            self.agent,
            "script.check",
            {"paths": ["src/server/Main.server.luau"]},
            self.ctx,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["verified"])
        self.assertFalse(res["mutated"])
        data = res["data"]
        self.assertEqual(data["checkedCount"], 1)
        self.assertIn("errors", data)
        self.assertIn("warnings", data)
        self.assertIn("toolsUsed", data)
        self.assertIn("missingTools", data)

    async def test_script_inspect_sync_diff_readback_and_undo(self) -> None:
        # 1. Inspect existing Studio script
        ins = await scripts.invoke(self.agent, "script.inspect", {"studioPath": "ServerScriptService.Main"}, self.ctx)
        self.assertTrue(ins["ok"])
        h = ins["data"]["instanceHandle"]
        src_hash = ins["data"]["sourceHash"]
        self.assertEqual(h, "debug:h_main_1")
        self.assertEqual(src_hash, _sha256("print('hello v1')\n"))

        # 2. Dry-run diff preview does not mutate
        local_ver = _sha256(self.main_local.read_text(encoding="utf-8"))
        dry = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Main",
                "className": "Script",
                "localPath": "src/server/Main.server.luau",
                "expectedLocalVersion": local_ver,
                "expectedInstanceHandle": h,
                "expectedStudioSourceHash": src_hash,
                "dryRun": True,
            },
            self.ctx,
        )
        self.assertTrue(dry["ok"])
        self.assertFalse(dry["mutated"])
        self.assertEqual(self.bridge.write_count, 0)
        self.assertIn("-print('hello v1')", dry["data"]["diffPreview"])
        self.assertIn("+print('hello v2')", dry["data"]["diffPreview"])

        # 3. Real sync updates Studio, verifies readback, and returns undoToken
        synced = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Main",
                "className": "Script",
                "localPath": "src/server/Main.server.luau",
                "expectedLocalVersion": local_ver,
                "expectedInstanceHandle": h,
                "expectedStudioSourceHash": src_hash,
            },
            self.ctx,
        )
        self.assertTrue(synced["ok"])
        self.assertTrue(synced["verified"])
        self.assertTrue(synced["mutated"])
        self.assertEqual(self.bridge.objects["ServerScriptService.Main"]["source"], "print('hello v2')\n")
        undo_token = synced["undoToken"]
        self.assertTrue(undo_token.startswith("script_undo_"))

        # 4. Undo restores original source and verifies readback
        undone = await scripts.invoke(self.agent, "script.undo", {"undoToken": undo_token}, self.ctx)
        self.assertTrue(undone["ok"])
        self.assertTrue(undone["verified"])
        self.assertEqual(self.bridge.objects["ServerScriptService.Main"]["source"], "print('hello v1')\n")

    async def test_script_sync_safety_protections_refuse_unsafe_writes(self) -> None:
        # 1. Refuse same-name non-script Folder overwrite (zero writes, never destroys Folder)
        r_folder = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.DoorFolder",
                "className": "Script",
                "source": "print('nope')\n",
                "createIfMissing": True,
            },
            self.ctx,
        )
        self.assertFalse(r_folder["ok"])
        self.assertEqual(r_folder["code"], "CLASS_MISMATCH")
        self.assertIn("ServerScriptService.DoorFolder", self.bridge.objects)
        self.assertEqual(self.bridge.write_count, 0)

        # 2. Refuse same-name different-class script (LocalScript vs Script)
        r_cls = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.ClientOnly",
                "className": "Script",
                "source": "print('nope')\n",
                "expectedInstanceHandle": "debug:h_local_1",
                "expectedStudioSourceHash": _sha256("print('client')\n"),
            },
            self.ctx,
        )
        self.assertFalse(r_cls["ok"])
        self.assertEqual(r_cls["code"], "CLASS_MISMATCH")
        self.assertEqual(self.bridge.objects["ServerScriptService.ClientOnly"]["className"], "LocalScript")
        self.assertEqual(self.bridge.write_count, 0)

        # 3. Refuse blind write without expectedInstanceHandle / expectedStudioSourceHash
        r_no_id = await scripts.invoke(
            self.agent,
            "script.sync",
            {"studioPath": "ServerScriptService.Main", "source": "print('blind')\n"},
            self.ctx,
        )
        self.assertFalse(r_no_id["ok"])
        self.assertEqual(r_no_id["code"], "MISSING_INSTANCE_IDENTITY")

        r_no_hash = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Main",
                "source": "print('blind')\n",
                "expectedInstanceHandle": "debug:h_main_1",
            },
            self.ctx,
        )
        self.assertFalse(r_no_hash["ok"])
        self.assertEqual(r_no_hash["code"], "MISSING_STUDIO_SOURCE_HASH")

        # 4. Refuse stale local file version conflict
        r_local = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Main",
                "localPath": "src/server/Main.server.luau",
                "expectedLocalVersion": "deadbeef" * 8,
                "expectedInstanceHandle": "debug:h_main_1",
                "expectedStudioSourceHash": _sha256("print('hello v1')\n"),
            },
            self.ctx,
        )
        self.assertFalse(r_local["ok"])
        self.assertEqual(r_local["code"], "LOCAL_FILE_VERSION_CONFLICT")

        # 5. Refuse stale commit after manual user edit in Studio
        old_hash = _sha256("print('hello v1')\n")
        self.bridge.objects["ServerScriptService.Main"]["source"] = "print('manual user edit')\n"
        r_manual = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Main",
                "source": "print('agent overwrite')\n",
                "expectedInstanceHandle": "debug:h_main_1",
                "expectedStudioSourceHash": old_hash,
            },
            self.ctx,
        )
        self.assertFalse(r_manual["ok"])
        self.assertEqual(r_manual["code"], "STUDIO_SOURCE_CONFLICT")
        self.assertEqual(self.bridge.objects["ServerScriptService.Main"]["source"], "print('manual user edit')\n")

        # 6. Refuse write in Play mode
        self.bridge.is_playing = True
        r_play = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Main",
                "source": "print('during play')\n",
                "expectedInstanceHandle": "debug:h_main_1",
                "expectedStudioSourceHash": _sha256("print('manual user edit')\n"),
            },
            self.ctx,
        )
        self.assertFalse(r_play["ok"])
        self.assertEqual(r_play["code"], "STUDIO_NOT_IN_EDIT_MODE")
        self.bridge.is_playing = False

        # 7. Undo conflict protection: manual edit after sync blocks blind undo
        cur_hash = _sha256(self.bridge.objects["ServerScriptService.Main"]["source"])
        ok_sync = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Main",
                "source": "print('agent v3')\n",
                "expectedInstanceHandle": "debug:h_main_1",
                "expectedStudioSourceHash": cur_hash,
            },
            self.ctx,
        )
        self.assertTrue(ok_sync["ok"])
        self.bridge.objects["ServerScriptService.Main"]["source"] = "print('user edited after sync')\n"
        r_undo_conflict = await scripts.invoke(
            self.agent,
            "script.undo",
            {"undoToken": ok_sync["undoToken"]},
            self.ctx,
        )
        self.assertFalse(r_undo_conflict["ok"])
        self.assertEqual(r_undo_conflict["code"], "UNDO_SOURCE_CONFLICT")
        self.assertEqual(
            self.bridge.objects["ServerScriptService.Main"]["source"],
            "print('user edited after sync')\n",
        )

    async def test_output_after_stop_is_diagnostic_only(self) -> None:
        started = await playtest.invoke(self.agent, "playtest.control", {"action": "start"}, self.ctx)
        self.assertTrue(started["ok"])
        self.bridge.console_lines.append("R22_PASS_OLD")
        live = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertTrue(live["verified"])
        stopped = await playtest.invoke(self.agent, "playtest.control", {"action": "stop"}, self.ctx)
        self.assertTrue(stopped["ok"])
        for sid in ("fresh", self.ctx["sessionId"]):
            with self.subTest(session=sid):
                after = await playtest.invoke(self.agent, "playtest.output", {}, dict(self.ctx, sessionId=sid))
                self.assertTrue(after["ok"])
                self.assertFalse(after["verified"], after["summary"])
                self.assertFalse(after["data"]["verificationComplete"])
                self.assertFalse(after["data"]["baselineAvailable"])
                self.assertIn("R22_PASS_OLD", after["data"]["deltaLines"])

    async def test_output_other_context_does_not_consume_owner_cursor(self) -> None:
        started = await playtest.invoke(self.agent, "playtest.control", {"action": "start"}, self.ctx)
        self.assertTrue(started["ok"])
        self.bridge.console_lines.append("R22_NEW")
        for alt in ({"sessionId": "other"}, {"projectId": "other"}):
            with self.subTest(alt=alt):
                obs = await playtest.invoke(self.agent, "playtest.output", {}, dict(self.ctx, **alt))
                self.assertFalse(obs["verified"], obs["summary"])
                self.assertFalse(obs["data"]["runBoundaryConfirmed"])
        owner = await playtest.invoke(self.agent, "playtest.output", {}, dict(self.ctx, runId="next"))
        self.assertTrue(owner["verified"])
        self.assertIn("R22_NEW", owner["data"]["deltaLines"])

    async def test_playtest_ownership_delta_output_and_cleanup(self) -> None:
        # Pre-existing console error before playtest starts
        self.bridge.console_lines = [
            "ServerScriptService.OldScript:1: Pre-existing historical error",
            "Game booted in Edit",
        ]

        # 1. Start agent-owned playtest
        started = await playtest.invoke(
            self.agent,
            "playtest.control",
            {"action": "start", "timeoutSec": 2.0},
            self.ctx,
        )
        self.assertTrue(started["ok"])
        self.assertTrue(started["verified"])
        self.assertEqual(started["data"]["owner"], "agent")
        self.assertTrue(started["data"]["isPlaying"])

        # 2. New runtime error + stack trace emitted during playtest
        self.bridge.console_lines.extend(
            [
                "ServerScriptService.Main:4: attempt to index nil with 'Value'",
                "Stack Begin",
                "Script 'ServerScriptService.Main', Line 4",
                "Stack End",
            ]
        )
        out1 = await playtest.invoke(self.agent, "playtest.output", {"includePreExisting": True}, self.ctx)
        self.assertTrue(out1["ok"])
        self.assertTrue(out1["data"]["outputAvailable"])
        self.assertTrue(out1["data"]["verificationComplete"])
        self.assertEqual(out1["data"]["preExistingErrorCount"], 1)
        self.assertGreaterEqual(out1["data"]["newErrorCount"], 1)
        self.assertGreaterEqual(out1["data"]["incrementalErrorCount"], 1)
        self.assertTrue(any("attempt to index nil" in e for e in out1["data"]["newErrors"]))
        self.assertFalse(any("Pre-existing historical error" in e for e in out1["data"]["newErrors"]))
        self.assertTrue(len(out1["data"]["stackTraces"]) >= 1)

        # 3. Second incremental output read with no new lines -> incrementalLineCount == 0
        out2 = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertEqual(out2["data"]["incrementalLineCount"], 0)
        self.assertEqual(out2["data"]["newErrorCount"], out1["data"]["newErrorCount"])

        # 4. Output unavailable must report verificationComplete=False, never "0 errors"
        self.bridge.console_error = RuntimeError("Output stream disconnected")
        out_err = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertFalse(out_err["ok"])
        self.assertEqual(out_err["code"], "OUTPUT_UNAVAILABLE")
        self.assertFalse(out_err["data"]["outputAvailable"])
        self.assertFalse(out_err["data"]["verificationComplete"])
        self.bridge.console_error = None

        # 5. Stop agent-owned playtest confirms Edit mode restored
        stopped = await playtest.invoke(
            self.agent,
            "playtest.control",
            {"action": "stop", "timeoutSec": 2.0},
            self.ctx,
        )
        self.assertTrue(stopped["ok"])
        self.assertTrue(stopped["data"]["editModeConfirmed"])
        self.assertTrue(stopped["data"]["isEditMode"])

        # 6. User-started playtest session must NEVER be stopped by agent or cleanup
        self.bridge.is_playing = True
        self.agent._playtest_sessions.clear()
        refused_stop = await playtest.invoke(
            self.agent,
            "playtest.control",
            {"action": "stop", "timeoutSec": 1.0},
            self.ctx,
        )
        self.assertFalse(refused_stop["ok"])
        self.assertEqual(refused_stop["code"], "USER_PLAYTEST_SESSION_PROTECTED")
        self.assertTrue(self.bridge.is_playing)
        cleaned = await playtest.cleanup_agent_playtest(self.agent, self.ctx["runId"])
        self.assertEqual(cleaned, [])
        self.assertTrue(self.bridge.is_playing)

    async def test_ai_native_closed_loop_inspect_sync_play_diagnose_fix_retest(self) -> None:
        """Full simulated AI-native loop: sync buggy script -> playtest -> read runtime error -> stop -> fix -> retest -> 0 errors."""
        data_dir = self.tmp_path / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        db_path = str(data_dir / "journal.sqlite3")

        def _connect():
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            return conn

        journal = Journal(SimpleNamespace(_connect=_connect))
        proj = {"id": "proj_b28", "name": "B28Demo", "root": str(self.proj_root)}
        sess = {"id": "sess_b28"}

        class _DummyDB:
            def __init__(self):
                self.path = data_dir / "gamecraft.db"
                self.messages = []

            def list_messages(self, _sid, limit=16):
                return list(self.messages)

            def add_message(self, _sid, role, content, **kwargs):
                msg = {"id": f"m_{len(self.messages) + 1}", "role": role, "content": content, "meta": kwargs.get("meta") or {}}
                self.messages.append(msg)
                return msg

            def update_session(self, _sid, **_kwargs):
                return None

            def get_session_memory(self, _sid):
                return None

        class _DummyPolicy:
            max_steps_per_turn = 16

            def check_turn_budget(self, step, _tokens):
                return (step <= 16, "")

        db = _DummyDB()
        cfg = SimpleNamespace(get_project=lambda _pid: proj)
        policy_store = SimpleNamespace(load=lambda: _DummyPolicy())
        rules_store = SimpleNamespace(build_prompt_block=lambda **_kw: ("", []))

        buggy_code = "local x = nil\nprint(x.Value)\n"
        fixed_code = "local x = { Value = 42 }\nprint('fixed:', x.Value)\n"

        def _on_play(br: _FakeStudioScriptBridge):
            cur = br.objects["ServerScriptService.Main"]["source"]
            if "x.Value" in cur and "local x = nil" in cur:
                br.console_lines.append("ServerScriptService.Main:2: attempt to index nil with 'Value'")
            else:
                br.console_lines.append("fixed: 42")

        self.bridge.on_play_start = _on_play

        v1_hash = _sha256("print('hello v1')\n")
        buggy_hash = _sha256(buggy_code)

        model_client = _ScriptedModelClient(
            [
                {"kind": "observe", "tool": "script.inspect", "args": {"studioPath": "ServerScriptService.Main"}},
                {
                    "kind": "call",
                    "tool": "script.sync",
                    "args": {
                        "studioPath": "ServerScriptService.Main",
                        "className": "Script",
                        "source": buggy_code,
                        "expectedInstanceHandle": "debug:h_main_1",
                        "expectedStudioSourceHash": v1_hash,
                    },
                },
                {"kind": "call", "tool": "playtest.control", "args": {"action": "start", "timeoutSec": 2.0}},
                {"kind": "observe", "tool": "playtest.output", "args": {}},
                {"kind": "call", "tool": "playtest.control", "args": {"action": "stop", "timeoutSec": 2.0}},
                {
                    "kind": "call",
                    "tool": "script.sync",
                    "args": {
                        "studioPath": "ServerScriptService.Main",
                        "className": "Script",
                        "source": fixed_code,
                        "expectedInstanceHandle": "debug:h_main_1",
                        "expectedStudioSourceHash": buggy_hash,
                    },
                },
                {"kind": "call", "tool": "playtest.control", "args": {"action": "start", "timeoutSec": 2.0}},
                {"kind": "observe", "tool": "playtest.output", "args": {}},
                {"kind": "call", "tool": "playtest.control", "args": {"action": "stop", "timeoutSec": 2.0}},
                {
                    "kind": "finish",
                    "outcome": "completed",
                    "message": "已定位并修复 ServerScriptService.Main 空指针报错，重新试玩 0 报错并已恢复 Edit 模式。",
                },
            ]
        )

        import asyncio

        agent = SimpleNamespace(
            db=db,
            config_store=cfg,
            journal=journal,
            policy_store=policy_store,
            rules_store=rules_store,
            steer_broker=SteerBroker(),
            studio_bridge=self.bridge,
            running={},
            write_lock=asyncio.Lock(),
            viewport_stream=None,
            control_plane=None,
            usage_ledger=SimpleNamespace(record_turn=lambda *a, **kw: None),
        )

        orig_resolve = loop.intake.resolve

        def _fake_resolve(ag, req):
            ctx = {
                "sessionId": sess["id"],
                "projectId": proj["id"],
                "requestId": "req_b28_loop",
                "mode": "agent",
                "origin": "chat",
                "worker": False,
                "previewOnly": False,
                "allowStudio": True,
                "root": self.proj_root,
                "dataDir": data_dir,
                "selection": [],
                "selectionDetails": [],
                "focusedPartPaths": [],
                "modelContext": {},
                "instruction": req["user_text"],
                "context_ok": lambda: True,
            }
            return ctx, model_client

        loop.intake.resolve = _fake_resolve
        try:
            res = await loop.run(
                agent,
                {
                    "session_id": sess["id"],
                    "project_id": proj["id"],
                    "user_text": "帮我运行测试 ServerScriptService.Main，如果有报错就自动修复并重新验证",
                },
            )
        finally:
            loop.intake.resolve = orig_resolve

        self.assertEqual(res["status"], "completed")
        self.assertEqual(self.bridge.objects["ServerScriptService.Main"]["source"], fixed_code)
        self.assertFalse(self.bridge.is_playing)
        self.assertEqual(self.bridge.play_calls, [True, False, True, False])
        self.assertEqual(model_client.calls, 10)

    async def test_playtest_real_studiomcp_plaintext_state_parsing(self) -> None:
        """Real StudioMCP get_studio_state() returns plain text instead of dict."""

        async def _plaintext_state(studio_id=None):
            if self.bridge.is_playing:
                return (
                    "- Current Studio Mode: Play\n"
                    "- Available DataModels: Client, Server\n"
                    "- Focused DataModel in the viewport: Client\n"
                )
            return (
                "- Current Studio Mode: Edit\n"
                "- Available DataModels: Edit\n"
                "- Focused DataModel in the viewport: Edit\n"
            )

        self.bridge.get_studio_state = _plaintext_state

        st_edit = await playtest.invoke(self.agent, "playtest.control", {"action": "status"}, self.ctx)
        self.assertTrue(st_edit["ok"])
        self.assertFalse(st_edit["data"]["isPlaying"])
        self.assertTrue(st_edit["data"]["isEditMode"])

        started = await playtest.invoke(
            self.agent, "playtest.control", {"action": "start", "timeoutSec": 2.0}, self.ctx
        )
        self.assertTrue(started["ok"])
        self.assertTrue(started["data"]["isPlaying"])
        self.assertFalse(started["data"]["isEditMode"])

        stopped = await playtest.invoke(
            self.agent, "playtest.control", {"action": "stop", "timeoutSec": 2.0}, self.ctx
        )
        self.assertTrue(stopped["ok"])
        self.assertTrue(stopped["data"]["editModeConfirmed"])
        self.assertTrue(stopped["data"]["isEditMode"])

    async def test_playtest_console_reset_and_repeated_identical_error_capture(self) -> None:
        """Real Roblox Studio clears Output on Play start; identical repeated errors must never be cancelled out."""
        repeated_run_lines = [
            "Failed to load plugin {type=BuiltInStandalone} in datamodel PlayServer",
            "ServerScriptService.Main:2: attempt to index nil with 'MissingField'",
            "Stack Begin",
            "Script 'ServerScriptService.Main', Line 2",
            "Stack End",
        ]
        self.bridge.console_lines = list(repeated_run_lines)

        orig_exec = self.bridge.execute_luau

        async def _exec_with_print(script: str, studio_id=None, timeout=25, datamodel_type="Edit"):
            m = re.search(r'print\("(__GC_PLAY_START_[^"]+__)"\)', script)
            if m:
                self.bridge.console_lines.append(m.group(1))
                return {"ok": True}
            return await orig_exec(script, studio_id=studio_id, timeout=timeout, datamodel_type=datamodel_type)

        self.bridge.execute_luau = _exec_with_print

        def _clear_and_repeat(br: _FakeStudioScriptBridge):
            br.console_lines = list(repeated_run_lines)

        self.bridge.on_play_start = _clear_and_repeat

        started = await playtest.invoke(
            self.agent, "playtest.control", {"action": "start", "timeoutSec": 2.0}, self.ctx
        )
        self.assertTrue(started["ok"])

        out1 = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertTrue(out1["ok"])
        self.assertTrue(out1["data"]["consoleBufferReset"])
        self.assertTrue(
            any("MissingField" in e for e in out1["data"]["newErrors"]),
            f"Repeated error after console reset must be captured, got: {out1['data']}",
        )
        self.assertGreaterEqual(len(out1["data"]["stackTraces"]), 1)

        out2 = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertEqual(out2["data"]["incrementalLineCount"], 0)

        await playtest.invoke(self.agent, "playtest.control", {"action": "stop", "timeoutSec": 2.0}, self.ctx)


    async def test_b281_concurrent_create_preserves_human_source(self) -> None:
        """Probe 01: human creates same-name script between pre-inspect and commit -> must NOT overwrite."""
        orig_exec = self.bridge.execute_luau
        injected = {"done": False}

        async def _racing_exec(script: str, studio_id=None, timeout=25, datamodel_type="Edit"):
            res = await orig_exec(script, studio_id=studio_id, timeout=timeout, datamodel_type=datamodel_type)
            q = self.bridge._extract_query(script)
            if q.get("op") == "inspect" and not injected["done"]:
                injected["done"] = True
                self.bridge.objects["ServerScriptService.RaceScript"] = {
                    "fullName": "ServerScriptService.RaceScript",
                    "name": "RaceScript",
                    "className": "Script",
                    "instanceHandle": "debug:h_human_race",
                    "instanceId": "gc_human_race",
                    "source": "-- human source\nprint('keep me')\n",
                }
            return res

        self.bridge.execute_luau = _racing_exec
        res = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.RaceScript",
                "className": "Script",
                "source": "print('agent overwrite')\n",
                "createIfMissing": True,
            },
            self.ctx,
        )
        self.assertFalse(res["ok"])
        self.assertFalse(res["mutated"])
        self.assertEqual(res["code"], "TARGET_EXISTS")
        self.assertNotIn("undoToken", res)
        self.assertEqual(self.bridge.write_count, 0)
        self.assertEqual(
            self.bridge.objects["ServerScriptService.RaceScript"]["source"],
            "-- human source\nprint('keep me')\n",
        )

    def test_b281_writesource_luau_cas_and_no_fallback(self) -> None:
        """Embedded Luau writeSource must re-check expectedSource in UpdateSourceAsync and never fall back."""
        src = scripts._SCRIPT_LUAU
        self.assertIn("ses:UpdateSourceAsync(inst, function(currentSource)", src)
        self.assertIn("SCRIPT_EDITOR_UPDATE_FAILED", src)
        self.assertIn("UNDO_CHILD_CONFLICT", src)

    async def test_b281_undo_rejects_forged_dict_cross_project_and_children(self) -> None:
        """script.undo must only accept server-issued string tokens, verify projectId, and refuse destroying scripts with children."""
        forged = await scripts.invoke(
            self.agent,
            "script.undo",
            {
                "undoToken": {
                    "token": "fake",
                    "studioId": self.bridge.studio_id,
                    "studioPath": "ServerScriptService.Main",
                    "instanceHandle": "debug:h_main_1",
                    "created": True,
                    "afterSource": "print('hello v1')\n",
                    "beforeSource": "",
                }
            },
            self.ctx,
        )
        self.assertFalse(forged["ok"])
        self.assertEqual(forged["code"], "INVALID_UNDO_TOKEN")
        self.assertIn("ServerScriptService.Main", self.bridge.objects)

        created = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.TempCreated",
                "className": "Script",
                "source": "print('temp')\n",
                "createIfMissing": True,
            },
            self.ctx,
        )
        self.assertTrue(created["ok"])
        tok = created["undoToken"]

        # Cross-project undo rejected
        other_ctx = dict(self.ctx, projectId="proj_other")
        r_cross = await scripts.invoke(self.agent, "script.undo", {"undoToken": tok}, other_ctx)
        self.assertFalse(r_cross["ok"])
        self.assertEqual(r_cross["code"], "PROJECT_IDENTITY_CHANGED")

        # Created script with child instance refused
        self.bridge.objects["ServerScriptService.TempCreated"]["children"] = ["ChildModule"]
        r_child = await scripts.invoke(self.agent, "script.undo", {"undoToken": tok}, self.ctx)
        self.assertFalse(r_child["ok"])
        self.assertEqual(r_child["code"], "UNDO_CHILD_CONFLICT")
        self.assertIn("ServerScriptService.TempCreated", self.bridge.objects)

        # Removing child allows clean undo; re-using token is rejected
        self.bridge.objects["ServerScriptService.TempCreated"]["children"] = []
        r_ok = await scripts.invoke(self.agent, "script.undo", {"undoToken": tok}, self.ctx)
        self.assertTrue(r_ok["ok"])
        self.assertNotIn("ServerScriptService.TempCreated", self.bridge.objects)
        r_reuse = await scripts.invoke(self.agent, "script.undo", {"undoToken": tok}, self.ctx)
        self.assertFalse(r_reuse["ok"])
        self.assertEqual(r_reuse["code"], "INVALID_UNDO_TOKEN")

    async def test_b281_playtest_no_baseline_and_error_output_unverified(self) -> None:
        """Probes 02 & 03: missing pre-start baseline or error-dict Output must never claim verificationComplete=True."""
        # Probe 02: baseline fails before start
        self.bridge.console_error = RuntimeError("baseline unavailable")
        started = await playtest.invoke(
            self.agent, "playtest.control", {"action": "start", "timeoutSec": 2.0}, self.ctx
        )
        self.assertTrue(started["ok"])
        self.assertFalse(started["data"]["baselineAvailable"])

        self.bridge.console_error = None
        self.bridge.console_lines = ["hello from play"]
        out_no_base = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertTrue(out_no_base["ok"])
        self.assertFalse(out_no_base["verified"])
        self.assertFalse(out_no_base["data"]["verificationComplete"])

        # Probe 03: get_console_output returns {"isError": True, "error": "..."}
        async def _err_dict_console(studio_id=None):
            return {"isError": True, "error": "Output channel broken"}

        self.bridge.get_console_output = _err_dict_console
        out_err = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertFalse(out_err["ok"])
        self.assertFalse(out_err["verified"])
        self.assertEqual(out_err["code"], "OUTPUT_UNAVAILABLE")
        self.assertFalse(out_err["data"]["verificationComplete"])

        await playtest.invoke(self.agent, "playtest.control", {"action": "stop", "timeoutSec": 2.0}, self.ctx)

    async def test_b281_playtest_stop_no_state_and_write_lock(self) -> None:
        """Probe 04: stop when get_studio_state returns error dict must fail confirmation and lock script writes."""
        started = await playtest.invoke(
            self.agent, "playtest.control", {"action": "start", "timeoutSec": 2.0}, self.ctx
        )
        self.assertTrue(started["ok"])

        calls = {"n": 0}
        orig_state = self.bridge.get_studio_state

        async def _flaky_state(studio_id=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return await orig_state(studio_id=studio_id)
            return {"error": "no state confirmation"}

        self.bridge.get_studio_state = _flaky_state
        stopped = await playtest.invoke(
            self.agent, "playtest.control", {"action": "stop", "timeoutSec": 0.3}, self.ctx
        )
        self.assertFalse(stopped["ok"])
        self.assertFalse(stopped["verified"])
        self.assertEqual(stopped["code"], "EDIT_MODE_NOT_CONFIRMED")
        self.assertEqual(stopped["data"]["lifecycle"], "UNKNOWN")

        # Subsequent script.sync must be locked while playtest lifecycle is UNKNOWN
        self.bridge.get_studio_state = orig_state
        r_locked = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Main",
                "source": "print('blocked')\n",
                "expectedInstanceHandle": "debug:h_main_1",
                "expectedStudioSourceHash": _sha256("print('hello v1')\n"),
            },
            self.ctx,
        )
        self.assertFalse(r_locked["ok"])
        self.assertEqual(r_locked["code"], "STUDIO_STATE_UNCONFIRMED")

    async def test_b281_playtest_cancel_during_start_cleaned_up(self) -> None:
        """Probe 05: cancelling playtest.control(start) mid-flight must still be tracked and stopped by cleanup."""
        import asyncio

        started_evt = asyncio.Event()
        orig_start = self.bridge.start_stop_play

        async def _slow_start(is_start: bool, studio_id=None):
            res = await orig_start(is_start, studio_id=studio_id)
            if is_start:
                started_evt.set()
                await asyncio.sleep(5.0)
            return res

        self.bridge.start_stop_play = _slow_start
        task = asyncio.create_task(
            playtest.invoke(self.agent, "playtest.control", {"action": "start", "timeoutSec": 5.0}, self.ctx)
        )
        await started_evt.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertTrue(self.bridge.is_playing)
        cleaned = await playtest.cleanup_agent_playtest(self.agent, self.ctx["runId"], timeout_sec=2.0)
        self.assertTrue(cleaned)
        self.assertTrue(cleaned[0]["restoredEditMode"])
        self.assertFalse(self.bridge.is_playing)

    async def test_b281_large_script_inspect_summarize_preserves_metadata(self) -> None:
        """Probe 06: 45,000-char script.inspect summarized by loop.summarize must preserve sourceHash & handle."""
        big_src = "-- line\n" * 6000  # 48,000 chars
        self.bridge.objects["ServerScriptService.Huge"] = {
            "fullName": "ServerScriptService.Huge",
            "name": "Huge",
            "className": "Script",
            "instanceHandle": "debug:h_huge_1",
            "instanceId": "gc_huge_1",
            "source": big_src,
        }
        ins = await scripts.invoke(
            self.agent,
            "script.inspect",
            {"studioPath": "ServerScriptService.Huge", "maxChars": 50000},
            self.ctx,
        )
        self.assertTrue(ins["ok"])
        summarized = loop.summarize(ins)
        self.assertTrue(summarized["truncated"])
        data = summarized.get("data") or {}
        self.assertEqual(data.get("sourceHash"), _sha256(big_src))
        self.assertEqual(data.get("instanceHandle"), "debug:h_huge_1")
        self.assertEqual(data.get("instanceId"), "gc_huge_1")
        self.assertEqual(data.get("studioPath"), "ServerScriptService.Huge")
        self.assertEqual(data.get("className"), "Script")
        self.assertEqual(data.get("lineCount"), 6000)


    # This contract checks the entire live tool manifest in compatibility mode.
    @patch_env.dict("os.environ", {"GAMECRAFT_DEFERRED_TOOLS": "0"})
    async def test_b282_cross_turn_playtest_observe_stop_rebind_and_ownership(self) -> None:
        """Batch 2.8.2 P1-01: cross-turn Play mode exposes only playtest tools, enforces ownership, and rebinds Edit after stop."""
        import asyncio

        data_dir = self.tmp_path / "data_b282"
        data_dir.mkdir(parents=True, exist_ok=True)
        db_path = str(data_dir / "journal.sqlite3")

        def _connect():
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            return conn

        journal = Journal(SimpleNamespace(_connect=_connect))
        proj = {"id": "proj_b282", "name": "B282Demo", "root": str(self.proj_root)}

        class _DummyDB:
            def __init__(self):
                self.path = data_dir / "gamecraft.db"
                self.messages = []

            def list_messages(self, _sid, limit=16):
                return list(self.messages[-limit:])

            def add_message(self, _sid, role, content, **kwargs):
                msg = {"id": f"m_{len(self.messages) + 1}", "role": role, "content": content, "meta": kwargs.get("meta") or {}}
                self.messages.append(msg)
                return msg

            def update_session(self, _sid, **_kwargs):
                return None

            def get_session_memory(self, _sid):
                return None

        class _CaptureModel(_ScriptedModelClient):
            def __init__(self, responses):
                super().__init__(responses)
                self.prompts = []

            async def ask(self, system, prompt, images=()):
                self.prompts.append(json.loads(prompt))
                return await super().ask(system, prompt, images)

        agent = SimpleNamespace(
            db=_DummyDB(),
            config_store=SimpleNamespace(get_project=lambda _pid: proj),
            journal=journal,
            policy_store=SimpleNamespace(load=lambda: SimpleNamespace(max_steps_per_turn=12, check_turn_budget=lambda *_: (True, ""))),
            rules_store=SimpleNamespace(build_prompt_block=lambda **_kw: ("", [])),
            steer_broker=SteerBroker(),
            studio_bridge=self.bridge,
            running={},
            write_lock=asyncio.Lock(),
            viewport_stream=None,
            control_plane=None,
            usage_ledger=SimpleNamespace(record_turn=lambda *a, **kw: None),
        )

        orig_resolve = loop.intake.resolve

        async def _run_turn(sid: str, rid: str, text: str, actions: list[dict]):
            client = _CaptureModel(actions + [{"kind": "finish", "outcome": "completed", "message": "ok"}])

            def _fake_resolve(ag, req):
                return (
                    {
                        "sessionId": sid,
                        "projectId": proj["id"],
                        "requestId": rid,
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "previewOnly": False,
                        "allowStudio": True,
                        "studioId": "",
                        "root": self.proj_root,
                        "dataDir": data_dir,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "instruction": req["user_text"],
                        "context_ok": lambda: True,
                    },
                    client,
                )

            loop.intake.resolve = _fake_resolve
            try:
                await loop.run(agent, {"session_id": sid, "project_id": proj["id"], "user_text": text})
            finally:
                loop.intake.resolve = orig_resolve
            return client.prompts

        # Turn 1: start playtest and leave it running
        await _run_turn(
            "sess_A",
            "req_t1",
            "启动试玩，先别停。",
            [{"kind": "call", "tool": "playtest.control", "args": {"action": "start", "timeoutSec": 1.0}}],
        )
        self.assertTrue(self.bridge.is_playing)
        self.bridge.console_lines.append("ServerScriptService.Main:2: attempt to index nil with 'MissingField'")

        # Other session cannot stop sess_A's playtest
        other_prompts = await _run_turn(
            "sess_B",
            "req_other",
            "停止试玩",
            [{"kind": "call", "tool": "playtest.control", "args": {"action": "stop", "timeoutSec": 1.0}}],
        )
        self.assertTrue(self.bridge.is_playing)
        self.assertIn("PLAYTEST_SESSION_OWNERSHIP_MISMATCH", json.dumps(other_prompts[-1].get("results", [])))

        # Turn 2 in same session: while Playing, only playtest.* Studio tools are exposed (no scene.*/script.sync);
        # after playtest.control(stop), Edit re-binds and script.inspect unlocks in the same turn!
        t2_prompts = await _run_turn(
            "sess_A",
            "req_t2",
            "看看报错，停下来检查脚本。",
            [
                {"kind": "observe", "tool": "playtest.output", "args": {}},
                {"kind": "call", "tool": "playtest.control", "args": {"action": "stop", "timeoutSec": 1.0}},
                {"kind": "observe", "tool": "script.inspect", "args": {"studioPath": "ServerScriptService.Main"}},
            ],
        )
        t2_step1_tools = set(t2_prompts[0]["tools"].keys())
        self.assertIn("playtest.control", t2_step1_tools)
        self.assertIn("playtest.output", t2_step1_tools)
        self.assertNotIn("scene.patch", t2_step1_tools)
        self.assertNotIn("script.sync", t2_step1_tools)
        self.assertNotIn("script.inspect", t2_step1_tools)

        # After stop (step 3 prompt), Edit re-bound so script.inspect and scene.patch are back!
        t2_step3_tools = set(t2_prompts[2]["tools"].keys())
        self.assertIn("script.inspect", t2_step3_tools)
        self.assertIn("script.sync", t2_step3_tools)
        self.assertIn("scene.patch", t2_step3_tools)
        self.assertFalse(self.bridge.is_playing)
        self.assertIn("MissingField", json.dumps(t2_prompts[-1].get("results", [])))

    async def test_b282_mcp_console_iserror_and_unconfirmed_marker(self) -> None:
        """Batch 2.8.2 P1-02: MCP CallToolResult(isError=True) and unconfirmed start marker must never report verified 0 errors."""
        from gas.engines.studio_bridge import StudioBridge
        from mcp.types import CallToolResult, TextContent

        # Case A: real StudioBridge.get_console_output checks res.isError before decode_text_result
        started = await playtest.invoke(
            self.agent, "playtest.control", {"action": "start", "timeoutSec": 1.0}, self.ctx
        )
        self.assertTrue(started["ok"])

        class _ErrTransport:
            async def resolve_studio_id(self, *args, **kwargs):
                return self.bridge_id, {}

            async def call_raw(self, *args, **kwargs):
                return CallToolResult(isError=True, content=[TextContent(type="text", text="Studio disconnected")])

            get_console_output = StudioBridge.get_console_output

        tr = _ErrTransport()
        tr.bridge_id = self.bridge.studio_id
        self.bridge.get_console_output = tr.get_console_output
        out_err = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertFalse(out_err["ok"])
        self.assertFalse(out_err["verified"])
        self.assertEqual(out_err["code"], "OUTPUT_UNAVAILABLE")
        self.assertFalse(out_err["data"]["verificationComplete"])

        # Case B: non-empty baseline + unconfirmed start marker + identical repeated error after Output clear
        b2 = _FakeStudioScriptBridge()
        a2 = SimpleNamespace(studio_bridge=b2)
        ctx2 = dict(self.ctx, studioId=b2.studio_id)
        repeated = "ServerScriptService.Main:2: attempt to index nil with 'MissingField'"
        b2.console_lines = [repeated]

        async def _marker_fail(*args, **kwargs):
            return {"ok": False, "error": "marker unavailable"}

        b2.execute_luau = _marker_fail
        b2.on_play_start = lambda br: setattr(br, "console_lines", [repeated])
        s2 = await playtest.invoke(a2, "playtest.control", {"action": "start", "timeoutSec": 1.0}, ctx2)
        self.assertTrue(s2["ok"])
        out_unconf = await playtest.invoke(a2, "playtest.output", {}, ctx2)
        self.assertTrue(out_unconf["ok"])
        self.assertFalse(out_unconf["verified"])
        self.assertFalse(out_unconf["data"]["verificationComplete"])
        self.assertFalse(out_unconf["data"]["runBoundaryConfirmed"])

    # This contract checks the entire live tool manifest in compatibility mode.
    @patch_env.dict("os.environ", {"GAMECRAFT_DEFERRED_TOOLS": "0"})
    async def test_b283_same_turn_play_prompt_and_cross_turn_chat_undo(self) -> None:
        """Batch 2.8.3 P1-A & P1-B: live studioMode/tool refresh on start, persisted Edit re-bind for /api/agent/undo, and project-switch refusal."""
        import asyncio
        from gas.agent.runtime import transactions

        data_dir = self.tmp_path / "data_b283"
        data_dir.mkdir(parents=True, exist_ok=True)
        db_path = str(data_dir / "journal.sqlite3")

        def _connect():
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            return conn

        journal = Journal(SimpleNamespace(_connect=_connect))
        proj = {"id": "proj_b283", "name": "B283Demo", "root": str(self.proj_root)}

        class _DummyDB:
            def __init__(self):
                self.path = data_dir / "gamecraft.db"
                self.messages = []

            def get_session(self, sid):
                return {"id": sid, "project_id": proj["id"]}

            def list_messages(self, _sid, limit=16):
                return list(self.messages[-limit:])

            def add_message(self, _sid, role, content, **kwargs):
                msg = {"id": f"m_{len(self.messages) + 1}", "role": role, "content": content, "meta": kwargs.get("meta") or {}}
                self.messages.append(msg)
                return msg

            def update_session(self, _sid, **_kwargs):
                return None

            def get_session_memory(self, _sid):
                return None

        class _CaptureModel(_ScriptedModelClient):
            def __init__(self, responses):
                super().__init__(responses)
                self.prompts = []

            async def ask(self, system, prompt, images=()):
                self.prompts.append(json.loads(prompt))
                return await super().ask(system, prompt, images)

        agent = SimpleNamespace(
            db=_DummyDB(),
            config_store=SimpleNamespace(get_project=lambda _pid: proj, load=lambda: {"activeProjectId": proj["id"]}),
            journal=journal,
            policy_store=SimpleNamespace(load=lambda: SimpleNamespace(max_steps_per_turn=12, check_turn_budget=lambda *_: (True, ""))),
            rules_store=SimpleNamespace(build_prompt_block=lambda **_kw: ("", [])),
            steer_broker=SteerBroker(),
            studio_bridge=self.bridge,
            running={},
            write_lock=asyncio.Lock(),
            viewport_stream=None,
            control_plane=None,
            usage_ledger=SimpleNamespace(record_turn=lambda *a, **kw: None),
        )

        orig_resolve = loop.intake.resolve

        async def _run_turn(rid: str, text: str, actions: list[dict]):
            client = _CaptureModel(actions + [{"kind": "finish", "outcome": "completed", "message": "ok"}])

            def _fake_resolve(ag, req):
                return (
                    {
                        "sessionId": "sess_b283",
                        "projectId": proj["id"],
                        "requestId": rid,
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "previewOnly": False,
                        "allowStudio": True,
                        "studioId": "",
                        "root": self.proj_root,
                        "dataDir": data_dir,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "instruction": req["user_text"],
                        "context_ok": lambda: True,
                    },
                    client,
                )

            loop.intake.resolve = _fake_resolve
            try:
                await loop.run(agent, {"session_id": "sess_b283", "project_id": proj["id"], "user_text": text})
            finally:
                loop.intake.resolve = orig_resolve
            return client.prompts

        # Turn 1: start playtest -> next prompt in SAME turn must show studioMode="Play" and hide Edit tools
        t1_prompts = await _run_turn(
            "req_b283_1",
            "启动试玩",
            [{"kind": "call", "tool": "playtest.control", "args": {"action": "start", "timeoutSec": 1.0}}],
        )
        self.assertEqual(t1_prompts[0].get("studioMode"), "Edit")
        self.assertEqual(t1_prompts[-1].get("studioMode"), "Play")
        t1_play_edits = [
            t for t in t1_prompts[-1]["tools"] if t.startswith("scene.") or t in ("script.inspect", "script.sync", "script.undo")
        ]
        self.assertEqual(t1_play_edits, [])
        self.assertIn("script.check", t1_prompts[-1]["tools"])

        # Turn 2: cross-turn stop -> Edit re-bind persisted to agent_runs.scope.studio -> script.sync create
        path = "ServerScriptService.B283Created"
        await _run_turn(
            "req_b283_2",
            "停止并创建脚本",
            [
                {"kind": "call", "tool": "playtest.control", "args": {"action": "stop", "timeoutSec": 1.0}},
                {
                    "kind": "call",
                    "tool": "script.sync",
                    "args": {"studioPath": path, "className": "Script", "createIfMissing": True, "source": "-- b283"},
                },
            ],
        )
        self.assertIn(path, self.bridge.objects)
        with agent.journal.connect() as db:
            row = db.execute("SELECT run, scope FROM agent_runs WHERE request='req_b283_2'").fetchone()
        saved_studio = json.loads(row["scope"])["studio"]
        self.assertEqual(saved_studio.get("studioMode"), "Edit")
        self.assertTrue(saved_studio.get("sceneIdentity"))

        # Project-switch refusal must still hold during chat undo
        orig_ident = dict(self.bridge.identity)
        self.bridge.identity["workspace"] = "ws_switched_other"
        with self.assertRaises(ValueError):
            await transactions.undo(agent, proj["id"], "sess_b283", row["run"])
        self.assertIn(path, self.bridge.objects)
        self.bridge.identity = orig_ident

        # Restored identity -> turn-level chat undo succeeds and removes created script
        await transactions.undo(agent, proj["id"], "sess_b283", row["run"])
        self.assertNotIn(path, self.bridge.objects)


if __name__ == "__main__":
    unittest.main()
