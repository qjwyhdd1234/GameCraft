from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import numpy as np

from gas.config import ConfigStore
from gas.engines import voice_realtime as vr


class JarviWakeRecallTests(unittest.IsolatedAsyncioTestCase):
    def test_jarvi_real_sensevoice_homophones_and_bpe_bleed_match(self) -> None:
        positives = [
            ("贾维", ""),
            ("贾维。", ""),
            ("贾ia为。", ""),
            ("嘿y贾为。", ""),
            ("你好，贾ia wei。", ""),
            ("价为。", ""),
            ("价位。", ""),
            ("解为。", ""),
            ("嘿贾位。", ""),
            ("嘿价位。", ""),
            ("嘿加为。", ""),
            ("黑加为。", ""),
            ("黑甲为。", ""),
            ("黑贾为。", ""),
            ("嗨贾维", ""),
            ("贾维斯。", ""),
            ("假维斯。", ""),
            ("黑贾维斯。", ""),
            ("Hey, JV.", ""),
            ("Jarv.", ""),
            ("Jharv.", ""),
            ("贾维，帮我打开设置", "帮我打开设置"),
            ("价位帮我打开设置。", "帮我打开设置。"),
            ("假为帮我打开设置", "帮我打开设置"),
            ("黑加为，切到暗色主题", "切到暗色主题"),
        ]
        for text, expected_rem in positives:
            with self.subTest(text=text):
                res = vr.match_wake_word(text, vr.WAKE_WORD_PRESETS["jarvi"])
                self.assertIsNotNone(res, f"Expected wake match for {text!r}")
                self.assertEqual(res[1], expected_rem)

    def test_false_positive_guards_preserved(self) -> None:
        negatives = [
            "今天天气真不错啊",
            "假为",
            "我喜欢甲鱼",
            "甲鱼汤怎么做",
            "驾驭赛车",
            "Jia Wei is here",
            "这个价位有点贵",
            "加微信聊一下",
            "帮我解围吧",
            "因为我觉得可以",
            "请帮我打开设置",
        ]
        for text in negatives:
            with self.subTest(text=text):
                self.assertIsNone(vr.match_wake_word(text, vr.WAKE_WORD_PRESETS["jarvi"]), f"False positive on {text!r}")

    def test_onboarding_relaxed_matching_accepts_short_jarvi_variants(self) -> None:
        for sample in ("贾维", "贾ia为。", "价为。", "价位。", "假为。", "解为。", "嘿贾位。", "黑加为。", "Hey, JV.", "Jarv."):
            with self.subTest(sample=sample):
                pick = vr.parse_onboarding_intent(sample, phase="pick_name")
                self.assertEqual(pick["matchedPreset"], "jarvi")
                wake = vr.parse_onboarding_intent(sample, phase="test_wake", expected_name="贾维")
                self.assertTrue(wake["wakeMatched"])

    def test_prepare_speech_pads_short_clips_with_silence_context(self) -> None:
        # 400ms of clean 440Hz tone at 16kHz -> should be padded with 160ms silence on both sides (+5120 samples = +10240 bytes)
        t = np.arange(6400, dtype=np.float32) / 16000.0
        pcm = (np.sin(2 * np.pi * 440 * t) * 12000).astype("<i2").tobytes()
        prepared, voiced_ms = vr._prepare_speech(pcm)
        self.assertGreater(voiced_ms, 300)
        # 6400 + 2 * 2560 = 11520 samples = 23040 bytes
        self.assertEqual(len(prepared), (6400 + 5120) * 2)
        arr = np.frombuffer(prepared, dtype="<i2")
        self.assertTrue(np.all(arr[:2560] == 0))
        self.assertTrue(np.all(arr[-2560:] == 0))

    async def test_probe_wake_and_onboarding_use_zh_second_pass_when_auto_misses(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            adapter = MagicMock()
            adapter.external_voice_active.return_value = False
            engine = vr.VoiceRealtimeEngine(config_store=cfg, voice_adapter=adapter, broadcast=AsyncMock())
            # Simulate language=auto returning garbled non-matching English/noise, while language=zh decodes cleanly.
            engine.transcribe_pcm = AsyncMock(return_value=("Hey, Rley.", "", "sensevoice_local"))
            engine._transcribe_local_zh_sync = MagicMock(return_value=("贾维。", "NEUTRAL"))

            pcm = b"\x00\x18" * 2400  # 150ms (> 3200 bytes)
            res = await engine.probe_wake_pcm(pcm)
            self.assertTrue(res["ok"])
            self.assertTrue(res["woke"])
            self.assertEqual(res["wakeWord"], "贾维")
            self.assertEqual(res["asrBackend"], "sensevoice_local_zh")

            onb = await engine.onboarding_listen_pcm(pcm, phase="test_wake", expected_name="贾维")
            self.assertTrue(onb["ok"])
            self.assertTrue(onb["wakeMatched"])
            self.assertEqual(onb["asrBackend"], "sensevoice_local_zh")


if __name__ == "__main__":
    unittest.main()
