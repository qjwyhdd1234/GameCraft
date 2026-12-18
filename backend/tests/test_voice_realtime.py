import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from backend.gas.engines.voice_realtime import VoiceRealtimeEngine


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or json.dumps(payload, ensure_ascii=False)

    def json(self) -> dict:
        return self._payload


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.closed = False

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self) -> None:
        self.closed = True


class _FakeConfigStore:
    def __init__(self, cfg: dict):
        self._cfg = cfg

    def load(self) -> dict:
        return self._cfg

    def save(self, cfg: dict) -> None:
        self._cfg = cfg


class VoiceRealtimeTests(unittest.TestCase):
    def _make_engine(self, api_key: str = "test-key-1") -> VoiceRealtimeEngine:
        adapter = SimpleNamespace(
            call_tool=AsyncMock(return_value={"ok": True, "summary": "done"}),
            touch_client=lambda **kwargs: None,
            external_voice_active=lambda: False,
            viewport_stream=None,
        )
        cfg = {
            "engine": {"geminiApiKeys": [api_key] if api_key else [], "proxyUrl": ""},
            "voiceRealtime": {"engine": "fusion_auto", "liveModel": "gemini-live-duplex-1"},
        }
        return VoiceRealtimeEngine(
            config_store=_FakeConfigStore(cfg),
            voice_adapter=adapter,
            broadcast=AsyncMock(),
        )

    def test_capability_question_gate_and_reply(self) -> None:
        eng = self._make_engine(api_key="")
        verdict = asyncio.run(eng.evaluate_ambient_gate("你能做什么"))
        self.assertEqual(verdict["decision"], "execute")
        self.assertEqual(verdict["route"], "capability_qa")
        self.assertTrue(eng._is_instant_hot_command("你能做什么", verdict))
        res = asyncio.run(eng.execute_routed_utterance("你能做什么", verdict))
        self.assertTrue(res["ok"])
        self.assertIn("GameCraft", res["spokenSummary"])

    def test_transcribe_pcm_fallback_to_35_flash_lite_and_records_error(self) -> None:
        eng = self._make_engine()
        called_models: list[str] = []

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url: str, **kwargs):
                model = url.split("/models/")[1].split(":")[0]
                called_models.append(model)
                if model == "gemini-3.5-flash-lite":
                    return _FakeResponse(
                        200,
                        {"candidates": [{"content": {"parts": [{"text": "你 能 做 什 么 ?"}]}}]},
                    )
                return _FakeResponse(404, {"error": {"message": "retired"}})

        pcm = b"\x10\x00" * 8000
        with patch("backend.gas.engines.voice_realtime.create_async_http_client", return_value=_FakeClient()):
            text, _emotion, backend = asyncio.run(eng.transcribe_pcm(pcm))
        self.assertEqual(text, "你能做什么 ?")
        self.assertEqual(backend, "gemini_audio_fast")
        self.assertEqual(called_models, ["gemini-3.5-flash-lite"])
        self.assertEqual(eng._last_asr_error, "")

        # When all ASR endpoints fail, _last_asr_error is populated instead of failing silently
        class _FailClient(_FakeClient):
            async def post(self, url: str, **kwargs):
                return _FakeResponse(404, {"error": {"message": "not found"}}, text='{"error":"not found"}')

        eng._asr_model_cooldowns.clear()
        with patch("backend.gas.engines.voice_realtime.create_async_http_client", return_value=_FailClient()):
            text2, _emotion2, backend2 = asyncio.run(eng.transcribe_pcm(pcm))
        self.assertEqual((text2, backend2), ("", "none"))
        self.assertIn("404", eng._last_asr_error)

    def test_bidi_setup_and_interactions_wire_frames(self) -> None:
        eng = self._make_engine()
        live_url, setup, _use_proxy = eng._build_gemini_live_setup(eng.get_settings(), model_override="gemini-4-live")
        self.assertIn("BidiGenerateContent", live_url)
        self.assertIn("inputAudioTranscription", setup["setup"])
        self.assertIn("outputAudioTranscription", setup["setup"])

        ws = _FakeWs()
        asyncio.run(eng._send_live_audio_chunk(ws, "interactions", b"\x01\x02"))
        asyncio.run(eng._close_live_ws(ws, "interactions"))
        self.assertEqual(ws.sent[0]["event_type"], "input.audio.append")
        self.assertEqual(ws.sent[1]["event_type"], "interaction.complete")
        self.assertTrue(ws.closed)

    def test_live_upstream_payload_forwards_transcriptions_and_tool_calls(self) -> None:
        eng = self._make_engine()
        ws = _FakeWs()
        emitted: list[dict] = []

        async def _send(msg: dict) -> None:
            emitted.append(msg)

        async def _run() -> None:
            await eng._handle_live_upstream_payload(
                {
                    "serverContent": {
                        "inputTranscription": {"text": "你能做什么"},
                        "outputTranscription": {"text": "我可以控制游戏引擎并编写脚本。"},
                        "turnComplete": True,
                    }
                },
                ws_live=ws,
                proto="bidi",
                active_model="gemini-4-live",
                kidx=0,
                settings=eng.get_settings(),
                send_ws=_send,
                client_name="test",
                client_id="test",
            )
            await eng._handle_live_upstream_payload(
                {"event_type": "output.transcript.start", "transcript_id": "tr_u", "source": "user"},
                ws_live=ws,
                proto="interactions",
                active_model="gemini-live-duplex-1",
                kidx=0,
                settings=eng.get_settings(),
                send_ws=_send,
                client_name="test",
                client_id="test",
            )
            await eng._handle_live_upstream_payload(
                {"event_type": "output.transcript.delta", "transcript_id": "tr_u", "text": "你能做什么"},
                ws_live=ws,
                proto="interactions",
                active_model="gemini-live-duplex-1",
                kidx=0,
                settings=eng.get_settings(),
                send_ws=_send,
                client_name="test",
                client_id="test",
            )
            await eng._handle_live_upstream_payload(
                {"event_type": "output.transcript.start", "transcript_id": "tr_m", "source": "model"},
                ws_live=ws,
                proto="interactions",
                active_model="gemini-live-duplex-1",
                kidx=0,
                settings=eng.get_settings(),
                send_ws=_send,
                client_name="test",
                client_id="test",
            )
            await eng._handle_live_upstream_payload(
                {"event_type": "output.transcript.delta", "transcript_id": "tr_m", "text": "你好，我是 GameCraft。"},
                ws_live=ws,
                proto="interactions",
                active_model="gemini-live-duplex-1",
                kidx=0,
                settings=eng.get_settings(),
                send_ws=_send,
                client_name="test",
                client_id="test",
            )
            await eng._handle_live_upstream_payload(
                {"event_type": "output.audio.append", "data": "AAAA"},
                ws_live=ws,
                proto="interactions",
                active_model="gemini-live-duplex-1",
                kidx=0,
                settings=eng.get_settings(),
                send_ws=_send,
                client_name="test",
                client_id="test",
            )
            await eng._handle_live_upstream_payload(
                {"event_type": "output.transcript.end", "transcript_id": "tr_m"},
                ws_live=ws,
                proto="interactions",
                active_model="gemini-live-duplex-1",
                kidx=0,
                settings=eng.get_settings(),
                send_ws=_send,
                client_name="test",
                client_id="test",
            )
            await eng._handle_live_upstream_payload(
                {"event_type": "function_call", "call_id": "c1", "name": "studio_status", "arguments": {}},
                ws_live=ws,
                proto="interactions",
                active_model="gemini-live-duplex-1",
                kidx=0,
                settings=eng.get_settings(),
                send_ws=_send,
                client_name="test",
                client_id="test",
            )

        asyncio.run(_run())
        types = [m["type"] for m in emitted]
        self.assertEqual(
            types,
            ["transcript", "ai_transcript", "ai_transcript_done", "transcript", "ai_transcript", "pcm24_audio", "ai_transcript_done", "tool_executed"],
        )
        self.assertEqual(ws.sent[0]["event_type"], "function_result")
        self.assertEqual(ws.sent[0]["call_id"], "c1")


if __name__ == "__main__":
    unittest.main()
