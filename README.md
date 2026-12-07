# Codex Auto-Resume

A small app for Windows (and, experimentally, Linux) that **automatically resumes your Codex chats when the usage limit resets**,
only for the chats you choose.

When Codex stops with *"You've hit your usage limit … try again at 1:58 PM"*, you normally have to
come back at 1:58 and type "continue". This app does it for you, at 1:58 exactly.

![Codex Auto-Resume window](assets/screenshot.png)

*(The chats in the screenshot are invented examples.)*

> **Windows** is the main platform: it is used every day with the Codex desktop app.
> **Linux support is experimental**: the app runs on Linux (tested on Ubuntu 20.04 under WSL), but it has
> not yet been tried with a real Codex installation on Linux, nor on a full Linux desktop.
> See [Linux](#linux-experimental) below. Not available for macOS: use
> [ayqy/codex-auto-resume](https://github.com/ayqy/codex-auto-resume), which inspired this app.

---

## Features

- **Pick the chats**: tick the box in the *Auto* column for each chat you want resumed.
  The box in the *Auto* header turns all the chats shown on at once (every time, any hour; chats
  that are already on keep their settings), or all of them off. It asks before changing anything.
- **Every time or only once**: resume a chat every time it hits the limit, or just once
  (auto-resume then turns itself off for that chat).
- **Time window** (optional): resume a chat only between, say, 08:00 and 23:00.
  If the limit resets at 02:00, the chat waits until 08:00. Overnight windows such as 22:00-06:00 work too.
- **On time**: the chat is resumed at the reset time. If Codex still reports the limit for a few seconds,
  the app retries every 30 s (every 5 min after 10 minutes).
- **Your own message**: choose what is sent when resuming (default: *"continue where you left off"*).
- **Runs quietly**: closing the window leaves a small robot icon next to the clock; it can also start
  when you sign in.
- **Errors at a glance**: the robot turns red and the top bar says what went wrong.
- **Hands off**: if you resume a chat yourself first, the scheduled resume is cancelled.

## Requirements

- Windows 10 or 11 (for Linux, see [Linux](#linux-experimental))
- The **Codex desktop app** (Microsoft Store), signed in. It must be installed; it does not need to be open
  for a chat to be resumed.
- **Python 3.9 or later** with tkinter (included in the python.org installer and in Anaconda)
- The Python packages `pystray` and `pillow` (for the tray icon and the robot icon)

## Install

```powershell
git clone https://github.com/MattiaSabatini/codex-auto-resume.git
cd codex-auto-resume
python -m pip install -r requirements.txt
```

## Start

Double-click **`Start Codex Auto-Resume.cmd`**
(or run `pythonw codex_resume_gui.py`).

To start it automatically, tick **Start when I sign in to Windows** in *Settings*.

## Linux (experimental)

What is different on Linux:

| | Windows | Linux |
|---|---|---|
| Codex | the Codex desktop app (Microsoft Store) | the `codex` command (on the `PATH`, or in `~/.local/bin`, `~/.npm-global/bin`, `~/.nvm/...`) |
| Settings and logs | `%APPDATA%\codex-auto-resume-gui\` | `~/.config/codex-auto-resume-gui/` |
| Start at sign-in | shortcut in the Windows Startup folder | `~/.config/autostart/codex-auto-resume.desktop` |
| Icon next to the clock | always | needs a tray: on GNOME, the *AppIndicator* extension |

Install and start:

```bash
sudo apt install python3-tk          # tkinter (Debian/Ubuntu; other distributions have a similar package)
python3 -m pip install --user -r requirements.txt
python3 codex_resume_gui.py
```

- Use the system Python (`python3-tk`) if you can. Anaconda's Tk cannot use the system fonts, so the
  window shows a plain bitmap font (it still works).
- **Not verified yet:** whether the `codex` command on Linux records usage-limit errors in
  `~/.codex/logs_2.sqlite` as the Windows app does. If limits are not detected, **Resume now** still works.
  Reports are welcome.

## How to use it

1. Find the chat in the list (use *Search* if you have many). If you just created it in Codex,
   click **Refresh chat list**.
2. Tick its box in the **Auto** column. To turn on many chats at once, tick the box in the **Auto** header:
   it applies to the chats shown, so use *Search* first to pick only some of them.
3. Optionally, in the right panel:
   - choose **Every time** or **Only once**;
   - tick **Only within a time window** and set the hours;
   - change the **message sent when resuming**.
4. Leave the app running (closing the window keeps it next to the clock).

The *Status* column shows what will happen, for example `resumes at 15:02`, `running`, or `done: resumed 13:50`.

### Buttons

| Button | What it does |
|---|---|
| **Check now** | Checks the Codex logs right away instead of waiting for the next check. |
| **Pause** / **Resume watcher** | Stops automatic resumes for a while. Limits are still detected; resumes that came due start when you un-pause. |
| **Exit** | Quits the app (also in the tray icon menu). |
| **Refresh chat list** | Reloads the list of chats from Codex. |
| **Resume now** | Sends the message to the selected chat immediately. |
| **Last run log** | Opens what Codex printed during the last resume of that chat. |
| **Cancel scheduled resume** | Cancels the planned resume, and clears a failed one (the robot goes back to normal). |

### Settings

| Setting | Meaning |
|---|---|
| **Start when I sign in to Windows** (Linux: **Start when I log in**) | Adds a shortcut to the Windows Startup folder (Linux: an autostart `.desktop` file); the app starts next to the clock. |
| **Minimize to tray instead of closing** | On (default): the X button hides the window and keeps the robot icon next to the clock. Off: the X button quits. |
| **Full access when resuming** | Off (recommended): a resumed chat keeps its sandbox, and anything that would need your approval is refused because nobody is there to approve it. On: no sandbox and no approvals, so the chat can run any command and change any file. Use only for chats you trust. |
| **Check every … seconds** | How often the Codex logs are checked for new usage-limit errors (default 60). Resumes always start on time regardless. |

## How it works

- The Codex app records usage-limit errors, with the chat id and the reset time, in
  `%USERPROFILE%\.codex\logs_2.sqlite`. The app reads that file **read-only**.
- At the reset time it runs, with no window:

  ```
  codex.exe exec resume -c approval_policy="never" <chat-id> "<your message>"
  ```

  in the chat's working folder. `codex.exe` is found inside the Codex app installation, also after updates.
- The reply appears in the chat in the Codex app (reopen the chat if it was already open).
- Nothing is sent anywhere except through Codex itself. The app does not read your credentials and does
  not get around usage limits: it only waits for them to reset.

Settings, state and logs are kept in `%APPDATA%\codex-auto-resume-gui\`
(`config.json`, `watcher.log`, and one log per resume in `runs\`).

## Notes

- Avoid typing in a chat in the Codex app while it is being resumed (its *Status* says `running`).
- Chats started from the command line with `codex exec` are listed, but their usage-limit errors are not
  logged by Codex, so they are not detected automatically. Use **Resume now** for them.

## Tests

```powershell
python -m pytest test_car_core.py
```

## Credits

Inspired by [ayqy/codex-auto-resume](https://github.com/ayqy/codex-auto-resume), a command-line tool for
macOS and Linux that first had the idea of watching the Codex logs and running `codex exec resume` when
the limit resets. This app is a separate implementation, mainly for Windows, and does not contain its code.

## License

Copyright © 2026 Mattia Sabatini

This program is free software: you can redistribute it and/or modify it under the terms of the
GNU General Public License as published by the Free Software Foundation, either version 3 of the License,
or (at your option) any later version. See [LICENSE](LICENSE).

This project is not affiliated with or endorsed by OpenAI. "Codex" is used only to describe what the app works with.
