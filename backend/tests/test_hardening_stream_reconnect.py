"""Unit tests for RunStreamHub replay buffering, slow-consumer isolation, pruning, and cancellation."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any

from gas.engines.run_stream_hub import RunStreamHub, TERMINAL_EVENT_TYPES


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestHardeningStreamReconnect(unittest.IsolatedAsyncioTestCase):
    async def test_monotonic_seq_across_events_and_consecutive_runs(self) -> None:
        hub = RunStreamHub()
        hub.start_run("sess-1", "req-1", project_id="proj-a")
        e1 = hub.publish("sess-1", {"type": "token", "text": "a"}, request_id="req-1")
        e2 = hub.publish("sess-1", {"type": "token", "text": "b"}, request_id="req-1")
        e3 = hub.publish("sess-1", {"type": "done", "ok": True}, request_id="req-1")
        self.assertEqual([e1["streamSeq"], e2["streamSeq"], e3["streamSeq"]], [1, 2, 3])

        # Stale request_id from run 1 must not mutate state or bump seq.
        stale = hub.publish("sess-1", {"type": "token", "text": "stale"}, request_id="req-old")
        self.assertNotIn("streamSeq", stale)
        self.assertEqual(hub.get_snapshot("sess-1")["lastSeq"], 3)

        # Starting a new run clears the old replay buffer but keeps streamSeq strictly monotonic.
        snap2 = hub.start_run("sess-1", "req-2", project_id="proj-a")
        self.assertTrue(snap2["running"])
        self.assertFalse(snap2["terminal"])
        self.assertEqual(snap2["lastSeq"], 3)
        self.assertEqual(snap2["events"], [])

        e4 = hub.publish("sess-1", {"type": "token", "text": "c"}, request_id="req-2")
        e5 = hub.publish("sess-1", {"type": "done", "ok": True}, request_id="req-2")
        self.assertEqual([e4["streamSeq"], e5["streamSeq"]], [4, 5])

        # Stale request_id from req-1 must be ignored during req-2.
        stale2 = hub.publish("sess-1", {"type": "token", "text": "old-run"}, request_id="req-1")
        self.assertNotIn("streamSeq", stale2)
        self.assertEqual(hub.get_snapshot("sess-1")["lastSeq"], 5)

    async def test_bounded_head_plus_tail_retention(self) -> None:
        hub = RunStreamHub(max_events=10, head_events=3)
        hub.start_run("sess-ht", "req-ht")
        for i in range(1, 31):
            hub.publish("sess-ht", {"type": "token", "index": i}, request_id="req-ht")

        snap = hub.get_snapshot("sess-ht", after_seq=0)
        events = snap["events"]
        self.assertEqual(len(events), 10)
        self.assertEqual([e["index"] for e in events], [1, 2, 3, 24, 25, 26, 27, 28, 29, 30])
        self.assertEqual([e["streamSeq"] for e in events], [1, 2, 3, 24, 25, 26, 27, 28, 29, 30])
        self.assertEqual(snap["lastSeq"], 30)

        # Mutation of snapshot payload must not corrupt internal buffer.
        events[0]["index"] = 999
        self.assertEqual(hub.get_snapshot("sess-ht")["events"][0]["index"], 1)

    async def test_subscribe_replay_and_live_fanout_without_gaps_or_duplicates(self) -> None:
        hub = RunStreamHub()
        hub.start_run("sess-r", "req-r")
        hub.publish("sess-r", {"type": "token", "text": "e1"}, request_id="req-r")
        hub.publish("sess-r", {"type": "token", "text": "e2"}, request_id="req-r")
        hub.publish("sess-r", {"type": "token", "text": "e3"}, request_id="req-r")

        snapshot, queue, unsub = hub.subscribe("sess-r", after_seq=1)
        try:
            self.assertEqual([e["streamSeq"] for e in snapshot["events"]], [2, 3])
            self.assertEqual([e["text"] for e in snapshot["events"]], ["e2", "e3"])
            self.assertTrue(queue.empty())

            hub.publish("sess-r", {"type": "token", "text": "e4"}, request_id="req-r")
            hub.publish("sess-r", {"type": "done", "ok": True}, request_id="req-r")

            live: list[dict[str, Any]] = []
            while not queue.empty():
                live.append(queue.get_nowait())

            combined = snapshot["events"] + live
            self.assertEqual([e["streamSeq"] for e in combined], [2, 3, 4, 5])
            self.assertEqual([e["type"] for e in combined], ["token", "token", "token", "done"])
        finally:
            unsub()
            # Unsubscribe is idempotent.
            unsub()

        # Subscribe after lastSeq replays nothing and still receives subsequent live events.
        snap_tail, queue2, unsub2 = hub.subscribe("sess-r", after_seq=5)
        try:
            self.assertEqual(snap_tail["events"], [])
            hub.publish("sess-r", {"type": "token", "text": "e6"}, request_id="req-r")
            ev = queue2.get_nowait()
            self.assertEqual(ev["streamSeq"], 6)
            self.assertEqual(ev["text"], "e6")
        finally:
            unsub2()

    async def test_slow_consumer_drops_intermediate_but_guarantees_terminal(self) -> None:
        for terminal_type in ("done", "error", "cancelled"):
            with self.subTest(terminal_type=terminal_type):
                hub = RunStreamHub(subscriber_queue_size=3)
                hub.start_run("sess-slow", f"req-{terminal_type}")
                _, slow_q, unsub_slow = hub.subscribe("sess-slow", after_seq=0)
                try:
                    # Publish more non-terminal events than the subscriber queue can hold.
                    for i in range(1, 8):
                        hub.publish(
                            "sess-slow",
                            {"type": "token", "text": f"t{i}"},
                            request_id=f"req-{terminal_type}",
                        )
                    self.assertTrue(slow_q.full())

                    # Attach a second healthy consumer just to verify terminal fan-out too.
                    _, fast_q, unsub_fast = hub.subscribe("sess-slow", after_seq=7)
                    try:
                        # Terminal event MUST enqueue on slow_q by evicting oldest non-terminal item.
                        term_ev = hub.publish(
                            "sess-slow",
                            {"type": terminal_type, "ok": terminal_type == "done"},
                            request_id=f"req-{terminal_type}",
                        )
                        self.assertEqual(term_ev["streamSeq"], 8)
                        self.assertIn(terminal_type, TERMINAL_EVENT_TYPES)

                        slow_items = [slow_q.get_nowait() for _ in range(slow_q.qsize())]
                        self.assertEqual(len(slow_items), 3)
                        self.assertEqual([it["streamSeq"] for it in slow_items], [2, 3, 8])
                        self.assertEqual(slow_items[-1]["type"], terminal_type)

                        fast_item = fast_q.get_nowait()
                        self.assertEqual(fast_item["streamSeq"], 8)
                        self.assertEqual(fast_item["type"], terminal_type)
                    finally:
                        unsub_fast()
                finally:
                    unsub_slow()

    async def test_model_frame_bypasses_buffer_seq_and_subscribers(self) -> None:
        hub = RunStreamHub()
        hub.start_run("sess-mf", "req-mf")
        _, q, unsub = hub.subscribe("sess-mf", after_seq=0)
        try:
            e1 = hub.publish("sess-mf", {"type": "token", "text": "before"}, request_id="req-mf")
            mf_in = {"type": "model_frame", "frameId": "f1", "payload": {"w": 64}}
            mf_out = hub.publish("sess-mf", mf_in, request_id="req-mf")
            e2 = hub.publish("sess-mf", {"type": "token", "text": "after"}, request_id="req-mf")

            self.assertNotIn("streamSeq", mf_out)
            mf_in["payload"]["w"] = 999
            self.assertEqual(mf_out["payload"]["w"], 64)
            self.assertEqual([e1["streamSeq"], e2["streamSeq"]], [1, 2])

            snap = hub.get_snapshot("sess-mf")
            self.assertEqual(snap["lastSeq"], 2)
            self.assertEqual([e["type"] for e in snap["events"]], ["token", "token"])

            drained = [q.get_nowait() for _ in range(q.qsize())]
            self.assertEqual([e["type"] for e in drained], ["token", "token"])
        finally:
            unsub()

    async def test_session_isolation_ttl_and_lru_pruning(self) -> None:
        clock = _FakeClock(10.0)
        hub = RunStreamHub(max_sessions=2, terminal_ttl_sec=30.0, clock=clock)

        hub.start_run("sess-a", "req-a")
        hub.start_run("sess-b", "req-b")
        _, qa, unsub_a = hub.subscribe("sess-a", after_seq=0)
        _, qb, unsub_b = hub.subscribe("sess-b", after_seq=0)
        try:
            hub.publish("sess-a", {"type": "token", "text": "only-a"}, request_id="req-a")
            hub.publish("sess-b", {"type": "token", "text": "only-b"}, request_id="req-b")
            self.assertEqual(qa.get_nowait()["text"], "only-a")
            self.assertEqual(qb.get_nowait()["text"], "only-b")
            self.assertTrue(qa.empty())
            self.assertTrue(qb.empty())

            hub.publish("sess-a", {"type": "done"}, request_id="req-a")
            hub.publish("sess-b", {"type": "done"}, request_id="req-b")
        finally:
            unsub_a()
            unsub_b()

        # Before TTL expiry, snapshots remain available.
        clock.advance(29.0)
        self.assertEqual(hub.get_snapshot("sess-a")["lastSeq"], 2)

        # sess-a was just touched (MRU), so creating sess-c should LRU-evict sess-b (LRU inactive).
        hub.start_run("sess-c", "req-c")
        self.assertEqual(hub.get_snapshot("sess-b")["lastSeq"], 0)
        self.assertEqual(hub.get_snapshot("sess-a")["lastSeq"], 2)
        self.assertTrue(hub.get_snapshot("sess-c")["running"])

        # Advance past TTL for sess-a; sess-a is pruned while running sess-c stays alive.
        clock.advance(31.0)
        self.assertEqual(hub.get_snapshot("sess-a")["lastSeq"], 0)
        self.assertTrue(hub.get_snapshot("sess-c")["running"])

    async def test_cancel_run_cancels_bound_task(self) -> None:
        hub = RunStreamHub()
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def _worker() -> None:
            started.set()
            try:
                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        task = asyncio.create_task(_worker())
        await started.wait()

        hub.start_run("sess-cancel", "req-cancel")
        # Stale request_id attach must not overwrite task binding.
        hub.attach_task("sess-cancel", "req-other", task)
        self.assertFalse(hub.cancel_run("sess-cancel"))

        hub.attach_task("sess-cancel", "req-cancel", task)
        self.assertFalse(hub.cancel_run("missing-session"))
        self.assertTrue(hub.cancel_run("sess-cancel"))

        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cancelled.is_set())
        # Already-done task returns False.
        self.assertFalse(hub.cancel_run("sess-cancel"))

    async def test_unsubscribe_removes_empty_idle_session(self) -> None:
        hub = RunStreamHub()
        snap, _, unsub = hub.subscribe("sess-empty", after_seq=0)
        self.assertEqual(snap["lastSeq"], 0)
        self.assertIn("sess-empty", hub._sessions)
        unsub()
        self.assertNotIn("sess-empty", hub._sessions)


if __name__ == "__main__":
    unittest.main()
