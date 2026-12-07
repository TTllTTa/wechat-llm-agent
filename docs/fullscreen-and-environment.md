# Fullscreen, multi-monitor, and three ways automation fails silently

> **English** | [简体中文](fullscreen-and-environment.zh-CN.md)
>
> Three environment problems from this project. None of them raises an error, and all of them look
> like "the bot stopped replying", which makes them hard to work back from the symptom.

## Pitfall 1: sending always fails while a fullscreen app is in front

### Symptom

The user is playing a game (exclusive fullscreen). The bot receives the message and generates a
reply, but cannot send it — and occasionally it kicks the user out of the game.

### Cause

Sending relies on real input, which needs the foreground first:

- `SetForegroundWindow` is mostly ineffective over exclusive fullscreen (proper D3D): DWM
  composition is owned by the game and other windows cannot be brought in front;
- `SendInput` delivers keys to *whatever window is in front* — the game;
- the screenshot fallback (`ImageGrab`) captures the game or a black frame, so OCR finds nothing.

### Detection

Windows exposes an official signal for "can I show the user a notification right now", and it also
recognises fullscreen takeover:

```python
import ctypes

QUNS_BUSY = 2                    # fullscreen app / presentation
QUNS_RUNNING_D3D_FULL_SCREEN = 3 # exclusive fullscreen game
QUNS_PRESENTATION_MODE = 4       # presentation mode
QUNS_ACCEPTS_NOTIFICATIONS = 5   # normal desktop

def notification_state() -> int | None:
    try:
        state = ctypes.c_int(-1)
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
        return int(state.value) if hr == 0 else None
    except Exception:
        return None
```

When it returns 2 / 3 / 4, leave the target window alone and queue instead. If the call fails
(`None`), treat the desktop as **available** — otherwise a probe failure would stop the bot from
ever sending again.

### Strategy: queue, expire, retry one at a time

Not every message is worth waiting for, and not for unlimited time. This project's policy:

- fullscreen detected → reply enters a FIFO queue, event status recorded as `deferred`;
- the main loop checks once a second: drop expired items (default 300 s), and when the desktop is
  idle flush **one** item from the head;
- if flushing hits fullscreen again → put it back at the head, not counted as a failure;
- if flushing raises → drop it and log, never block the rest of the queue.

Why a TTL: chat is time-sensitive; a reply to a five-minute-old message reads oddly.

## Pitfall 2: multi-monitor with mixed scaling makes clicks land in the wrong place

### Symptom

After moving to two displays (200% laptop + 100% external):

- opening a specific conversation fails;
- the search term ends up pasted into the chat input box;
- the automation also minimizes the "occluding window" — i.e. the running game.

It works perfectly on a single display, so the display configuration is the last thing you suspect.

### Cause

A process that has not declared DPI awareness sees virtualized coordinates: the rectangles UIA
reports and the coordinates `SetCursorPos` / `pyautogui` consume belong to different coordinate
spaces. A click computed from a UIA rectangle therefore lands on a different control.

### Fix

Declare awareness at the very start of the process (before any window or coordinate operation):

```python
import ctypes
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_DPI_AWARE
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()
```

### Side finding: the primary display is the one at (0, 0)

Changing the primary display with `ChangeDisplaySettingsEx(..., CDS_SET_PRIMARY)` returns
`SUCCESSFUL` but **has no effect**; moving the secondary display to negative coordinates is refused
with `DISP_CHANGE_FAILED`. The rules we observed:

- the primary display must stay at `(0, 0)`;
- moving the target display to `(0, 0)` first makes the two displays overlap, and the system pushes
  the other one somewhere else (e.g. above) without changing the primary;
- the dependable path is the Settings page (`ms-settings:display`): its UIA controls are
  `ListItemControl 'Display N'` plus `CheckBoxControl 'Make this my main display'` (with a Toggle
  pattern). Select the target display, call `Toggle()`, and Windows computes the other display's
  negative coordinates itself.

## Pitfall 3: a self-held cache handle → "online but silent"

### Symptom

The process is alive, the listener thread is running, WeChat is logged in — yet **not a single
reply is sent**. The terminal repeats
`listener poll error: PermissionError [WinError 5]`, and the data source (message database,
watermark file) is hours old.

### Cause

Before reading, the source database is decrypted into a "readable copy", and a refresh swaps it in
atomically with `os.replace`. If the process still holds a **read-only connection to the previous
copy**, Windows refuses the rename:

```
PermissionError: [WinError 5] Access is denied: '...\contact\contact.db' -> '...\contact\contact.db'
```

That exception aborts the whole message-handling path, and the caller usually just logs one line
inside `except Exception` — so from outside, the bot has simply gone quiet.

### Detection

Inspect the cache directory (e.g. `%TEMP%\<tool>_db\<account>\`):

- `*.stamp` timestamps hours old → refreshes keep failing;
- piles of `*.tmp` / `*.tmp-wal` files → every attempt decrypts and then fails to swap;
- try `open(file, "rb+")` on a copy: it opens → nobody holds it; it fails → somebody does.

### Fix

1. **Stop the process first**, delete the cache copies, let them be rebuilt (the cache is
   disposable);
2. structural fix: do not raise on a failed refresh — keep the previous copy, log a WARNING, and
   write the stamp so the process does not re-decrypt every second;
3. only raise when there is no previous copy at all (first build failed).

## Cheat sheet

| Symptom | Check first | Typical cause |
|---|---|---|
| Receives messages but never replies | `PermissionError` in the log; cache `*.stamp` age | cache copy held open / refresh failing |
| Silent while gaming | is the foreground fullscreen (`SHQueryUserNotificationState`) | cannot take foreground, input goes to the game |
| Misclicks after attaching a monitor | does the process declare DPI awareness | coordinates virtualized under mixed scaling |
| Second launch does nothing | is a named mutex held by a leftover process | previous instance never exited |
| Occasional empty message | was the input box read back before Enter | focus not in the box, Enter sent nothing |
