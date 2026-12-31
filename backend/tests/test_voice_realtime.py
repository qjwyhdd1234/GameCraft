import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from backend.gas.engines.voice_realtime import VoiceRealtimeEngine
from backend.gas.engines.voice_adapter import VoiceAdapterEngine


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
    def test_voice_rollback_reports_conflicts_from_both_entry_points(self):
        adapter = VoiceAdapterEngine.__new__(VoiceAdapterEngine)
        adapter._active_project_and_session = lambda: ({"id": "project"}, "session")
        runner = SimpleNamespace(undo_last=AsyncMock(return_value={"ok": False, "status": "recovery_failed"}))
        adapter.bind_evolution(object(), runner)
        params = {"action": "rollback", "snapshot_id": "example"}
        for operation in (adapter._tool_evolve(params), adapter._tool_steer_or_stop(params, "test")):
            result = asyncio.run(operation)
            self.assertFalse(result["ok"])
        runner.undo_last.assert_not_awaited()
        # Direct evolution rollback stays disabled from voice; only status queries are permitted.
        adapter.control_plane = SimpleNamespace(watchdog=SimpleNamespace(get_status=lambda: {"baseVersion": "0.10.9-r2", "snapshotCount": 2}))
        status_res = asyncio.run(adapter._tool_evolve({"action": "status"}))
        self.assertTrue(status_res["ok"])
        self.assertIn("0.10.9-r2", status_res["spokenSummary"])

    def test_single_lamp_request_cannot_adjust_global_lighting(self):
        adapter = VoiceAdapterEngine.__new__(VoiceAdapterEngine)
        for legacy in ("_tool_explore_intent", "_tool_tune_live"):
            self.assertFalse(hasattr(adapter, legacy))
        adapter.studio_bridge = SimpleNamespace(list_studios=AsyncMock())
        adapter._active_project_and_session = lambda: ({"id": "project"}, "session")
        adapter._submit = AsyncMock(return_value={"ok": True, "mode": "awaiting_approval"})
        adapter._submit_lock = asyncio.Lock()
        adapter._stop_epoch = 0
        adapter._requests = {}
        adapter.touch_client = lambda **kw: {}
        adapter.record_handoff_turn = lambda **kw: None
        adapter._recent_calls, adapter._event_cursor = [], 0
        adapter._emit_ui = AsyncMock()
        adapter.status = lambda: {}
        request = "把吧台第二盏灯调暖一点"
        res = asyncio.run(adapter.call_tool("gamecraft_voice_tune_live", {"tweaks": request}))
        self.assertEqual(res["mode"], "awaiting_approval")
        adapter._submit.assert_awaited_once()
        self.assertEqual(adapter._submit.await_args.args[0], request)
        adapter.studio_bridge.list_studios.assert_not_awaited()

    def test_lighting_undo_requires_same_studio_and_unchanged_values(self):
        import tempfile
        from pathlib import Path
        from backend.gas.engines.scene_transaction import SceneTransactionManager

        adapter = VoiceAdapterEngine.__new__(VoiceAdapterEngine)
        self.assertFalse(hasattr(adapter, "_apply_lighting_live"))
        self.assertFalse(hasattr(adapter, "_revert_last_tune_baseline"))

        with tempfile.TemporaryDirectory() as td:
            mgr = SceneTransactionManager(Path(td))
            snap = {
                "name": "Lamp1", "path": "Workspace.Lamp1", "objectId": "lamp_1", "className": "Model",
                "light": {"className": "PointLight", "color": "#d8e6ff", "brightness": 1.0, "range": 16.0, "enabled": True},
            }
            changed = {**snap, "light": {**snap["light"], "brightness": 2.0}}
            drifted = {**snap, "light": {**snap["light"], "brightness": 3.0}}
            bridge = SimpleNamespace(
                list_studios=AsyncMock(return_value=[{"id": "original"}]),
                execute_luau=AsyncMock(side_effect=[
                    {"ok": True, "focused": snap, "objects": []},
                    {"ok": True},
                    {"ok": True, "focused": changed, "objects": []},
                ]),
            )
            tx = asyncio.run(mgr.apply_direct(bridge, studio_id="original", target_snapshot=snap, patch={"lightBrightness": 2.0}))
            self.assertTrue(tx["ok"])
            bridge.list_studios.return_value = [{"id": "other"}]
            self.assertFalse(asyncio.run(mgr.undo(bridge, tx["txId"]))["ok"])
            bridge.list_studios.return_value = [{"id": "original"}]
            bridge.execute_luau.side_effect = [
                {"ok": True, "focused": drifted, "objects": []},
                {"ok": True, "focused": changed, "objects": []},
                {"ok": True},
                {"ok": True, "focused": snap, "objects": []},
            ]
            conflict = asyncio.run(mgr.undo(bridge, tx["txId"]))
            self.assertFalse(conflict["ok"])
            self.assertEqual(conflict["status"], "conflict")
            self.assertTrue(asyncio.run(mgr.undo(bridge, tx["txId"]))["ok"])

    def test_lighting_requires_positive_ack_and_matching_readback(self):
        import tempfile
        from pathlib import Path
        from backend.gas.engines.scene_transaction import SceneTransactionManager

        adapter = VoiceAdapterEngine.__new__(VoiceAdapterEngine)
        self.assertFalse(hasattr(adapter, "_apply_lighting_live"))

        with tempfile.TemporaryDirectory() as td:
            mgr = SceneTransactionManager(Path(td))
            snap = {
                "name": "Lamp1", "path": "Workspace.Lamp1", "objectId": "lamp_1", "className": "Model",
                "light": {"className": "PointLight", "color": "#d8e6ff", "brightness": 1.0, "range": 16.0, "enabled": True},
            }
            matched = {**snap, "light": {**snap["light"], "brightness": 2.5}}
            for side_effect, expected in (
                ([{"ok": True, "focused": snap}, {"ok": False}], False),
                ([{"ok": True, "focused": snap}, "[Luau Error] rejected"], False),
                ([{"ok": True, "focused": snap}, {"ok": True}, {"ok": True, "focused": snap}], False),
                ([{"ok": True, "focused": snap}, {"ok": True}, {"ok": True, "focused": matched}], True),
            ):
                bridge = SimpleNamespace(
                    list_studios=AsyncMock(return_value=[{"id": "studio"}]),
                    execute_luau=AsyncMock(side_effect=side_effect),
                )
                res = asyncio.run(mgr.apply_direct(bridge, studio_id="studio", target_snapshot=snap, patch={"lightBrightness": 2.5}))
                self.assertEqual(res["ok"], expected)

    def test_ambiguous_target_and_empty_patch_do_not_write(self):
        import tempfile
        from pathlib import Path
        from backend.gas.engines.scene_transaction import SceneTransactionManager, resolve_scene_target

        adapter = VoiceAdapterEngine.__new__(VoiceAdapterEngine)
        self.assertFalse(hasattr(adapter, "_tool_tune_live"))
        for count, query in ((0, "吧台第二盏灯"), (1, "吧台第二盏灯"), (3, "灯")):
            objects = [{"path": f"Workspace.Bar.Lamp{number}", "name": "Lamp", "pos": [number, 4, 0]} for number in range(count)]
            res = resolve_scene_target(objects, query)
            self.assertFalse(res["ok"], (count, query))
        with tempfile.TemporaryDirectory() as td:
            mgr = SceneTransactionManager(Path(td))
            bridge = SimpleNamespace(list_studios=AsyncMock(return_value=[{"id": "studio"}]), execute_luau=AsyncMock())
            snap = {"name": "Lamp1", "path": "Workspace.Lamp1", "objectId": "lamp_1", "light": {"brightness": 1.0}}
            res_empty = asyncio.run(mgr.apply_direct(bridge, studio_id="studio", target_snapshot=snap, patch={}))
            self.assertFalse(res_empty["ok"])
            bridge.execute_luau.assert_not_awaited()

    def _make_engine(self, api_key: str = "test-key-1") -> VoiceRealtimeEngine:
        adapter = SimpleNamespace(
            call_tool=AsyncMock(return_value={"ok": True, "summary": "done"}),
            touch_client=lambda **kwargs: None,
            external_voice_active=lambda: False,
            viewport_stream=None,
        )
        cfg = {
            "engine": {"geminiApiKeys": [api_key] if api_key else [], "proxyUrl": ""},
            "voiceRealtime": {"engine": "fusion_auto", "liveModel": "gemini-live-duplex-1", "useDecisionGate": False},
        }
        return VoiceRealtimeEngine(
            config_store=_FakeConfigStore(cfg),
            voice_adapter=adapter,
            broadcast=AsyncMock(),
        )

    def test_capability_question_gate_and_reply(self) -> None:
        eng = self._make_engine(api_key="")
        verdict = asyncio.run(eng.evaluate_ambient_gate("你能做什么"))
        # Batch 4 (N16): capability utterances dispatch through unified Agent instead of local canned QA.
        self.assertEqual(verdict["decision"], "execute")
        self.assertEqual(verdict["route"], "dispatch")
        res = asyncio.run(eng.execute_routed_utterance("你能做什么", verdict))
        self.assertTrue(res["ok"])
        eng.voice_adapter.call_tool.assert_awaited()
        self.assertEqual(eng.voice_adapter.call_tool.await_args.args[0], "gamecraft_voice_dispatch")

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
        with patch("backend.gas.engines.voice_realtime._bundled_voice_models_dir", return_value=None), patch("backend.gas.engines.voice_realtime.create_async_http_client", return_value=_FakeClient()):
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
        with patch("backend.gas.engines.voice_realtime._bundled_voice_models_dir", return_value=None), patch("backend.gas.engines.voice_realtime.create_async_http_client", return_value=_FailClient()):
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
            from backend.gas.engines.voice_realtime import _LiveInput
            turn = _LiveInput()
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
                turn=turn,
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
                turn=turn,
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
                turn=turn,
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
                turn=turn,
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
                turn=turn,
            )
            eng.config_store.load().setdefault("voiceRealtime", {})["ttsEnabled"] = True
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
                turn=turn,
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
                turn=turn,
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
                turn=turn,
            )

        asyncio.run(_run())
        types = [m["type"] for m in emitted]
        self.assertEqual(
            types,
            ["transcript", "ai_transcript", "ai_transcript_done", "transcript", "ai_transcript", "pcm24_audio", "ai_transcript_done", "tool_executed"],
        )
        self.assertEqual(ws.sent[0]["event_type"], "function_result")
        self.assertEqual(ws.sent[0]["call_id"], "c1")


    def test_local_ui_control_and_capability_fast_paths_bypass_cloud_gate(self):
        eng = self._make_engine()
        async def _run():
            v1 = await eng.evaluate_ambient_gate("把界面调成浅色")
            v2 = await eng.evaluate_ambient_gate("打开设置")
            v3 = await eng.evaluate_ambient_gate("收起右侧栏")
            v4 = await eng.evaluate_ambient_gate("你能做什么")
            return v1, v2, v3, v4
        v1, v2, v3, v4 = asyncio.run(_run())
        # Batch 4 (N16): local semantic UI/QA shortcuts removed; all utterances dispatch to unified Agent.
        for v in (v1, v2, v3, v4):
            self.assertEqual((v["decision"], v["route"], v["source"]), ("execute", "dispatch", "heuristic"))

    def test_siri_wake_and_sleep_word_matchers(self):
        from backend.gas.engines.voice_realtime import WAKE_WORD_PRESETS, match_wake_word, match_sleep_word
        # Jarvi (CN + EN + homophones)
        self.assertEqual(match_wake_word("贾维"), ("贾维", ""))
        self.assertEqual(match_wake_word("嘿佳维，切到深色模式"), ("嘿贾维", "切到深色模式"))
        self.assertEqual(match_wake_word("Hey Jarvi, open settings"), ("Hey Jarvi", "open settings"))
        self.assertEqual(match_wake_word("Jarvy"), ("Jarvi", ""))
        # Steve (CN + EN + homophones)
        steve_ww = WAKE_WORD_PRESETS["steve"]
        self.assertEqual(match_wake_word("史蒂夫帮我看看场景", steve_ww), ("史蒂夫", "帮我看看场景"))
        self.assertEqual(match_wake_word("斯蒂夫", steve_ww), ("史蒂夫", ""))
        self.assertEqual(match_wake_word("Hey Steve, check the map", steve_ww), ("Hey Steve", "check the map"))
        # GameCraft
        gc_ww = WAKE_WORD_PRESETS["gamecraft"]
        self.assertEqual(match_wake_word("Hey GameCraft", gc_ww), ("Hey GameCraft", ""))
        self.assertEqual(match_wake_word("GameCraft，打开设置", gc_ww), ("GameCraft", "打开设置"))
        self.assertIsNone(match_wake_word("今天天气真不错啊"))
        for ph in ("退下吧", "拜拜", "休眠", "待机", "退出语音", "关闭语音", "Stop listening"):
            self.assertIsNotNone(match_sleep_word(ph), ph)
        for ph in ("好了", "停下", "停一下", "stop", "贾维，停下", "别说了", "打住", "cancel", "暂停", "不要停止"):
            self.assertIsNone(match_sleep_word(ph), ph)
        self.assertIsNone(match_sleep_word("把这个模型修好了再保存一下"))

if __name__ == "__main__":
    unittest.main()

class TestVoiceWorkspaceAndSystemCoverage(unittest.TestCase):
    async def _admin_only(self, adapter, group, params):
        response = await adapter.call_tool("gamecraft_voice_" + group, params)
        self.assertFalse(response["ok"], params["action"])
        return await getattr(adapter, "_tool_" + group)(params)

    def _make_adapter(self):
        from backend.gas.engines.voice_adapter import VoiceAdapterEngine
        st = {"activeProjectId": "p1", "projects": [{"id": "p1", "name": "SlimeRanch", "root": "E:/tmp/p1", "kind": "roblox"}, {"id": "p2", "name": "SpaceRPG", "root": "E:/tmp/p2", "kind": "roblox"}], "updater": {}, "network": {"clashGroup": "PROXY"}, "voiceAgent": {"enabled": True}}
        class _Cfg:
            def load(self): return st
            def update(self, patch):
                for k, v in patch.items():
                    if isinstance(v, dict) and isinstance(st.get(k), dict): st[k].update(v)
                    else: st[k] = v
                return st
            def get_project(self, pid=None): return next(x for x in st["projects"] if x["id"] == (pid or st["activeProjectId"]))
        class _DB:
            def __init__(self):
                self.sessions = [{"id": "s1", "project_id": "p1", "title": "地图搭建"}]
                self.cps = [{"id": "cp1", "project_id": "p1", "label": "大改前存档"}]
            def list_sessions(self, project_id=None, limit=20): return [s for s in self.sessions if not project_id or s["project_id"] == project_id]
            def create_session(self, project_id, title="新对话", provider="cli_agy"):
                s = {"id": f"s{len(self.sessions)+1}", "project_id": project_id, "title": title}; self.sessions.insert(0, s); return s
            def list_checkpoints(self, project_id=None, session_id=None, limit=15): return [c for c in self.cps if not project_id or c["project_id"] == project_id]
            def get_checkpoint(self, cid): return next((c for c in self.cps if c["id"] == cid), None)
        class _CP:
            async def create(self, **kw): return {"id": "cp_new", "label": kw.get("label")}
            async def restore(self, cid, root, restore_place=True): return {"ok": True, "restored": cid}
        class _Orch: checkpoints = _CP()
        class _Ctrl:
            def __init__(self): self.cmds = []
            def get_full_state(self, scan_fleet=False): return {"ui": {"activeView": "spatial", "connected": True}}
            async def dispatch_command(self, a, pl, wait_ack=True, source="voice"): self.cmds.append((a, pl)); return {"ok": True}
            class watchdog:
                @staticmethod
                def get_status(): return {"baseVersion": "0.10.1", "snapshotCount": 2}
        async def _bc(_ev): pass
        va = VoiceAdapterEngine(db=_DB(), config_store=_Cfg(), studio_bridge=object(), orchestrator=_Orch(), broadcast=_bc)
        va.control_plane, va.evolution_runner = _Ctrl(), object()
        return va, st

    def test_aliases_workspace_and_system(self):
        va, st = self._make_adapter()
        async def _run():
            self.assertTrue((await va.call_tool("gamecraft_voice_control_ui", {"action": "get_state"}))["ok"])
            self.assertTrue((await va.call_tool("mycraft_voice_control_ui", {"action": "get_state"}))["ok"])
            self.assertTrue((await va.call_tool("gamecraft_voice_evolve", {"action": "status"}))["ok"])
            self.assertTrue((await va.call_tool("mycraft_voice_evolve", {"action": "status"}))["ok"])
            self.assertTrue((await va.call_tool("gamecraft_voice_workspace", {"action": "switch_project", "query": "space"}))["ok"] and st["activeProjectId"] == "p2")
            # Privileged workspace/system mutations are refused from both call_tool and direct internal helpers.
            self.assertFalse((await self._admin_only(va, "workspace", {"action": "create_session", "title": "UI打磨"}))["ok"])
            await va.call_tool("gamecraft_voice_workspace", {"action": "switch_project", "project_id": "p1"})
            self.assertFalse((await self._admin_only(va, "workspace", {"action": "restore_checkpoint"}))["ok"])
            self.assertFalse((await self._admin_only(va, "workspace", {"action": "qa_scripts"}))["ok"])
            class _Upd:
                async def check(self, _c): return {"currentVersion": "0.10.1", "latestVersion": "0.10.2", "updateAvailable": True}
            with patch("backend.gas.engines.updater.get_update_manager", return_value=_Upd()):
                self.assertIn("0.10.2", (await va.call_tool("gamecraft_voice_system", {"action": "updater_check"}))["spokenSummary"])
            self.assertFalse((await self._admin_only(va, "system", {"action": "proxy_fastest"}))["ok"])
        asyncio.run(_run())

    def test_local_fast_path_matcher(self):
        from backend.gas.engines.voice_realtime import VoiceRealtimeEngine
        self.assertEqual(VoiceRealtimeEngine._match_local_workspace_or_system("帮我检查更新"), ("gamecraft_voice_system", {"action": "updater_check"}))
        # Privileged direct actions must NOT match local voice shortcuts.
        self.assertIsNone(VoiceRealtimeEngine._match_local_workspace_or_system("测速并切换到最快节点"))
        self.assertIsNone(VoiceRealtimeEngine._match_local_workspace_or_system("跑一下脚本质检"))
        self.assertIsNone(VoiceRealtimeEngine._match_local_workspace_or_system("回档到上一个检查点"))

    def test_evolve_4_branches_and_workers(self):
        va, _st = self._make_adapter()
        va.evolution_runner = SimpleNamespace(undo_last=AsyncMock(return_value={"ok": True, "snapshot_id": "snap_9"}))
        class _Ovl:
            def list_overlays(self): return [{"id": "o1", "title": "暗夜紫"}]
        class _BaseUp:
            def plan_upgrade(self, ref): return {"ok": True, "ref": ref, "conflicts": []}
            def upgrade_base(self, ref, auto=True): return {"ok": True, "ref": ref}
        class _WM:
            def __init__(self): self.items = [{"id": "w1", "role": "map", "status": "needs_you"}]
            def list_workers(self, pid=None): return self.items
            def spawn(self, project_id, role, prompt):
                w = {"id": "w2", "role": role, "status": "working"}; self.items.append(w); return w
            def reply(self, wid, ans): return {"id": wid, "status": "working", "answer": ans}
            def cancel(self, wid): return {"id": wid, "status": "cancelled"}
            def cancel_all(self): self.items.clear()
        wm = _WM()
        va.overlay_manager, va.base_upgrader = _Ovl(), _BaseUp()
        va.bind_runtime(worker_manager=wm)
        async def _run():
            self.assertTrue((await va.call_tool("gamecraft_voice_evolve", {"action": "status"}))["ok"])
            for act in ("rollback", "list_overlays", "base_plan", "base_upgrade"):
                self.assertFalse((await self._admin_only(va, "evolve", {"action": act, "target_ref": "origin/main"}))["ok"])
            va.evolution_runner.undo_last.assert_not_awaited()
            for act, extra in (
                ("spawn_worker", {"role": "ui", "prompt": "做背包"}),
                ("reply_worker", {"answer": "按方案A"}),
                ("cancel_all_workers", {}),
            ):
                self.assertFalse((await self._admin_only(va, "workspace", {"action": act, **extra}))["ok"])
            self.assertEqual(len(wm.items), 1)
        asyncio.run(_run())

    def test_rules_model_mcp_and_ops(self):
        va, st = self._make_adapter()
        class _RS:
            def __init__(self): self.rules = []
            def list_rules(self): return self.rules
            def create_rule(self, title, content, scope="all", enabled=True):
                r = {"id": "r1", "title": title, "content": content, "enabled": enabled}; self.rules.append(r); return r
            def update_rule(self, rid, patch):
                for r in self.rules:
                    if r["id"] == rid: r.update(patch); return r
                return None
            def delete_rule(self, rid):
                self.rules = [r for r in self.rules if r["id"] != rid]; return True
        class _GW:
            def status(self): return {"running": True, "tunnelUrl": "https://x.trycloudflare.com"}
            async def start(self, with_tunnel=True, tunnel_mode=None): return {"running": True, "tunnelUrl": "https://x.trycloudflare.com"}
            async def stop(self, keep_tunnel=False): return {"running": True, "tunnelUrl": ""}
        rs, gw = _RS(), _GW()
        va.bind_runtime(rules_store=rs, mcp_gateway=gw)
        async def _run():
            self.assertTrue((await va.call_tool("gamecraft_voice_system", {"action": "model_status"}))["ok"])
            self.assertFalse((await self._admin_only(va, "workspace", {"action": "create_rule", "title": "中文注释", "content": "全部中文"}))["ok"])
            self.assertFalse((await self._admin_only(va, "workspace", {"action": "toggle_rule", "query": "中文", "enabled": False}))["ok"])
            self.assertFalse((await self._admin_only(va, "workspace", {"action": "delete_rule", "rule_id": "r1"}))["ok"])
            self.assertEqual(rs.rules, [])
            self.assertFalse((await self._admin_only(va, "system", {"action": "model_switch", "provider": "claude", "model": "claude-sonnet-4"}))["ok"])
            self.assertNotIn("engine", st)
            self.assertFalse((await self._admin_only(va, "system", {"action": "mcp_start_tunnel"}))["ok"])
            self.assertFalse((await self._admin_only(va, "system", {"action": "mcp_stop_tunnel"}))["ok"])
            self.assertFalse((await self._admin_only(va, "system", {"action": "ops_cancel_all"}))["ok"])
        asyncio.run(_run())

    def test_viewport_fly_and_bookmarks(self):
        import pathlib, tempfile
        from backend.gas.engines.viewport_stream import ViewportStreamManager
        from backend.gas.engines.voice_realtime import VoiceRealtimeEngine
        class _Bridge:
            def __init__(self): self.scripts = []
            async def execute_luau(self, code):
                self.scripts.append(code)
                if "JSONEncode" in code:
                    return {"result": '{"pos":[10,20,30],"focus":[0,0,0],"fov":70}'}
                return {"result": "OK"}
        br = _Bridge()
        vs = ViewportStreamManager(br)
        with tempfile.TemporaryDirectory() as td:
            vs._bookmarks_file = pathlib.Path(td) / "bm.json"
            vs._bookmarks = {}
            async def _run():
                r_fly = await vs.control_camera(action="fly", forward=6.0, right=-3.0, up=2.0)
                self.assertTrue(r_fly["ok"] and any("LookVector" in s for s in br.scripts))
                r_pan = await vs.control_camera(action="pan", dx=2.0, dy=1.0)
                self.assertTrue(r_pan["ok"] and any("math.clamp(dist / 35" in s for s in br.scripts))
                sv = await vs.save_bookmark(slot=2, label="农场入口")
                self.assertTrue(sv["ok"] and sv["bookmark"]["slot"] == 2)
                gt = await vs.goto_bookmark(query="入口")
                self.assertTrue(gt["ok"] and gt["bookmark"]["label"] == "农场入口")
                va, _ = self._make_adapter()
                va.viewport_stream = vs
                dv = await va.call_tool("gamecraft_voice_direct_view", {"bookmark_action": "goto", "bookmark_slot": 2})
                self.assertTrue(dv["ok"] and "2 号机位" in dv["spokenSummary"])
                self.assertTrue(vs.delete_bookmark(2)["ok"])
            asyncio.run(_run())
        eng = VoiceRealtimeEngine.__new__(VoiceRealtimeEngine)
        self.assertEqual(eng._parse_director_voice_command("保存当前视角到2号机位叫主岛全景"), {"bookmark_action": "save", "bookmark_slot": 2, "bookmark_label": "主岛全景"})
        self.assertEqual(eng._parse_director_voice_command("切到2号机位"), {"bookmark_action": "goto", "bookmark_slot": 2})

    def test_viewport_adaptive_hd_and_presets(self):
        import time, numpy as np
        from backend.gas.engines.viewport_stream import ViewportStreamManager
        vs = ViewportStreamManager(object())
        st_s = vs.update_config(quality_preset="smooth", adaptive_hd=True)
        self.assertEqual((st_s["qualityPreset"], st_s["targetFps"], st_s["maxWidth"]), ("smooth", 45, 960))
        st_h = vs.update_config(quality_preset="hd")
        self.assertEqual((st_h["qualityPreset"], st_h["targetFps"], st_h["maxWidth"]), ("hd", 24, 1920))
        vs.update_config(quality_preset="balanced", adaptive_hd=True, crop_mode="full")
        img = np.zeros((1080, 1920, 3), dtype=np.uint8)
        vs._last_motion_ts = time.perf_counter()
        vs._ingest_bgr_frame(img, time.perf_counter())
        self.assertEqual(vs.status()["frameWidth"], 960)
        self.assertFalse(vs.status()["isHdRefined"])
        vs._last_motion_ts = time.perf_counter() - 0.6
        vs._ingest_bgr_frame(img, time.perf_counter())
        self.assertEqual(vs.status()["frameWidth"], 1600)
        self.assertTrue(vs.status()["isHdRefined"])

