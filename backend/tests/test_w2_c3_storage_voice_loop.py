"""Wave 2 C3 storage regressions. All stores use disposable paths."""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx

import gas.app as api
from gas import config
from gas.agent.runtime import memory_tools
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines import voice_realtime as w2_voice
from gas.memory import (
    ProjectMemoryStore,
    build_auto_memory_projection,
    forget_project_memory,
    list_project_memories,
    update_project_memory,
)


class StorageCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))


class ConfigPersistenceTests(StorageCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(config, "SNAPSHOTS_DIR", self.root / "snapshots"))
        self.projects = [{"id": "p", "root": str(self.root)}]
        self.enterContext(patch.object(config, "_default_projects", return_value=self.projects))
        self.path = self.root / "config.json"
        self.store = config.ConfigStore(self.path)
        self.store.save({"projects": self.projects, "engine": {"openaiApiKey": "private-test-value"}})

    def test_transient_read_failure_cannot_overwrite_registry_or_key(self):
        original = self.path.read_bytes()
        read = Path.read_text
        for write in (self.store.update, self.store.save):
            failed = False

            def fail_once(path, *args, **kwargs):
                nonlocal failed
                if path == self.path and not failed:
                    failed = True
                    raise OSError("transient read failure")
                return read(path, *args, **kwargs)

            with self.subTest(write=write.__name__), patch.object(Path, "read_text", fail_once):
                with self.assertRaises(OSError):
                    write({"ui": {"theme": "dark"}})
                self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(list(self.root.glob("config.json.corrupt.*")))

    def test_corruption_is_backed_up_verbatim_before_recovery(self):
        damaged = set()
        for raw, operation in ((b'{"partial":\r\n', self.store.load), (b"[]", lambda: self.store.update({})),
                               (b"\xff\xfe", lambda: self.store.save({}))):
            self.path.write_bytes(raw)
            operation()
            damaged.add(raw)
            backups = list(self.root.glob("config.json.corrupt.*"))
            self.assertEqual({p.read_bytes() for p in backups}, damaged)
            if os.name == "posix":
                for p in backups:
                    self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_sync_failure_keeps_previous_file_and_cleans_temp(self):
        original = self.path.read_bytes()
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        with patch.object(os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.store.update({"ui": {"theme": "dark"}})
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_failed_corruption_backup_cannot_replace_the_original(self):
        damaged = b'{"engine":{"openaiApiKey":"recoverable"'
        self.path.write_bytes(damaged)
        with patch.object(os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.store.update({"ui": {"theme": "dark"}})
        self.assertEqual(self.path.read_bytes(), damaged)
        self.assertFalse(list(self.root.glob("config.json.corrupt.*")))

    def test_corrupt_read_during_an_external_replace_does_not_reset_a_valid_registry(self):
        with patch.object(Path, "read_text", return_value="{"):
            self.store.update({"ui": {"theme": "dark"}})
        saved = self.store.load()
        self.assertEqual(saved["engine"]["openaiApiKey"], "private-test-value")
        self.assertEqual(saved["ui"]["theme"], "dark")
        self.assertFalse(list(self.root.glob("config.json.corrupt.*")))

    @unittest.skipUnless(os.name == "nt", "Windows sharing violations")
    def test_replace_retries_a_transient_sharing_violation(self):
        replace = os.replace
        attempts = []

        def busy_once(src, dst):
            attempts.append(dst)
            if len(attempts) == 1:
                raise PermissionError("sharing violation")
            replace(src, dst)

        with patch.object(os, "replace", busy_once):
            self.store.update({"ui": {"theme": "dark"}})
        self.assertGreaterEqual(len(attempts), 2)
        self.assertEqual(self.store.load()["ui"]["theme"], "dark")

    def test_two_instances_serialize_read_modify_write(self):
        other = config.ConfigStore(self.path)
        entered = threading.Event()
        release = threading.Event()
        write = self.store._atomic_write_json

        def pause_before_replace(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            write(*args)

        with patch.object(self.store, "_atomic_write_json", pause_before_replace), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.store.update, {"ui": {"theme": "dark"}})
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(other.update, {"ui": {"splitRatio": 0.8}})
                with self.assertRaises(TimeoutError):
                    second.result(timeout=0.1)
            finally:
                release.set()
            first.result()
            second.result()
        cfg = other.load()
        self.assertEqual((cfg["ui"]["theme"], cfg["ui"]["splitRatio"]), ("dark", 0.8))
        self.assertEqual(cfg["engine"]["openaiApiKey"], "private-test-value")


class StudioPersistenceTests(StorageCase):
    def setUp(self):
        super().setUp()
        self.db = StudioDB(self.root / "studio.db")

    def test_connection_is_closed_if_pragma_fails(self):
        with closing(sqlite3.connect(":memory:")) as con:
            con.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_PRAGMA else sqlite3.SQLITE_OK)
            with patch.object(sqlite3, "connect", return_value=con), self.assertRaises(sqlite3.DatabaseError):
                self.db._connect()
            with self.assertRaises(sqlite3.ProgrammingError):
                con.execute("SELECT 1")

    def test_write_reads_its_own_row_before_commit_and_rolls_back_on_error(self):
        connect = self.db._connect
        traces = []

        def traced():
            con = connect()
            traces.append([])
            con.set_trace_callback(traces[-1].append)
            return con

        with patch.object(self.db, "_connect", traced):
            session = self.db.create_session("p")
            sid = session["id"]
            self.assertEqual(self.db.update_session(sid, title="renamed")["title"], "renamed")
            self.assertEqual(self.db.update_model_session_meta(sid, modelId="demo")["model_id"], "demo")
            self.assertEqual(self.db.add_message(sid, "user", "hello")["content"], "hello")
        self.assertEqual(len(traces), 4)
        for trace in traces:
            self.assertEqual(trace[0], "BEGIN IMMEDIATE")
            self.assertTrue(trace[-2].lstrip().startswith("SELECT"), trace)
            self.assertEqual(trace[-1], "COMMIT")
        with closing(connect()) as con:
            con.execute("CREATE TRIGGER stop_delete BEFORE DELETE ON sessions BEGIN SELECT RAISE(ABORT, 'stop'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.delete_session(sid)
        self.assertEqual(self.db.count_messages(sid), 1)

    def test_bad_json_is_isolated_per_column_and_per_row(self):
        db = self.db
        snap = db.create_snapshot(project_id="p", source="ui", image_path="a", meta={})
        other = db.create_snapshot(project_id="p", source="ui", image_path="b", meta={"valid": True})
        db.create_pick(snapshot_id=snap["id"], project_id="p", kind="point", u=0, v=0, box=None,
                       annotated_path="", crop_path="", anchor={})
        db.create_checkpoint(project_id="p", label="start", studio_saved=True)
        db.add_journal_entry(session_id="s", project_id="p")
        db.upsert_session_memory(session_id="s", project_id="p", summary_md="keep", facts={}, compacted_count=2)
        with closing(db._connect()) as con, con:
            con.execute("UPDATE snapshots SET meta_json='[', regions_json='{}' WHERE id=?", (snap["id"],))
            con.execute("UPDATE spatial_picks SET box_json='x', anchor_json='null'")
            con.execute("UPDATE checkpoints SET meta_json='x'")
            con.execute("UPDATE run_journal SET gate_json='x', critic_json='['")
            con.execute("UPDATE session_memory SET facts_json='x'")
        snaps = {s["id"]: s for s in db.list_snapshots("p")}
        self.assertEqual(snaps[other["id"]]["meta"], {"valid": True})
        self.assertEqual((snaps[snap["id"]]["meta"], snaps[snap["id"]]["regions"]), ({}, []))
        pick = db.list_picks(snap["id"])[0]
        self.assertEqual((pick["box"], pick["anchor"]), (None, {}))
        checkpoint = db.list_checkpoints("p")[0]
        self.assertEqual((checkpoint["meta"], checkpoint["studio_saved"]), ({}, True))
        entry = db.list_journal(session_id="s")[0]
        self.assertEqual((entry["gate"], entry["critic"]), ({}, {}))
        memory = db.get_session_memory("s")
        self.assertEqual((memory["facts"], memory["summary_md"]), ({}, "keep"))


class MemoryPersistenceTests(StorageCase):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.root / "a", self.root / "b"
        self.path = self.root / "shared.sqlite3"
        self.store = ProjectMemoryStore(self.path)
        self.mid = self.store.remember(
            project_id="p", project_root=self.a, category="decision", title="旧版地图布局", content="only A",
        )["memoryId"]

    def test_list_patch_and_forget_respect_root_even_with_same_id_and_db(self):
        other = {"project_root": self.b, "db_path": self.path}
        self.assertEqual(list_project_memories("p", **other)["items"], [])
        self.assertEqual(update_project_memory("p", self.mid, {"title": "B"}, 1, **other)["httpStatus"], 403)
        self.assertEqual(forget_project_memory("p", self.mid, **other)["httpStatus"], 403)
        own = list_project_memories("p", store=self.store, project_root=self.a)["items"]
        self.assertEqual([(row["content"], row["rev"]) for row in own], [("only A", 1)])

    def test_replay_cannot_bypass_scope_or_claim_a_different_operation(self):
        own = {"store": self.store, "project_root": self.a, "request_id": "update-A"}
        updated = update_project_memory("p", self.mid, {"content": "new"}, 1, **own)
        self.assertEqual(updated["rev"], 2)
        self.assertFalse(forget_project_memory("p", self.mid, **own)["ok"])
        other = {**own, "project_root": self.b}
        self.assertEqual(update_project_memory("p", self.mid, {}, 1, **other)["httpStatus"], 403)
        own["request_id"] = "forget-A"
        self.assertTrue(forget_project_memory("p", self.mid, **own)["forgotten"])
        self.assertTrue(forget_project_memory("p", self.mid, **own)["idempotentReplay"])
        ctx = {"projectId": "p", "root": self.b, "memoryStore": self.store, "memoryEnabled": True}
        result = asyncio.run(memory_tools.invoke(None, "memory.forget", {"memoryId": self.mid, "requestId": "forget-A"}, ctx))
        self.assertEqual(result["code"], "SCOPE_CHANGED")
        self.assertFalse(result["mutated"])
        replay = asyncio.run(memory_tools.invoke(
            None, "memory.forget", {"memoryId": self.mid, "requestId": "forget-A"}, {**ctx, "root": self.a},
        ))
        self.assertTrue(replay["ok"])
        self.assertTrue(replay["data"]["idempotentReplay"])
        self.assertFalse(replay["mutated"])

    def test_forget_scrubs_title_only_summary_after_restart_in_its_root(self):
        for _ in range(2):
            self.assertTrue(forget_project_memory("p", self.mid, store=self.store, project_root=self.a)["ok"])
        with closing(sqlite3.connect(self.path)) as con:
            row = con.execute("SELECT title, content FROM project_memories WHERE memory_id=?", (self.mid,)).fetchone()
            self.assertEqual(row, ("[forgotten]", ""))
            self.assertNotIn("旧版地图布局", "\n".join(con.iterdump()))
        summary = f"保留这行\n- 继续使用旧版地图布局。\n- {self.mid} 相关记录"
        for mode in ("auto", "on_demand"):
            ctx = {"projectId": "p", "memoryDbPath": self.path, "memoryEnabled": True, "memoryMode": mode}
            a = build_auto_memory_projection({**ctx, "projectRoot": self.a}, session_summary=summary)
            b = build_auto_memory_projection({**ctx, "projectRoot": self.b}, session_summary=summary)
            self.assertEqual((a["sanitizedSummary"], a["excludedForgottenCount"]), ("保留这行", 2))
            self.assertEqual(b["sanitizedSummary"], summary)

    def test_memory_wal_and_concurrent_cas_have_one_winner(self):
        other = ProjectMemoryStore(self.path)
        with closing(sqlite3.connect(self.path)) as con:
            self.assertEqual(con.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        ready = threading.Barrier(2, timeout=5)

        def update(store, title):
            ready.wait()
            return update_project_memory("p", self.mid, {"title": title}, 1, store=store, project_root=self.a)

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(update, (self.store, other), ("first", "second")))
        self.assertEqual(sorted(r["httpStatus"] for r in results), [200, 409])
        winner = next(r for r in results if r["ok"])
        row = list_project_memories("p", store=self.store, project_root=self.a)["items"][0]
        self.assertEqual((row["rev"], row["title"]), (2, winner["title"]))

    def test_forget_cannot_report_success_if_search_index_retains_plaintext(self):
        if not self.store._fts_available:
            self.skipTest("SQLite build does not support the optional FTS index")
        connect = sqlite3.connect

        def deny_index_delete(action, table, *_):
            if action == sqlite3.SQLITE_DELETE and table == "project_memories_fts":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def guarded(*args, **kwargs):
            con = connect(*args, **kwargs)
            con.set_authorizer(deny_index_delete)
            return con

        with patch.object(sqlite3, "connect", guarded), self.assertRaises(sqlite3.DatabaseError):
            self.store.forget(project_id="p", project_root=self.a, memory_id=self.mid)
        items = list_project_memories("p", store=self.store, project_root=self.a)["items"]
        self.assertEqual([(it["title"], it["rev"]) for it in items], [("旧版地图布局", 1)])

    def test_forgotten_short_title_does_not_scrub_unrelated_words(self):
        created = self.store.remember(
            project_id="p", project_root=self.a, category="decision", title="a", content="path a",
        )
        self.store.forget(project_id="p", project_root=self.a, memory_id=created["memoryId"])
        ctx = {"projectId": "p", "projectRoot": self.a, "memoryEnabled": True, "memoryMode": "on_demand"}
        output = build_auto_memory_projection(ctx, store=self.store, session_summary="map assets\n- a")
        self.assertEqual(output["sanitizedSummary"], "map assets")

    def test_memory_write_locks_before_reading_revision_and_forget_rolls_back(self):
        connect = sqlite3.connect
        statements = []

        def traced(*args, **kwargs):
            con = connect(*args, **kwargs)
            con.set_trace_callback(lambda sql: statements.append(sql.strip().upper()))
            return con

        with patch.object(sqlite3, "connect", traced):
            result = update_project_memory("p", self.mid, {"content": "v2"}, 1, store=self.store, project_root=self.a)
        self.assertTrue(result["ok"])
        sql = [s for s in statements if not s.startswith("PRAGMA")]
        self.assertEqual(sql[0], "BEGIN IMMEDIATE")
        with closing(connect(self.path)) as con:
            con.execute("CREATE TRIGGER stop_event BEFORE INSERT ON memory_events BEGIN SELECT RAISE(ABORT, 'stop'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.forget(project_id="p", project_root=self.a, memory_id=self.mid)
        result = asyncio.run(memory_tools.invoke(
            None, "memory.forget", {"memoryId": self.mid},
            {"projectId": "p", "projectRoot": self.a, "memoryStore": self.store, "memoryEnabled": True},
        ))
        self.assertFalse(result["ok"])
        self.assertFalse(result["mutated"])
        self.assertEqual(self.store.query(project_id="p", project_root=self.a)["items"][0]["content"], "v2")

    def test_preview_does_not_create_memory_database(self):
        ctx = {"projectId": "p", "projectRoot": self.b, "previewOnly": True, "memoryEnabled": True}
        result = asyncio.run(memory_tools.invoke(None, "memory.remember", {"title": "x", "content": "y"}, ctx))
        self.assertFalse(result["ok"])
        self.assertFalse((self.b / ".gamecraft").exists())


class _W2VoiceSocket:
    def __init__(self):
        self.inbox = asyncio.Queue()
        self.sent = []
        self.closed = False

    async def accept(self):
        pass

    async def send_json(self, event):
        if self.closed:
            raise RuntimeError("client gone")
        self.sent.append(event)

    async def receive(self):
        event = await self.inbox.get()
        if event.get("type") == "websocket.disconnect":
            self.closed = True
        return event

    async def close(self, **kwargs):
        self.closed = True

    def control(self, **event):
        self.inbox.put_nowait({"text": json.dumps(event)})


class _W2VoiceUpstream:
    def __init__(self, *events):
        self.events = list(events)
        self.reading = asyncio.Event()
        self.reader_stopped = False
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.events:
            return json.dumps(self.events.pop(0))
        self.reading.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            self.reader_stopped = True

    async def close(self):
        await asyncio.sleep(0)
        self.closed = True


class W2VoiceLifecycleTests(unittest.IsolatedAsyncioTestCase):
    key = "w2-fixture-secret"

    def engine(self, mode="local_hybrid"):
        cfg = {
            "engine": {"geminiApiKeys": [self.key]},
            "voiceRealtime": {"engine": mode, "useDecisionGate": False, "ttsEnabled": True,
                              "wakeWords": ["贾维"], "liveModel": "gemini-4-live"},
        }
        with patch.object(w2_voice.VoiceRealtimeEngine, "_load_voiceprint", return_value=None):
            engine = w2_voice.VoiceRealtimeEngine(
                config_store=SimpleNamespace(load=lambda: cfg),
                voice_adapter=SimpleNamespace(external_voice_active=lambda: False),
                broadcast=AsyncMock(),
            )
        engine.local_models_status = lambda: {}
        return engine

    async def test_reconnect_drains_speech_and_starts_with_clean_vad_and_transcript(self):
        engine = self.engine()
        started = asyncio.Event()
        stopped = asyncio.Event()
        first, second = _W2VoiceSocket(), _W2VoiceSocket()
        fresh_vad = []
        threads = []

        def detect(data, rms):
            threads.append(threading.get_ident())
            fresh_vad.append(engine._sherpa_vad is None)
            engine._sherpa_vad = object()
            return True

        async def synthesize(text):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                stopped.set()

        engine._is_speech_chunk = detect
        engine.synthesize_edge_tts_b64 = synthesize
        first.inbox.put_nowait({"bytes": bytes(3200)})
        first.control(type="text_sim", text="能听到吗？", forceAddressed=True)
        async with asyncio.timeout(3):
            old = asyncio.create_task(engine.handle_live_websocket(first))
            await started.wait()
            second.inbox.put_nowait({"bytes": bytes(3200)})
            second.inbox.put_nowait({"type": "websocket.disconnect"})
            await engine.handle_live_websocket(second)
            self.assertTrue(first.closed and stopped.is_set())
            await old
        self.assertEqual(fresh_vad, [True, True])
        self.assertNotIn(threading.get_ident(), threads)
        self.assertEqual(second.sent[0]["status"]["activeSessions"], 1)
        self.assertIsNone(second.sent[0]["status"]["lastTranscript"])
        self.assertEqual(engine.status()["gateState"], "idle")

    async def test_shutdown_joins_gemini_reader_viewport_and_download(self):
        engine = self.engine("gemini_live")
        ws, upstream = _W2VoiceSocket(), _W2VoiceUpstream()
        engine._connect_with_key_rotation = AsyncMock(return_value=(upstream, "bidi", "gemini-4-live", 0, ""))
        started = {"viewport": asyncio.Event(), "download": asyncio.Event()}
        stopped = set()

        async def block(name):
            started[name].set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                stopped.add(name)

        engine._maybe_push_live_viewport_frame = lambda *a, **kw: block("viewport")
        engine._download_models_bg = lambda: block("download")
        async with asyncio.timeout(3):
            await engine.start_model_download()
            handler = asyncio.create_task(engine.handle_live_websocket(ws))
            await upstream.reading.wait()
            for event in started.values():
                await event.wait()
            await engine.shutdown()
            self.assertTrue(ws.closed and upstream.closed and upstream.reader_stopped)
            self.assertEqual(stopped, {"viewport", "download"})
            self.assertEqual(engine.status()["activeSessions"], 0)
            await handler
            await engine.shutdown()

    async def test_fusion_disconnect_closes_upstream_even_when_client_cannot_receive(self):
        engine = self.engine("fusion_auto")
        ws, upstream = _W2VoiceSocket(), _W2VoiceUpstream()
        engine._connect_with_key_rotation = AsyncMock(return_value=(upstream, "bidi", "gemini-4-live", 0, ""))
        ws.control(type="text_sim", text="贾维")
        async with asyncio.timeout(3):
            task = asyncio.create_task(engine.handle_live_websocket(ws))
            await upstream.reading.wait()
            ws.inbox.put_nowait({"type": "websocket.disconnect"})
            await task
        self.assertTrue(upstream.closed and upstream.reader_stopped)

    async def test_live_auth_and_proxy_are_per_connection_and_failed_handshakes_close(self):
        engine = self.engine()
        proxy = "http://proxy.invalid:8888"
        before = {name: "http://prior.invalid" for name in ("HTTP_PROXY", "HTTPS_PROXY")}
        for model in ("gemini-4-live", "gemini-live-duplex-1"):
            upstream = SimpleNamespace(send=AsyncMock(), recv=AsyncMock(return_value="{"), close=AsyncMock())
            connect = AsyncMock(return_value=upstream)
            with self.subTest(model=model), patch.dict(os.environ, before), \
                    patch.object(w2_voice.websockets, "__version__", "15.0"), \
                    patch.object(w2_voice, "resolve_proxy_settings", return_value={"effectiveProxy": proxy}), \
                    patch.object(w2_voice.websockets, "connect", connect), \
                    patch.object(engine, "_iter_live_candidates", return_value=[(0, self.key, model)]):
                result = await engine._connect_with_key_rotation(engine.get_settings(), AsyncMock())
                self.assertIsNone(result)
                self.assertEqual({k: os.environ[k] for k in before}, before)
                self.assertNotIn(self.key, connect.await_args.args[0])
                self.assertEqual(connect.await_args.kwargs["additional_headers"]["x-goog-api-key"], self.key)
                self.assertEqual(connect.await_args.kwargs["proxy"], proxy)
                upstream.close.assert_awaited_once()

    async def test_reopening_fusion_does_not_join_transcript_fragments_across_upstreams(self):
        engine, ws = self.engine("fusion_auto"), _W2VoiceSocket()
        first = _W2VoiceUpstream({"serverContent": {"outputTranscription": {"text": "unfinished"}}})
        second = _W2VoiceUpstream({"serverContent": {"outputTranscription": {"text": "new"}, "turnComplete": True}})
        engine._connect_with_key_rotation = AsyncMock(side_effect=[
            (channel, "bidi", "gemini-4-live", 0, "") for channel in (first, second)
        ])
        log = []
        engine._append_voice_log = log.append
        async with asyncio.timeout(3):
            task = asyncio.create_task(engine.handle_live_websocket(ws))
            ws.control(type="text_sim", text="贾维")
            await first.reading.wait()
            ws.control(type="close_hot")
            ws.control(type="text_sim", text="贾维")
            await second.reading.wait()
            ws.inbox.put_nowait({"type": "websocket.disconnect"})
            await task
        self.assertTrue(first.closed and second.closed)
        self.assertEqual([entry["text"] for entry in log if entry["role"] == "assistant"], ["new"])

    async def test_tool_failure_redacts_keys_before_log_and_both_socket_replies(self):
        engine = self.engine()
        engine.voice_adapter.touch_client = lambda **kwargs: None
        engine.voice_adapter.call_tool = AsyncMock(return_value={
            "ok": False, "error": f"failed ?key={self.key}", "spokenSummary": f"failed {self.key}",
        })
        log, messages = [], []
        engine._append_voice_log = log.append
        upstream = SimpleNamespace(send=AsyncMock())
        client = AsyncMock(side_effect=messages.append)
        await engine._handle_live_upstream_payload(
            {"event_type": "function_call", "name": "gamecraft_voice_poll_status", "call_id": "c1"},
            turn=w2_voice._LiveInput(), ws_live=upstream, proto="interactions", active_model="gemini-live-duplex-1",
            kidx=0, settings={"visionFeedEnabled": False}, send_ws=client, client_name="test", client_id="test",
        )
        self.assertFalse(messages[0]["result"]["ok"])
        self.assertFalse(log[0]["ok"])
        self.assertNotIn(self.key, str((log, messages, upstream.send.await_args.args[0])))

    async def test_shutdown_during_handshake_closes_before_returning(self):
        for model in ("gemini-4-live", "gemini-live-duplex-1"):
            engine, ws = self.engine("gemini_live"), _W2VoiceSocket()
            waiting, closed = asyncio.Event(), asyncio.Event()

            async def receive_ack():
                waiting.set()
                await asyncio.Event().wait()

            async def close():
                await asyncio.sleep(0)
                closed.set()

            upstream = SimpleNamespace(send=AsyncMock(), recv=receive_ack, close=close)
            with self.subTest(model=model), \
                    patch.object(w2_voice, "resolve_proxy_settings", return_value={}), \
                    patch.object(w2_voice.websockets, "connect", AsyncMock(return_value=upstream)), \
                    patch.object(engine, "_iter_live_candidates", return_value=[(0, self.key, model)]):
                async with asyncio.timeout(3):
                    handler = asyncio.create_task(engine.handle_live_websocket(ws))
                    await waiting.wait()
                    await engine.shutdown()
                    self.assertTrue(closed.is_set())
                    await handler

    async def test_failed_upstream_close_aborts_transport(self):
        engine = self.engine()
        transport = MagicMock()
        upstream = SimpleNamespace(close=AsyncMock(side_effect=TimeoutError()), transport=transport)
        await engine._close_live_ws(upstream, "bidi")
        transport.abort.assert_called_once()

    async def test_asr_never_sends_query_keys_or_reflects_provider_secrets(self):
        engine = self.engine()
        client = MagicMock()
        client.__aenter__.return_value = client
        client.post = AsyncMock(return_value=SimpleNamespace(status_code=503, text=f"key={self.key}"))
        with patch.object(engine, "_model_paths", return_value={"asr_model": SimpleNamespace(is_file=lambda: False)}), \
                patch.object(w2_voice, "create_async_http_client", return_value=client):
            await engine.transcribe_pcm(bytes(3200))
            self.assertIn("503", engine._last_asr_error)
            self.assertNotIn(self.key, engine._last_asr_error)
            client.post.side_effect = RuntimeError(f"rejected x-goog-api-key: {self.key}")
            await engine.transcribe_pcm(bytes(3200))
        self.assertTrue(engine._last_asr_error)
        self.assertNotIn(self.key, engine._last_asr_error)
        self.assertEqual(client.post.await_count, 3)
        for request in client.post.await_args_list:
            self.assertNotIn(self.key, request.args[0])
            self.assertNotIn("key", request.kwargs.get("params", {}))
            self.assertEqual(request.kwargs["headers"]["x-goog-api-key"], self.key)

    async def test_upstream_exception_does_not_leak_credentials_to_client(self):
        engine = self.engine("gemini_live")
        engine._connect_with_key_rotation = AsyncMock(side_effect=RuntimeError(f"upstream rejected {self.key}"))
        ws = _W2VoiceSocket()
        await engine.handle_live_websocket(ws)
        self.assertTrue(any(event["type"] == "error" for event in ws.sent))
        self.assertNotIn(self.key, str(ws.sent))

    async def test_async_transcript_read_does_not_block_the_event_loop(self):
        engine = self.engine()
        log = MagicMock()
        threads = []

        def read(**kwargs):
            threads.append(threading.get_ident())
            return '{"text":"first"}\n{"text":"last"}\n'

        log.read_text.side_effect = read
        with patch.object(w2_voice, "VOICE_TRANSCRIPT_LOG_PATH", log):
            entries = await engine.get_recent_transcript_log_async(limit=1)
        self.assertEqual(entries, [{"text": "last"}])
        self.assertNotIn(threading.get_ident(), threads)


class Wave2ApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(self.tmp)
        self.root = self.base / "game"
        (self.root / "assets").mkdir(parents=True)
        self.cfg = ConfigStore(self.base / "config.json")
        self.pid = self.cfg.add_project(str(self.root), "game", "mini_wx")["activeProjectId"]
        self.db = StudioDB(self.base / "state.db")
        self.enterContext(patch.object(api, "SNAPSHOTS_DIR", self.base / "shots"))
        self.gateway = self.enterContext(patch.object(api, "GameCraftMcpGateway"))
        self.gateway.return_value.tunnel.has_live_daemon.return_value = False
        self.gateway.return_value.start = AsyncMock()
        self.gateway.return_value.stop = AsyncMock()
        self.voice = self.enterContext(patch.object(api, "VoiceRealtimeEngine")).return_value
        self.voice.shutdown = AsyncMock()
        self.agent = self.enterContext(patch.object(api, "AgentOrchestrator")).return_value
        self.agent._mcp_client_manager.close_all = AsyncMock()
        self.app = api.create_app(config_store=self.cfg, db=self.db, studio_bridge=Mock(close=AsyncMock()))
        self.app.state.evolution_watchdog = None
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False),
            base_url="http://127.0.0.1:47890",
            headers={"X-GameCraft-Token": get_local_auth_token()},
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_unknown_project_rejected_before_work(self):
        for path in ("/api/diff", "/api/models", "/api/workspace/files", "/api/builds", "/api/map-director",
                     "/api/tuning/evolutions", "/api/stage2/assets", "/api/stage3/minigame/audit", "/api/stage4/godot/inspect"):
            with self.subTest(path=path):
                response = await self.client.get(path, params={"project_id": "missing"})
                self.assertEqual(response.status_code, 404, response.text)
        response = await self.client.post(
            "/api/snapshots/upload-image",
            json={"project_id": "missing", "data_url": "data:image/png;base64,QQ=="},
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse((self.base / "shots" / "missing").exists())

    async def test_upload_limit_precedes_decode_and_storage(self):
        async def post(data):
            return await self.client.post("/api/snapshots/upload-image", json={"data_url": "data:image/png;base64," + data})

        with patch.object(api, "_MAX_UPLOAD_IMAGE_BYTES", 4, create=True):
            with patch.object(base64, "b64decode", side_effect=AssertionError("oversized data decoded")):
                self.assertEqual((await post("A" * 12)).status_code, 413)
            self.assertEqual((await post("QUJDREU=")).status_code, 413)
            self.assertEqual((await post("@@@@")).status_code, 400)
            self.assertFalse((self.base / "shots" / self.pid).exists())
            ok = await post("QUJDRA==")
            self.assertEqual(ok.status_code, 200, ok.text)
            self.assertEqual(next((self.base / "shots" / self.pid).glob("*.png")).read_bytes(), b"ABCD")

    async def test_lifespan_drains_runtime_and_ui_mcp_on_abnormal_exit(self):
        with patch("gas.engines.mcp_client.manager.McpClientManager.close_all", new_callable=AsyncMock) as ui_close, \
                patch("gas.engines.gemini_dock.shutdown_gemini_embed"):
            with self.assertRaisesRegex(RuntimeError, "sentinel"):
                async with self.app.router.lifespan_context(self.app):
                    raise RuntimeError("sentinel")
            self.voice.shutdown.assert_awaited_once()
            self.agent._mcp_client_manager.close_all.assert_awaited_once()
            ui_close.assert_awaited_once()
            self.gateway.return_value.stop.assert_awaited_once()

    async def test_slow_subscriber_is_removed_after_parallel_broadcast(self):
        send = self.gateway.call_args.kwargs["broadcast"]
        ws_handler = next(r.endpoint for r in self.app.routes if getattr(r, "path", None) == "/ws/events")
        ready = [asyncio.Event(), asyncio.Event()]
        gate = asyncio.Event()
        seen = []

        class Subscriber:
            scope = {"server": ("127.0.0.1", 47890)}
            headers = {}
            client = SimpleNamespace(host="testclient")

            def __init__(self, i):
                self.i = i

            async def accept(self):
                pass

            async def receive_text(self):
                ready[self.i].set()
                await gate.wait()
                raise api.WebSocketDisconnect()

            async def send_json(self, msg):
                if msg.get("type") == "fixture":
                    seen.append(self.i)
                    if self.i == 0:
                        await gate.wait()

        tasks = [asyncio.create_task(ws_handler(Subscriber(i))) for i in range(2)]
        try:
            await asyncio.wait_for(asyncio.gather(*(e.wait() for e in ready)), 1)
            delivery = asyncio.create_task(send({"type": "fixture"}))
            try:
                await asyncio.sleep(0.08)
                self.assertCountEqual(seen, [0, 1])
                await asyncio.wait_for(delivery, 2.6)
                await asyncio.wait_for(send({"type": "fixture"}), 0.5)
                self.assertCountEqual(seen, [0, 1, 1])
            finally:
                delivery.cancel()
                await asyncio.gather(delivery, return_exceptions=True)
        finally:
            gate.set()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def test_disk_and_cli_work_runs_off_event_loop(self):
        loop_thread = threading.get_ident()
        checks = [
            ("/api/stage2/assets", "gas.api_stage2_ui.Sprite2DAssetStore.list_assets", []),
            ("/api/stage3/minigame/audit", "gas.api_stage3_pipelines.audit_minigame_package", {"ok": True}),
            ("/api/stage4/godot/inspect", "gas.api_stage4_godot.detect_godot4_cli", {}),
            ("/api/models", "pathlib.Path.rglob", []),
        ]
        for path, name, output in checks:
            with self.subTest(path=path):
                calls = []

                def probe(*args, **kwargs):
                    calls.append(threading.get_ident())
                    return output

                with patch(name, side_effect=probe):
                    response = await self.client.get(path)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(calls)
                self.assertNotIn(loop_thread, calls)


if __name__ == "__main__":
    unittest.main()
