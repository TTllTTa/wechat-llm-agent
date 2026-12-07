# 不抢焦点、不动鼠标地操作 Windows 应用

[English](automation-without-focus.md) | **简体中文**

> 这份笔记记录的是本项目在 Windows 上把消息「送进」微信窗口时踩出来的做法。
> 结论对任何 Win32 / Qt / 自绘界面的桌面应用都适用，不限于微信。
>
> 所有数据来自 2026-12 在 Windows 11 + 微信 4.2.0.53 上的实测。

## 0. 问题：常规自动化太"吵"

绝大多数桌面自动化最后都落到这两个 API 上：

| 做法 | 代价 |
|---|---|
| `pyautogui.click()` / `SendInput` | 真实移动光标、真实按键，前台窗口必须是目标应用 |
| `SetForegroundWindow` + `SendKeys` | 抢焦点；全屏游戏会被切出后台，按键可能落进别的窗口 |

对一个需要**长期挂在后台、和用户抢同一台电脑**的机器人来说，这两个代价都不能接受：
用户在打游戏，机器人每回一条消息就把他的光标拽走、把游戏切到后台，这是不可用的。

所以目标是：**不调用 `SetForegroundWindow`、不调用 `SendInput`、不移动光标**，
仍然把文字写进目标应用的输入框并"按下发送"。

## 1. 三条可用的机制

### 1.1 机制一：UIA `ValuePattern.SetValue` —— 无焦点写入

UI Automation 的 `ValuePattern` 允许直接设置控件文本，**不要求窗口在前台，也不要求它有焦点**。

```python
import uiautomation as auto

win = auto.ControlFromHandle(hwnd)                 # 顶层窗口句柄
edit = win.EditControl(AutomationId="chat_input_field")
edit.GetValuePattern().SetValue("要发送的文字")
print(edit.GetValuePattern().Value)                 # 读回校验，别只看返回值
```

实测结果：

- 目标窗口被其他窗口完全遮挡 → 可写；
- 目标窗口被**最小化**（坐标被系统挪到 `-32000`）→ 仍可写；
- 写完之后读回的值与写入一致 → 说明控件真的接受了内容，而不是接口空转。

**要点**

1. 写完必须**读回**。`SetValue` 不返回值，静默失败是常态。
2. 控件不一定实现 `ValuePattern`：先探测 `GetValuePattern()`，拿不到就退 `GetLegacyIAccessiblePattern()`（`SetValue`）或 `TextPattern`（只读，不能写）。
3. 有些应用的输入框会做异步校验/格式化，写进去的内容可能被改写——回来还是要靠"读回 + 独立数据源确认"两道校验。

### 1.2 机制二：`PostMessage` 回车 —— 无焦点"按下发送"

把内容写进输入框之后，还差"按发送"。普通做法是 `SendKeys("{Enter}")`，那是全局注入。
改成向目标窗口**投递**键盘消息：

```python
import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]

VK_RETURN, WM_KEYDOWN, WM_KEYUP = 0x0D, 0x0100, 0x0101

def post_enter(hwnd: int) -> bool:
    down = user32.PostMessageW(hwnd, WM_KEYDOWN, VK_RETURN, 0x001C0001)
    up   = user32.PostMessageW(hwnd, WM_KEYUP,   VK_RETURN, 0xC01C0001)
    return bool(down and up)
```

`lparam` 里那串数字是扫描码与状态位：低 16 位是扫描码（Enter 为 `0x1C`），
`0x00010001` 是按键重复次数 1，`0xC0000000` 是抬起标志。多数应用不校验它们，
但给对更稳。

实测：消息真的发出去了——`PostMessage` 之后输入框被清空，且对方能在数据库里读回这条内容。

**为什么能成**：Qt / Win32 应用在自己的消息循环里把 `WM_KEYDOWN` 翻译成内部键事件，
再派发给"内部焦点控件"。窗口不在前台，内部焦点依然存在（上一步 `SetValue` 已经把内容写进那个控件），
所以回车能落到输入框上。

**会失败的场景**（必须留兜底）：

- 应用检查 `GetForegroundWindow()` / `GetFocus()` 后才处理按键；
- 游戏类程序用 Raw Input / DirectInput，根本不看窗口消息；
- Chromium 系（Electron）对"投递来"的输入普遍不响应；
- 应用在别的线程处理键盘，`PostMessage` 排队顺序无法保证。

判据很简单：**投递后读输入框是否被清空**。没清空就是没发出去，不要猜。

### 1.3 机制三：`PostMessage` 鼠标点击 —— 无光标点击

有些界面元素 UIA 拿不到（Qt 自绘控件、画布、列表项在某些页面才物化）。这时可以投递鼠标消息：

```python
WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x0201, 0x0202, 0x0001

def post_click(win, screen_x: int, screen_y: int) -> bool:
    rect = win.BoundingRectangle                 # 屏幕坐标
    x = int(screen_x - rect.left)                # 转客户区坐标
    y = int(screen_y - rect.top)
    if x < 0 or y < 0:
        return False
    lparam = (y << 16) | (x & 0xFFFF)            # 低 16 位 x，高 16 位 y
    hwnd = int(win.NativeWindowHandle)
    ok1 = user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
    ok2 = user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam)
    return bool(ok1 and ok2)
```

实测：给微信主窗口投递一次点击（客户区坐标），界面从"聊天页"切到"通讯录页"；
再投递一次，切成"会话列表页"。**光标全程没有移动**，前台一直是别的窗口。

**关键细节**

1. 坐标必须是**客户区**坐标，不是屏幕坐标；`lparam` 的低 16 位是 x、高 16 位是 y。
2. 按下时要带 `MK_LBUTTON`，否则部分控件不认。
3. 自绘控件常常只需要按下/抬起这一对消息，不需要 hover、drag 或 `WM_MOUSEMOVE`。
4. 点击目标要"可证明"：点完读一个能反映状态的值（当前页面、当前标题、列表内容），
   不要点了就算完成。

## 2. 组合起来：一个"读状态 → 投递操作 → 再读状态"的循环

单条机制都不可靠，可靠的是这个循环：

```
while 目标状态未达成:
    读取当前状态（UIA 某控件的 Name / 某列表是否存在）
    计算这一步该点哪里（UIA 矩形，或已知布局的固定位置）
    投递一次点击 / 一次按键
    等待，再次读取状态，确认这一步生效
    最多重试 N 次，超过就放弃并交给兜底路径
```

本项目里"当前会话是谁"就是从输入框的 `Name` 读出来的（微信把会话标题放在输入框的
Name 上），发送前后的状态都靠它判定。

## 3. 必须先做的一件事：声明 DPI 感知

多显示器、且两块屏缩放不同（例如笔记本 200% + 外接 100%）时，**未声明 DPI 感知的进程
拿到的是被虚拟化的坐标**：

- UIA 报告的矩形和 `pyautogui` / `SetCursorPos` 使用的坐标系不一致；
- 症状不是报错，而是"点歪了"——点到了输入框而不是搜索框，于是把搜索词粘进了聊天框；
- 同一个应用在单屏 100% 下完全正常，接上第二块屏才开始出错。

修复只要一行，但**必须在任何窗口/坐标操作之前执行**：

```python
import ctypes
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_DPI_AWARE
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()        # 老系统兜底
```

声明之后，UIA 矩形与点击坐标都按物理像素工作，双屏混合缩放也不再错位。

## 4. 实测数据

单次"切换到指定会话 → 写入 → 回车 → 回读数据源确认"：

| 步骤 | 耗时 |
|---|---|
| 投递点击「微信」tab，回到会话列表 | ≈ 1.2 s（含等待渲染） |
| 投递点击目标会话项 | ≈ 1.2 s |
| `SetValue` + 回车 + 等输入框清空 | ≈ 0.3 s |
| 回读数据库确认 | 0.3 ~ 3 s（取决于对方客户端落库速度） |
| **合计** | **4 ~ 5 s** |

对比 GUI 通道（真实点击 + 剪贴板粘贴）：单条 1~3 s，但会移动光标、抢一次前台。

## 5. 排查清单

拿到一个新应用时，按这个顺序试，每一步都能独立验证：

1. **能不能读到控件？** 打印 UIA 树，找目标输入框（`EditControl`，看 `AutomationId` / `Name`）。
2. **能不能后台写？** `ValuePattern.SetValue` 后读回，值一致即成功。
3. **能不能后台发？** 投递回车，观察输入框是否清空。
4. **不能点的地方怎么办？** 找导航按钮的 UIA 矩形，投递点击；点完验证页面状态变化。
5. **内容要不要二次确认？** 一定要。用应用自己的数据源（数据库、日志、文件），不要用 UI 反馈。
6. **失败怎么兜底？** 退回真实输入（`SendInput`）或排队等环境恢复；两条路都要有超时。

## 6. 边界与免责

- 这套做法只是**把用户自己的操作换成程序投递**，没有绕过任何加密或鉴权；但它仍然属于
  "非官方自动化"，可能违反目标应用的用户协议（微信是明确禁止的）。
- 投递式输入不是通用银弹：对 Raw Input、Chromium 系、需要真实焦点校验的应用无效。
  遇到这类目标，唯一稳的做法还是真实输入 + 前台，然后接受"会打扰用户"这个代价。
- 本文只讨论技术可行性，不构成对任何具体用途的许可。不要用于骚扰、批量营销或规避平台规则。
