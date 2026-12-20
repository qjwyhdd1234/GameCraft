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
        for phrase in ("打开建模画面", "帮我专门打开那个建模画面", "打开建模", "进入建模编辑器"):
            self.assertEqual(match_navigation(phrase), ("ui.toggle_panel", {"panel": "creator_workbench", "open": True, "tab": "workbench"}))
        for phrase in ("切换到画板", "切到画板", "打开画板", "回到设计画板", "打开那个画板画面"):
            self.assertEqual(match_navigation(phrase), ("ui.navigate", {"tab": "design"}))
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

    def test_vfx_editor_routes_to_vfx_tab(self):
        for phrase in ("打开特效编辑器", "切换到粒子特效", "打开特效画面"):
            self.assertEqual(
                match_navigation(phrase),
                ("ui.toggle_panel", {"panel": "creator_workbench", "open": True, "tab": "vfx"}),
                phrase,
            )

    def test_workbench_stage_voice_actions(self):
        cases = [
            ("切到顶视图", ("ui.workbench_action", {"action": "camera", "preset": "top"})),
            ("打开线框", ("ui.workbench_action", {"action": "wireframe", "value": True})),
            ("关闭挂点", ("ui.workbench_action", {"action": "sockets", "value": False})),
            ("开启实机对比", ("ui.workbench_action", {"action": "split_live", "value": True})),
            ("隐藏手动面板", ("ui.workbench_action", {"action": "manual_panels", "value": False})),
            ("打开手动指令", ("ui.workbench_action", {"action": "manual_cmd", "value": True})),
            ("暂停特效", ("ui.workbench_action", {"action": "vfx_play", "value": False})),
            ("慢放", ("ui.workbench_action", {"action": "vfx_speed", "value": 0.5})),
            ("切到黄昏背景", ("ui.workbench_action", {"action": "vfx_backdrop", "value": "dusk"})),
            ("孤立看特效", ("ui.workbench_action", {"action": "vfx_on_prop", "value": False})),
            ("试跳一下", ("ui.workbench_action", {"action": "entity_jump"})),
            ("把移速调到24", None), ("把跳跃高度改成12.5", None),
            ("模型变大一点", None), ("应用到实机", None),
        ]
        for phrase, expected in cases:
            with self.subTest(phrase=phrase):
                self.assertEqual(match_navigation(phrase), expected)
