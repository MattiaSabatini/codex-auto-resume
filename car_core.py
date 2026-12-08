# Codex Auto-Resume
# Copyright (C) 2026 Mattia Sabatini
# SPDX-License-Identifier: GPL-3.0-or-later
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY.
# See the LICENSE file for details.

"""Core logic of Codex Auto-Resume (Windows and Linux).

How it works
------------
* Codex records every turn that fails because of the usage limit:

  - in ``~/.codex/thread_history_1.sqlite`` (table ``thread_turns``: status
    ``failed``, ``error_json`` with ``usageLimitExceeded`` and the message), for the
    desktop app and the command line alike, on Windows and Linux;
  - and, for the Windows desktop app, also as a log line in ``~/.codex/logs_2.sqlite``::

      Turn error: You've hit your usage limit. ... try again at 1:58 PM.

  Both carry the ``thread_id`` (= the chat id).
* For every chat the user enabled in the GUI, the watcher schedules a
  ``codex exec resume <thread_id> "<prompt>"`` at the reset time (plus a small
  margin), optionally only inside a daily time window.
* If the resume hits the limit again, its own output is parsed and the job is
  rescheduled.  If the user already resumed the chat by hand (a new turn
  appears in the logs after the error) the job is cancelled.

The Codex databases are always opened read-only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional

CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
IS_WINDOWS = os.name == "nt"
if IS_WINDOWS:
    APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / "codex-auto-resume-gui"
else:  # Linux: ~/.config/codex-auto-resume-gui
    APP_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "codex-auto-resume-gui"
CONFIG_PATH = APP_DIR / "config.json"
RUNS_DIR = APP_DIR / "runs"
LOG_PATH = APP_DIR / "watcher.log"

LIMIT_MARKER = "hit your usage limit"
INTERRUPTED_NOTE = "interrupted (app was closed)"
STILL_RUNNING_NOTE = "still running in Codex (app was restarted)"
# another program (usually the Codex app) has the chat open and Codex lets only one write to it
WRITER_CONFLICT = "already has an active writer"
LOCKED_NOTE = "waiting: chat is blocked by the Codex app"
QUICK_RETRY = timedelta(seconds=10)  # limit not lifted yet at the announced time: retry this often...
QUICK_RETRY_WINDOW = timedelta(minutes=10)  # ...for this long, then every SLOW_RETRY
SLOW_RETRY = timedelta(minutes=5)
BUSY_RETRY = timedelta(minutes=1)  # chat kept busy by the Codex app (or the app cannot be closed yet)
INITIAL_LOOKBACK_HOURS = 24
DEFAULT_PROMPT = "continue where you left off"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0  # Windows: start codex without a console window

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
SHORT_TIME_RE = re.compile(r"try again at (\d{1,2}):(\d{2}) ?([AP]M)", re.I)
LONG_TIME_RE = re.compile(
    r"try again at ([A-Za-z]{3})[a-z]* (\d{1,2})(?:st|nd|rd|th)?,? (?:(\d{4}) )?(\d{1,2}):(\d{2}) ?([AP]M)",
    re.I,
)
THREAD_IN_BODY_RE = re.compile(r"(?:thread_id=|thread\.id=|conversation\.id=)([0-9a-f]{8}-[0-9a-f-]{27})")

DEFAULT_CONFIG = {
    "paused": False,
    "codex_path": "",
    "poll_seconds": 60,
    "bypass_sandbox": False,
    "minimize_to_tray": True,
    "show_archived": False,
    "close_codex_app": False,   # Windows: close the Codex app if it keeps a chat busy, resume, reopen it
    "reopen_codex_app": None,   # app id of the Codex app closed by us, reopened when our resumes end
    "codex_idle_minutes": 2,    # close the Codex app only if no chat was active for this long...
    "pc_idle_check": False,     # ...and, if on, nobody touched keyboard or mouse...
    "pc_idle_minutes": 2,       # ...for this long
    "chats": {},      # thread_id -> chat settings (see chat_settings())
    "jobs": {},       # thread_id -> scheduled/running/finished resume job
    "last_log_id": None,
    "last_turn_ts": None,  # completed_at of the newest turn already checked in thread_history_1.sqlite
}

DEFAULT_CHAT = {
    "enabled": False,
    "window_enabled": False,
    "window_start": "08:00",
    "window_end": "23:00",
    "prompt": DEFAULT_PROMPT,
    "once": False,  # True = resume only once, then turn auto-resume off for this chat
}


# --------------------------------------------------------------------------- time helpers
def _to_24h(hour: int, minute: int, ampm: str) -> tuple:
    hour = hour % 12
    if ampm.upper() == "PM":
        hour += 12
    return hour, minute


def parse_reset_time(text: str, reference: datetime) -> Optional[datetime]:
    """Return the local datetime contained in a "try again at ..." message."""
    m = LONG_TIME_RE.search(text)
    if m:
        mon, day, year, hh, mm, ampm = m.groups()
        month = MONTHS.get(mon[:3].lower())
        if month:
            hour, minute = _to_24h(int(hh), int(mm), ampm)
            dt = datetime(int(year) if year else reference.year, month, int(day), hour, minute)
            if not year and dt < reference - timedelta(days=1):
                dt = dt.replace(year=dt.year + 1)
            return dt
    m = SHORT_TIME_RE.search(text)
    if m:
        hh, mm, ampm = m.groups()
        hour, minute = _to_24h(int(hh), int(mm), ampm)
        dt = reference.replace(hour=hour, minute=minute, second=0, microsecond=0)
        # Codex shows minutes only and may still print the same time just after it has
        # passed, so a time slightly in the past still means "today".
        if dt < reference - timedelta(minutes=30):
            dt += timedelta(days=1)
        return dt
    return None


def parse_hhmm(value: str) -> Optional[tuple]:
    m = re.fullmatch(r"\s*([01]?\d|2[0-3])[:.]([0-5]\d)\s*", value or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def in_window(dt: datetime, start: str, end: str) -> bool:
    s, e = parse_hhmm(start), parse_hhmm(end)
    if not s or not e or s == e:
        return True  # invalid or 24h window: always allowed
    t = (dt.hour, dt.minute)
    if s < e:
        return s <= t < e
    return t >= s or t < e  # window across midnight, e.g. 22:00-06:00


def next_allowed(dt: datetime, chat: dict) -> datetime:
    """First moment >= dt that respects the chat's time window."""
    if not chat.get("window_enabled") or in_window(dt, chat["window_start"], chat["window_end"]):
        return dt
    s = parse_hhmm(chat["window_start"])
    candidate = dt.replace(hour=s[0], minute=s[1], second=0, microsecond=0)
    if candidate <= dt:
        candidate += timedelta(days=1)
    return candidate


def fmt_dt(iso: Optional[str]) -> str:
    if not iso:
        return ""
    dt = datetime.fromisoformat(iso)
    today = datetime.now().date()
    if dt.date() == today:
        return dt.strftime("%H:%M")
    if dt.date() == today + timedelta(days=1):
        return "tomorrow " + dt.strftime("%H:%M")
    return dt.strftime("%d/%m %H:%M")


# --------------------------------------------------------------------------- config
def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    for old in ("busy_retry_minutes", "quick_retry_seconds"):  # settings of an earlier version, now fixed
        cfg.pop(old, None)
    return cfg


def save_config(cfg: dict) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


TIMINGS = {  # setting -> (lowest, highest)
    "codex_idle_minutes": (1, 60),
    "pc_idle_minutes": (1, 120),
}


def timing(cfg: dict, key: str) -> int:
    """A timing setting, kept within its range (falls back to the default if invalid)."""
    low, high = TIMINGS[key]
    try:
        return max(low, min(high, int(cfg.get(key, DEFAULT_CONFIG[key]))))
    except (TypeError, ValueError):
        return DEFAULT_CONFIG[key]


def chat_settings(cfg: dict, thread_id: str) -> dict:
    merged = dict(DEFAULT_CHAT)
    merged.update(cfg["chats"].get(thread_id, {}))
    return merged


# --------------------------------------------------------------------------- codex discovery
def _ro(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def find_codex_exe(override: str = "") -> Optional[str]:
    if override and Path(override).is_file():
        return override
    if not IS_WINDOWS:
        return find_codex_linux()
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-AppxPackage OpenAI.Codex | Sort-Object Version -Descending | Select-Object -First 1).InstallLocation"],
            capture_output=True, text=True, timeout=30, creationflags=CREATE_NO_WINDOW,
        ).stdout.strip()
        if out:
            exe = Path(out) / "app" / "resources" / "codex.exe"
            if exe.is_file():
                return str(exe)
    except (OSError, subprocess.SubprocessError):
        pass
    return shutil.which("codex")


def find_codex_linux() -> Optional[str]:
    """The `codex` command: on the PATH, or where npm and the installer usually put it
    (the PATH can be shorter when the app is started at login)."""
    found = shutil.which("codex")
    if found:
        return found
    home = Path.home()
    candidates = [home / ".local" / "bin" / "codex", home / ".npm-global" / "bin" / "codex",
                  Path("/usr/local/bin/codex"), Path("/usr/bin/codex")]
    candidates += sorted((home / ".nvm" / "versions" / "node").glob("*/bin/codex"), reverse=True)
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def open_file(path: str) -> None:
    """Open a file with the program the system uses for it."""
    if IS_WINDOWS:
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def clean_cwd(cwd: str) -> str:
    return cwd[4:] if cwd.startswith("\\\\?\\") else cwd


@dataclass
class Chat:
    id: str
    name: str
    cwd: str
    updated_at: int
    archived: bool
    source: str


def list_chats(include_archived: bool = False) -> List[Chat]:
    names: Dict[str, str] = {}
    index = CODEX_HOME / "session_index.jsonl"
    try:
        for line in index.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
                if row.get("thread_name"):
                    names[row["id"]] = row["thread_name"]  # last entry wins
            except ValueError:
                continue
    except OSError:
        pass
    chats = []
    with _ro(CODEX_HOME / "state_5.sqlite") as conn:
        rows = conn.execute(
            "select id, title, cwd, updated_at, archived, source from threads "
            + ("" if include_archived else "where archived = 0 ")
            + "order by updated_at desc"
        ).fetchall()
    for r in rows:
        title = names.get(r["id"]) or " ".join((r["title"] or "").split())[:90] or r["id"]
        chats.append(Chat(r["id"], title, clean_cwd(r["cwd"]), r["updated_at"], bool(r["archived"]), r["source"]))
    return chats


# --------------------------------------------------------------------------- watcher
class Watcher:
    """Polls Codex logs and runs scheduled resumes.  Thread-safe via self.lock."""

    def __init__(self, log_cb: Optional[Callable[[str], None]] = None):
        self.lock = threading.RLock()
        self.cfg = load_config()
        self.log_cb = log_cb
        self.codex_exe: Optional[str] = None
        self.started = False  # True once codex.exe lookup has run
        self.cycle_error: Optional[str] = None  # last polling error, cleared by a good cycle
        self.running: Dict[str, subprocess.Popen] = {}
        self._room_reason = ""  # last reason for not closing the Codex app (logged once)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        APP_DIR.mkdir(parents=True, exist_ok=True)
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        # jobs left "running" by a previous instance can't be tracked any more; Codex may still finish
        # them, so resolve_interrupted_jobs() checks its turn history before calling them an error
        for job in self.cfg["jobs"].values():
            if job.get("status") == "running":
                job["status"] = "failed"
                job["note"] = INTERRUPTED_NOTE

    # ---- logging / persistence
    def log(self, msg: str) -> None:
        line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
        try:
            with LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
        if self.log_cb:
            self.log_cb(line)

    def save(self) -> None:
        with self.lock:
            save_config(self.cfg)

    # ---- lifecycle
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        self.codex_exe = find_codex_exe(self.cfg.get("codex_path", ""))
        self.started = True
        self.log(f"watcher started; codex = {self.codex_exe or 'NOT FOUND'}")
        while not self._stop.is_set():
            try:
                self.cycle()
                self.cycle_error = None
            except Exception as exc:  # keep the watcher alive whatever happens
                if self.cycle_error != repr(exc):
                    self.log(f"error in polling cycle: {exc!r}")
                self.cycle_error = repr(exc)
            self._wake.wait(self.seconds_until_next_check())
            self._wake.clear()

    # ---- one polling cycle
    def cycle(self, now: Optional[datetime] = None) -> None:
        now = now or datetime.now()
        self.scan_limit_errors(now)
        self.scan_turn_errors()
        self.cancel_resolved_jobs()
        self.resolve_interrupted_jobs()
        if not self.cfg.get("paused"):
            self.run_due_jobs(now)
        self.reopen_codex_if_done()
        self.save()

    def scan_limit_errors(self, now: datetime) -> None:
        db = CODEX_HOME / "logs_2.sqlite"
        if not db.exists():
            return
        with _ro(db) as conn:
            max_id = conn.execute("select max(id) from logs").fetchone()[0] or 0
            last = self.cfg.get("last_log_id")
            if last is None or last > max_id:  # first run, or log db was rotated
                since = int(time.time()) - INITIAL_LOOKBACK_HOURS * 3600
                row = conn.execute("select min(id) from logs where ts >= ?", (since,)).fetchone()
                last = (row[0] or max_id + 1) - 1
            rows = conn.execute(
                "select id, ts, thread_id, feedback_log_body from logs "
                "where id > ? and id <= ? and feedback_log_body like ? order by id",
                (last, max_id, f"%{LIMIT_MARKER}%"),
            ).fetchall()
        with self.lock:
            self.cfg["last_log_id"] = max_id
            for r in rows:
                body = r["feedback_log_body"] or ""
                tid = r["thread_id"]
                if not tid:
                    m = THREAD_IN_BODY_RE.search(body)
                    tid = m.group(1) if m else None
                if not tid:
                    continue
                err_dt = datetime.fromtimestamp(r["ts"])
                reset = parse_reset_time(body, err_dt) or (err_dt + timedelta(minutes=30))
                self.register_limit(tid, err_dt, reset, source="app")

    def scan_turn_errors(self) -> None:
        """Usage-limit errors recorded as failed turns (desktop app and command line, Windows and Linux)."""
        db = CODEX_HOME / "thread_history_1.sqlite"
        if not db.exists():
            return
        with _ro(db) as conn:
            last = self.cfg.get("last_turn_ts")
            if last is None:
                last = int(time.time()) - INITIAL_LOOKBACK_HOURS * 3600
            rows = conn.execute(
                "select thread_id, completed_at, error_json from thread_turns "
                "where status = 'failed' and completed_at >= ? and error_json like '%usageLimitExceeded%' "
                "order by completed_at", (last,),
            ).fetchall()
            newest = conn.execute("select max(completed_at) from thread_turns").fetchone()[0]
        with self.lock:
            self.cfg["last_turn_ts"] = max(last, newest or 0)
            latest = {r["thread_id"]: r for r in rows}  # several failed tries in a row: the last one counts
            for r in latest.values():
                tid = r["thread_id"]
                if tid in self.running:
                    continue  # our own resume: its output is checked when it ends
                try:
                    body = json.loads(r["error_json"]).get("message", "")
                except (ValueError, AttributeError):
                    body = r["error_json"] or ""
                err_dt = datetime.fromtimestamp(r["completed_at"])
                reset = parse_reset_time(body, err_dt) or (err_dt + timedelta(minutes=30))
                self.register_limit(tid, err_dt, reset, source="turn")

    def register_limit(self, tid: str, err_dt: datetime, reset: datetime, source: str) -> None:
        with self.lock:
            job = self.cfg["jobs"].get(tid, {})
            # already known: the same error can be seen in both databases, a few seconds apart
            if job.get("error_ts", 0) >= err_dt.timestamp() - 10 and job.get("status") != "running":
                return
            job.update({
                "error_ts": int(err_dt.timestamp()),
                "reset_at": reset.isoformat(timespec="minutes"),
                "status": "pending" if job.get("status") != "running" else "running",
                "note": "", "retry_at": None, "quick_since": None, "attempts": 0, "codex_closed": False,
            })
            self.cfg["jobs"][tid] = job
            enabled = chat_settings(self.cfg, tid)["enabled"]
            self.log(f"usage limit detected ({source}) on chat {tid[:8]}: resets at {fmt_dt(job['reset_at'])}"
                     + ("" if enabled else " [auto-resume is off for this chat]"))

    def resolve_interrupted_jobs(self) -> None:
        """A resume cut off by closing the app keeps running in Codex: look at the turn it made."""
        turns_db = CODEX_HOME / "thread_history_1.sqlite"
        with self.lock:
            jobs = {t: j for t, j in self.cfg["jobs"].items()
                    if j.get("status") == "failed" and j.get("note") in (INTERRUPTED_NOTE, STILL_RUNNING_NOTE)}
        if not jobs or not turns_db.exists():
            return
        found = {}
        with _ro(turns_db) as conn:
            for tid, job in jobs.items():
                start = job.get("run_start_ts")
                if not start:  # jobs saved before run_start_ts existed: minute precision
                    try:
                        start = int(datetime.fromisoformat(job["started_at"]).timestamp())
                    except (KeyError, TypeError, ValueError):
                        continue
                # the resume's own turn starts within seconds of the launch
                row = conn.execute(
                    "select status, completed_at from thread_turns where thread_id = ? "
                    "and started_at between ? and ? order by started_at limit 1",
                    (tid, start - 5, start + 120)).fetchone()
                if row:
                    found[tid] = row
        for tid, row in found.items():
            with self.lock:
                job = self.cfg["jobs"][tid]
                if job.get("status") != "failed" or tid in self.running:
                    continue
                if row["status"] == "completed":
                    end = datetime.fromtimestamp(row["completed_at"]) if row["completed_at"] else datetime.now()
                    job.update({"status": "done", "note": "resumed (finished while the app was closed)",
                                "finished_at": end.isoformat(timespec="minutes"), "retry_at": None, "quick_since": None})
                    chat = self.cfg["chats"].get(tid)
                    if chat and chat.get("once") and chat.get("enabled") and not job.get("manual"):
                        chat["enabled"] = False
                    msg = "resume finished in Codex while the app was closed"
                elif row["status"] == "inProgress":
                    if job.get("note") == STILL_RUNNING_NOTE:
                        continue
                    job["note"] = STILL_RUNNING_NOTE
                    msg = "resume still running in Codex (app was restarted)"
                else:
                    continue
            self.log(f"chat {tid[:8]}: {msg}")

    def cancel_resolved_jobs(self) -> None:
        """A new turn after the error (not one of our resumes) means the user resumed by hand:
        a scheduled resume is not needed any more, and a failed one is no longer an error."""
        with self.lock:
            jobs = {t: j for t, j in self.cfg["jobs"].items() if j.get("status") in ("pending", "failed")}
        if not jobs:
            return
        after = {}  # turns started after this are not ours
        for tid, job in jobs.items():
            start = job.get("run_start_ts")
            if not start and job.get("status") == "failed" and job.get("started_at"):
                try:
                    start = int(datetime.fromisoformat(job["started_at"]).timestamp())
                except ValueError:
                    start = None
            # our own resume makes its turn within seconds; run_end_ts is missing if the app was closed meanwhile
            ours = (start + 120) if start and job.get("status") == "failed" else 0
            after[tid] = max(job.get("error_ts", 0), job.get("run_end_ts") or 0, ours) + 5
        resolved = set()
        logs_db, turns_db = CODEX_HOME / "logs_2.sqlite", CODEX_HOME / "thread_history_1.sqlite"
        if logs_db.exists():
            with _ro(logs_db) as conn:
                for tid in jobs:
                    if conn.execute(
                        "select 1 from logs where thread_id = ? and ts > ? "
                        "and feedback_log_body like '%op.dispatch.turn_input%' "
                        "and feedback_log_body not like ? limit 1",
                        (tid, after[tid], f"%{LIMIT_MARKER}%"),
                    ).fetchone():
                        resolved.add(tid)
        if turns_db.exists():
            with _ro(turns_db) as conn:
                for tid in jobs:
                    if conn.execute("select 1 from thread_turns where thread_id = ? and started_at > ? limit 1",
                                    (tid, after[tid])).fetchone():
                        resolved.add(tid)
        for tid in resolved:
            with self.lock:
                job = jobs[tid]
                if tid in self.running or job.get("status") not in ("pending", "failed"):
                    continue
                was = job["status"]
                job["status"] = "done"
                job["note"] = "resumed manually"
            self.log(f"chat {tid[:8]}: new turn seen in Codex, "
                     + ("scheduled resume cancelled" if was == "pending" else "failed resume cleared"))

    def seconds_until_next_check(self) -> float:
        """Poll interval, shortened so a due resume starts on time (to the second)."""
        wait = max(10, int(self.cfg.get("poll_seconds", 60)))
        now = datetime.now()
        with self.lock:
            for tid, job in self.cfg["jobs"].items():
                if job.get("status") == "pending" and chat_settings(self.cfg, tid)["enabled"] and tid not in self.running:
                    wait = min(wait, (self.planned_run(tid, job) - now).total_seconds())
        return max(1.0, wait)

    def planned_run(self, tid: str, job: dict) -> datetime:
        chat = chat_settings(self.cfg, tid)
        base = datetime.fromisoformat(job["reset_at"])
        if job.get("retry_at"):
            base = max(base, datetime.fromisoformat(job["retry_at"]))
        return next_allowed(base, chat)

    def run_due_jobs(self, now: datetime) -> None:
        with self.lock:
            due = [
                tid for tid, job in self.cfg["jobs"].items()
                if job.get("status") == "pending"
                and chat_settings(self.cfg, tid)["enabled"]
                and tid not in self.running
                and self.planned_run(tid, job) <= now
            ]
        locked = [t for t in due if self.cfg["jobs"][t].get("note") == LOCKED_NOTE]
        if locked and not self._make_room(locked, now):
            due = [t for t in due if t not in locked]
        for tid in due:
            self.launch_resume(tid)

    def _make_room(self, locked: List[str], now: datetime) -> bool:
        """Chats kept busy by the Codex app are due. Close the app if allowed and safe; False = wait."""
        if not (IS_WINDOWS and self.cfg.get("close_codex_app")) or self.cfg.get("reopen_codex_app"):
            return True  # option off (just retry), or the app is already closed by us
        if all(self.cfg["jobs"][t].get("codex_closed") for t in locked):
            return True  # closing it did not help these chats before: just retry
        app = codex_app_windows()
        if not app:
            return True  # the app is not running (any more): try again
        idle = user_idle_seconds() if self.cfg.get("pc_idle_check") else None
        reason = ("our other resumes are running" if self.running
                  else "Codex is working" if codex_busy(idle_seconds=60 * timing(self.cfg, "codex_idle_minutes"))
                  else "the PC is in use" if idle is not None and idle < 60 * timing(self.cfg, "pc_idle_minutes")
                  else "")
        if reason:
            with self.lock:
                for t in locked:
                    self.cfg["jobs"][t]["retry_at"] = (now + BUSY_RETRY).isoformat(timespec="seconds")
            if reason != self._room_reason:  # retried every minute: log only when the reason changes
                self.log(f"not closing the Codex app now ({reason}); trying again every minute")
            self._room_reason = reason
            return False
        self._room_reason = ""
        app_id = codex_app_id(app[0][1])
        self.log("closing the Codex app to resume " + ", ".join(t[:8] for t in locked))
        ok = close_codex_app()
        with self.lock:
            self.cfg["reopen_codex_app"] = app_id
            for t in locked:
                self.cfg["jobs"][t]["codex_closed"] = True
            self.save()
        if not ok:
            self.log("the Codex app did not close")
        return True

    def reopen_codex_if_done(self) -> None:
        """Reopen the Codex app we closed, once our resumes have finished."""
        app_id = self.cfg.get("reopen_codex_app")
        if not app_id or self.running:
            return
        with self.lock:
            self.cfg["reopen_codex_app"] = None
            self.save()
        if codex_app_windows():
            return  # the user opened it already
        try:
            open_codex_app(app_id)
            self.log("Codex app reopened")
        except OSError as exc:
            self.log(f"could not reopen the Codex app: {exc}")

    # ---- resume execution
    def launch_resume(self, tid: str, manual: bool = False) -> bool:
        if not self.codex_exe:
            self.codex_exe = find_codex_exe(self.cfg.get("codex_path", ""))
            if not self.codex_exe:
                self.log("codex not found: cannot resume")
                return False
        with self.lock:
            if tid in self.running:
                return False
            chat = chat_settings(self.cfg, tid)
            cwd = self._thread_cwd(tid)
            cmd = [self.codex_exe, "exec", "resume", "-c", 'approval_policy="never"', "--skip-git-repo-check"]
            if self.cfg.get("bypass_sandbox"):
                cmd.append("--dangerously-bypass-approvals-and-sandbox")
            cmd += [tid, chat.get("prompt") or DEFAULT_PROMPT]
            out_path = RUNS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{tid[:8]}.log"
            fh = out_path.open("wb")
            try:
                proc = subprocess.Popen(
                    cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW,
                )
            except OSError as exc:
                fh.close()
                self.log(f"failed to start resume for chat {tid[:8]}: {exc}")
                return False
            job = self.cfg["jobs"].setdefault(tid, {"error_ts": int(time.time()), "reset_at": datetime.now().isoformat(timespec="minutes")})
            job.update({"status": "running", "started_at": datetime.now().isoformat(timespec="minutes"),
                        "run_start_ts": int(time.time()),
                        "run_log": str(out_path), "note": "manual" if manual else "",
                        "manual": manual})
            job["attempts"] = job.get("attempts", 0) + 1
            self.running[tid] = proc
            self.save()
        self.log(f"resume started for chat {tid[:8]} (folder {cwd})")
        threading.Thread(target=self._wait_resume, args=(tid, proc, fh, out_path), daemon=True).start()
        return True

    def _thread_cwd(self, tid: str) -> str:
        try:
            with _ro(CODEX_HOME / "state_5.sqlite") as conn:
                row = conn.execute("select cwd from threads where id = ?", (tid,)).fetchone()
            if row and Path(clean_cwd(row["cwd"])).is_dir():
                return clean_cwd(row["cwd"])
        except sqlite3.Error:
            pass
        return str(Path.home())

    def _wait_resume(self, tid: str, proc: subprocess.Popen, fh, out_path: Path) -> None:
        code = proc.wait()
        fh.close()
        text = out_path.read_bytes().decode("utf-8", errors="replace")
        now = datetime.now()
        with self.lock:
            self.running.pop(tid, None)
            job = self.cfg["jobs"].get(tid, {})
            job["run_end_ts"] = int(time.time())  # turns up to now are ours, not a manual resume
            if WRITER_CONFLICT in text:
                # refused before anything was sent: wait, without using up an attempt
                first = job.get("note") != LOCKED_NOTE
                job.update({"status": "pending", "note": LOCKED_NOTE, "attempts": max(0, job.get("attempts", 1) - 1),
                            "retry_at": (now + BUSY_RETRY).isoformat(timespec="seconds")})
                if first:
                    hint = ("the Codex app will be closed and reopened" if IS_WINDOWS and self.cfg.get("close_codex_app")
                            else "close the Codex app to let it resume")
                    self.log(f"chat {tid[:8]} is blocked by the Codex app: retrying every minute ({hint})")
            elif LIMIT_MARKER in text:
                reset = parse_reset_time(text, now) or (now + timedelta(minutes=30))
                job.update({"status": "pending", "error_ts": int(now.timestamp()), "attempts": 0,
                            "reset_at": reset.isoformat(timespec="minutes")})
                if reset <= now + timedelta(minutes=1):
                    # announced time reached (or about to be) but the limit is not lifted yet
                    if not job.get("quick_since"):  # the key exists with None on a new job
                        job["quick_since"] = now.isoformat(timespec="seconds")
                    first = datetime.fromisoformat(job["quick_since"])
                    delay = QUICK_RETRY if now - first < QUICK_RETRY_WINDOW else SLOW_RETRY
                    job["retry_at"] = (now + delay).isoformat(timespec="seconds")
                    job["note"] = f"limit not lifted yet, retrying in {int(delay.total_seconds())} s"
                    self.log(f"chat {tid[:8]}: limit not lifted yet, retrying at {datetime.fromisoformat(job['retry_at']):%H:%M:%S}")
                else:
                    job.update({"retry_at": None, "quick_since": None, "note": "limit still active"})
                    self.log(f"chat {tid[:8]}: limit still active, next attempt at {fmt_dt(job['reset_at'])}")
            elif code == 0:
                job.update({"status": "done", "finished_at": now.isoformat(timespec="minutes"), "note": "resumed",
                            "retry_at": None, "quick_since": None})
                self.log(f"chat {tid[:8]}: resume completed")
                chat = self.cfg["chats"].get(tid)
                if chat and chat.get("once") and chat.get("enabled") and not job.get("manual"):
                    chat["enabled"] = False
                    self.log(f"chat {tid[:8]}: auto-resume turned off (set to resume only once)")
            else:
                attempts = job.get("attempts", 1)
                if attempts < 3:
                    job.update({"status": "pending", "retry_at": (now + timedelta(minutes=10)).isoformat(timespec="minutes"),
                                "note": f"error (exit {code}), retrying in 10 min"})
                else:
                    job.update({"status": "failed", "note": f"error (exit {code}) after {attempts} attempts"})
                tail = " | ".join(text.strip().splitlines()[-3:])
                self.log(f"chat {tid[:8]}: exit {code}: {tail[:300]}")
            self.save()
        if self.cfg.get("reopen_codex_app"):
            self.wake()

    # ---- GUI helpers
    def cancel_job(self, tid: str) -> None:
        with self.lock:
            job = self.cfg["jobs"].get(tid)
            if job and job.get("status") in ("pending", "failed"):  # also clears a failure
                job["status"] = "cancelled"
                job["note"] = "cancelled"
                self.save()

    def errors(self) -> List[str]:
        """Problems that need the user's attention (they turn the robot icon red)."""
        out = []
        if self.started and not self.codex_exe:
            out.append("Codex not found, chats cannot be resumed")
        if self.cycle_error:
            out.append(f"cannot read the Codex logs: {self.cycle_error}")
        with self.lock:
            for tid, job in self.cfg["jobs"].items():
                if job.get("status") == "failed" and job.get("note") != STILL_RUNNING_NOTE \
                        and chat_settings(self.cfg, tid)["enabled"]:
                    out.append(f"resume failed for chat {tid[:8]}: {job.get('note', '')}")
        return out

    def notices(self) -> List[str]:
        """Things worth knowing that are not errors (shown in the top bar, the icon stays normal)."""
        with self.lock:
            busy = [t for t, j in self.cfg["jobs"].items() if j.get("status") == "pending"
                    and j.get("note") == LOCKED_NOTE and chat_settings(self.cfg, t)["enabled"]]
        if not busy:
            return []
        what = f"chat {busy[0][:8]}" + (f" (+{len(busy) - 1} more)" if len(busy) > 1 else "")
        return [f"{what} is blocked by the Codex app, close Codex to let it resume"]

    def describe(self, tid: str) -> str:
        with self.lock:
            job = self.cfg["jobs"].get(tid)
            if not job:
                return ""
            st = job.get("status")
            if st == "running" or tid in self.running:
                return f"running (since {fmt_dt(job.get('started_at'))})"
            if st == "pending":
                if not chat_settings(self.cfg, tid)["enabled"]:
                    return f"limit hit, resets {fmt_dt(job['reset_at'])} (auto-resume off)"
                when = self.planned_run(tid, job).isoformat(timespec="minutes")
                extra = " [paused]" if self.cfg.get("paused") else ""
                return f"resumes at {fmt_dt(when)}{extra}" + (f" - {job['note']}" if job.get("note") else "")
            if st == "done":
                return f"done: {job.get('note', '')} {fmt_dt(job.get('finished_at'))}".strip()
            if st == "failed" and job.get("note") == STILL_RUNNING_NOTE:
                return STILL_RUNNING_NOTE
            if st == "failed":
                return f"failed: {job.get('note', '')}"
            if st == "cancelled":
                return "cancelled"
            return st or ""


# --------------------------------------------------------------------------- the Codex app (Windows)
def _windows_processes() -> List[tuple]:
    """(pid, executable path) of the processes this user can see."""
    import ctypes
    from ctypes import wintypes
    psapi, kernel32 = ctypes.WinDLL("psapi"), ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    pids = (wintypes.DWORD * 4096)()
    size = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(size)):
        return []
    out = []
    for pid in pids[:size.value // ctypes.sizeof(wintypes.DWORD)]:
        h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(wintypes.HANDLE(h), 0, buf, ctypes.byref(n)):
            out.append((pid, buf.value))
        kernel32.CloseHandle(wintypes.HANDLE(h))
    return out


CODEX_PACKAGE_RE = re.compile(r"\\WindowsApps\\(OpenAI\.Codex)_[^\\]*_([a-z0-9]{13})\\", re.I)


def codex_app_windows() -> List[tuple]:
    """(pid, path) of the Codex desktop app's own windows process (not codex.exe, not our resumes)."""
    if not IS_WINDOWS:
        return []
    return [(pid, path) for pid, path in _windows_processes()
            if CODEX_PACKAGE_RE.search(path) and not path.lower().endswith("\\codex.exe")]


def codex_app_id(path: str) -> Optional[str]:
    """Start-menu app id of the package, e.g. OpenAI.Codex_2p2nqsd0c76g0!App."""
    m = CODEX_PACKAGE_RE.search(path)
    return f"{m.group(1)}_{m.group(2)}!App" if m else None


def close_codex_app(timeout: float = 8) -> bool:
    """Ask the Codex app to close, then force it: its X button only hides it next to the clock."""
    procs = codex_app_windows()
    for pid, _ in procs:
        subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)
    end = time.time() + timeout
    while time.time() < end:
        if not codex_app_windows():
            return True
        time.sleep(1)
    for pid, _ in codex_app_windows():
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)
    time.sleep(2)
    return not codex_app_windows()


def open_codex_app(app_id: str) -> None:
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"], creationflags=CREATE_NO_WINDOW)


def user_idle_seconds() -> Optional[float]:
    """Seconds since the last keyboard or mouse input on this PC (None where it cannot be read)."""
    if not IS_WINDOWS:
        return None
    import ctypes
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000  # both wrap around after 49.7 days


def codex_busy(now: Optional[float] = None, idle_seconds: int = 120) -> bool:
    """True if any chat is working or was active in the last idle_seconds."""
    now = now or time.time()
    since = now - idle_seconds
    turns_db, logs_db = CODEX_HOME / "thread_history_1.sqlite", CODEX_HOME / "logs_2.sqlite"
    if turns_db.exists():
        with _ro(turns_db) as conn:
            if conn.execute("select 1 from thread_turns where started_at > ? or completed_at > ? limit 1",
                            (since, since)).fetchone():
                return True
            # a turn still in progress counts only if it is the newest of its chat (older ones can be stale)
            if conn.execute(
                    "select 1 from thread_turns t where status = 'inProgress' and started_at > ? and started_at = "
                    "(select max(started_at) from thread_turns u where u.thread_id = t.thread_id) limit 1",
                    (now - 6 * 3600,)).fetchone():
                return True
    if logs_db.exists():
        with _ro(logs_db) as conn:
            if conn.execute("select 1 from logs where ts > ? and thread_id is not null limit 1", (since,)).fetchone():
                return True
    return False


# --------------------------------------------------------------------------- autostart
if IS_WINDOWS:  # a shortcut in the Startup folder
    STARTUP_DIR = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    SHORTCUT = STARTUP_DIR / "Codex Auto-Resume.lnk"
else:  # Linux: a .desktop file in ~/.config/autostart (GNOME, KDE, Xfce, ...)
    STARTUP_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart"
    SHORTCUT = STARTUP_DIR / "codex-auto-resume.desktop"


def autostart_enabled() -> bool:
    return SHORTCUT.exists()


def set_autostart(enabled: bool, script: Path) -> None:
    if not enabled:
        SHORTCUT.unlink(missing_ok=True)
        return
    if not IS_WINDOWS:
        STARTUP_DIR.mkdir(parents=True, exist_ok=True)
        SHORTCUT.write_text(
            "[Desktop Entry]\nType=Application\nName=Codex Auto-Resume\n"
            "Comment=Resume Codex chats when the usage limit resets\n"
            f'Exec="{sys.executable}" "{script}" --minimized\n'
            f"Icon={script.parent / 'assets' / 'robot.png'}\n"
            "Terminal=false\nX-GNOME-Autostart-enabled=true\n", encoding="utf-8")
        return
    pyw = Path(sys.executable).with_name("pythonw.exe")
    target = str(pyw if pyw.exists() else sys.executable)
    env = dict(os.environ, CAR_LNK=str(SHORTCUT), CAR_TARGET=target,
               CAR_ARGS=f'"{script}" --minimized', CAR_WD=str(script.parent),
               CAR_ICON=f"{script.parent / 'assets' / 'robot.ico'},0")
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:CAR_LNK);"
          "$s.TargetPath=$env:CAR_TARGET;$s.Arguments=$env:CAR_ARGS;"
          "$s.WorkingDirectory=$env:CAR_WD;$s.IconLocation=$env:CAR_ICON;$s.Description='Codex Auto-Resume';$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, check=True,
                   capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
