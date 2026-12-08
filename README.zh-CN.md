# wechat-llm-agent

[English](README.md) | **简体中文**

在 Windows 上把一个**微信小号**接给大模型（默认 DeepSeek），按设定人格和联系人白名单自动回复。
只做个人自用、单账号、低频聊天，不涉及群发、营销或任何批量操作。

> ⚠️ **风险提示（请先读）**
>
> - 本项目的做法是**模拟人工操作微信客户端**（UIA + 窗口消息），不是官方接口。这违反微信的
>   用户协议，可能导致**账号被限制或封禁**。只应使用专门的测试小号。
> - 仅用于个人学习与自用。**不要**用于骚扰他人、批量营销、自动化引流、刷量或规避平台规则。
> - 使用本项目产生的任何后果由使用者自行承担，作者不提供任何担保。
> - 仓库中**不包含**任何人的人格设定、聊天记录、微信 ID、表情素材或密钥。

## 它做什么

```
微信本地库（只读） → 新消息 → 过滤（白名单/群规则/静默时段/冷却）
        → 组装上下文（人设 + 历史 + 长期记忆 + 天气/图片）
        → 调模型生成回复 → 分段清洗 → 发送 → 回读数据库确认
```

- **读**：直接读微信本地的 SQLite 库（`wechatauto-replica` 负责解密与缓存），不依赖界面。
- **写**：见下面「三种发送通道」。**发送后一定回读数据库**，只用「库里真的出现这条」来判断成功，
  不信 UI 的瞬时反馈。
- 内置单实例锁、每联系人冷却、每小时上限、夜间静默、过期消息丢弃。

![三条发送通道](docs/assets/send-channels.png)

*通道①不抢焦点、不动鼠标；②全屏占用时排队补发；③GUI 兜底。*

## 三种发送通道（本项目的核心）

模拟微信最麻烦的不是调模型，而是**把消息发出去**。这里有三种通道，按打扰程度排序：

| 通道 | 原理 | 抢焦点 | 动鼠标 | 适用 |
|---|---|---|---|---|
| **① 后台通道** | `ValuePattern.SetValue` 写输入框 + `PostMessage` 回车；切会话用投递式点击（`WM_LBUTTONDOWN/UP`）点「微信」tab 和会话列表项 | 否 | 否 | 默认首选，全屏游戏里也能用 |
| **② 排队补发** | `SHQueryUserNotificationState` 判断前台是否被全屏/锁屏占用，占用时把回复入队，桌面恢复后补发（默认 5 分钟内有效） | 否 | 否 | 后台通道失败且桌面被占用 |
| **③ GUI 通道** | `uiautomation` + `pyautogui` 真实点击、剪贴板 `Ctrl+V`、真实回车 | 是 | 是 | 最后兜底 |

实测数据（微信 4.2 / Windows 11 / 双屏混合缩放）：

- ① 切会话 + 发送 + 数据库确认 ≈ **4~5 秒**，光标全程未移动；
- 后台写值在窗口被遮挡、甚至最小化时都可用；
- ③ 会一次性把光标挪走 1~3 秒，全屏游戏时可能把游戏切到后台，所以只做兜底。

关键点都在 `app/background_send.py`，注释里写了每一步为什么这么做。

## 文档

- [不抢焦点、不动鼠标地操作 Windows 应用](docs/automation-without-focus.zh-CN.md)
  —— 三套投递式机制（`ValuePattern.SetValue` / `PostMessage` 回车 / `PostMessage` 点击）的原理、
  可复用代码骨架、实测耗时与排查清单。
- [全屏、多屏与「静默失效」的三个坑](docs/fullscreen-and-environment.zh-CN.md)
  —— 全屏检测与排队补发、混合 DPI 导致的点击错位、缓存副本被占用导致「在线但不回话」。

## 踩过的坑

**1. 全屏游戏时发送必然失败，还可能误操作游戏**
前台被独占全屏占住时，`SetForegroundWindow` 抢不到前台，`SendInput` 的按键会落进游戏里。
`app/fullscreen.py` 用 `SHQueryUserNotificationState` 判断（`QUNS_RUNNING_D3D_FULL_SCREEN` 等），
命中就完全不碰微信窗口，交给 `app/deferred.py` 排队。

**2. 多显示器 + 混合缩放下点击错位**
笔记本 200% + 外接 100% 时，未声明 DPI 感知的进程拿到的是虚拟化坐标，表现为开会话失败、
搜索词被粘贴到聊天输入框。`run.py` 启动时先调 `SetProcessDpiAwareness(2)`，让 UIA 返回的矩形和
点击坐标都按物理像素走。

**3. 缓存副本被自己占用，导致「在线但不回话」**
微信数据库会被解密到临时目录再读取，刷新时用 `os.replace` 原子替换。如果进程里还有上一份副本的
只读连接没释放，Windows 会报「拒绝访问」，异常打断整条消息处理，而终端只反复刷
`listener poll error`——表面现象就是机器人一直不回。排查方法：看
`%TEMP%\wechatauto_db\<账号>\` 下的 `.stamp` 时间是否很久没更新、是否堆了大量 `.tmp` 文件。
该目录可以整个删掉，程序会重建。

**4. 单实例锁会说实话但不好懂**
重复启动时用命名互斥量阻止第二份，日志里的提示是「已经在运行」。如果上一份是残留进程，需要先在
任务管理器结束 `python.exe`。

## 安装

要求：Windows 10/11、已登录的 PC 微信（4.x）、Python 3.11。

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

copy config.example.json config.json
copy persona.example.md persona.md
copy .env.example .env      # 填 DEEPSEEK_API_KEY
```

把 `config.json` 里的 `wechat.data_dir` / `account` 改成你自己的微信数据目录与账号，然后把
`safety.allowed_contacts` 填上要回复的联系人（`"*"` 表示所有私聊，慎用），
`safety.master_contacts` 填账号主人的备注名。

## 常用命令

```powershell
.\start.ps1 doctor                 # 检查微信账号与数据库是否可读
.\start.ps1 list-chats             # 列出会话，用来填白名单
.\start.ps1 preview "联系人"        # 生成一条预览，不发送
.\start.ps1 run                    # 演练模式：只打印打算发什么
.\start.ps1 run --send             # 真正发送（要求 safety.dry_run=false）
.\start.ps1 test-key               # 验证 API Key
.\start.ps1 show-growth            # 查看成长记录
.\start.ps1 show-memory "联系人"    # 查看某个联系人的长期记忆
```

`start-agent.cmd` 是双击启动的封装（以真实发送模式运行，并在窗口里持续打印日志）。

## 目录结构

```
run.py                 命令行入口（含 DPI 感知声明）
app/
  bridge.py            消息桥：监听、过滤、组装上下文、发送、回读校验
  background_send.py   ① 后台通道：写值 + 投递回车 + 投递式点击切会话
  fullscreen.py        全屏/锁屏检测（SHQueryUserNotificationState）
  deferred.py          ② 排队补发队列（带有效期）
  deepseek.py          提示词组装、回复解析、称呼清洗、表情策略
  memory.py            本地 SQLite：事件、长期记忆、FTS 检索、冷却计数
  config.py            配置模型与校验
  stickers.py          表情包库
  weather.py           实时天气（Open-Meteo，免密钥）
  growth.py            成长记录整理
  instance_lock.py     单实例锁
tests/                 单元测试（33 个）
```

## 测试

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
```

测试只覆盖纯逻辑（回复分段、称呼规则、FTS 查询、队列语义、会话标题解析），
不需要微信在运行。

## 已知限制

- 表情包发送仍走文件选择器（GUI 通道），会动一次鼠标。不想被打扰就把
  `expression.stickers_enabled` 设为 `false`。
- 会话项不在当前可见列表、搜索也搜不到时，会退回 GUI 通道。
- 只支持文字与普通图片理解；语音、视频、小程序卡片不处理。
- 只针对微信 4.x 的界面结构，微信改版后可能需要重做定位逻辑。

## 第三方与许可

- 本仓库代码：MIT，见 `LICENSE`。
- 运行时依赖：`wechatauto-replica`（Apache-2.0，PyPI 可装；负责微信 4.x 数据库解密读取与
  UIA/OCR 混合发送）、`uiautomation`、`pywin32`、`pyautogui`、`openai`、`pillow`、`winsdk` 等，
  各自遵循其自身许可，本仓库不包含它们的源码。
- 微信客户端、表情素材、微信数据库的版权归腾讯及原权利人所有。
