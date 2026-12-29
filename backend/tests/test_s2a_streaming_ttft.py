import asyncio
import unittest

from gas.agent.runtime import commentary
from gas.agent.runtime.telemetry import TurnTelemetry


class S2AStreamingTTFTTests(unittest.TestCase):
    def test_first_public_commentary_records_real_visible_time(self):
        tel = TurnTelemetry(turn_id="t1", started_at=10.0)
        events = []
        ctx = {"_modelCommentary": []}

        async def emit(event):
            events.append(event)

        async def run():
            await commentary.publish(ctx, emit, tel, 1, "正在读取工程", 0)

        asyncio.run(run())
        summary = tel.summary()
        self.assertEqual(events[0]["type"], "assistant_commentary")
        self.assertIsNotNone(summary["firstUserVisibleMs"])
        self.assertEqual(summary["milestoneKind"], "text")

    def test_no_public_text_keeps_visible_time_unknown(self):
        tel = TurnTelemetry(turn_id="t2", started_at=10.0)
        events = []

        async def emit(event):
            events.append(event)

        async def run():
            await commentary.publish({"_modelCommentary": []}, emit, tel, 1, '{"kind":"call"}', 0)

        asyncio.run(run())
        self.assertEqual(events, [])
        self.assertIsNone(tel.summary()["firstUserVisibleMs"])

