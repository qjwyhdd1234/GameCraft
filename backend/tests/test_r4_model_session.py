"""Batch R4 unit tests for ModelSessionManager persistent reuse & db.py incremental migration."""

from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
import uuid

from gas.agent.runtime.model_session import ModelSessionManager
from gas.agent.runtime.provider_adapter import ModelSessionHandle
from gas.agent.runtime.provider_contracts import ModelBinding
from gas.db import StudioDB


class _FakeAdapter:
    def __init__(self) -> None:
        self.opened: list[ModelSessionHandle] = []
        self.closed: list[ModelSessionHandle] = []

    async def discover(self, request):
        raise NotImplementedError

    async def open_session(self, binding: ModelBinding) -> ModelSessionHandle:
        h = ModelSessionHandle(
            handle_id=f"h_{uuid.uuid4().hex[:8]}",
            binding=binding,
            project_id="",
            gamecraft_session_id="",
            engine_kind="",
        )
        self.opened.append(h)
        return h

    def run_turn(self, session, request):
        raise NotImplementedError

    async def submit_tool_result(self, session, result) -> None:
        return None

    async def cancel(self, session, reason: str) -> None:
        return None

    async def close(self, session: ModelSessionHandle) -> None:
        session.closed = True
        self.closed.append(session)


def _binding(**over) -> ModelBinding:
    base = dict(
        provider_id="openai",
        model_id="gpt-test",
        protocol="openai_responses",
        account_scope="acct_a",
        effort="medium",
        capability_revision="r1",
        tool_mode="native",
    )
    base.update(over)
    return ModelBinding(**base)


class TestModelSessionAndDbMigration(unittest.TestCase):
    def test_legacy_db_incremental_migration_and_cli_conversation_id_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.sqlite3"
            with closing(sqlite3.connect(str(db_path))) as con:
                con.execute(
                    """
                    CREATE TABLE sessions (
                        id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        provider TEXT NOT NULL DEFAULT 'cli_agy',
                        cli_conversation_id TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                con.execute(
                    "INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
                    ("s_legacy", "proj_a", "Legacy", "cli_agy", "conv_old_123", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
                )
                con.commit()

            # Re-initializing StudioDB twice must be idempotent and keep cli_conversation_id intact
            db = StudioDB(db_path)
            StudioDB(db_path)
            row = db.get_session("s_legacy")
            assert row is not None
            self.assertEqual(row["cli_conversation_id"], "conv_old_123")

            meta = db.get_model_session_meta("s_legacy")
            assert meta is not None
            self.assertEqual(meta["binding_fingerprint"], "")
            self.assertEqual(meta["native_session_id"], "")
            self.assertEqual(meta["session_status"], "active")

            # Legacy record with empty binding_fingerprint MUST NOT be resumed
            db.update_model_session_meta("s_legacy", native_session_id="nat_legacy")
            mgr = ModelSessionManager(db)
            adapter = _FakeAdapter()
            handle, reused = asyncio.run(
                mgr.acquire(
                    adapter,
                    _binding(),
                    project_id="proj_a",
                    session_id="s_legacy",
                    engine_kind="web",
                    scope_epoch="1",
                )
            )
            self.assertFalse(reused)
            self.assertIsNone(handle.native_session_id)
            self.assertEqual(db.get_session("s_legacy")["cli_conversation_id"], "conv_old_123")

    def test_three_and_ten_turn_reuse_hit_rates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = StudioDB(Path(tmp) / "studio.sqlite3")
            s = db.create_session("proj_a", "Chat")
            mgr = ModelSessionManager(db)
            adapter = _FakeAdapter()
            b = _binding()

            async def _run():
                handles = []
                flags = []
                for _ in range(10):
                    h, reused = await mgr.acquire(
                        adapter,
                        b,
                        project_id="proj_a",
                        session_id=s["id"],
                        engine_kind="roblox",
                        scope_epoch="1",
                    )
                    if not reused:
                        mgr.record_native_session(h, "nat_001")
                    handles.append(h)
                    flags.append(reused)
                return handles, flags

            handles, flags = asyncio.run(_run())
            # Turn 1 cold, turns 2..10 reused (1 cold, 9 reused = 90%)
            self.assertEqual(flags, [False] + [True] * 9)
            self.assertEqual(len(adapter.opened), 1)
            self.assertTrue(all(h.handle_id == handles[0].handle_id for h in handles))
            st = mgr.stats()
            self.assertEqual(st["misses"], 1)
            self.assertEqual(st["hits"], 9)
            self.assertGreaterEqual(st["reuseRate"], 0.9)

            # Separate 3-turn check (>= 66.7%)
            s2 = db.create_session("proj_b", "Chat3")
            mgr3 = ModelSessionManager(db)
            f3 = []
            for _ in range(3):
                _, reused = asyncio.run(
                    mgr3.acquire(
                        adapter,
                        b,
                        project_id="proj_b",
                        session_id=s2["id"],
                        engine_kind="web",
                        scope_epoch="1",
                    )
                )
                f3.append(reused)
            self.assertEqual(f3, [False, True, True])
            self.assertGreaterEqual(mgr3.stats()["reuseRate"], 0.66)

    def test_every_isolation_dimension_forces_new_session(self) -> None:
        dimensions = [
            ("project_id", {"project_id": "proj_b"}, {}),
            ("model_id", {}, {"model_id": "gpt-other"}),
            ("provider_id", {}, {"provider_id": "anthropic", "protocol": "anthropic_messages"}),
            ("effort", {}, {"effort": "high"}),
            ("protocol", {}, {"protocol": "openai_chat"}),
            ("account_scope", {}, {"account_scope": "acct_b"}),
            ("engine_kind", {"engine_kind": "web"}, {}),
            ("scope_epoch", {"scope_epoch": "2"}, {}),
            ("capability_revision", {}, {"capability_revision": "r2"}),
            ("force_new", {"force_new": True}, {}),
        ]
        for label, acq_over, bind_over in dimensions:
            with self.subTest(dimension=label), tempfile.TemporaryDirectory() as tmp:
                db = StudioDB(Path(tmp) / "studio.sqlite3")
                s = db.create_session("proj_a", "Iso")
                mgr = ModelSessionManager(db)
                adapter = _FakeAdapter()
                b1 = _binding()
                h1, r1 = asyncio.run(
                    mgr.acquire(
                        adapter,
                        b1,
                        project_id="proj_a",
                        session_id=s["id"],
                        engine_kind="roblox",
                        scope_epoch="1",
                    )
                )
                self.assertFalse(r1)
                mgr.record_native_session(h1, "nat_orig")

                b2 = _binding(**bind_over)
                kwargs = dict(project_id="proj_a", session_id=s["id"], engine_kind="roblox", scope_epoch="1")
                kwargs.update(acq_over)
                h2, r2 = asyncio.run(mgr.acquire(adapter, b2, **kwargs))
                self.assertFalse(r2, f"{label} should force new session")
                self.assertNotEqual(h2.handle_id, h1.handle_id)
                self.assertIsNone(h2.native_session_id)
                self.assertTrue(h1.closed)

    def test_restart_recovery_with_matching_fingerprint_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = StudioDB(Path(tmp) / "studio.sqlite3")
            s = db.create_session("proj_a", "Restart")
            b = _binding()

            mgr1 = ModelSessionManager(db)
            ad1 = _FakeAdapter()
            h1, r1 = asyncio.run(
                mgr1.acquire(ad1, b, project_id="proj_a", session_id=s["id"], engine_kind="web", scope_epoch="1")
            )
            self.assertFalse(r1)
            mgr1.record_native_session(h1, "nat_persist_42")

            # Simulated restart: brand-new ModelSessionManager reads DB safely
            mgr2 = ModelSessionManager(db)
            ad2 = _FakeAdapter()
            h2, r2 = asyncio.run(
                mgr2.acquire(ad2, b, project_id="proj_a", session_id=s["id"], engine_kind="web", scope_epoch="1")
            )
            self.assertTrue(r2)
            self.assertEqual(h2.native_session_id, "nat_persist_42")

            # Cross-project attempt against same session_id MUST NOT recover nat_persist_42
            mgr3 = ModelSessionManager(db)
            ad3 = _FakeAdapter()
            h3, r3 = asyncio.run(
                mgr3.acquire(ad3, b, project_id="proj_other", session_id=s["id"], engine_kind="web", scope_epoch="1")
            )
            self.assertFalse(r3)
            self.assertIsNone(h3.native_session_id)
            # Original project A row must NOT be overwritten by cross-project acquire
            self.assertEqual(db.get_model_session_meta(s["id"])["native_session_id"], "nat_persist_42")

    def test_invalidate_and_auth_failure_status_separation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = StudioDB(Path(tmp) / "studio.sqlite3")
            s1 = db.create_session("proj_a", "Inv")
            s2 = db.create_session("proj_a", "Auth")
            mgr = ModelSessionManager(db)
            ad = _FakeAdapter()
            b = _binding()

            h1, _ = asyncio.run(mgr.acquire(ad, b, project_id="proj_a", session_id=s1["id"], engine_kind="web"))
            mgr.record_native_session(h1, "nat_1")
            removed = mgr.invalidate(s1["id"], "model_reset", project_id="proj_a")
            self.assertEqual(removed, 1)
            self.assertTrue(h1.closed)
            m1 = db.get_model_session_meta(s1["id"])
            self.assertEqual(m1["session_status"], "invalidated")
            self.assertEqual(m1["invalidated_reason"], "model_reset")
            self.assertEqual(m1["native_session_id"], "")

            # Wrong project invalidate must not touch proj_a session
            h2, _ = asyncio.run(mgr.acquire(ad, b, project_id="proj_a", session_id=s2["id"], engine_kind="web"))
            mgr.record_native_session(h2, "nat_2")
            self.assertEqual(mgr.invalidate(s2["id"], "bad", project_id="proj_wrong"), 0)
            self.assertEqual(db.get_model_session_meta(s2["id"])["native_session_id"], "nat_2")

            # Auth failure marks auth_invalidated distinctly and clears memory handle
            removed2 = mgr.handle_auth_failure(s2["id"], "token_expired", project_id="proj_a")
            self.assertEqual(removed2, 1)
            self.assertTrue(h2.closed)
            m2 = db.get_model_session_meta(s2["id"])
            self.assertEqual(m2["session_status"], "auth_invalidated")
            self.assertEqual(m2["invalidated_reason"], "token_expired")
            self.assertEqual(m2["native_session_id"], "")

            # Re-acquire after auth failure opens fresh session (does not resume)
            h2_new, r2_new = asyncio.run(mgr.acquire(ad, b, project_id="proj_a", session_id=s2["id"], engine_kind="web"))
            self.assertFalse(r2_new)
            self.assertIsNone(h2_new.native_session_id)


if __name__ == "__main__":
    unittest.main()
