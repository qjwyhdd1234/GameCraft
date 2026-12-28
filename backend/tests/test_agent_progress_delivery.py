"""Product failures must survive CLI cleanup, and the user must see each action."""
import asyncio
import ctypes
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from gas.agent import models
from gas.agent.runtime import providers, commentary
from backend.tests.test_r5_r7_main_chain_runtime import _make_agent


class ScratchLifetime(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.name == "nt", "Windows sharing violation")
    async def test_real_locked_cwd_preserves_success_and_reaps_directory(self):
        from ctypes import wintypes
        dll = ctypes.WinDLL("kernel32", use_last_error=True)
        open_dir = dll.CreateFileW
        open_dir.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        open_dir.restype = wintypes.HANDLE
        dll.CloseHandle.argtypes = [wintypes.HANDLE]
        held = []

        async def fake(provider, prompt, cwd, **options):
            handle = open_dir(str(cwd), 0x80000000, 3, None, 3, 0x02000000, None)
            self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
            held.append((handle, cwd))
            with self.assertRaises(PermissionError):
                cwd.rmdir()
            return {"ok": True, "text": "complete"}

        try:
            with patch.object(models, "run_local_cli_turn", new=fake):
                response = await providers.Provider({}, "cli_agy", "gemini-4-neon-high", "high").ask("s", "p")
            self.assertEqual(response["text"], "complete")
            self.assertEqual(len(held), 1)
        finally:
            for handle, _ in held:
                dll.CloseHandle(handle)
        for _ in range(100):
            if not held[0][1].exists():
                break
            await asyncio.sleep(.02)
        self.assertFalse(held[0][1].exists())

    async def test_cleanup_does_not_mask_timeout_or_cancellation(self):
        real = tempfile.TemporaryDirectory.cleanup
        for error in (TimeoutError("upstream timeout"), asyncio.CancelledError()):
            failed = set()
            def busy_once(folder):
                if folder.name not in failed:
                    failed.add(folder.name)
                    exc = PermissionError("busy")
                    exc.winerror = 32
                    raise exc
                real(folder)
            runner = AsyncMock(side_effect=error)
            with (patch.object(models, "run_local_cli_turn", new=runner),
                  patch.object(tempfile.TemporaryDirectory, "cleanup", new=busy_once)):
                with self.assertRaises(type(error)):
                    await providers.Provider({}, "cli_agy", "gemini-4-neon-high", "high").ask("s","p")
            self.assertEqual(runner.await_count, 1)
            self.assertEqual(len(failed), 2)
            for _ in range(100):
                if not any(Path(name).exists() for name in failed):
                    break
                await asyncio.sleep(.02)
            self.assertFalse(any(Path(name).exists() for name in failed))


class StepDelivery(unittest.IsolatedAsyncioTestCase):
    def test_public_prefix_is_bounded_and_never_digs_into_arguments(self):
        self.assertEqual(commentary.read_prefix('{"progress":"找到入口了。下一步'), "找到入口了。")
        self.assertEqual(commentary.read_prefix('{"kind":"call","progress":"准备检查。",'), "准备检查。")
        for raw in ('{"args":{"progress":"not public。",', '{"kind":"finish","message":"private。",',
                    '{"progress":"<think>hidden。</think>",', '{"progress":"key undoToken=secret。",',
                    '{"progress":"Bearer aaaaaa。" ,', '{"progress":"unfinished', '{"progress":"\\ud800",'):
            self.assertEqual(commentary.read_prefix(raw), "", raw)

    async def test_cli_answer_can_be_read_while_it_is_being_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent, _, _, _, _, sid, _, _, _ = _make_agent(Path(tmp))
            events = []
            async def sink(event):
                events.append(event)
            async def cli(*args, emit, **kwargs):
                parts = ['{"kind":"finish","message":"先看场景。', '再看材质。"}']
                await emit({"type": "token", "delta": parts[0]})
                self.assertEqual([e["text"] for e in events if e["type"] == "assistant_draft"],
                                 ["先看场景。"])
                await emit({"type": "token", "delta": parts[1]})
                return {"ok": True, "text": "".join(parts)}
            with patch.object(models,"run_local_cli_turn",new=cli):
                result = await agent.run_turn(session_id=sid, user_text="建议一下",
                    provider_override="cli_agy", model_override="gemini-4-neon-high", allow_studio=False, emit=sink)
            self.assertEqual(result["assistantMessage"]["content"], "先看场景。再看材质。")
            self.assertFalse(result["assistantMessage"]["meta"].get("modelCommentary"))
            self.assertFalse(any(e["type"] == "tool_start" for e in events))

    def test_gemini_finish_outcome_before_message(self):
        for value in ("answer", "completed", "cannot_complete", "declined"):
            raw = '{"kind":"finish","outcome":"' + value + '","message":"先看场景。再看'
            self.assertEqual(commentary.read_answer_prefix(raw), "先看场景。")
        self.assertEqual(commentary.read_answer_prefix('{"kind":"finish","args":{"message":"不可显示。'), "")

    def test_answer_preview_never_reads_tool_messages_or_private_fields(self):
        for raw in ('{"kind":"call","message":"不要显示。"', '{"args":{"kind":"finish","message":"不要显示。"',
                    '{"kind":"finish","message":"<think>不要显示。', '{"kind":"finish","message":"Bearer abcd。',
                    '{"kind":"finish","message":"undoToken:private。', '{"kind":"finish","message":"还没说完'):
            self.assertEqual(commentary.read_answer_prefix(raw), "")

    async def test_broken_decision_cannot_dispatch_and_progress_is_never_a_final_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, _, _, _, _, sid, _, root, _ = _make_agent(Path(tmp))
            events = []
            async def sink(e):
                events.append(e)
            async def cli(*args, emit, **kw):
                raw = '{"progress":"我将检查。之后核对文件。","kind":"call","tool":"project.create","args":{"path":"bad.txt"'
                await emit({"type":"token","delta":raw[:raw.index("之后")]})
                await emit({"type":"token","delta":raw[raw.index("之后"):]})
                return {"ok":True, "text":raw}
            with patch.object(models, "run_local_cli_turn", new=cli):
                r = await a.run_turn(session_id=sid, user_text="check", provider_override="cli_agy",
                                     model_override="gemini-4-neon-high", allow_studio=False, emit=sink)
            self.assertFalse((root/"bad.txt").exists())
            self.assertFalse(r["assistantMessage"])
            self.assertFalse(any(e["type"] in ("tool_start","model_text_delta") for e in events))
            self.assertEqual([e["text"] for e in events if e["type"]=="assistant_commentary" and e["step"]==1],
                             ["我将检查。","我将检查。之后核对文件。"])

    async def test_public_steps_survive_partial_result_and_keep_parallel_pairing(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent, _, _, _, _, sid, _, root, _ = _make_agent(Path(tmp))
            events = []
            async def sink(event):
                events.append(event)
            replies = [
                {"kind":"observe", "progress":"我先核对现有文件和目录。",
                 "calls":[{"tool":"project.read", "args":{"path":"notes.txt"}},
                          {"tool":"project.list", "args":{}}]},
                {"kind":"call", "progress":"我会把结果放在独立文件里。", "tool":"project.create",
                 "args":{"path":"fresh.txt", "content":"private-edit-content"}},
            ]
            async def request(_provider, prompt, *_args, emit, **_opts):
                if not replies:
                    raise TimeoutError("test")
                action = replies.pop(0)
                text = json.dumps({"progress":action["progress"], **action}, ensure_ascii=False)
                prefix, rest = text.split('"kind"',1)
                await emit({"type":"token","delta":prefix[:14]})
                await emit({"type":"token","delta":prefix[14:]})
                self.assertEqual(events[-1]["type"], "assistant_commentary")
                self.assertEqual(events[-1]["text"], action["progress"])
                await emit({"type":"token","delta":'"kind"' + rest})
                return {"ok":True, "text":text}
            cli = AsyncMock(side_effect=request)
            with patch.object(models, "run_local_cli_turn", new=cli):
                result = await agent.run_turn(session_id=sid, user_text="Write a new file",
                    provider_override="cli_agy", model_override="gemini-4-neon-high", allow_studio=False, emit=sink)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(cli.await_count, 3)
            self.assertEqual((root/"fresh.txt").read_text(), "private-edit-content")
            starts = [x for x in events if x["type"]=="tool_start"]
            ends = [x for x in events if x["type"]=="tool_end"]
            self.assertEqual([x["id"] for x in starts], [x["id"] for x in ends])
            notes = [x for x in events if x["type"]=="assistant_commentary"]
            self.assertEqual([x["step"] for x in notes], [1,2])
            self.assertLess(events.index(notes[0]), events.index(starts[0]))
            self.assertLess(events.index(ends[1]), events.index(notes[1]))
            self.assertNotIn("private-edit-content", str(notes))
            recorded = result["systemMessage"]["meta"]["modelCommentary"]
            self.assertEqual([x["text"] for x in recorded], [x["text"] for x in notes])
            self.assertEqual([x["step"] for x in recorded], [1,2])
            self.assertEqual([x["afterTools"] for x in recorded], [0,2])
            self.assertFalse(result["assistantMessage"])
            self.assertTrue(result["undoable"])

    async def test_native_model_preface_is_distinct_from_final_reply(self):
        from backend.tests.test_r5_r7_main_chain_runtime import _ScriptedNativeAdapter
        with tempfile.TemporaryDirectory() as tmp:
            a, _, _, _, _, sid, _, _, _ = _make_agent(Path(tmp))
            events = []
            async def sink(ev):
                events.append(ev)
            adapter = _ScriptedNativeAdapter(turns=[
                [{"type":"text","text":"我来核对文件。"},
                 {"type":"tool_call","callId":"a","name":"project.read","args":{"path":"notes.txt"}}],
                [{"type":"text","text":"文件已经读完。"}],
            ])
            r = await a.run_turn(session_id=sid, user_text="Check file", allow_studio=False, emit=sink,
                                 tool_mode="native", provider_adapter=adapter)
            self.assertEqual(r["reply"],"文件已经读完。")
            self.assertEqual([e["text"] for e in events if e["type"]=="assistant_commentary"], ["我来核对文件。"])
            self.assertEqual(r["assistantMessage"]["meta"]["modelCommentary"][0]["text"], "我来核对文件。")
