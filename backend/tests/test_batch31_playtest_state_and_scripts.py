"""Batch 3.1 regression tests: unified Studio state parsing, N18/N19 playtest safety, and D1 script hardening."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from PIL import Image  # noqa: E402

from gas.agent.runtime import playtest, scripts  # noqa: E402
from gas.engines.spatial_studio import (  # noqa: E402
    _studio_has_client,
    is_studio_edit_state,
    is_studio_playing_state,
    normalize_studio_state,
    verify_studio_gameplay,
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_UNSET = object()


class _StudioSimBridge:
    """In-memory Studio simulator supporting plain-text/dict states, CRLF/Unicode, and racing edits."""

    def __init__(self, *, studio_id: str = "studio_b31") -> None:
        self.studio_id = studio_id
        self.identity = {
            "workspace": "ws_b31_001",
            "place": "23456",
            "universe": "78901",
            "version": "1",
        }
        self.state_override = _UNSET
        self.state_sequence: list = []
        self.is_playing = False
        self.play_calls: list[bool] = []
        self.console_lines: list[str] = []
        self.console_response_override = _UNSET
        self.console_error: Exception | None = None
        self.execute_calls: list[tuple[str, str]] = []
        self.write_count = 0
        self.objects: dict[str, dict] = {}
        self.on_play_start = None
        self.on_before_sync_write = None
        self._handle_seq = 0

    async def get_studio_state(self, studio_id=None):
        if self.state_sequence:
            return self.state_sequence.pop(0)
        if self.state_override is not _UNSET:
            return self.state_override() if callable(self.state_override) else self.state_override
        if self.is_playing:
            return (
                "- Current Studio Mode: Play\n"
                "- Available DataModels: Edit, Server, Client\n"
                "- Focused DataModel in the viewport: Client\n"
            )
        return "- Current Studio Mode: Edit\n- Available DataModels: Edit\n"

    async def start_stop_play(self, is_start: bool, studio_id=None):
        self.play_calls.append(bool(is_start))
        self.is_playing = bool(is_start)
        if is_start and callable(self.on_play_start):
            self.on_play_start(self)
        return {"ok": True, "is_start": bool(is_start)}

    async def get_console_output(self, studio_id=None):
        if self.console_error is not None:
            raise self.console_error
        if self.console_response_override is not _UNSET:
            return (
                self.console_response_override()
                if callable(self.console_response_override)
                else self.console_response_override
            )
        return {"lines": list(self.console_lines)}

    async def capture_image(self, save_to: Path, **_kwargs):
        Image.new("RGB", (96, 64), (40, 80, 120)).save(save_to, format="PNG")
        return save_to

    def _extract_query(self, script_text: str) -> dict:
        m = re.search(r"JSONDecode\(\[(=*)\[(.*?)\]\1\]\)", script_text, flags=re.S)
        if not m:
            raise AssertionError("Could not parse Luau JSON payload")
        return json.loads(m.group(2))

    async def execute_luau(self, script: str, studio_id=None, timeout=25, datamodel_type="Edit"):
        self.execute_calls.append((datamodel_type, script))
        m_marker = re.search(r'print\("(__GC_PLAY_START_[^"]+__)"\)', script)
        if m_marker:
            self.console_lines.append(m_marker.group(1))
            return {"ok": True}
        if datamodel_type in ("Server", "Client"):
            return {"ok": True, "datamodel": datamodel_type}

        q = self._extract_query(script)
        req_id = q.get("request", "")

        def _wrap(obj: dict) -> dict:
            obj["request"] = req_id
            return obj

        if self.is_playing:
            return _wrap({"ok": False, "code": "STUDIO_NOT_IN_EDIT_MODE", "error": "Not in Edit mode"})
        if q.get("identity") and q["identity"] != self.identity:
            return _wrap({"ok": False, "code": "STUDIO_IDENTITY_CHANGED", "error": "Identity changed"})

        op = q.get("op")
        path = str(q.get("studioPath") or "").removeprefix("game.")
        exp_h = str(q.get("expectedHandle") or "")
        exp_i = str(q.get("expectedId") or "")
        obj = self.objects.get(path)

        if op == "inspect":
            if obj is None:
                return _wrap({"ok": False, "code": "NOT_FOUND", "error": f"Not found: {path}"})
            if exp_h and obj["instanceHandle"] != exp_h:
                return _wrap({"ok": False, "code": "INSTANCE_IDENTITY_MISMATCH", "error": "Handle mismatch"})
            if exp_i and obj["instanceId"] != exp_i:
                return _wrap({"ok": False, "code": "INSTANCE_IDENTITY_MISMATCH", "error": "Id mismatch"})
            return _wrap(
                {
                    "ok": True,
                    "exists": True,
                    "isEditMode": True,
                    "identity": dict(self.identity),
                    "script": {**obj, "isScript": obj["className"] in scripts.VALID_SCRIPT_CLASSES},
                }
            )

        if op == "sync":
            if callable(self.on_before_sync_write):
                self.on_before_sync_write(self, q)
            sync_mode = str(q.get("syncMode") or "")
            if sync_mode == "create":
                if obj is not None:
                    return _wrap({"ok": False, "code": "TARGET_EXISTS", "error": "Already exists"})
                if not q.get("createIfMissing"):
                    return _wrap({"ok": False, "code": "NOT_FOUND", "error": "Not found"})
                self._handle_seq += 1
                new_obj = {
                    "fullName": path,
                    "name": path.split(".")[-1],
                    "className": str(q.get("className") or ""),
                    "instanceHandle": f"debug:h_new_{self._handle_seq}",
                    "instanceId": f"gc_new_{self._handle_seq}",
                    "source": str(q.get("newSource") or ""),
                    "children": [],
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
            if obj is None:
                return _wrap({"ok": False, "code": "NOT_FOUND", "error": "Missing target"})
            if q.get("expectedSource") is not None and obj["source"] != q["expectedSource"]:
                return _wrap({"ok": False, "code": "STUDIO_SOURCE_CONFLICT", "error": "CAS mismatch"})
            before = obj["source"]
            obj["source"] = str(q.get("newSource") or "")
            self.write_count += 1
            return _wrap(
                {
                    "ok": True,
                    "created": False,
                    "writeMethod": "ScriptEditorService",
                    "beforeSource": before,
                    "afterSource": obj["source"],
                    "script": {**obj, "isScript": True},
                    "identity": dict(self.identity),
                    "isEditMode": True,
                }
            )

        if op == "undo":
            if obj is None:
                return _wrap({"ok": False, "code": "NOT_FOUND", "error": "Missing target"})
            if exp_h and obj["instanceHandle"] != exp_h:
                return _wrap({"ok": False, "code": "INSTANCE_IDENTITY_MISMATCH", "error": "Handle mismatch"})
            if exp_i and obj["instanceId"] != exp_i:
                return _wrap({"ok": False, "code": "INSTANCE_IDENTITY_MISMATCH", "error": "Id mismatch"})
            if q.get("expectedCurrentSource") is not None and obj["source"] != q["expectedCurrentSource"]:
                return _wrap({"ok": False, "code": "UNDO_SOURCE_CONFLICT", "error": "Modified after sync"})
            if q.get("removeCreated"):
                if obj.get("children"):
                    return _wrap({"ok": False, "code": "UNDO_CHILD_CONFLICT", "error": "Script has children"})
                self.objects.pop(path, None)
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

        return _wrap({"ok": False, "code": "UNKNOWN_OP", "error": f"Unknown op: {op}"})


class Batch31StudioStateParserTests(unittest.TestCase):
    """Unified Studio state parsing matrix covering text, dict, conflicts, errors, Server-only, and empty."""

    def test_canonical_and_adversarial_state_matrix(self) -> None:
        cases = [
            # (name, raw, expect_client, expect_playing, expect_edit)
            (
                "text-play-client",
                "- Current Studio Mode: Play\n- Available DataModels: Edit, Server, Client",
                True,
                True,
                False,
            ),
            (
                "text-edit",
                "- Current Studio Mode: Edit\n- Available DataModels: Edit",
                False,
                False,
                True,
            ),
            (
                "dict-edit",
                {"isPlaying": False, "isEditMode": True},
                False,
                False,
                True,
            ),
            (
                "dict-client",
                {"available_datamodel_types": ["Edit", "Client", "Server"]},
                True,
                True,
                False,
            ),
            (
                "dict-play-client",
                {"mode": "Play", "available_datamodel_types": ["Edit", "Server", "Client"]},
                True,
                True,
                False,
            ),
            (
                "dict-datamodels-objs",
                {"isPlaying": True, "isEditMode": False, "datamodels": [{"type": "Edit"}, {"type": "Server"}, {"type": "Client"}]},
                True,
                True,
                False,
            ),
            (
                "json-string-edit",
                '{"isPlaying": false, "isEditMode": true}',
                False,
                False,
                True,
            ),
            (
                "dict-substring-trap",
                {"isPlaying": False, "isEditMode": True, "note": "client was playing earlier"},
                False,
                False,
                True,
            ),
            (
                "text-substring-trap",
                "Studio idle; last session stopped playing client cleanly",
                False,
                False,
                False,
            ),
            # Server-only (no Client)
            (
                "server-only-dict",
                {"available_datamodel_types": ["Edit", "Server"]},
                False,
                True,
                False,
            ),
            (
                "server-only-play-dict",
                {"mode": "Play", "isPlaying": True, "isEditMode": False, "available_datamodel_types": ["Edit", "Server"]},
                False,
                True,
                False,
            ),
            (
                "server-only-text",
                "- Current Studio Mode: Play\n- Available DataModels: Edit, Server",
                False,
                True,
                False,
            ),
            (
                "playing-bool-without-client-dm",
                {"isPlaying": True, "isEditMode": False},
                False,
                True,
                False,
            ),
            # Empty / unstructured
            ("empty-str", "", False, False, False),
            ("whitespace-str", "   \n\t ", False, False, False),
            ("empty-dict", {}, False, False, False),
            ("none", None, False, False, False),
            # Errors
            (
                "error-dict-with-client",
                {"error": "disconnected", "available_datamodel_types": ["Edit", "Client"]},
                False,
                False,
                False,
            ),
            (
                "isError-dict-with-play",
                {"isError": True, "isPlaying": True, "available_datamodel_types": ["Client"]},
                False,
                False,
                False,
            ),
            (
                "ok-false-dict-with-client",
                {"ok": False, "available_datamodel_types": ["Edit", "Client"]},
                False,
                False,
                False,
            ),
            # Conflicts
            (
                "conflict-dict-edit-and-client",
                {"isPlaying": False, "isEditMode": True, "available_datamodel_types": ["Edit", "Server", "Client"]},
                False,
                False,
                False,
            ),
            (
                "conflict-dict-playing-and-edit-true",
                {"isPlaying": True, "isEditMode": True, "available_datamodel_types": ["Client"]},
                False,
                False,
                False,
            ),
            (
                "conflict-text-edit-mode-client-dm",
                "- Current Studio Mode: Edit\n- Available DataModels: Edit, Server, Client",
                False,
                False,
                False,
            ),
            (
                "conflict-text-play-mode-edit-only",
                "- Current Studio Mode: Play\n- Available DataModels: Edit",
                False,
                False,
                False,
            ),
            (
                "conflict-dict-isPlaying-true-edit-only",
                {"isPlaying": True, "available_datamodel_types": ["Edit"]},
                False,
                False,
                False,
            ),
            # Transitional / unknown modes
            (
                "stopping-mode-with-client",
                {"mode": "Stopping", "available_datamodel_types": ["Edit", "Client"]},
                False,
                False,
                False,
            ),
            (
                "unknown-mode-with-client",
                {"mode": "Unknown", "available_datamodel_types": ["Client"]},
                False,
                False,
                False,
            ),
        ]
        for name, raw, exp_client, exp_playing, exp_edit in cases:
            with self.subTest(case=name):
                norm = normalize_studio_state(raw)
                self.assertEqual(_studio_has_client(raw), exp_client, f"{name}: client mismatch norm={norm}")
                self.assertEqual(is_studio_playing_state(raw), exp_playing, f"{name}: playing mismatch norm={norm}")
                self.assertEqual(is_studio_edit_state(raw), exp_edit, f"{name}: edit mismatch norm={norm}")
                # Playtest module aliases must agree identically with spatial_studio.
                self.assertEqual(playtest._is_playing_state(raw), exp_playing, f"{name}: playtest playing mismatch")
                self.assertEqual(playtest._is_edit_state(raw), exp_edit, f"{name}: playtest edit mismatch")


class Batch31PlaytestEdgeCaseTests(unittest.IsolatedAsyncioTestCase):
    """Offline counterexample tests for N18 (user Play, Server-only, empty, slow start) and N19 (Output gaps)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.bridge = _StudioSimBridge()
        self.agent = SimpleNamespace(studio_bridge=self.bridge)
        self.ctx = {
            "projectId": "proj_b31",
            "sessionId": "sess_b31",
            "runId": "run_b31_1",
            "root": self.tmp_path,
            "mode": "agent",
            "allowStudio": True,
            "studioId": self.bridge.studio_id,
            "sceneIdentity": dict(self.bridge.identity),
            "context_ok": lambda: True,
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_verify_gameplay_server_only_empty_and_slow_start(self) -> None:
        snaps = self.tmp_path / "snaps"
        with patch("gas.engines.spatial_studio.SNAPSHOTS_DIR", snaps), patch(
            "gas.engines.spatial_studio.asyncio.sleep", return_value=None
        ):
            # 1. Server-only already running -> no restart, no force stop, clientReady=False, passed=False
            b_srv = _StudioSimBridge()
            b_srv.state_override = "- Current Studio Mode: Play\n- Available DataModels: Edit, Server"
            res_srv = await verify_studio_gameplay(b_srv, "p_srv", self.tmp_path, capture_motion=False)
            self.assertFalse(res_srv["passed"])
            self.assertFalse(res_srv["probeResults"]["clientReady"])
            self.assertIn("clientError", res_srv["probeResults"])
            self.assertEqual(b_srv.play_calls, [])

            # 2. Empty state throughout -> fails closed, still sends stop for started session
            b_empty = _StudioSimBridge()
            b_empty.state_override = ""
            res_empty = await verify_studio_gameplay(
                b_empty,
                "p_empty",
                self.tmp_path,
                server_test_luau="return 1",
                client_test_luau="return 2",
                capture_motion=False,
            )
            self.assertFalse(res_empty["passed"])
            self.assertFalse(res_empty["probeResults"]["clientReady"])
            self.assertEqual(b_empty.play_calls, [True, False])
            self.assertEqual(b_empty.execute_calls, [])

            # 3. Slow start (Edit -> empty -> Server-only -> plain-text Play+Client) -> succeeds cleanly
            b_slow = _StudioSimBridge()
            b_slow.state_sequence = [
                "- Current Studio Mode: Edit\n- Available DataModels: Edit",
                "",
                {"mode": "Play", "available_datamodel_types": ["Edit", "Server"]},
                "- Current Studio Mode: Play\n- Available DataModels: Edit, Server, Client",
            ]
            b_slow.console_lines = []
            b_slow.on_play_start = lambda bridge: bridge.console_lines.append("Booted ok")
            res_slow = await verify_studio_gameplay(b_slow, "p_slow", self.tmp_path, capture_motion=False)
            self.assertTrue(res_slow["passed"])
            self.assertTrue(res_slow["verificationComplete"])
            self.assertTrue(res_slow["probeResults"]["clientReady"])
            self.assertEqual(b_slow.play_calls, [True, False])

            # 4. User-started plain-text Play+Client -> neither restarted nor stopped
            b_user = _StudioSimBridge()
            b_user.is_playing = True
            b_user.console_lines = ["User session ok"]
            res_user = await verify_studio_gameplay(b_user, "p_user", self.tmp_path, capture_motion=False)
            self.assertTrue(res_user["passed"])
            self.assertTrue(res_user["probeResults"]["clientReady"])
            self.assertEqual(b_user.play_calls, [])

            # 5. Incomplete / error console payload in verify_studio_gameplay -> never passes
            for bad_console in (
                {"isError": True, "error": "Output broken"},
                {"ok": False, "error": "No output"},
                {"lines": ["all good"], "truncated": True},
                {"lines": ["all good"], "incomplete": True},
                None,
            ):
                with self.subTest(bad_console=bad_console):
                    b_bad = _StudioSimBridge()
                    b_bad.console_response_override = bad_console
                    res_bad = await verify_studio_gameplay(b_bad, "p_bad", self.tmp_path, capture_motion=False)
                    self.assertFalse(res_bad["passed"])
                    self.assertFalse(res_bad["probeResults"]["outputAvailable"])

    async def test_n18_user_playtest_plaintext_protection_and_empty_status(self) -> None:
        # Empty state -> UNKNOWN, not Edit
        self.bridge.state_override = ""
        st = await playtest.invoke(self.agent, "playtest.control", {"action": "status"}, self.ctx)
        self.assertTrue(st["ok"])
        self.assertFalse(st["verified"])
        self.assertEqual(st["data"]["lifecycle"], "UNKNOWN")
        self.assertFalse(self.ctx.get("studioEditBound", True))

        # User-started Play (plain text) -> start & stop refused, cleanup skips
        self.bridge.state_override = _UNSET
        self.bridge.is_playing = True
        r_start = await playtest.invoke(self.agent, "playtest.control", {"action": "start"}, self.ctx)
        self.assertFalse(r_start["ok"])
        self.assertEqual(r_start["code"], "USER_PLAYTEST_ALREADY_RUNNING")
        r_stop = await playtest.invoke(self.agent, "playtest.control", {"action": "stop"}, self.ctx)
        self.assertFalse(r_stop["ok"])
        self.assertEqual(r_stop["code"], "USER_PLAYTEST_SESSION_PROTECTED")
        self.assertEqual(self.bridge.play_calls, [])
        cleaned = await playtest.cleanup_agent_playtest(self.agent, self.ctx["runId"])
        self.assertEqual(cleaned, [])
        self.assertTrue(self.bridge.is_playing)

        # Plain-text Play mode also blocks script.sync pre-check before calling execute_luau
        r_sync = await scripts.invoke(
            self.agent,
            "script.sync",
            {"studioPath": "ServerScriptService.Main", "className": "Script", "createIfMissing": True, "source": "-- hi"},
            self.ctx,
        )
        self.assertFalse(r_sync["ok"])
        self.assertEqual(r_sync["code"], "STUDIO_NOT_IN_EDIT_MODE")
        self.assertEqual(self.bridge.execute_calls, [])

    async def test_n18_server_only_and_slow_start_timeout_write_lock(self) -> None:
        # Server-only status reports playing=True, hasClient=False
        self.bridge.state_override = "- Current Studio Mode: Play\n- Available DataModels: Edit, Server"
        st = await playtest.invoke(self.agent, "playtest.control", {"action": "status"}, self.ctx)
        self.assertTrue(st["data"]["isPlaying"])
        self.assertFalse(st["data"]["hasClient"])
        self.assertFalse(st["data"]["isEditMode"])

        # Start times out when state never enters Play -> lifecycle=UNKNOWN, write locked
        self.bridge.state_override = "- Current Studio Mode: Edit\n- Available DataModels: Edit"
        started = await playtest.invoke(
            self.agent, "playtest.control", {"action": "start", "timeoutSec": 0.2}, self.ctx
        )
        self.assertFalse(started["ok"])
        self.assertEqual(started["code"], "PLAYTEST_START_UNCONFIRMED")
        self.assertEqual(started["data"]["lifecycle"], "UNKNOWN")
        locked, _ = playtest.is_playtest_write_locked(self.agent, self.bridge.studio_id)
        self.assertTrue(locked)

    async def test_n19_unmarked_buffer_reset_stays_unverified_across_polls(self) -> None:
        repeated_err = "ServerScriptService.Main:2: attempt to index nil with 'Value'"
        self.bridge.console_lines = [repeated_err, "noise line"]

        orig_exec = self.bridge.execute_luau

        async def _no_marker_exec(script: str, studio_id=None, timeout=25, datamodel_type="Edit"):
            if "__GC_PLAY_START_" in script:
                return {"ok": False, "error": "marker blocked"}
            return await orig_exec(script, studio_id=studio_id, timeout=timeout, datamodel_type=datamodel_type)

        self.bridge.execute_luau = _no_marker_exec
        self.bridge.on_play_start = lambda br: setattr(br, "console_lines", [repeated_err])

        s = await playtest.invoke(self.agent, "playtest.control", {"action": "start", "timeoutSec": 1.0}, self.ctx)
        self.assertTrue(s["ok"])

        # Poll 1: buffer shrank -> consoleBufferReset=True, unverified
        out1 = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertTrue(out1["ok"])
        self.assertTrue(out1["data"]["consoleBufferReset"])
        self.assertFalse(out1["data"]["runBoundaryConfirmed"])
        self.assertFalse(out1["data"]["verificationComplete"])
        self.assertFalse(out1["verified"])

        # Poll 2: subsequent poll must NOT flip to verified=True after baselineLines was cleared!
        self.bridge.console_lines.append("later log line")
        out2 = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
        self.assertTrue(out2["ok"])
        self.assertTrue(out2["data"]["consoleBufferReset"])
        self.assertFalse(out2["data"]["runBoundaryConfirmed"])
        self.assertFalse(out2["data"]["verificationComplete"])
        self.assertFalse(out2["verified"])

    async def test_n19_incomplete_console_payloads_refuse_zero_error_claim(self) -> None:
        s = await playtest.invoke(self.agent, "playtest.control", {"action": "start", "timeoutSec": 1.0}, self.ctx)
        self.assertTrue(s["ok"])
        for payload in (
            {"lines": ["clean"], "truncated": True},
            {"lines": ["clean"], "incomplete": True},
            {"lines": ["clean"], "partial": True},
            {"is_error": True, "error": "stream reset"},
            None,
        ):
            with self.subTest(payload=payload):
                self.bridge.console_response_override = payload
                out = await playtest.invoke(self.agent, "playtest.output", {}, self.ctx)
                self.assertFalse(out["ok"])
                self.assertFalse(out["verified"])
                self.assertEqual(out["code"], "OUTPUT_UNAVAILABLE")
                self.assertFalse(out["data"]["verificationComplete"])

    async def test_d201_verify_gameplay_reset_repeat_fresh_and_positive_marker(self) -> None:
        snaps = self.tmp_path / "snaps_d201"
        err = "ServerScriptService.Main:2: attempt to index nil with 'Value'"
        with patch("gas.engines.spatial_studio.SNAPSHOTS_DIR", snaps), patch(
            "gas.engines.spatial_studio.asyncio.sleep", return_value=None
        ):
            # 1. Reset with identical repeated error -> fails, keeps error & verificationComplete=False
            b_rep = _StudioSimBridge()
            b_rep.console_lines = [err]
            b_rep.on_play_start = lambda bridge: setattr(bridge, "console_lines", [err])
            r_rep = await verify_studio_gameplay(b_rep, "p_d201_rep", self.tmp_path, capture_motion=False)
            self.assertFalse(r_rep["passed"])
            self.assertFalse(r_rep["verificationComplete"])
            self.assertFalse(r_rep["probeResults"]["runBoundaryConfirmed"])
            self.assertEqual(r_rep["errors"], [err])
            self.assertIn(err, r_rep["consoleTail"])

            # 2. Reset with truncated/diverged buffer + identical repeated error -> fails closed, keeps error
            b_div = _StudioSimBridge()
            b_div.console_lines = ["old noise line", err]
            b_div.on_play_start = lambda bridge: setattr(bridge, "console_lines", [err])
            r_div = await verify_studio_gameplay(b_div, "p_d201_div", self.tmp_path, capture_motion=False)
            self.assertFalse(r_div["passed"])
            self.assertFalse(r_div["verificationComplete"])
            self.assertTrue(r_div["probeResults"]["consoleBufferReset"])
            self.assertFalse(r_div["probeResults"]["runBoundaryConfirmed"])
            self.assertEqual(r_div["errors"], [err])

            # 3. Fresh error after play start -> fails with captured error
            b_fresh = _StudioSimBridge()
            b_fresh.console_lines = []
            b_fresh.on_play_start = lambda bridge: setattr(bridge, "console_lines", [err])
            r_fresh = await verify_studio_gameplay(b_fresh, "p_d201_fresh", self.tmp_path, capture_motion=False)
            self.assertFalse(r_fresh["passed"])
            self.assertEqual(r_fresh["errors"], [err])

            # 4. Clean baseline appending positive signal -> passed=True, verificationComplete=True
            b_pos = _StudioSimBridge()
            b_pos.console_lines = []
            b_pos.on_play_start = lambda bridge: bridge.console_lines.append("POSITIVE_SIGNAL_OK_123")
            r_pos = await verify_studio_gameplay(b_pos, "p_d201_pos", self.tmp_path, capture_motion=False)
            self.assertTrue(r_pos["passed"])
            self.assertTrue(r_pos["verificationComplete"])
            self.assertTrue(r_pos["probeResults"]["runBoundaryConfirmed"])
            self.assertEqual(r_pos["errors"], [])
            self.assertEqual(r_pos["probeResults"]["newConsoleLines"], 1)
            self.assertIn("POSITIVE_SIGNAL_OK_123", r_pos["consoleTail"])

            # 4b. Unmarked baseline with pre-existing Edit error + appended line -> fail closed (cannot prove no reset)
            b_amb = _StudioSimBridge()
            b_amb.console_lines = ["old edit error: ignore pre-existing"]
            b_amb.on_play_start = lambda bridge: bridge.console_lines.append("POSITIVE_SIGNAL_OK_123")
            r_amb = await verify_studio_gameplay(b_amb, "p_d201_amb", self.tmp_path, capture_motion=False)
            self.assertFalse(r_amb["passed"])
            self.assertFalse(r_amb["verificationComplete"])
            self.assertFalse(r_amb["probeResults"]["runBoundaryConfirmed"])
            self.assertTrue(r_amb["errors"])
            self.assertIn("POSITIVE_SIGNAL_OK_123", r_amb["consoleTail"])

            # 5. Prefix match when baseline already had an error + no start marker (e.g. [err] -> [err, "Server ready"]):
            #    without a unique start boundary, must NOT claim passed=True / verificationComplete=True / errors=[]
            b_pref = _StudioSimBridge()
            b_pref.console_lines = [err]
            b_pref.on_play_start = lambda bridge: setattr(bridge, "console_lines", [err, "Server ready"])
            r_pref = await verify_studio_gameplay(b_pref, "p_d201_pref", self.tmp_path, capture_motion=False)
            self.assertFalse(r_pref["passed"])
            self.assertFalse(r_pref["verificationComplete"])
            self.assertFalse(r_pref["probeResults"]["runBoundaryConfirmed"])
            self.assertIn(err, r_pref["errors"])
            self.assertIn("Server ready", r_pref["consoleTail"])

            # 7. Studio Output cleared/reset on restart with fresh zero-error output & active probe -> confirmed pass
            #    (mirrors real live J07: baseline had old error, restart cleared buffer, probe emitted clean output)
            b_clean_rst = _StudioSimBridge()
            b_clean_rst.console_lines = [err, "stale edit noise"]
            b_clean_rst.on_play_start = lambda bridge: setattr(
                bridge, "console_lines", ["R32_REWARD_OK:360", "[QA_GATE] READY_WIN", "R32_INDEP_BOUNDARY"]
            )
            r_clean_rst = await verify_studio_gameplay(
                b_clean_rst,
                "p_d201_clean_rst",
                self.tmp_path,
                server_test_luau='return "R32_INDEP_BOUNDARY"',
                capture_motion=False,
            )
            self.assertTrue(r_clean_rst["passed"])
            self.assertTrue(r_clean_rst["verificationComplete"])
            self.assertTrue(r_clean_rst["probeResults"]["consoleBufferReset"])
            self.assertTrue(r_clean_rst["probeResults"]["runBoundaryConfirmed"])
            self.assertEqual(r_clean_rst["errors"], [])
            self.assertEqual(r_clean_rst["probeResults"]["newConsoleLines"], 3)

            # 8. Output reset with zero errors AND zero baseline errors -> confirmed pass
            b_clean_rst2 = _StudioSimBridge()
            b_clean_rst2.console_lines = ["old edit info"]
            b_clean_rst2.on_play_start = lambda bridge: setattr(bridge, "console_lines", ["fresh clean line"])
            r_clean_rst2 = await verify_studio_gameplay(
                b_clean_rst2, "p_d201_clean_rst2", self.tmp_path, capture_motion=False
            )
            self.assertTrue(r_clean_rst2["passed"])
            self.assertTrue(r_clean_rst2["verificationComplete"])

            # 9. Output reset to EMPTY lines must stay fail-closed (no fresh output observed)
            b_empty_rst = _StudioSimBridge()
            b_empty_rst.console_lines = [err]
            b_empty_rst.on_play_start = lambda bridge: setattr(bridge, "console_lines", [])
            r_empty_rst = await verify_studio_gameplay(
                b_empty_rst,
                "p_d201_empty_rst",
                self.tmp_path,
                server_test_luau='return "ok"',
                capture_motion=False,
            )
            self.assertFalse(r_empty_rst["passed"])
            self.assertFalse(r_empty_rst["verificationComplete"])

            # 10. Output reset with prior error baseline, NO probe executed, clean output -> stay fail-closed
            b_no_probe = _StudioSimBridge()
            b_no_probe.console_lines = [err]
            b_no_probe.on_play_start = lambda bridge: setattr(bridge, "console_lines", ["unrelated info"])
            r_no_probe = await verify_studio_gameplay(
                b_no_probe, "p_d201_no_probe", self.tmp_path, capture_motion=False
            )
            self.assertFalse(r_no_probe["passed"])
            self.assertFalse(r_no_probe["verificationComplete"])

            # 11. playtest.output also reports verificationComplete=False when confirmed marker vanishes on reset
            b_pt = _StudioSimBridge()
            b_pt.console_lines = [err]
            b_pt.on_play_start = lambda bridge: setattr(bridge, "console_lines", [err])
            ag_pt = SimpleNamespace(studio_bridge=b_pt)
            ctx_pt = dict(self.ctx, studioId=b_pt.studio_id)
            st = await playtest.invoke(ag_pt, "playtest.control", {"action": "start", "timeoutSec": 1.0}, ctx_pt)
            self.assertTrue(st["ok"])
            out_pt = await playtest.invoke(ag_pt, "playtest.output", {}, ctx_pt)
            self.assertTrue(out_pt["ok"])
            self.assertFalse(out_pt["verified"])
            self.assertFalse(out_pt["data"]["verificationComplete"])
            self.assertTrue(out_pt["data"]["consoleBufferReset"])
            self.assertIn(err, out_pt["data"]["newErrors"])


class Batch31ScriptSafetyTests(unittest.IsolatedAsyncioTestCase):
    """D1 hardening tests: >60k partial edits, unique match, Unicode/CRLF, CAS conflicts, child protection."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.proj_root = self.tmp_path / "proj"
        self.proj_root.mkdir(parents=True, exist_ok=True)
        self.bridge = _StudioSimBridge()
        self.agent = SimpleNamespace(studio_bridge=self.bridge)
        self.ctx = {
            "projectId": "proj_b31",
            "sessionId": "sess_b31",
            "runId": "run_b31_s",
            "root": self.proj_root,
            "dataDir": self.tmp_path / "data",
            "mode": "agent",
            "allowStudio": True,
            "studioId": self.bridge.studio_id,
            "sceneIdentity": dict(self.bridge.identity),
            "context_ok": lambda: True,
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_long_script_partial_edit_preserves_full_tail_and_undo(self) -> None:
        head = "-- HEADER\nlocal VERSION = 'v1'\n"
        middle = "-- padding line with 中文 🎮\n" * 2400  # > 60,000 chars
        tail = "local TAIL_SENTINEL = 'DO_NOT_TRUNCATE_999'\nreturn TAIL_SENTINEL\n"
        full_src = head + middle + tail
        self.assertGreater(len(full_src), 60000)

        self.bridge.objects["ServerScriptService.Giant"] = {
            "fullName": "ServerScriptService.Giant",
            "name": "Giant",
            "className": "ModuleScript",
            "instanceHandle": "debug:h_giant",
            "instanceId": "gc_giant",
            "source": full_src,
            "children": [{"name": "ConfigChild"}],
        }

        ins = await scripts.invoke(
            self.agent, "script.inspect", {"studioPath": "ServerScriptService.Giant", "maxChars": 60000}, self.ctx
        )
        self.assertTrue(ins["ok"])
        self.assertTrue(ins["data"]["truncated"])
        self.assertEqual(ins["data"]["sourceLength"], len(full_src))
        self.assertEqual(ins["data"]["sourceHash"], _sha256(full_src))

        # Patch near head -> tail sentinel past 60,000 chars MUST survive verbatim, children untouched
        patched = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Giant",
                "className": "ModuleScript",
                "oldText": "local VERSION = 'v1'",
                "newText": "local VERSION = 'v2'",
                "expectedInstanceHandle": ins["data"]["instanceHandle"],
                "expectedStudioSourceHash": ins["data"]["sourceHash"],
            },
            self.ctx,
        )
        self.assertTrue(patched["ok"], patched)
        self.assertTrue(patched["verified"])
        after_head = self.bridge.objects["ServerScriptService.Giant"]["source"]
        self.assertEqual(len(after_head), len(full_src))
        self.assertIn("local VERSION = 'v2'", after_head)
        self.assertTrue(after_head.endswith(tail))
        self.assertEqual(self.bridge.objects["ServerScriptService.Giant"]["children"], [{"name": "ConfigChild"}])

        # Patch inside tail (past 60,000 chars)
        patched_tail = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.Giant",
                "oldText": "DO_NOT_TRUNCATE_999",
                "newText": "TAIL_EDITED_OK_1000",
                "expectedInstanceHandle": ins["data"]["instanceHandle"],
                "expectedStudioSourceHash": patched["data"]["afterSourceHash"],
            },
            self.ctx,
        )
        self.assertTrue(patched_tail["ok"], patched_tail)
        after_tail = self.bridge.objects["ServerScriptService.Giant"]["source"]
        self.assertIn("local VERSION = 'v2'", after_tail)
        self.assertIn("TAIL_EDITED_OK_1000", after_tail)
        self.assertEqual(len(after_tail), len(full_src))

        # Undo tail then head restores exact original >60,000-char source
        u2 = await scripts.invoke(self.agent, "script.undo", {"undoToken": patched_tail["undoToken"]}, self.ctx)
        self.assertTrue(u2["ok"])
        u1 = await scripts.invoke(self.agent, "script.undo", {"undoToken": patched["undoToken"]}, self.ctx)
        self.assertTrue(u1["ok"])
        self.assertEqual(self.bridge.objects["ServerScriptService.Giant"]["source"], full_src)

    async def test_partial_edit_rejects_ambiguous_missing_and_invalid_args(self) -> None:
        src = "print('dup')\nprint('dup')\nlocal x = 'aaaa'\nlocal drop = true\n"
        self.bridge.objects["ServerScriptService.PatchMe"] = {
            "fullName": "ServerScriptService.PatchMe",
            "name": "PatchMe",
            "className": "Script",
            "instanceHandle": "debug:h_pm",
            "instanceId": "gc_pm",
            "source": src,
            "children": [],
        }
        h = "debug:h_pm"
        sh = _sha256(src)

        # Duplicate match refused
        r_dup = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.PatchMe",
                "oldText": "print('dup')",
                "newText": "print('one')",
                "expectedInstanceHandle": h,
                "expectedStudioSourceHash": sh,
            },
            self.ctx,
        )
        self.assertFalse(r_dup["ok"])
        self.assertEqual(r_dup["code"], "PATCH_TARGET_AMBIGUOUS")

        # Overlapping match ("aaa" in "aaaa") refused
        r_ov = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.PatchMe",
                "oldText": "aaa",
                "newText": "bbb",
                "expectedInstanceHandle": h,
                "expectedStudioSourceHash": sh,
            },
            self.ctx,
        )
        self.assertFalse(r_ov["ok"])
        self.assertEqual(r_ov["code"], "PATCH_TARGET_AMBIGUOUS")

        # Missing match refused
        r_miss = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.PatchMe",
                "oldText": "nonexistent_snippet",
                "newText": "anything",
                "expectedInstanceHandle": h,
                "expectedStudioSourceHash": sh,
            },
            self.ctx,
        )
        self.assertFalse(r_miss["ok"])
        self.assertEqual(r_miss["code"], "PATCH_TARGET_NOT_FOUND")

        # Invalid args (empty oldText, same old/new, mixed with source)
        for bad in (
            {"studioPath": "ServerScriptService.PatchMe", "oldText": "", "newText": "x"},
            {"studioPath": "ServerScriptService.PatchMe", "oldText": "x", "newText": "x"},
            {"studioPath": "ServerScriptService.PatchMe", "oldText": "a", "newText": "b", "source": "s"},
            {"studioPath": "ServerScriptService.PatchMe", "oldText": "a"},
        ):
            r_bad = await scripts.invoke(self.agent, "script.sync", bad, self.ctx)
            self.assertFalse(r_bad["ok"])
            self.assertEqual(r_bad["code"], "INVALID_PATCH_ARGS")

        # Zero writes occurred on all rejected cases
        self.assertEqual(self.bridge.write_count, 0)
        self.assertEqual(self.bridge.objects["ServerScriptService.PatchMe"]["source"], src)

        # Unique delete (newText == "") succeeds
        r_del = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.PatchMe",
                "oldText": "local drop = true\n",
                "newText": "",
                "expectedInstanceHandle": h,
                "expectedStudioSourceHash": sh,
            },
            self.ctx,
        )
        self.assertTrue(r_del["ok"])
        self.assertNotIn("local drop = true", self.bridge.objects["ServerScriptService.PatchMe"]["source"])

    async def test_unicode_and_crlf_fidelity_via_source_patch_and_localpath(self) -> None:
        crlf_unicode = "-- 你好世界 日本語 🎮\r\nlocal msg = 'CRLF_A'\r\nlocal keep = '保留尾行'\r\n"
        exact_hash = _sha256(crlf_unicode)

        # Direct source sync preserves exact CRLF + Unicode byte-for-byte
        created = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.UnicodeCrlf",
                "className": "Script",
                "source": crlf_unicode,
                "createIfMissing": True,
            },
            self.ctx,
        )
        self.assertTrue(created["ok"], created)
        stored = self.bridge.objects["ServerScriptService.UnicodeCrlf"]["source"]
        self.assertEqual(stored, crlf_unicode)
        self.assertEqual(stored.count("\r\n"), 3)
        self.assertEqual(created["data"]["afterSourceHash"], exact_hash)

        # Partial edit preserves surrounding CRLF and Unicode verbatim
        patched = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.UnicodeCrlf",
                "oldText": "CRLF_A",
                "newText": "CRLF_B_更新",
                "expectedInstanceHandle": created["data"]["instanceHandle"],
                "expectedStudioSourceHash": exact_hash,
            },
            self.ctx,
        )
        self.assertTrue(patched["ok"], patched)
        expected_after = crlf_unicode.replace("CRLF_A", "CRLF_B_更新", 1)
        self.assertEqual(self.bridge.objects["ServerScriptService.UnicodeCrlf"]["source"], expected_after)
        self.assertEqual(expected_after.count("\r\n"), 3)

        # Undo restores exact CRLF + Unicode
        undone = await scripts.invoke(self.agent, "script.undo", {"undoToken": patched["undoToken"]}, self.ctx)
        self.assertTrue(undone["ok"])
        self.assertEqual(self.bridge.objects["ServerScriptService.UnicodeCrlf"]["source"], crlf_unicode)

        # Local UTF-8 Unicode file sync preserves all Unicode characters
        lf_unicode = "-- 本地中文 日本語 🚀\nreturn 'OK_中文'\n"
        local_file = self.proj_root / "Unicode.server.luau"
        local_file.write_text(lf_unicode, encoding="utf-8", newline="\n")
        local_hash = _sha256(lf_unicode)
        created_local = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.UnicodeLocal",
                "className": "Script",
                "localPath": "Unicode.server.luau",
                "expectedLocalVersion": local_hash,
                "createIfMissing": True,
            },
            self.ctx,
        )
        self.assertTrue(created_local["ok"], created_local)
        self.assertEqual(self.bridge.objects["ServerScriptService.UnicodeLocal"]["source"], lf_unicode)

    async def test_manual_tail_race_conflict_undo_identity_and_children(self) -> None:
        base_src = "local A = 1\n" + ("-- body\n" * 8000) + "local TAIL = 'orig'\n"
        self.bridge.objects["ServerScriptService.RaceLong"] = {
            "fullName": "ServerScriptService.RaceLong",
            "name": "RaceLong",
            "className": "Script",
            "instanceHandle": "debug:h_rl",
            "instanceId": "gc_rl",
            "source": base_src,
            "children": [],
        }

        # Human edits tail between inspect and commit -> CAS rejects overwrite
        raced = {"done": False}

        def _human_tail_edit(br: _StudioSimBridge, _q: dict) -> None:
            if not raced["done"]:
                raced["done"] = True
                br.objects["ServerScriptService.RaceLong"]["source"] = base_src.replace(
                    "local TAIL = 'orig'", "local TAIL = 'human_edit'"
                )

        self.bridge.on_before_sync_write = _human_tail_edit
        r_race = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.RaceLong",
                "oldText": "local A = 1",
                "newText": "local A = 2",
                "expectedInstanceHandle": "debug:h_rl",
                "expectedStudioSourceHash": _sha256(base_src),
            },
            self.ctx,
        )
        self.assertFalse(r_race["ok"])
        self.assertEqual(r_race["code"], "STUDIO_SOURCE_CONFLICT")
        self.assertIn("local TAIL = 'human_edit'", self.bridge.objects["ServerScriptService.RaceLong"]["source"])
        self.bridge.on_before_sync_write = None

        # Undo refuses deletion when child attached, succeeds only after child removed
        created = await scripts.invoke(
            self.agent,
            "script.sync",
            {
                "studioPath": "ServerScriptService.WithChild",
                "className": "Script",
                "source": "print('child test')\n",
                "createIfMissing": True,
            },
            self.ctx,
        )
        self.assertTrue(created["ok"])
        self.bridge.objects["ServerScriptService.WithChild"]["children"] = [{"name": "SubModule"}]
        r_child = await scripts.invoke(self.agent, "script.undo", {"undoToken": created["undoToken"]}, self.ctx)
        self.assertFalse(r_child["ok"])
        self.assertEqual(r_child["code"], "UNDO_CHILD_CONFLICT")
        self.assertIn("ServerScriptService.WithChild", self.bridge.objects)

        # Undo forwards recorded sceneIdentity even when ctx omits sceneIdentity
        ctx_no_ident = dict(self.ctx)
        ctx_no_ident.pop("sceneIdentity", None)
        orig_ident = dict(self.bridge.identity)
        self.bridge.identity["workspace"] = "ws_changed"
        self.bridge.objects["ServerScriptService.WithChild"]["children"] = []
        r_ident = await scripts.invoke(self.agent, "script.undo", {"undoToken": created["undoToken"]}, ctx_no_ident)
        self.assertFalse(r_ident["ok"])
        self.assertEqual(r_ident["code"], "STUDIO_IDENTITY_CHANGED")
        self.assertIn("ServerScriptService.WithChild", self.bridge.objects)

        # Restoring identity allows clean undo
        self.bridge.identity = orig_ident
        r_ok = await scripts.invoke(self.agent, "script.undo", {"undoToken": created["undoToken"]}, ctx_no_ident)
        self.assertTrue(r_ok["ok"])
        self.assertNotIn("ServerScriptService.WithChild", self.bridge.objects)


if __name__ == "__main__":
    unittest.main()
