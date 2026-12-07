# Automating Windows without stealing focus or the cursor

> **English** | [简体中文](automation-without-focus.zh-CN.md)
>
> Notes from driving a WeChat window on Windows. The conclusions apply to any Win32 / Qt /
> custom-drawn desktop application, not just WeChat.
>
> All measurements are from December 2026, Windows 11 + WeChat 4.2.0.53.

## 0. The problem: conventional automation is noisy

Almost every desktop automation ends up on one of these two APIs:

| Approach | Cost |
|---|---|
| `pyautogui.click()` / `SendInput` | really moves the cursor, really presses keys; the target must be in the foreground |
| `SetForegroundWindow` + `SendKeys` | steals focus; a fullscreen game gets pushed to the background, and keystrokes may land in the wrong window |

For a bot that has to **live in the background on the same machine the user is using**, neither
cost is acceptable: every reply yanks the cursor away or minimises the game.

So the goal is: **never call `SetForegroundWindow`, never call `SendInput`, never move the
cursor**, and still put text into the target's input box and "press send".

## 1. Three mechanisms that work

### 1.1 Mechanism one: UIA `ValuePattern.SetValue` — write without focus

UI Automation's `ValuePattern` lets you set a control's text directly, **without the window being
in the foreground and without it having focus**.

```python
import uiautomation as auto

win = auto.ControlFromHandle(hwnd)                 # top-level window handle
edit = win.EditControl(AutomationId="chat_input_field")
edit.GetValuePattern().SetValue("text to send")
print(edit.GetValuePattern().Value)                 # read back — do not trust the call
```

Measured:

- target completely covered by another window → still writable;
- target **minimized** (the system parks it at `-32000`) → still writable;
- reading the value back returns exactly what was written → the control really accepted it,
  rather than the call silently doing nothing.

**Notes**

1. Always **read back**. `SetValue` returns nothing and silent failure is common.
2. Not every control implements `ValuePattern`. Probe `GetValuePattern()` first; fall back to
   `GetLegacyIAccessiblePattern()` (`SetValue`) or `TextPattern` (read-only — cannot write).
3. Some apps validate or reformat input asynchronously. The content may be rewritten after you
   write it, so keep two checks: read-back *and* an independent data source.

### 1.2 Mechanism two: `PostMessage` Enter — "press send" without focus

With the text in the box, the only thing missing is the keystroke. `SendKeys("{Enter}")` is
global input. Instead, **post** the key message to the target window:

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

The `lparam` encodes the scan code and status bits: the low 16 bits are the scan code
(`0x1C` for Enter), `0x00010001` is repeat count 1, `0xC0000000` is the key-up flag. Most apps do
not validate them, but sending them correctly is more reliable.

Measured: the message really went out — the input box was cleared after `PostMessage`, and the
recipient could read the text back from their database.

**Why it works**: a Qt / Win32 app translates `WM_KEYDOWN` in its own message loop into an
internal key event and dispatches it to its "internally focused" widget. The window does not need
to be foreground: the internal focus still exists (the previous `SetValue` wrote into that very
widget), so Enter lands on the input box.

**Where it fails** (keep a fallback):

- the app checks `GetForegroundWindow()` / `GetFocus()` before handling keys;
- games using Raw Input / DirectInput never look at window messages;
- Chromium-based apps (Electron) generally ignore posted input;
- the app handles keys on another thread, so posted ordering is not guaranteed.

The test is trivial: **did the input box clear?** If not, it was not sent. Do not guess.

### 1.3 Mechanism three: `PostMessage` clicks — click without the cursor

Some elements are not exposed through UIA (custom-drawn Qt widgets, canvases, list items that are
only materialised on certain pages). Post mouse messages instead:

```python
WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x0201, 0x0202, 0x0001

def post_click(win, screen_x: int, screen_y: int) -> bool:
    rect = win.BoundingRectangle                 # screen coordinates
    x = int(screen_x - rect.left)                # convert to client coordinates
    y = int(screen_y - rect.top)
    if x < 0 or y < 0:
        return False
    lparam = (y << 16) | (x & 0xFFFF)            # low 16 bits x, high 16 bits y
    hwnd = int(win.NativeWindowHandle)
    ok1 = user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
    ok2 = user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam)
    return bool(ok1 and ok2)
```

Measured: one posted click on the WeChat main window (client coordinates) moved the UI from the
chat page to the contacts page; another brought up the session list. **The cursor never moved**
and the foreground window stayed whatever the user was using.

**Details that matter**

1. Coordinates must be **client** coordinates, not screen coordinates; `lparam` holds x in the low
   16 bits and y in the high 16 bits.
2. Send `MK_LBUTTON` with the button-down message, or some controls ignore it.
3. Custom-drawn widgets usually need only the down/up pair — no hover, no drag, no `WM_MOUSEMOVE`.
4. Make the click **provable**: after clicking, read something that reflects the state (current
   page, current title, list contents). Do not count a posted message as success.

## 2. Putting them together: read → post → read again

No single mechanism is reliable on its own. The reliable part is the loop:

```
while target state not reached:
    read current state (a UIA control's Name, or whether a list exists)
    work out where to click (UIA rectangle, or a known layout position)
    post exactly one click / one key
    wait, then read the state again to confirm the step took effect
    retry at most N times; give up and hand over to the fallback path
```

In this project "which conversation is open" is read from the input box's `Name` (WeChat exposes
the chat title there), and both the pre-send and post-send state checks rely on it.

## 3. Do this first: declare DPI awareness

On multi-monitor machines with different per-monitor scaling (say a 200% laptop panel plus a 100%
external monitor), **a process without a DPI-awareness declaration receives virtualized
coordinates**:

- rectangles reported by UIA and the coordinate system used by `pyautogui` / `SetCursorPos`
  disagree;
- the symptom is not an exception but "the click landed somewhere else" — e.g. on the chat input
  box instead of the search box, pasting the search term into the chat;
- the same app works fine on a single 100% monitor and only breaks once the second screen is
  attached.

The fix is one call, but it **must run before any window or coordinate operation**:

```python
import ctypes
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_DPI_AWARE
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()        # older systems
```

After that, UIA rectangles and input coordinates both use physical pixels, and mixed scaling stops
causing misclicks.

## 4. Measurements

One full "switch to the target conversation → write → press Enter → confirm via the data source":

| Step | Time |
|---|---|
| posted click on the chat tab, back to the session list | ≈ 1.2 s (including render wait) |
| posted click on the target session item | ≈ 1.2 s |
| `SetValue` + Enter + wait for the box to clear | ≈ 0.3 s |
| read the database back to confirm | 0.3 – 3 s (depends on the peer client's flush) |
| **total** | **4 – 5 s** |

For comparison, the GUI channel (real clicks + clipboard paste) takes 1–3 s per message, but moves
the cursor and steals focus once.

## 5. Checklist for a new target app

Try these in order; each step is independently verifiable:

1. **Can you see the control?** Dump the UIA tree and find the input box (`EditControl`, check
   `AutomationId` / `Name`).
2. **Can you write in the background?** `ValuePattern.SetValue`, then read back; equal means yes.
3. **Can you send in the background?** Post Enter and watch whether the input box clears.
4. **What about elements you cannot reach?** Find a nav button's UIA rectangle, post a click, and
   verify the page state changed.
5. **Always confirm the outcome out of band.** Use the app's own data source (database, log,
   file), never the UI's immediate feedback.
6. **Plan the fallback.** Either real input (`SendInput`) or a queue that waits for a usable
   desktop; both need timeouts.

## 6. Limits and disclaimer

- These techniques merely replace the user's own actions with posted messages; nothing
  cryptographic or authentication-related is bypassed. It is still **unofficial automation** and
  may violate the target application's Terms of Service (WeChat explicitly forbids it).
- Posted input is not a silver bullet: it does not work for Raw Input, Chromium-based apps, or
  apps that validate real focus. For those, real input plus foreground is the only stable option,
  and you accept that it disturbs the user.
- This document discusses technical feasibility only and grants no permission for any particular
  use. Do not use it for harassment, bulk marketing, or evading platform rules.
