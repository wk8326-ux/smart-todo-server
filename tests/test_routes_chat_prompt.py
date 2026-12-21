"""Regression tests for chat prompt composition with ui_context + attachments."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

SERVER_DIR = Path(__file__).resolve().parent.parent / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from web.routes_chat import _compose_chat_prompt  # noqa: E402


class RoutesChatPromptTests(unittest.TestCase):
    def test_ui_context_preserved_with_attachment_context(self) -> None:
        out = _compose_chat_prompt(
            "帮我把附件里的航班更新进去",
            ui_context="当前页面：行程航班（去程）",
            att_ctx="[已暂存附件] test.xlsx",
        )
        self.assertIn("[用户当前同屏画面上下文]", out)
        self.assertIn("当前页面：行程航班（去程）", out)
        self.assertIn("帮我把附件里的航班更新进去", out)
        self.assertIn("[已暂存附件] test.xlsx", out)

    def test_ui_context_preserved_with_attachment_names_fallback(self) -> None:
        out = _compose_chat_prompt(
            "看看这张图",
            ui_context="当前页面：住宿排房",
            attachment_names=["room.png"],
        )
        self.assertIn("当前页面：住宿排房", out)
        self.assertIn("[附件: room.png]", out)


if __name__ == "__main__":
    unittest.main()
