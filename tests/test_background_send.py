from __future__ import annotations

import unittest

from app.background_send import _first_line


class SessionTitleTests(unittest.TestCase):
    def test_takes_first_line_of_session_item(self) -> None:
        name = "张三\n【后台通道实测】这条是在微信没有抢前台的情况下发出的"
        self.assertEqual(_first_line(name), "张三")

    def test_handles_single_line(self) -> None:
        self.assertEqual(_first_line("文件传输助手"), "文件传输助手")

    def test_strips_whitespace(self) -> None:
        self.assertEqual(_first_line("  群聊名字 \n最后一条消息"), "群聊名字")

    def test_empty(self) -> None:
        self.assertEqual(_first_line(""), "")
        self.assertEqual(_first_line(None), "")


if __name__ == "__main__":
    unittest.main()
