from __future__ import annotations

import os
import unittest

from app.deferred import DeferredSender, PendingReply
from app.fullscreen import (
    QUNS_ACCEPTS_NOTIFICATIONS,
    QUNS_RUNNING_D3D_FULL_SCREEN,
    desktop_blocked,
    notification_state,
)


class DeferredSenderTests(unittest.TestCase):
    def make(self, sent_log, blocked_flag, deliver_status="sent", max_age=300.0):
        def deliver(item):
            sent_log.append(item.label)
            return deliver_status if isinstance(deliver_status, str) else deliver_status()

        return DeferredSender(
            deliver=deliver,
            blocked=lambda: blocked_flag[0],
            max_age_seconds=max_age,
            log=lambda level, message: None,
        )

    def test_holds_while_fullscreen_then_sends(self) -> None:
        sent: list[str] = []
        blocked = [True]
        sender = self.make(sent, blocked)
        sender.submit(PendingReply("wxid_a", "张三", ["在"]))
        self.assertEqual(sender.pending(), 1)

        sender.tick()
        self.assertEqual(sent, [])
        self.assertEqual(sender.pending(), 1)

        blocked[0] = False
        sender.tick()
        self.assertEqual(sent, ["张三"])
        self.assertEqual(sender.pending(), 0)

    def test_fifo_order(self) -> None:
        sent: list[str] = []
        blocked = [False]
        sender = self.make(sent, blocked)
        sender.submit(PendingReply("wxid_a", "A", ["1"]))
        sender.submit(PendingReply("wxid_b", "B", ["2"]))
        sender.tick()
        sender.tick()
        self.assertEqual(sent, ["A", "B"])

    def test_expired_reply_is_dropped(self) -> None:
        sent: list[str] = []
        blocked = [False]
        sender = self.make(sent, blocked, max_age=60)
        old = PendingReply("wxid_a", "旧消息", ["来不及了"])
        old.created_at -= 600
        sender.submit(old)
        sender.tick()
        self.assertEqual(sent, [])
        self.assertEqual(sender.pending(), 0)

    def test_deferred_status_keeps_item(self) -> None:
        sent: list[str] = []
        blocked = [False]
        sender = self.make(sent, blocked, deliver_status="deferred")
        sender.submit(PendingReply("wxid_a", "A", ["hi"]))
        sender.tick()
        self.assertEqual(sent, ["A"])
        self.assertEqual(sender.pending(), 1)

    def test_failed_delivery_does_not_requeue(self) -> None:
        sent: list[str] = []
        blocked = [False]
        sender = self.make(sent, blocked, deliver_status="failed")
        sender.submit(PendingReply("wxid_a", "A", ["hi"]))
        sender.tick()
        self.assertEqual(sender.pending(), 0)

    def test_deliver_exception_is_swallowed(self) -> None:
        blocked = [False]

        def boom(item):
            raise RuntimeError("微信窗口没了")

        sender = DeferredSender(
            deliver=boom,
            blocked=lambda: blocked[0],
            max_age_seconds=300,
            log=lambda level, message: None,
        )
        sender.submit(PendingReply("wxid_a", "A", ["hi"]))
        sender.tick()  # 不应抛出
        self.assertEqual(sender.pending(), 0)


class FullscreenTests(unittest.TestCase):
    def test_force_env_reports_blocked(self) -> None:
        os.environ["AGENT_FORCE_FULLSCREEN"] = "1"
        try:
            self.assertEqual(notification_state(), QUNS_RUNNING_D3D_FULL_SCREEN)
            self.assertTrue(desktop_blocked())
        finally:
            os.environ.pop("AGENT_FORCE_FULLSCREEN", None)

    def test_real_probe_does_not_crash(self) -> None:
        state = notification_state()
        self.assertIsInstance(state, (int, type(None)))
        self.assertIsInstance(desktop_blocked(), bool)

    def test_blocked_matches_state(self) -> None:
        # 本机可能正在跑全屏游戏，不能假定一定是「正常桌面」；
        # 只校验两者一致：被占用的状态集合里才返回 True。
        state = notification_state()
        blocked = desktop_blocked()
        if state is None:
            self.assertFalse(blocked)
        else:
            from app.fullscreen import BLOCKING_STATES

            self.assertEqual(blocked, state in BLOCKING_STATES)


if __name__ == "__main__":
    unittest.main()
