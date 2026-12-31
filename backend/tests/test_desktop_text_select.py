"""Regression test: desktop pywebview window must enable native text selection."""

from __future__ import annotations

import ast
import inspect
import re
import unittest
from pathlib import Path


DESKTOP_PY = Path(__file__).resolve().parents[1] / "gas" / "desktop.py"
_CSS_IMPORT_RE = re.compile(r'@import\s+["\']([^"\']+)["\']\s*;')


def _read_styles_with_imports(entry: Path) -> str:
    root_text = entry.read_text(encoding="utf-8")
    parts = [root_text]
    for rel in _CSS_IMPORT_RE.findall(root_text):
        target = (entry.parent / rel).resolve()
        if target.is_file():
            parts.append(target.read_text(encoding="utf-8"))
    return "\n".join(parts)


class DesktopTextSelectTests(unittest.TestCase):
    def test_create_window_enables_text_select(self) -> None:
        tree = ast.parse(DESKTOP_PY.read_text(encoding="utf-8"), filename=str(DESKTOP_PY))
        calls = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "create_window":
                    calls.append(node)
        self.assertGreaterEqual(len(calls), 1, "expected webview.create_window call in desktop.py")
        for call in calls:
            kw = {item.arg: item.value for item in call.keywords if item.arg is not None}
            self.assertIn("text_select", kw, "webview.create_window must explicitly set text_select=True")
            self.assertIsInstance(kw["text_select"], ast.Constant)
            self.assertIs(kw["text_select"].value, True)

    def test_pywebview_signature_accepts_text_select_when_installed(self) -> None:
        try:
            import webview  # type: ignore
        except ImportError:
            self.skipTest("pywebview not installed in this interpreter")
        params = inspect.signature(webview.create_window).parameters
        self.assertIn("text_select", params)

    def test_chat_feed_styles_enable_text_selection(self) -> None:
        styles_css = DESKTOP_PY.parents[2] / "frontend" / "src" / "styles.css"
        css = _read_styles_with_imports(styles_css)
        self.assertIn(".chat-feed .md-body", css)
        self.assertIn(".chat-feed .gc-receipt-card", css)
        self.assertIn(".composer-input", css)
        self.assertIn("user-select: text;", css)

    def test_desktop_enables_webview2_context_menu_clipboard_and_drop_bridge(self) -> None:
        src = DESKTOP_PY.read_text(encoding="utf-8")
        self.assertIn("AreDefaultContextMenusEnabled = True", src)
        self.assertIn("ContextMenuRequested +=", src)
        self.assertIn("ClipboardRead", src)
        self.assertIn("AllowExternalDrop = True", src)
        self.assertIn("GameCraftFilesDropped", src)
        self.assertIn("def read_clipboard_files(", src)
        self.assertIn("def read_clipboard_text(", src)

    def test_webview_context_menu_filter_keeps_editing_and_strips_browser_chrome(self) -> None:
        from types import SimpleNamespace
        from gas import desktop

        class _FakeMenuList(list):
            @property
            def Count(self) -> int:
                return len(self)

            def RemoveAt(self, idx: int) -> None:
                del self[idx]

        def _item(name: str, kind: str = "Command"):
            return SimpleNamespace(Name=name, Kind=kind)

        editable_items = _FakeMenuList([
            _item("", "Separator"),
            _item("undo"),
            _item("redo"),
            _item("", "Separator"),
            _item("cut"),
            _item("copy"),
            _item("paste"),
            _item("selectAll"),
            _item("", "Separator"),
            _item("print"),
            _item("saveAs"),
            _item("", "Separator"),
            _item("inspectElement"),
        ])
        self.assertTrue(
            desktop._filter_webview_context_menu_items(
                editable_items,
                is_editable=True,
                has_selection=True,
            )
        )
        names = [x.Name if x.Kind != "Separator" else "---" for x in editable_items]
        self.assertEqual(names, ["undo", "redo", "---", "cut", "copy", "paste", "selectAll"])

        selection_items = _FakeMenuList([
            _item("back"),
            _item("reload"),
            _item("", "Separator"),
            _item("copy"),
            _item("selectAll"),
            _item("webSearch"),
            _item("inspectElement"),
        ])
        self.assertTrue(
            desktop._filter_webview_context_menu_items(
                selection_items,
                is_editable=False,
                has_selection=True,
            )
        )
        self.assertEqual([x.Name for x in selection_items], ["copy", "selectAll"])

        blank_items = _FakeMenuList([_item("back"), _item("reload"), _item("inspectElement")])
        self.assertFalse(
            desktop._filter_webview_context_menu_items(
                blank_items,
                is_editable=False,
                has_selection=False,
            )
        )
        self.assertEqual(len(blank_items), 0)

    def test_extract_dropped_paths_deduplicates_and_supports_getter(self) -> None:
        from types import SimpleNamespace
        from gas import desktop

        class _GetterFile:
            def get_Path(self):
                return r"E:\wb\proj\src\main.lua"

        objs = [
            SimpleNamespace(Path=r"F:\docs\design.md"),
            _GetterFile(),
            SimpleNamespace(Path=r"F:\docs\design.md"),
            SimpleNamespace(Path=""),
            object(),
        ]
        self.assertEqual(
            desktop._extract_dropped_paths_from_additional_objects(objs),
            [r"F:\docs\design.md", r"E:\wb\proj\src\main.lua"],
        )


if __name__ == "__main__":
    unittest.main()
