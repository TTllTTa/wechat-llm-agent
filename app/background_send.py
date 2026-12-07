"""不抢前台、不动鼠标的发送通道。

三道实测发现（微信 4.2.0.53，2026-12-06）：

1. 聊天输入框有 ``ValuePattern``，``SetValue`` 能在微信不在前台时写入文字；
2. 给主窗口 ``PostMessage`` 一个 ``VK_RETURN`` 的 WM_KEYDOWN/WM_KEYUP 就会真正发送；
3. 界面的导航栏按钮和会话列表项也能用 ``PostMessage`` 的左键消息点击——
   **不需要 SetCursorPos，光标一动都不动**。

所以整套发送可以做到：不抢前台、不动光标、不注入全局键鼠。流程：

    当前会话已是目标 → 写值 + 回车
    否则 → 点「微信」tab 回到会话列表 → 点目标会话项（必要时用搜索框）
          → 复核会话标题 → 写值 + 回车

离开这条通道的情况（都退回原 GUI 路径）：微信窗口最小化/找不到、会话项不在列表也
搜不到、写入未落进输入框、发送后输入框没清空。

注意：GUI 路径是用真实鼠标点击的，会动光标；本模块存在的意义就是尽量不走它。
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Callable

import uiautomation as auto

CHAT_INPUT_AID = "chat_input_field"
CHAT_TAB_NAME = "微信"
SEARCH_NAME = "搜索"
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001
VK_RETURN = 0x0D
_MAIN_WINDOW_TITLE = "微信"
_MAIN_WINDOW_CLASS_HINT = "QWindowIcon"

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
_user32.PostMessageW.restype = ctypes.c_bool


# ----------------------------------------------------------------------
# 窗口与控件
# ----------------------------------------------------------------------
def _enum_windows() -> list[tuple[int, str, str]]:
    rows: list[tuple[int, str, str]] = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd):
                return True
            length = _user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(length + 1)
            _user32.GetWindowTextW(hwnd, buf, length + 1)
            cls_buf = ctypes.create_unicode_buffer(256)
            _user32.GetClassNameW(hwnd, cls_buf, 256)
            rows.append((int(hwnd), buf.value, cls_buf.value))
        except Exception:
            pass
        return True

    _user32.EnumWindows(EnumProc(_cb), 0)
    return rows


def find_main_window() -> int | None:
    for hwnd, title, cls in _enum_windows():
        if title == _MAIN_WINDOW_TITLE and _MAIN_WINDOW_CLASS_HINT in cls:
            return hwnd
    return None


def _walk(root, depth_limit: int = 26):
    out = []

    def rec(ctrl, depth=0):
        if depth > depth_limit:
            return
        try:
            out.append(ctrl)
        except Exception:
            return
        try:
            for child in ctrl.GetChildren():
                rec(child, depth + 1)
        except Exception:
            pass

    rec(root)
    return out


def _chat_input(win):
    for ctrl in _walk(win):
        try:
            if ctrl.ControlTypeName == "EditControl" and \
                    getattr(ctrl, "AutomationId", "") == CHAT_INPUT_AID:
                return ctrl
        except Exception:
            continue
    return None


def _first_line(name: str) -> str:
    """会话项的名字形如 "标题\\n最后一条消息"，取第一行做标题。"""
    return (name or "").split("\n")[0].strip()


def current_chat_title() -> str | None:
    hwnd = find_main_window()
    if hwnd is None:
        return None
    box = _chat_input(auto.ControlFromHandle(hwnd))
    if box is None:
        return None
    try:
        return (box.Name or "").strip() or None
    except Exception:
        return None


# ----------------------------------------------------------------------
# 投递式点击（不移动光标）
# ----------------------------------------------------------------------
def _post_click(win, screen_x: int, screen_y: int) -> bool:
    rect = win.BoundingRectangle
    client_x = int(screen_x - rect.left)
    client_y = int(screen_y - rect.top)
    if client_x < 0 or client_y < 0:
        return False
    lparam = (client_y << 16) | (client_x & 0xFFFF)
    ok1 = _user32.PostMessageW(int(win.NativeWindowHandle), WM_LBUTTONDOWN, MK_LBUTTON, lparam)
    time.sleep(0.05)
    ok2 = _user32.PostMessageW(int(win.NativeWindowHandle), WM_LBUTTONUP, 0, lparam)
    return bool(ok1 and ok2)


def _click_center(win, ctrl) -> bool:
    try:
        rect = ctrl.BoundingRectangle
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return False
        return _post_click(
            win,
            rect.left + (rect.right - rect.left) // 2,
            rect.top + (rect.bottom - rect.top) // 2,
        )
    except Exception:
        return False


def _click_button(win, name: str) -> bool:
    for ctrl in _walk(win):
        try:
            if ctrl.ControlTypeName == "ButtonControl" and (ctrl.Name or "").strip() == name:
                return _click_center(win, ctrl)
        except Exception:
            continue
    return False


def _session_item(win, title: str):
    for ctrl in _walk(win):
        try:
            if ctrl.ControlTypeName == "ListItemControl" and _first_line(ctrl.Name) == title:
                return ctrl
        except Exception:
            continue
    return None


def _search_box(win):
    for ctrl in _walk(win):
        try:
            if ctrl.ControlTypeName == "EditControl":
                aid = getattr(ctrl, "AutomationId", "") or ""
                if aid == CHAT_INPUT_AID:
                    continue
                if (ctrl.Name or "").strip() == SEARCH_NAME or "search" in aid.lower():
                    return ctrl
        except Exception:
            continue
    return None


# ----------------------------------------------------------------------
# 打开会话
# ----------------------------------------------------------------------
def ensure_chat(title: str, attempts: int = 2) -> bool:
    """让微信停在该会话上；全程只用投递式点击，不动光标、不抢前台。"""
    hwnd = find_main_window()
    if hwnd is None:
        return False
    win = auto.ControlFromHandle(hwnd)
    if (current_chat_title() or "") == title:
        return True

    for attempt in range(attempts):
        # 回到会话列表（点「微信」tab 会退出当前会话）
        _click_button(win, CHAT_TAB_NAME)
        time.sleep(1.2)
        if current_chat_title() != title:
            item = _session_item(win, title)
            if item is not None:
                _click_center(win, item)
                time.sleep(1.2)
        if (current_chat_title() or "") == title:
            return True
        # 列表里没有：用搜索框
        box = _search_box(win)
        if box is not None:
            try:
                box.GetValuePattern().SetValue(title)
                time.sleep(1.5)
            except Exception:
                pass
            item = _session_item(win, title)
            if item is not None:
                _click_center(win, item)
                time.sleep(1.2)
            if (current_chat_title() or "") == title:
                return True
        time.sleep(0.5)
    return False


# ----------------------------------------------------------------------
# 发送
# ----------------------------------------------------------------------
def _post_enter(hwnd: int) -> bool:
    down = _user32.PostMessageW(hwnd, WM_KEYDOWN, VK_RETURN, 0x001C0001)
    up = _user32.PostMessageW(hwnd, WM_KEYUP, VK_RETURN, 0xC01C0001)
    return bool(down and up)


def send_one(hwnd: int, box, text: str, timeout: float = 3.0) -> bool:
    """写进输入框并回车；输入框被清空才算成功。"""
    try:
        box.GetValuePattern().SetValue(text)
    except Exception:
        return False
    time.sleep(0.15)
    try:
        got = (box.GetValuePattern().Value or "").strip()
    except Exception:
        return False
    if got != text.strip():
        return False
    if not _post_enter(hwnd):
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.15)
        try:
            if not (box.GetValuePattern().Value or "").strip():
                return True
        except Exception:
            return False
    return False


def try_send(
    target_title: str,
    segments: list[str],
    verify: Callable[[str, float], bool] | None = None,
) -> bool:
    """尝试用无鼠标通道发送；任何一步不满足就返回 False 交给调用方回退。"""
    if not segments or not target_title:
        return False
    hwnd = find_main_window()
    if hwnd is None:
        return False
    import win32gui  # 延迟导入，避免影响不发送的场景

    if win32gui.IsIconic(hwnd):
        return False
    win = auto.ControlFromHandle(hwnd)

    for segment in segments:
        if not ensure_chat(target_title):
            return False
        box = _chat_input(win)
        if box is None:
            return False
        if (box.Name or "").strip() != target_title:
            return False
        started = time.time()
        if not send_one(hwnd, box, segment):
            return False
        if verify is not None and not verify(segment, started):
            return False
        time.sleep(0.3)
    return True


# 兼容旧名字
try_send_when_open = try_send
