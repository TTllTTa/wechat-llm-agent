# wechat-llm-agent

**English** | [简体中文](README.zh-CN.md)

Connect a **spare WeChat account** to an LLM (DeepSeek by default) on Windows and let it reply
on its own, within a persona and a contact allow-list. Built for single-account, low-frequency
personal use — no bulk sending, no marketing, no scraping.

**中文**：把微信小号接入大模型（DeepSeek）的 Windows 实现——微信 AI 自动回复 / 微信机器人，
按人设和联系人白名单聊天，发送不抢前台、不动鼠标，全屏游戏和双屏混合缩放下也能用。

> ⚠️ **Read this first**
>
> - This project **drives the official WeChat client by simulating user input** (UI Automation +
>   window messages). It is not an official API. This violates WeChat's Terms of Service and can
>   get an account **restricted or banned**. Only use a throwaway account.
> - For personal learning and self-hosting only. **Do not** use it to harass people, spam,
>   run marketing campaigns, farm engagement, or evade platform rules.
> - You are responsible for anything that happens when you run it. No warranty of any kind.
> - This repository contains **no** personal persona, chat history, WeChat IDs, sticker assets
>   or API keys.

## What it does

```
WeChat local DB (read-only) → new message → filters (allow-list / group rules / quiet hours / cooldown)
        → context assembly (persona + history + long-term memory + weather / images)
        → LLM reply → segment & clean → send → read the DB back to confirm
```

- **Read** straight from WeChat's local SQLite databases (`wechatauto-replica` handles decryption
  and caching). No UI scraping.
- **Write** through one of three channels (below). Every send is **verified by reading the
  database back** — success means "the row is really there", not "the UI blinked".
- Built-in single-instance lock, per-contact cooldown, hourly cap, quiet hours, and dropping of
  stale messages.

![Three send channels](docs/assets/send-channels.png)

*Channel ① writes and sends without taking focus or moving the cursor; ② queues replies while a
fullscreen app owns the desktop; ③ is the GUI fallback.*

## Three send channels (the interesting part)

The hard part of automating WeChat is not calling the model — it is **getting the message out**.
Three channels, ordered by how much they disturb the user:

| Channel | Mechanism | Steals focus | Moves cursor | When |
|---|---|---|---|---|
| **① Background** | `ValuePattern.SetValue` into the input box + `PostMessage` Enter; switch chats with posted clicks (`WM_LBUTTONDOWN/UP`) on the tab and session list item | no | no | default; also works in fullscreen games |
| **② Deferred queue** | `SHQueryUserNotificationState` detects a fullscreen/locked desktop; replies are queued and flushed when the desktop comes back (5 min TTL) | no | no | background channel failed and the desktop is busy |
| **③ GUI** | `uiautomation` + `pyautogui` real clicks, clipboard `Ctrl+V`, real Enter | yes | yes | last resort only |

Measured on WeChat 4.2 / Windows 11 / two monitors with mixed scaling:

- ① switch chat + send + DB confirmation ≈ **4–5 s**, cursor never moved;
- background writing works even when the window is covered or **minimized**;
- ③ moves the cursor away for 1–3 s and can push a fullscreen game to the background,
  which is why it is only a fallback.

The implementation lives in `app/background_send.py`, with comments explaining why each step is
done that way.

## Docs

- [Automating Windows without stealing focus or the cursor](docs/automation-without-focus.md)
  — the three message-posting mechanisms (`ValuePattern.SetValue` / `PostMessage` Enter /
  `PostMessage` click), reusable snippets, measured timings, and a checklist.
- [Fullscreen, multi-monitor, and three ways automation fails silently](docs/fullscreen-and-environment.md)
  — fullscreen detection and deferred sending, mixed-DPI click offsets, and a database cache
  that deadlocks itself into "online but not replying".

## Pitfalls we hit

**1. Sending always fails while a fullscreen game is in front — and may click into the game.**
`SetForegroundWindow` cannot raise a window over exclusive fullscreen, and `SendInput` goes to
whatever window is in front. `app/fullscreen.py` asks
`SHQueryUserNotificationState` (`QUNS_RUNNING_D3D_FULL_SCREEN` etc.); when the desktop is busy we
do not touch WeChat at all and hand the reply to `app/deferred.py` instead.

**2. Clicks land in the wrong place on multi-monitor setups with mixed scaling.**
With a 200% laptop panel and a 100% external monitor, a process without a DPI-awareness
declaration receives virtualized coordinates — the symptom is failed chat switches and search
terms pasted into the chat box. `run.py` calls `SetProcessDpiAwareness(2)` first, so UIA
rectangles and click coordinates both work in physical pixels.

**3. A self-held cache handle makes the bot go quiet.**
WeChat databases are decrypted into a cache directory and refreshed with `os.replace`. If the
process still holds a read-only connection to the previous copy, Windows refuses the rename
("access denied"), the exception aborts message handling, and the terminal only repeats
`listener poll error` — from the outside, the bot simply stops replying. Check whether the
`*.stamp` files under `%TEMP%\wechatauto_db\<account>\` are hours old and whether `.tmp` files
pile up. The whole cache directory is disposable; delete it and it will be rebuilt.

**4. The single-instance lock is honest but cryptic.**
A named mutex blocks a second copy; the hint says "already running". If the previous copy is a
zombie, kill `python.exe` in Task Manager first.

## Install

Requirements: Windows 10/11, a logged-in WeChat 4.x client, Python 3.11.

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

copy config.example.json config.json
copy persona.example.md persona.md
copy .env.example .env      # put your DEEPSEEK_API_KEY here
```

Then edit `config.json`:

- `wechat.data_dir` / `wechat.account` — your WeChat data directory and account;
- `safety.allowed_contacts` — who the bot may reply to (`"*"` means every DM; be careful);
- `safety.master_contacts` — the account owner's remark name.

`config.json` starts with `dry_run=true` and an empty allow-list on purpose.

## Commands

```powershell
.\start.ps1 doctor                 # check the account and database are readable
.\start.ps1 list-chats             # list conversations (to fill the allow-list)
.\start.ps1 preview "contact"      # generate one reply, do not send
.\start.ps1 run                    # dry run: print what it would send
.\start.ps1 run --send             # actually send (requires safety.dry_run=false)
.\start.ps1 test-key               # verify the API key
.\start.ps1 show-growth            # show the growth journal
.\start.ps1 show-memory "contact"  # show a contact's long-term memory
```

`start-agent.cmd` is the double-click wrapper: runs in real-send mode and keeps the log window open.

## Layout

```
run.py                 CLI entry point (declares DPI awareness first)
app/
  bridge.py            message bridge: listen, filter, assemble context, send, verify
  background_send.py   channel ①: write value + post Enter + posted clicks to switch chats
  fullscreen.py        fullscreen / lock-screen detection (SHQueryUserNotificationState)
  deferred.py          channel ②: deferred reply queue with TTL
  deepseek.py          prompt assembly, reply parsing, title sanitizing, emoji policy
  memory.py            local SQLite: events, long-term memory, FTS search, cooldown counters
  config.py            config model and validation
  stickers.py          sticker library
  weather.py           live weather (Open-Meteo, no API key)
  growth.py            growth journal summarizer
  instance_lock.py     single-instance mutex
tests/                 unit tests (33)
```

## Tests

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
```

They cover pure logic only (reply splitting, title rules, FTS query building, queue semantics,
session-title parsing) and need neither WeChat nor a network connection.

## Known limitations

- Sticker sending still goes through the file picker (GUI channel) and moves the cursor once.
  Set `expression.stickers_enabled` to `false` if that bothers you.
- If the target conversation is neither in the visible session list nor findable by search, the
  bot falls back to the GUI channel.
- Text and ordinary image understanding only; voice, video and mini-program cards are ignored.
- Pinned to the WeChat 4.x UI structure. A client redesign may require reworking the locators.

## Third-party and licensing

- Code in this repository: MIT, see `LICENSE`.
- Runtime dependencies: `wechatauto-replica` (Apache-2.0, on PyPI; decrypts and caches the
  WeChat databases and drives UIA/OCR), `uiautomation`, `pywin32`, `pyautogui`, `openai`,
  `pillow`, `winsdk`, and friends. Each keeps its own license; their source is not bundled here.
- The WeChat client, sticker images and WeChat databases remain the property of Tencent and the
  respective rights holders.
