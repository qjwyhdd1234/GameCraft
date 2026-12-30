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
        self.assertIn("user-select: text;", css)


if __name__ == "__main__":
    unittest.main()
