"""全屏期间把回复排队，桌面恢复后再补发。

为什么需要它：发送依赖「真实键鼠 + 微信在前台」，独占全屏时抢不到前台，
发送只会失败，还可能把点击/按键送进游戏。与其丢消息，不如排队等桌面恢复。

设计要点：
- 只在真正要发送（actual_send）时入队；演练模式不排队。
- 队列按时间先进先出，超过 ``max_age_seconds`` 的回复直接丢弃（聊天有时效，
  五分钟前的回复补发出去反而奇怪）。
- ``tick()`` 由主循环每秒调用一次；只有当前没被全屏占用时才尝试发送。
- 发送沿用调用方给的 ``deliver`` 回调，本模块不关心怎么发。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class PendingReply:
    username: str
    label: str
    segments: list[str]
    sticker: object | None = None
    created_at: float = field(default_factory=time.time)


class DeferredSender:
    def __init__(
        self,
        deliver: Callable[[PendingReply], str],
        blocked: Callable[[], bool],
        max_age_seconds: float = 300.0,
        log: Callable[[str, str], None] | None = None,
    ) -> None:
        self._deliver = deliver
        self._blocked = blocked
        self._max_age = max(30.0, float(max_age_seconds))
        self._log = log
        self._items: list[PendingReply] = []
        self._lock = threading.Lock()

    # -- 队列 ---------------------------------------------------------
    def submit(self, reply: PendingReply) -> None:
        with self._lock:
            self._items.append(reply)
            count = len(self._items)
        self._say("warning", f"桌面前台是全屏应用，回复已排队（待补发 {count} 条）：{reply.label}")

    def pending(self) -> int:
        with self._lock:
            return len(self._items)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    # -- 补发 ---------------------------------------------------------
    def tick(self) -> None:
        """主循环每秒调一次：先丢掉过期回复，桌面空闲时补发最早的那一条。"""
        now = time.time()
        expired: list[PendingReply] = []
        with self._lock:
            kept = []
            for item in self._items:
                if now - item.created_at > self._max_age:
                    expired.append(item)
                else:
                    kept.append(item)
            self._items = kept
            head = kept[0] if kept else None

        for item in expired:
            self._say(
                "warning",
                f"排队超过 {int(self._max_age)} 秒，放弃补发：{item.label} -> "
                + " / ".join(item.segments)[:60],
            )

        if head is None:
            return
        if self._blocked():
            return

        with self._lock:
            if not self._items or self._items[0] is not head:
                return  # 已被别的线程取走
            self._items.pop(0)
        try:
            status = self._deliver(head)
        except Exception as exc:  # 补发失败不阻塞队列
            self._say("error", f"补发失败 {head.label}：{exc!r}")
            return
        if status == "sent":
            self._say("info", f"补发成功：{head.label} -> " + " / ".join(head.segments)[:60])
        elif status == "deferred":
            with self._lock:
                self._items.insert(0, head)  # 又遇到全屏，放回队头
        else:
            self._say("error", f"补发未成功（{status}）：{head.label}")

    def _say(self, level: str, message: str) -> None:
        if self._log is not None:
            self._log(level, message)
