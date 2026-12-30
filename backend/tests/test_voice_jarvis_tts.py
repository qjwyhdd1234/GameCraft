import base64
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines import voice_realtime as voice
from gas.engines.voice_realtime import (
    DEFAULT_TTS_VOICE,
    VOICE_TTS_PRESET_MAP,
    VOICE_TTS_PRESETS,
    VoiceRealtimeEngine,
    _TTS_CACHE_MAX_ENTRIES,
    resolve_tts_profile,
)


class _FakeConfigStore:
    def __init__(self, cfg: dict | None = None):
        self._cfg = cfg or {}

    def load(self) -> dict:
        return self._cfg

    def update(self, patch_cfg: dict) -> dict:
        for k, v in patch_cfg.items():
            if isinstance(v, dict) and isinstance(self._cfg.get(k), dict):
                self._cfg[k].update(v)
            else:
                self._cfg[k] = v
        return self._cfg


def _make_fake_edge_tts(calls: list[dict], payload: bytes = b"MP3DATA"):
    mod = ModuleType("edge_tts")

    class _FakeCommunicate:
        def __init__(self, text: str, voice: str, *, rate: str = "+0%", pitch: str = "+0Hz", proxy=None):
            calls.append(
                {
                    "text": text,
                    "voice": voice,
                    "rate": rate,
                    "pitch": pitch,
                    "proxy": proxy,
                }
            )

        async def stream(self):
            yield {"type": "audio", "data": payload}

    mod.Communicate = _FakeCommunicate
    return mod


class VoiceJarvisTTSTests(unittest.IsolatedAsyncioTestCase):
    def _make_engine(self, cfg: dict | None = None) -> VoiceRealtimeEngine:
        adapter = SimpleNamespace(external_voice_active=lambda: False, status=lambda: {})
        return VoiceRealtimeEngine(
            config_store=_FakeConfigStore(cfg),
            voice_adapter=adapter,
            broadcast=AsyncMock(),
        )

    def test_default_and_resolve_tts_profile(self):
        self.assertEqual(DEFAULT_TTS_VOICE, "jarvis_cn")
        self.assertEqual(len(VOICE_TTS_PRESETS), 5)

        jarvis = resolve_tts_profile("jarvis_cn")
        self.assertEqual(jarvis["edgeVoice"], "zh-CN-YunyangNeural")
        self.assertEqual(jarvis["rate"], "-2%")
        self.assertEqual(jarvis["pitch"], "-6Hz")
        self.assertTrue(jarvis["holoDsp"])
        self.assertEqual(jarvis["liveVoice"], "Charon")
        # Returns a copy, not the shared dict
        jarvis["rate"] = "99%"
        self.assertEqual(VOICE_TTS_PRESET_MAP["jarvis_cn"]["rate"], "-2%")

        self.assertEqual(resolve_tts_profile("jarvis_deep")["edgeVoice"], "zh-CN-YunjianNeural")
        self.assertEqual(resolve_tts_profile("jarvis_en")["edgeVoice"], "en-GB-OliverNeural")
        self.assertEqual(resolve_tts_profile("butler_warm")["edgeVoice"], "zh-CN-YunxiNeural")
        self.assertFalse(resolve_tts_profile("butler_warm")["holoDsp"])
        self.assertEqual(resolve_tts_profile("zh-CN-XiaoxiaoNeural")["liveVoice"], "Aoede")

        # Legacy Gemini Live names
        self.assertEqual(resolve_tts_profile("Puck")["id"], "butler_warm")
        self.assertEqual(resolve_tts_profile("Zephyr")["id"], "butler_warm")
        self.assertEqual(resolve_tts_profile("Charon")["id"], "jarvis_cn")
        self.assertEqual(resolve_tts_profile("Fenrir")["id"], "jarvis_deep")
        self.assertEqual(resolve_tts_profile("Aoede")["id"], "zh-CN-XiaoxiaoNeural")
        self.assertEqual(resolve_tts_profile("Kore")["id"], "zh-CN-XiaoxiaoNeural")

        # Raw Edge-TTS neural voice
        raw = resolve_tts_profile("en-US-GuyNeural")
        self.assertEqual(raw["id"], "en-US-GuyNeural")
        self.assertEqual(raw["edgeVoice"], "en-US-GuyNeural")
        self.assertEqual(raw["rate"], "+0%")
        self.assertEqual(raw["pitch"], "+0Hz")
        self.assertFalse(raw["holoDsp"])
        self.assertEqual(raw["liveVoice"], "Charon")
        self.assertEqual(raw["description"], "")

        # Unknown / empty fallback
        self.assertEqual(resolve_tts_profile(None)["id"], "jarvis_cn")
        self.assertEqual(resolve_tts_profile("")["id"], "jarvis_cn")
        self.assertEqual(resolve_tts_profile("nonexistent_voice")["id"], "jarvis_cn")

    async def test_synthesize_preview_params_cache_and_lru(self):
        eng = self._make_engine()
        calls: list[dict] = []
        fake_mod = _make_fake_edge_tts(calls, b"HELLO_MP3")
        with patch.dict(sys.modules, {"edge_tts": fake_mod}):
            first = await eng.synthesize_tts_preview("你好，我是贾维斯", voice="jarvis_deep")
            self.assertTrue(first["ok"])
            self.assertFalse(first["cached"])
            self.assertEqual(first["voice"], "jarvis_deep")
            self.assertEqual(first["edgeVoice"], "zh-CN-YunjianNeural")
            self.assertTrue(first["holoDsp"])
            self.assertEqual(first["mime"], "audio/mpeg")
            self.assertEqual(base64.b64decode(first["data"]), b"HELLO_MP3")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["voice"], "zh-CN-YunjianNeural")
            self.assertEqual(calls[0]["rate"], "-3%")
            self.assertEqual(calls[0]["pitch"], "-8Hz")

            second = await eng.synthesize_tts_preview("你好，我是贾维斯", voice="jarvis_deep")
            self.assertTrue(second["ok"])
            self.assertTrue(second["cached"])
            self.assertEqual(second["data"], first["data"])
            self.assertEqual(len(calls), 1)

            # Respect LRU max entries
            for idx in range(_TTS_CACHE_MAX_ENTRIES + 4):
                res = await eng.synthesize_tts_preview(f"测试句子编号{idx}", voice="jarvis_cn")
                self.assertTrue(res["ok"])
            self.assertEqual(len(eng._tts_cache), _TTS_CACHE_MAX_ENTRIES)
            keys = list(eng._tts_cache.keys())
            self.assertTrue(all(k[3] != "你好，我是贾维斯" for k in keys))
            self.assertEqual(keys[-1][3], f"测试句子编号{_TTS_CACHE_MAX_ENTRIES + 3}")

    async def test_queue_tts_includes_voice_and_holo_dsp(self):
        eng = self._make_engine({"voiceRealtime": {"ttsVoice": "jarvis_en"}})
        calls: list[dict] = []
        fake_mod = _make_fake_edge_tts(calls, b"UK_AUDIO")
        send = AsyncMock()
        with patch.dict(sys.modules, {"edge_tts": fake_mod}):
            eng._queue_tts("Good evening, sir.", send)
            await eng._tts_task
        send.assert_awaited_once()
        msg = send.await_args.args[0]
        self.assertEqual(msg["type"], "tts_audio")
        self.assertEqual(msg["voice"], "jarvis_en")
        self.assertTrue(msg["holoDsp"])
        self.assertEqual(msg["mime"], "audio/mpeg")
        self.assertEqual(base64.b64decode(msg["data"]), b"UK_AUDIO")

    async def test_preview_ignores_tts_epoch_cancellation(self):
        eng = self._make_engine()
        mod = ModuleType("edge_tts")

        class _EpochBumpingCommunicate:
            def __init__(self, text, voice, *, rate="+0%", pitch="+0Hz", proxy=None):
                pass

            async def stream(self):
                eng._tts_epoch += 1
                yield {"type": "audio", "data": b"OK_BYTES"}

        mod.Communicate = _EpochBumpingCommunicate
        with patch.dict(sys.modules, {"edge_tts": mod}):
            res = await eng.synthesize_tts_preview("欢迎使用", voice="jarvis_cn")
        self.assertTrue(res["ok"])
        self.assertEqual(base64.b64decode(res["data"]), b"OK_BYTES")

    def test_http_tts_and_status_endpoints(self):
        calls: list[dict] = []
        fake_mod = _make_fake_edge_tts(calls, b"HTTP_MP3")
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            db = StudioDB(Path(td) / "gamecraft.db")
            app = create_app(config_store=cfg, db=db)
            client = TestClient(app, client=("127.0.0.1", 50000))
            hdr = {"Host": "127.0.0.1:47890", "X-GameCraft-Token": get_local_auth_token()}

            status_resp = client.get("/api/voice-live/status", headers=hdr)
            self.assertEqual(status_resp.status_code, 200)
            st = status_resp.json()
            self.assertTrue(st["ok"])
            self.assertIn("ttsPresets", st)
            self.assertEqual([p["id"] for p in st["ttsPresets"]], [p["id"] for p in VOICE_TTS_PRESETS])
            self.assertEqual(st["settings"]["ttsVoice"], "jarvis_cn")
            self.assertTrue(st["settings"]["ttsHoloDsp"])

            blank_resp = client.post("/api/voice-live/tts", headers=hdr, json={"text": "   "})
            self.assertEqual(blank_resp.status_code, 200)
            self.assertEqual(blank_resp.json(), {"ok": False, "error": "empty_text", "detail": "empty_text", "data": ""})

            with patch.dict(sys.modules, {"edge_tts": fake_mod}):
                tts_resp = client.post(
                    "/api/voice-live/tts",
                    headers=hdr,
                    json={"text": "你好，系统已就绪", "voice": "jarvis_cn", "maxChars": 999},
                )
            self.assertEqual(tts_resp.status_code, 200)
            body = tts_resp.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["voice"], "jarvis_cn")
            self.assertEqual(body["edgeVoice"], "zh-CN-YunyangNeural")
            self.assertTrue(body["holoDsp"])
            self.assertFalse(body["cached"])
            self.assertEqual(base64.b64decode(body["data"]), b"HTTP_MP3")
            self.assertEqual(calls[0]["rate"], "-2%")
            self.assertEqual(calls[0]["pitch"], "-6Hz")


if __name__ == "__main__":
    unittest.main()
