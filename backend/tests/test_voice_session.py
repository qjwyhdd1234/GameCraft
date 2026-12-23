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

    def test_onboarding_and_standby_agree_for_short_names(self):
        for preset, label, samples in [
            ("steve", "史蒂夫 / Steve", ["史蒂夫", "Steve.", "Hey, Steve.", "嘿斯蒂夫"]),
            ("jarvi", "贾维 / Jarvi", ["贾维", "甲鱼", "驾鱼", "甲ia鱼", "Jia Wei.", "黑甲为"]),
        ]:
            for sample in samples:
                with self.subTest(sample=sample):
                    self.assertEqual(voice.parse_onboarding_intent(sample)["matchedPreset"], preset)
                    self.assertTrue(voice.parse_onboarding_intent(
                        sample, phase="test_wake", expected_name=label)["wakeMatched"])
                    self.assertEqual(voice.match_wake_word(sample, voice.WAKE_WORD_PRESETS[preset])[1], "")
        for sample in ("甲鱼", "贾维", "天气怎么样"):
            self.assertFalse(voice.parse_onboarding_intent(
                sample, phase="test_wake", expected_name="Steve")["wakeMatched"])
        for sample in ("我喜欢甲鱼", "甲鱼汤怎么做", "驾驭赛车", "假为", "Jia Wei is here"):
            self.assertIsNone(voice.match_wake_word(sample))
        self.assertTrue(voice.match_wake_word("驾鱼", ["甲鱼"]))

    async def test_first_question_after_wake_replies_locally_then_changes_theme(self):
        pcm = [b"\x00\x18" * 1600] * 3 + [bytes(3200)] * 4
        for mode in ("fusion_auto", "local_hybrid"):
            self.engine.voice_adapter.call_tool.reset_mock()
            self.engine._gate_state = "guarding"
            self.engine.transcribe_pcm = AsyncMock(side_effect=[
                (text, "", "test") for text in ("能听到吗？", "你能听到我说话吗？", "把界面切成暗色。")
            ])
            out = await self.run_bridge(mode, [{"type": "voice_awake"}] + pcm * 3)
            self.assertEqual([e["text"] for e in out if e["type"] == "recognized"],
                             ["能听到吗？", "你能听到我说话吗？", "把界面切成暗色。"])
            replies = [m["spokenSummary"] for m in out if m["type"] == "reply"]
            self.assertEqual(len(replies), 3, out)
            self.assertTrue(all("能听到" in r for r in replies[:2]))
            self.engine.voice_adapter.call_tool.assert_awaited_once()
            # Batch 4 (N16): voice UI command forwards verbatim through unified gamecraft_voice_dispatch.
            self.assertEqual(self.engine.voice_adapter.call_tool.await_args.args[0], "gamecraft_voice_dispatch")
            self.assertIn("把界面切成暗色", str(self.engine.voice_adapter.call_tool.await_args))
            self.engine._connect_with_key_rotation.assert_not_called()
        self.assertIsNone(voice._match_local_ui_control("不要把界面切成暗色"))

    async def test_unverified_voice_has_visible_error_without_transcript_or_execution(self):
        pcm = [b"\x00\x18" * 1600] * 3 + [bytes(3200)] * 4
        for mode in ("fusion_auto", "local_hybrid"):
            for speaker in ("unknown", "other"):
                self.engine.identify_speaker.return_value = (speaker, 0.0)
                out = await self.run_bridge(mode, [{"type": "voice_awake"}] + pcm)
                self.assertTrue(any(e.get("reason") == "voiceprint" and "声纹" in e["error"] for e in out))
                self.assertFalse(any(m["type"] in {"recognized", "transcript", "reply"} for m in out))
        self.engine.transcribe_pcm.assert_not_awaited()
        self.engine._owner_embedding = [1.0]
        self.engine.transcribe_pcm.return_value = ("贾维打开设置", "", "test")
        refused = await self.engine.probe_wake_pcm(b"".join(pcm))
        self.assertFalse(refused["woke"])
        self.assertIn("声纹", refused["error"])
        self.engine.voice_adapter.call_tool.assert_not_awaited()

    async def test_island_json_and_onboarding_binary_enroll_identical_pcm(self):
        import base64
        import tempfile
        from pathlib import Path
        import httpx
        from backend.gas.app import ConfigStore, StudioDB, create_app

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(config_store=ConfigStore(root / "config.json"), db=StudioDB(root / "studio.db"))
            path = "/api/voice-live/voiceprint/enroll"
            pcm = b"\x02\x18" * 1600
            enroll = AsyncMock(return_value={"ok": True})
            with patch.object(voice.VoiceRealtimeEngine, "enroll_owner_voiceprint", enroll):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    for kwargs in ({"json": {"pcmBase64": base64.b64encode(pcm).decode()}}, {"content": pcm}):
                        response = await client.post(path, **kwargs)
                        self.assertEqual(response.status_code, 200, response.text)
                        enroll.assert_awaited_once_with(pcm)
                        enroll.reset_mock()
                    response = await client.post(path, json={"pcmBase64": "???"})
                    self.assertEqual(response.status_code, 400)
                    enroll.assert_not_awaited()

    async def test_short_or_failed_reenrollment_preserves_previous_profile(self):
        import tempfile
        from pathlib import Path
        previous = [0.4, 0.5]
        self.engine._owner_embedding = previous
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "voiceprint.json"
            profile.write_text("previous")
            with patch.object(voice, "VOICEPRINT_PATH", profile), \
                 patch.object(self.engine, "_model_paths", return_value={"speaker": profile}), \
                 patch.object(self.engine, "_transcribe_local_sync", return_value=("测试", "")), \
                 patch.object(self.engine, "_compute_embedding_sync", return_value=[0.1, 0.2]):
                for pcm in (bytes(160000), b"\x00\x18" * 8000 + bytes(144000)):
                    self.assertFalse((await self.engine.enroll_owner_voiceprint(pcm))["ok"])
                with patch.object(Path, "replace", side_effect=OSError("disk")):
                    self.assertFalse((await self.engine.enroll_owner_voiceprint(b"\x00\x18" * 48000))["ok"])
                self.assertEqual(profile.read_text(), "previous")
                self.assertEqual(self.engine._owner_embedding, previous)
                self.assertEqual(list(Path(tmp).iterdir()), [profile])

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
