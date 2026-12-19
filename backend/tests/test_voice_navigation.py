"""Navigation and voice acknowledgements without a physical microphone."""
import unittest

from backend.gas.engines.control_plane import ControlPlaneHub
from backend.gas.engines.voice_adapter import VoiceAdapterEngine
from backend.gas.engines.voice_navigation import match_navigation
from backend.gas.engines.voice_realtime import match_wake_word


class NavigationTests(unittest.TestCase):
    def test_wake_confusions_require_command_and_selected_name(self):
        self.assertEqual(match_wake_word("假为打开设置。"), ("贾维", "打开设置。"))
        self.assertEqual(match_wake_word("黑甲为打开地图编辑器。"), ("贾维", "打开地图编辑器。"))
        self.assertIsNone(match_wake_word("假为打开设置", ["史蒂夫"]))
        for other in ("假为", "黑甲为主色", "天气很好", "今天是假为了什么"):
            self.assertIsNone(match_wake_word(other))

    def test_workbench_tabs(self):
        for target, tab in zip(("地图编辑器", "可玩样板", "建模工作台", "多引擎", "Ｍ４ 创意卡"),
                               ("map", "playable", "workbench", "multi", "m4")):
            with self.subTest(target=target):
                self.assertEqual(match_navigation("帮我打开" + target + "。"),
                                 ("ui.toggle_panel", {"panel": "creator_workbench", "open": True, "tab": tab}))

    def test_settings_tabs(self):
        for target, tab in zip(("模型", "语音", "知识库", "视口", "工具链", "自动化", "工作区", "系统", "快捷键"),
                               ("models", "voice", "knowledge", "viewport", "toolchain", "workflow", "workspaces", "system", "shortcuts")):
            with self.subTest(target=target):
                self.assertEqual(match_navigation("切换到" + target + "设置"), ("ui.open_settings_tab", {"tab": tab}))

    def test_other_views(self):
        self.assertEqual(match_navigation("展开灵动岛"), ("ui.toggle_panel", {"panel": "voice_panel", "open": True}))
        self.assertEqual(match_navigation("收起语音面板"), ("ui.toggle_panel", {"panel": "voice_panel", "open": False}))
        self.assertEqual(match_navigation("看看实时画面"), ("ui.navigate", {"tab": "spatial"}))
        self.assertEqual(match_navigation("打开文件列表"), ("ui.toggle_panel", {"panel": "drawer", "open": True, "tab": "files"}))
        for other in ("别打开设置", "他刚才打开地图编辑器", "打开语音", "打开地图并删除", "切换到未知界面"):
            self.assertIsNone(match_navigation(other))


class AcknowledgementTests(unittest.IsolatedAsyncioTestCase):
    async def test_navigation_needs_successful_ack(self):
        hub = ControlPlaneHub(None, None)
        adapter = VoiceAdapterEngine.__new__(VoiceAdapterEngine)
        adapter.control_plane = hub
        action = {"action": "ui.toggle_panel", "payload": {"panel": "settings", "open": True}}
        self.assertFalse((await adapter._tool_control_ui(action))["ok"])

        class Client:
            async def send_json(self, msg):
                hub.handle_client_message({"type": "cmd_ack", "commandId": msg["commandId"], "result": self.reply})

        client = Client()
        hub._clients.add(client)
        for ack, ok in ((None, False), ({}, False), ({"ok": False, "error": "unknown"}, False), ({"ok": True}, True)):
            client.reply = ack
            result = await adapter._tool_control_ui(action)
            self.assertIs(result["ok"], ok)
            self.assertEqual("已为你完成" in result["spokenSummary"], ok)

    async def test_missing_ack_times_out_and_cleans_up(self):
        class Silent:
            async def send_json(self, msg):
                pass
        hub = ControlPlaneHub(None, None)
        hub._clients.add(Silent())
        result = await hub.dispatch_command("ui.toggle_panel", timeout=0.01)
        self.assertFalse(result["ok"])
        self.assertTrue(result["ackTimeout"])
        self.assertFalse(hub._pending_acks)
