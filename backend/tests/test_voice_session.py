"""Session-level voice regressions. No microphone, network or saved credentials."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.tests import test_voice_realtime as fixtures
from backend.gas.engines import voice_realtime as voice


class ConversationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = fixtures.VoiceRealtimeTests()._make_engine()
        self.engine._emit_ui = AsyncMock()
        self.engine.voice_adapter.call_tool = AsyncMock(return_value={"ok": True, "spokenSummary": "已打开设置"})
        self.engine._connect_with_key_rotation = AsyncMock(return_value=None)
        self.engine.identify_speaker = AsyncMock(return_value=("owner", 1.0))
        self.engine.transcribe_pcm = AsyncMock(return_value=("打开设置", "", "test"))
        self.engine._is_speech_chunk = lambda data, rms: rms > 0.015

    async def run_bridge(self, engine, frames):
        outgoing = []
        async def send(value):
            outgoing.append(value)
        events = [{"bytes": f} if isinstance(f, bytes) else {"text": json.dumps(f)} for f in frames]
        ws = SimpleNamespace(receive=AsyncMock(side_effect=events + [{"type":"websocket.disconnect"}]), send_json=send)
        config = dict(self.engine.get_settings(), engine=engine, wakeWordEnabled=True)
        func = getattr(self.engine, f"_run_{engine}_bridge")
        await asyncio.wait_for(func(ws, config), 2.0)
        return outgoing

    async def test_wake_remainder_delivered_once_in_both_modes(self):
        for mode in ("fusion_auto", "local_hybrid"):
            self.engine.voice_adapter.call_tool.reset_mock()
            out = await self.run_bridge(mode, [{"type":"voice_awake", "text":"打开设置"}])
            self.engine.voice_adapter.call_tool.assert_awaited_once()
            self.assertEqual([m["spokenSummary"] for m in out if m["type"]=="reply"], ["已打开设置"])
            self.engine._connect_with_key_rotation.assert_not_called()

    async def test_wake_then_speak_does_not_require_second_wake(self):
        self.engine._gate_state = "guarding"
        pcm = [b"\x00\x18"*1600]*3 + [bytes(3200)]*4
        out = await self.run_bridge("fusion_auto", [{"type":"voice_awake"}] + pcm)
        self.assertTrue(any(m["type"]=="reply" for m in out), out)
        self.engine.voice_adapter.call_tool.assert_awaited_once()
        self.engine._connect_with_key_rotation.assert_not_called()

    async def test_unawakened_fusion_still_ignores_ambient_speech(self):
        self.engine._gate_state = "guarding"
        await self.run_bridge("fusion_auto", [{"type":"text_sim","text":"打开设置"}])
        self.engine.voice_adapter.call_tool.assert_not_called()

    async def test_short_local_command_after_four_quiet_frames(self):
        out = await self.run_bridge("local_hybrid", [b"\x00\x18"*1600]*2 + [bytes(3200)]*4)
        self.assertTrue(any(x["type"]=="reply" for x in out), out)
        self.engine.voice_adapter.call_tool.assert_awaited_once()

    async def test_non_speech_ends_wait_without_execution(self):
        self.engine.transcribe_pcm = AsyncMock(return_value=("", "", "sensevoice_empty"))
        for mode in ("local_hybrid", "fusion_auto"):
            start = [{"type": "voice_awake"}]
            quiet = [bytes(3200)] * 4
            frame = b"\x00\x18" * 1600
            short = await self.run_bridge(mode, start + [frame] + quiet)
            self.assertTrue(any(e.get("discarded") for e in short), short)
            empty = await self.run_bridge(mode, start + [frame, frame] + quiet)
            self.assertTrue(any(e["type"] == "asr_empty" for e in empty), empty)
        self.engine.voice_adapter.call_tool.assert_not_awaited()

    async def test_cloud_error_is_not_a_ready_handshake(self):
        eng=fixtures.VoiceRealtimeTests()._make_engine()
        channel=SimpleNamespace(send=AsyncMock(), recv=AsyncMock(return_value='{"error":{"code":400}}'), close=AsyncMock())
        with patch.object(voice.websockets, "connect", AsyncMock(return_value=channel)), \
             patch.object(eng, "_iter_live_candidates", return_value=[(0, "fixture", "gemini-4-live")]):
            result=await eng._connect_with_key_rotation(eng.get_settings(), AsyncMock())
        self.assertIsNone(result)
        channel.close.assert_awaited_once()

    async def test_barge_in_cancels_slow_synthesis(self):
        started = asyncio.Event()
        async def slow(text):
            started.set()
            await asyncio.sleep(30)
            return "late"
        self.engine.synthesize_edge_tts_b64 = slow
        send = AsyncMock()
        self.engine._queue_tts("打开设置", send)
        job = self.engine._tts_task
        await asyncio.wait_for(started.wait(), 1)
        self.engine._cancel_tts()
        await asyncio.gather(job, return_exceptions=True)
        self.assertTrue(job.cancelled())
        send.assert_not_awaited()

    async def test_positive_handshake_and_audio(self):
        eng=fixtures.VoiceRealtimeTests()._make_engine()
        channel=SimpleNamespace(send=AsyncMock(), recv=AsyncMock(return_value='{"setupComplete":{}}'), close=AsyncMock())
        with patch.object(voice.websockets, "connect", AsyncMock(return_value=channel)), \
             patch.object(eng, "_iter_live_candidates", return_value=[(0, "fixture", "gemini-4-live")]):
            result=await eng._connect_with_key_rotation(eng.get_settings(), AsyncMock())
        self.assertEqual(result[2],"gemini-4-live")
        await eng._send_live_audio_chunk(channel, "bidi", b"\x01\x02")
        frame=json.loads(channel.send.await_args.args[0])
        self.assertEqual(frame["realtimeInput"]["audio"], {"mimeType":"audio/pcm;rate=16000", "data":"AQI="})
