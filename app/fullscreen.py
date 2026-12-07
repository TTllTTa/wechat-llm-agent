"""桌面可用性检测：判断当前是否被全屏应用（游戏/演示/锁屏）占住。

背景：小助手是靠「真实鼠标点击 + 真实键盘输入」把消息送进微信窗口的，
发送前必须把微信抢到前台。一旦前台是独占全屏的游戏，DWM 不给切窗口、
合成输入会落进游戏里，发送必然失败，还可能误操作游戏。

``SHQueryUserNotificationState`` 是 Windows 官方用来判断「当前能不能弹通知」
的接口，独占全屏（D3D）、演示模式、全屏 UWP 都会被它识别出来，正是我们要的
信号。
"""

from __future__ import annotations

import ctypes
import os

QUNS_NOT_PRESENT = 1          # 锁屏、屏保、切换用户
QUNS_BUSY = 2                 # 全屏应用（非 D3D）/演示中
QUNS_RUNNING_D3D_FULL_SCREEN = 3   # 独占全屏游戏
QUNS_PRESENTATION_MODE = 4    # 演示模式
QUNS_ACCEPTS_NOTIFICATIONS = 5     # 正常桌面
QUNS_QUIET_TIME = 6
QUNS_APP = 7                  # 全屏 UWP 应用

BLOCKING_STATES = frozenset(
    {
        QUNS_NOT_PRESENT,
        QUNS_BUSY,
        QUNS_RUNNING_D3D_FULL_SCREEN,
        QUNS_PRESENTATION_MODE,
        QUNS_APP,
    }
)

_FORCE_ENV = "AGENT_FORCE_FULLSCREEN"


def notification_state() -> int | None:
    """返回 SHQueryUserNotificationState 的状态值；调用失败返回 None。"""
    if os.environ.get(_FORCE_ENV) == "1":
        return QUNS_RUNNING_D3D_FULL_SCREEN
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        state = ctypes.c_int(-1)
        hr = shell32.SHQueryUserNotificationState(ctypes.byref(state))
        if hr != 0:
            return None
        return int(state.value)
    except Exception:
        return None


def desktop_blocked() -> bool:
    """前台被全屏应用/锁屏占住时为 True，此时不应尝试操作微信窗口。

    读不到状态时返回 False（宁可照旧尝试，也不要因为探测失败而永久不发）。
    """
    state = notification_state()
    if state is None:
        return False
    return state in BLOCKING_STATES
