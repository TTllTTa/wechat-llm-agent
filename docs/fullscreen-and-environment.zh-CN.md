# 全屏、多屏与"静默失效"的三个坑

[English](fullscreen-and-environment.md) | **简体中文**

> 记录本项目在 Windows 上遇到的三类环境问题：它们都不报错、都表现为"机器人不回话"，
> 很难从现象反推原因。

## 坑一：前台是全屏应用时，发送必然失败

### 现象

用户在打游戏（独占全屏），机器人收到了消息、也生成了回复，但就是发不出去；
更糟的是，偶尔会把用户从游戏里"踢"出来。

### 原因

发送要靠真实输入，就必须先抢前台：

- `SetForegroundWindow` 在独占全屏（D3D proper）下基本无效——DWM 合成被游戏接管，
  其他窗口无法显示在前台；
- `SendInput` 的按键会送到"当前前台窗口"，也就是游戏；
- 截图兜底（`ImageGrab`）抓到的是游戏画面或黑屏，OCR 找不到任何控件。

### 判断方法

Windows 提供了官方信号，用来回答"现在能不能给用户弹通知"，它同样能识别全屏占用：

```python
import ctypes

QUNS_BUSY = 2                    # 全屏应用 / 演示中
QUNS_RUNNING_D3D_FULL_SCREEN = 3 # 独占全屏游戏
QUNS_PRESENTATION_MODE = 4       # 演示模式
QUNS_ACCEPTS_NOTIFICATIONS = 5   # 正常桌面

def notification_state() -> int | None:
    try:
        state = ctypes.c_int(-1)
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
        return int(state.value) if hr == 0 else None
    except Exception:
        return None
```

返回 2 / 3 / 4 时就别碰目标窗口，直接进队列。读不到（返回 `None`）要按"可用"处理，
否则探测失败会让机器人永久不发消息。

### 处理策略：排队 + 有效期 + 单条重试

不是所有消息都值得等，也不是等多久都行。本项目的策略：

- 命中全屏 → 回复入队（先进先出），事件状态记为 `deferred`；
- 主循环每秒检查一次：先丢掉超期的（默认 300 秒），桌面空闲时补发队头**一条**；
- 补发又遇到全屏 → 放回队头，不算失败；
- 补发失败（异常）→ 出队并记日志，不阻塞后面的。

为什么设有效期：聊天有时效性，五分钟前的回复补发出去反而奇怪。

## 坑二：多显示器 + 混合缩放，点击"点歪了"

### 现象

换到双屏（笔记本 200% 缩放 + 外接 100%）之后：

- 打开指定会话失败；
- 搜索词被粘进了聊天输入框；
- 自动化流程还把"遮挡窗口"（正在运行的游戏）最小化了。

单屏时完全正常，所以一开始不会怀疑到显示配置上。

### 原因

未声明 DPI 感知的进程，看到的是被虚拟化的坐标：
UIA 报的矩形是一套坐标，`SetCursorPos` / `pyautogui` 用的是另一套。
于是"按 UIA 矩形算出来的点击位置"落到别的控件上。

### 修复

进程启动最早期声明感知（在任何窗口/坐标操作之前）：

```python
import ctypes
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_DPI_AWARE
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()
```

### 顺带一个发现：主屏是"位于 (0,0) 的那块"

用 `ChangeDisplaySettingsEx(..., CDS_SET_PRIMARY)` 改主屏时，返回值是 `SUCCESSFUL` 但
**实际没生效**；把副屏往负坐标挪也被拒绝（`DISP_CHANGE_FAILED`）。规律是：

- 主屏必须留在 `(0,0)`；
- 先把目标屏挪到 `(0,0)` 会让两块屏短暂重叠，系统会把它挤到别处（例如上方），主屏不变；
- 可靠的路径是走系统设置页（`ms-settings:display`）里的「设为主显示器」，它的
  UIA 控件是 `ListItemControl '显示器 N'` + `CheckBoxControl '设为主显示器'`（带 Toggle 模式），
  选中目标屏、`Toggle()` 一下就能生效，且系统会自己算好另一块屏的负坐标。

## 坑三：缓存副本被自己占用 → "在线但不回话"

### 现象

机器人进程活着、监听线程正常、微信也登录着，但**一条消息都不回**；
终端里反复刷 `listener poll error: PermissionError [WinError 5]`；
数据源（消息库、水位文件）停在几个小时前。

### 原因

读数据库前要先把源库解密成"可读副本"，刷新副本时用 `os.replace` 原子替换。
如果进程里还有**上一份副本的只读连接**没释放，Windows 下重命名会报"拒绝访问"：

```
PermissionError: [WinError 5] 拒绝访问。: '...\contact\contact.db' -> '...\contact\contact.db'
```

这个异常直接打断整条消息处理，而调用方通常只是 `except Exception` 打一行日志——
于是表面现象就是"机器人安静了"。

### 判断方法

看缓存目录（例如 `%TEMP%\<tool>_db\<账号>\`）：

- `*.stamp` 的时间很久没更新 → 刷新一直失败；
- 目录里堆着大量 `*.tmp` / `*.tmp-wal` → 每次都在解密、每次都替换失败；
- 用 `open(file, "rb+")` 试一下副本文件，如果能打开说明没有占用，打不开就是被占。

### 处理

1. **先停掉进程**、清掉缓存副本，让它重建（缓存是可丢弃的）；
2. 结构性地修：刷新失败时不要抛异常，沿用上一份副本 + 打 WARNING，
   同时写入 stamp 避免每秒重复解密；
3. 兜底判断：如果连旧副本都不存在（首次构建就失败），才允许抛错。

## 一张对照表

| 现象 | 先查 | 典型原因 |
|---|---|---|
| 收到消息但不回 | 有没有 `PermissionError`、副本 stamp 时间 | 缓存副本被占用 / 刷新失败 |
| 打游戏时不回 | 前台是否全屏（`SHQueryUserNotificationState`） | 抢不到前台、输入落进游戏 |
| 换了显示器后点歪 | 进程是否声明 DPI 感知 | 混合缩放下坐标被虚拟化 |
| 重复启动没反应 | 命名互斥量是否被残留进程占用 | 上一份实例没退干净 |
| 偶尔发出空消息 | 发送前有没有回读输入框 | 焦点没落到输入框，回车打空 |
