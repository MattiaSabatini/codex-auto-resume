# Codex Auto-Resume
# Copyright (C) 2026 Mattia Sabatini
# SPDX-License-Identifier: GPL-3.0-or-later
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY.
# See the LICENSE file for details.

import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import car_core as core  # noqa: E402


REF = datetime(2026, 12, 7, 12, 55)


def test_short_time_today():
    msg = "You've hit your usage limit. ... or try again at 1:58 PM."
    assert core.parse_reset_time(msg, REF) == datetime(2026, 12, 7, 13, 58)


def test_short_time_rolls_to_tomorrow():
    msg = "try again at 9:05 AM."
    assert core.parse_reset_time(msg, REF) == datetime(2026, 12, 8, 9, 5)


def test_long_time_with_ordinal():
    msg = "try again at Dec 7th, 2026 1:42 AM."
    assert core.parse_reset_time(msg, REF) == datetime(2026, 12, 7, 1, 42)
    msg = "try again at Jan 1st, 2027 12:13 AM."
    assert core.parse_reset_time(msg, REF) == datetime(2027, 1, 1, 0, 13)


def test_unparsable():
    assert core.parse_reset_time("nothing here", REF) is None


def test_window_same_day():
    chat = dict(core.DEFAULT_CHAT, window_enabled=True, window_start="08:00", window_end="23:00")
    assert core.next_allowed(datetime(2026, 12, 7, 13, 0), chat) == datetime(2026, 12, 7, 13, 0)
    assert core.next_allowed(datetime(2026, 12, 7, 23, 30), chat) == datetime(2026, 12, 8, 8, 0)
    assert core.next_allowed(datetime(2026, 12, 7, 3, 0), chat) == datetime(2026, 12, 7, 8, 0)


def test_window_over_midnight():
    chat = dict(core.DEFAULT_CHAT, window_enabled=True, window_start="22:00", window_end="06:00")
    assert core.next_allowed(datetime(2026, 12, 7, 23, 0), chat) == datetime(2026, 12, 7, 23, 0)
    assert core.next_allowed(datetime(2026, 12, 7, 2, 0), chat) == datetime(2026, 12, 7, 2, 0)
    assert core.next_allowed(datetime(2026, 12, 7, 13, 0), chat) == datetime(2026, 12, 7, 22, 0)


def test_window_disabled():
    chat = dict(core.DEFAULT_CHAT, window_enabled=False, window_start="08:00", window_end="09:00")
    assert core.next_allowed(datetime(2026, 12, 7, 13, 0), chat) == datetime(2026, 12, 7, 13, 0)


def test_time_just_passed_is_still_today():
    # Codex may still print "1:58 PM" at 13:59:10; that is today, not tomorrow
    assert core.parse_reset_time("try again at 1:58 PM.", datetime(2026, 12, 7, 13, 59, 10)) == datetime(2026, 12, 7, 13, 58)


class _FakeProc:
    def __init__(self, code):
        self.code = code

    def wait(self):
        return self.code


def _run_finished(tmp_path, monkeypatch, output, code=1, job=None):
    monkeypatch.setattr(core, "APP_DIR", tmp_path)
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(core, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(core, "LOG_PATH", tmp_path / "w.log")
    w = core.Watcher()
    tid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    w.cfg["chats"][tid] = {"enabled": True}
    w.cfg["jobs"][tid] = dict(job or {"status": "running", "reset_at": "2026-12-07T13:58", "error_ts": 0, "attempts": 1})
    out = tmp_path / "run.log"
    out.write_text(output, encoding="utf-8")
    w._wait_resume(tid, _FakeProc(code), open(tmp_path / "dummy", "wb"), out)
    return w, tid


def test_resume_runs_exactly_at_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    w = core.Watcher.__new__(core.Watcher)
    w.cfg = core.load_config()
    job = {"status": "pending", "reset_at": "2026-12-07T13:58"}
    assert w.planned_run("x", job) == datetime(2026, 12, 7, 13, 58)


def test_limit_not_lifted_retries_in_10s(tmp_path, monkeypatch):
    now = datetime.now().replace(second=0, microsecond=0)
    msg = f"ERROR: You've hit your usage limit. ... try again at {now:%I:%M %p}."
    w, tid = _run_finished(tmp_path, monkeypatch, msg)
    job = w.cfg["jobs"][tid]
    assert job["status"] == "pending"
    delay = (datetime.fromisoformat(job["retry_at"]) - datetime.now()).total_seconds()
    assert 5 <= delay <= 11
    assert w.planned_run(tid, job) == datetime.fromisoformat(job["retry_at"])


def test_limit_not_lifted_on_a_detected_job(tmp_path, monkeypatch):
    # a job made by register_limit has the key quick_since set to None
    now = datetime.now().replace(second=0, microsecond=0)
    msg = f"ERROR: You've hit your usage limit. ... try again at {now:%I:%M %p}."
    job = {"status": "running", "reset_at": f"{now:%Y-%m-%dT%H:%M}", "error_ts": 0, "attempts": 1,
           "note": "", "retry_at": None, "quick_since": None}
    w, tid = _run_finished(tmp_path, monkeypatch, msg, job=job)
    job = w.cfg["jobs"][tid]
    assert job["status"] == "pending" and job["quick_since"] and job["retry_at"]


def test_limit_with_later_time_waits_for_it(tmp_path, monkeypatch):
    msg = "ERROR: You've hit your usage limit. ... try again at Dec 31st, 2099 1:00 PM."
    w, tid = _run_finished(tmp_path, monkeypatch, msg)
    job = w.cfg["jobs"][tid]
    assert job["retry_at"] is None
    assert w.planned_run(tid, job) == datetime(2099, 12, 31, 13, 0)


def test_success_marks_done(tmp_path, monkeypatch):
    w, tid = _run_finished(tmp_path, monkeypatch, "all good", code=0)
    assert w.cfg["jobs"][tid]["status"] == "done"


def _run_once(tmp_path, monkeypatch, output, code, manual=False):
    job = {"status": "running", "reset_at": "2026-12-07T13:58", "error_ts": 0, "attempts": 1, "manual": manual}
    monkeypatch.setattr(core, "APP_DIR", tmp_path)
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(core, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(core, "LOG_PATH", tmp_path / "w.log")
    w = core.Watcher()
    tid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    w.cfg["chats"][tid] = {"enabled": True, "once": True}
    w.cfg["jobs"][tid] = job
    out = tmp_path / "run.log"
    out.write_text(output, encoding="utf-8")
    w._wait_resume(tid, _FakeProc(code), open(tmp_path / "dummy", "wb"), out)
    return w.cfg["chats"][tid]["enabled"]


def test_once_turns_off_after_successful_auto_resume(tmp_path, monkeypatch):
    assert _run_once(tmp_path, monkeypatch, "done", 0) is False


def test_once_stays_on_while_limit_still_active(tmp_path, monkeypatch):
    assert _run_once(tmp_path, monkeypatch, "You've hit your usage limit ... try again at Dec 31st, 2099 1:00 PM.", 1) is True


def test_once_stays_on_after_manual_resume_now(tmp_path, monkeypatch):
    assert _run_once(tmp_path, monkeypatch, "done", 0, manual=True) is True


# ----------------------------------------------------------------------------- thread_turns (Windows and Linux)
TID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
LIMIT_JSON = json.dumps({"message": "You\u2019ve hit your usage limit. Upgrade to Pro, or try again at 6:59 PM.",
                         "codexErrorInfo": "usageLimitExceeded"})


def _turns_watcher(tmp_path, monkeypatch, turns):
    """turns: (turn_id, status, started_at, completed_at, error_json)"""
    home = tmp_path / "codex"
    home.mkdir()
    with sqlite3.connect(home / "thread_history_1.sqlite") as c:
        c.execute("create table thread_turns (thread_id text, turn_id text, rollout_ordinal int, status text, "
                  "error_json text, started_at int, completed_at int)")
        for i, (turn, status, started, completed, err) in enumerate(turns):
            c.execute("insert into thread_turns values (?,?,?,?,?,?,?)", (TID, turn, i, status, err, started, completed))
    monkeypatch.setattr(core, "CODEX_HOME", home)
    monkeypatch.setattr(core, "APP_DIR", tmp_path)
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(core, "LOG_PATH", tmp_path / "w.log")
    w = core.Watcher()
    w.cfg["chats"][TID] = {"enabled": True}
    return w


def test_limit_found_in_failed_turn(tmp_path, monkeypatch):
    now = int(time.time())
    w = _turns_watcher(tmp_path, monkeypatch, [("t1", "completed", now - 300, now - 200, None),
                                               ("t2", "failed", now - 60, now - 59, LIMIT_JSON)])
    w.scan_turn_errors()
    job = w.cfg["jobs"][TID]
    assert job["status"] == "pending" and job["reset_at"].endswith("18:59")
    assert w.cfg["last_turn_ts"] == now - 59
    w.cfg["jobs"][TID]["note"] = "kept"
    w.scan_turn_errors()  # seen again: not registered twice
    assert w.cfg["jobs"][TID]["note"] == "kept"


def test_new_turn_after_limit_means_resumed_by_hand(tmp_path, monkeypatch):
    now = int(time.time())
    w = _turns_watcher(tmp_path, monkeypatch, [("t2", "failed", now - 600, now - 599, LIMIT_JSON),
                                               ("t3", "completed", now - 100, now - 90, None)])
    w.scan_turn_errors()
    w.cancel_resolved_jobs()
    assert w.cfg["jobs"][TID]["status"] == "done" and w.cfg["jobs"][TID]["note"] == "resumed manually"


def test_own_failed_resume_is_not_a_manual_resume(tmp_path, monkeypatch):
    now = int(time.time())
    w = _turns_watcher(tmp_path, monkeypatch, [("t2", "failed", now - 600, now - 599, LIMIT_JSON),
                                               ("t3", "failed", now - 100, now - 99, '{"message": "network error"}')])
    w.scan_turn_errors()
    w.cfg["jobs"][TID].update(status="pending", run_end_ts=now - 98)  # t3 was our resume, it failed
    w.cancel_resolved_jobs()
    assert w.cfg["jobs"][TID]["status"] == "pending"


def _restarted_watcher(tmp_path, monkeypatch, turns, job, chat=None):
    """The app was closed while a resume was running, then started again."""
    (tmp_path / "config.json").write_text(json.dumps({"jobs": {TID: job}}), encoding="utf-8")
    w = _turns_watcher(tmp_path, monkeypatch, turns)
    if chat:
        w.cfg["chats"][TID].update(chat)
    return w


def test_resume_finished_while_app_was_closed(tmp_path, monkeypatch):
    now = int(time.time())
    job = {"status": "running", "started_at": "2026-12-07T19:00", "run_start_ts": now - 600, "error_ts": now - 700}
    w = _restarted_watcher(tmp_path, monkeypatch, [("r1", "completed", now - 598, now - 100, None)], job, {"once": True})
    assert w.cfg["jobs"][TID]["status"] == "failed"  # what the restart sees at first
    w.resolve_interrupted_jobs()
    job = w.cfg["jobs"][TID]
    assert job["status"] == "done" and "while the app was closed" in job["note"]
    assert w.errors() == [] and w.cfg["chats"][TID]["enabled"] is False  # "only once" applies too


def test_resume_still_running_in_codex_is_not_an_error(tmp_path, monkeypatch):
    now = int(time.time())
    job = {"status": "running", "started_at": "2026-12-07T19:00", "run_start_ts": now - 60, "error_ts": now - 700}
    w = _restarted_watcher(tmp_path, monkeypatch, [("r1", "inProgress", now - 58, None, None)], job)
    w.resolve_interrupted_jobs()
    assert w.errors() == [] and w.describe(TID) == core.STILL_RUNNING_NOTE
    with sqlite3.connect(tmp_path / "codex" / "thread_history_1.sqlite") as c:
        c.execute("update thread_turns set status = 'completed', completed_at = ?", (now,))
    w.resolve_interrupted_jobs()
    assert w.cfg["jobs"][TID]["status"] == "done"


def test_interrupted_resume_without_a_turn_stays_an_error(tmp_path, monkeypatch):
    now = int(time.time())
    job = {"status": "running", "started_at": "2026-12-07T19:00", "run_start_ts": now - 900, "error_ts": now - 1000}
    # only a later turn typed by the user, long after the resume was started
    w = _restarted_watcher(tmp_path, monkeypatch, [("u1", "completed", now - 300, now - 200, None)], job)
    w.resolve_interrupted_jobs()
    assert w.cfg["jobs"][TID]["status"] == "failed" and len(w.errors()) == 1


def test_interrupted_job_saved_by_an_older_version(tmp_path, monkeypatch):
    start = datetime.now().replace(second=0, microsecond=0)
    t = int(start.timestamp())
    job = {"status": "failed", "note": core.INTERRUPTED_NOTE, "started_at": start.isoformat(timespec="minutes"),
           "error_ts": t - 700}
    w = _restarted_watcher(tmp_path, monkeypatch, [("r1", "completed", t + 1, t + 400, None)], job)
    w.resolve_interrupted_jobs()
    assert w.cfg["jobs"][TID]["status"] == "done"


# ---- chat kept busy by the Codex app
CONFLICT = ("ERROR codex_core::session::session: failed to initialize thread persistence: "
            "thread-store conflict: thread x already has an active writer")


def test_busy_chat_waits_without_using_an_attempt(tmp_path, monkeypatch):
    w, tid = _run_finished(tmp_path, monkeypatch, CONFLICT, code=1)
    job = w.cfg["jobs"][tid]
    assert job["status"] == "pending" and job["note"] == core.LOCKED_NOTE and job["attempts"] == 0
    delay = (datetime.fromisoformat(job["retry_at"]) - datetime.now()).total_seconds()
    assert 55 <= delay <= 61
    assert w.errors() == [] and len(w.notices()) == 1


def test_new_limit_starts_a_fresh_count_of_attempts(tmp_path, monkeypatch):
    w = _turns_watcher(tmp_path, monkeypatch, [])
    w.cfg["jobs"][TID] = {"status": "done", "attempts": 1, "error_ts": 0, "reset_at": "2026-12-07T18:59"}
    w.register_limit(TID, datetime.now(), datetime(2099, 1, 1), "turn")
    assert w.cfg["jobs"][TID]["attempts"] == 0


APP = r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1201.5006.0_x64__2p2nqsd0c76g0\app\ChatGPT.exe"


def _due_locked(tmp_path, monkeypatch, option, busy=False, pc_idle=3600):
    w = _turns_watcher(tmp_path, monkeypatch, [])
    w.cfg["close_codex_app"] = option
    w.cfg["jobs"][TID] = {"status": "pending", "reset_at": "2026-12-07T18:59", "retry_at": "2026-12-07T19:05",
                          "note": core.LOCKED_NOTE, "error_ts": 0}
    calls = []
    app = [(1, APP)]
    monkeypatch.setattr(core, "IS_WINDOWS", True)
    monkeypatch.setattr(core, "codex_app_windows", lambda: list(app))
    monkeypatch.setattr(core, "codex_busy", lambda now=None, idle_seconds=120: busy)
    monkeypatch.setattr(core, "user_idle_seconds", lambda: pc_idle)
    monkeypatch.setattr(core, "close_codex_app", lambda timeout=8: (calls.append("close"), app.clear(), True)[-1])
    monkeypatch.setattr(core, "open_codex_app", lambda app_id: calls.append(("open", app_id)))
    monkeypatch.setattr(w, "launch_resume", lambda tid, manual=False: calls.append(("resume", tid)) or True)
    return w, calls


def test_codex_app_closed_then_reopened(tmp_path, monkeypatch):
    w, calls = _due_locked(tmp_path, monkeypatch, option=True)
    w.run_due_jobs(datetime.now())
    assert calls == ["close", ("resume", TID)]
    assert w.cfg["reopen_codex_app"] == "OpenAI.Codex_2p2nqsd0c76g0!App"
    w.reopen_codex_if_done()  # our resume has finished (nothing in w.running)
    assert calls[-1] == ("open", "OpenAI.Codex_2p2nqsd0c76g0!App") and w.cfg["reopen_codex_app"] is None


def test_codex_app_not_closed_while_working(tmp_path, monkeypatch):
    w, calls = _due_locked(tmp_path, monkeypatch, option=True, busy=True)
    w.run_due_jobs(datetime.now())
    assert calls == []
    assert datetime.fromisoformat(w.cfg["jobs"][TID]["retry_at"]) > datetime.now()


def test_option_off_only_retries(tmp_path, monkeypatch):
    w, calls = _due_locked(tmp_path, monkeypatch, option=False)
    w.run_due_jobs(datetime.now())
    assert calls == [("resume", TID)]


def test_codex_app_closed_only_once_per_limit(tmp_path, monkeypatch):
    w, calls = _due_locked(tmp_path, monkeypatch, option=True)
    w.cfg["jobs"][TID]["codex_closed"] = True  # closing it did not free the chat last time
    w.run_due_jobs(datetime.now())
    assert calls == [("resume", TID)]


def test_codex_busy_ignores_stale_turns(tmp_path, monkeypatch):
    now = int(time.time())
    # an old turn left "inProgress" although newer turns of the same chat ended
    _turns_watcher(tmp_path, monkeypatch, [("a", "inProgress", now - 3600, None, None),
                                           ("b", "failed", now - 1800, now - 1790, LIMIT_JSON)])
    assert core.codex_busy() is False


def test_codex_busy_when_a_turn_runs(tmp_path, monkeypatch):
    now = int(time.time())
    _turns_watcher(tmp_path, monkeypatch, [("a", "inProgress", now - 1800, None, None)])
    assert core.codex_busy() is True


def test_codex_busy_when_a_turn_just_ended(tmp_path, monkeypatch):
    now = int(time.time())
    _turns_watcher(tmp_path, monkeypatch, [("a", "completed", now - 300, now - 30, None)])
    assert core.codex_busy() is True


def test_pc_check_is_off_by_default(tmp_path, monkeypatch):
    w, calls = _due_locked(tmp_path, monkeypatch, option=True, pc_idle=10)  # someone at the PC
    w.run_due_jobs(datetime.now())
    assert calls[0] == "close"


def test_codex_app_not_closed_while_the_pc_is_in_use(tmp_path, monkeypatch):
    w, calls = _due_locked(tmp_path, monkeypatch, option=True, pc_idle=60)
    w.cfg["pc_idle_check"] = True  # default: 2 minutes without keyboard or mouse
    w.run_due_jobs(datetime.now())
    assert calls == []
    retry = (datetime.fromisoformat(w.cfg["jobs"][TID]["retry_at"]) - datetime.now()).total_seconds()
    assert 55 <= retry <= 61
    w.cfg["jobs"][TID]["retry_at"] = "2026-12-07T19:05"
    monkeypatch.setattr(core, "user_idle_seconds", lambda: 150)
    w.run_due_jobs(datetime.now())
    assert calls[0] == "close"


def test_settings_of_an_older_version_are_dropped(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(json.dumps({"quick_retry_seconds": 30, "busy_retry_minutes": 5}),
                                          encoding="utf-8")
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    cfg = core.load_config()
    assert "quick_retry_seconds" not in cfg and "busy_retry_minutes" not in cfg
    assert cfg["pc_idle_check"] is False and cfg["pc_idle_minutes"] == 2
    assert core.timing({"pc_idle_minutes": "abc"}, "pc_idle_minutes") == 2



def test_typing_in_the_chat_clears_a_failed_resume(tmp_path, monkeypatch):
    now = int(time.time())
    w = _turns_watcher(tmp_path, monkeypatch, [("r3", "failed", now - 900, now - 899, '{"message": "boom"}'),
                                               ("u1", "completed", now - 300, now - 200, None)])
    w.cfg["jobs"][TID] = {"status": "failed", "note": "error (exit 1) after 3 attempts", "error_ts": now - 3600,
                          "run_start_ts": now - 900, "run_end_ts": now - 898, "started_at": "2026-12-08T00:10"}
    assert len(w.errors()) == 1
    w.cancel_resolved_jobs()
    assert w.cfg["jobs"][TID]["status"] == "done" and w.cfg["jobs"][TID]["note"] == "resumed manually"
    assert w.errors() == []


def test_own_failed_resume_does_not_clear_the_error(tmp_path, monkeypatch):
    now = int(time.time())
    w = _turns_watcher(tmp_path, monkeypatch, [("r3", "failed", now - 300, now - 299, '{"message": "boom"}')])
    w.cfg["jobs"][TID] = {"status": "failed", "note": "error (exit 1) after 3 attempts", "error_ts": now - 3600,
                          "run_start_ts": now - 301, "run_end_ts": now - 298}
    w.cancel_resolved_jobs()
    assert w.cfg["jobs"][TID]["status"] == "failed"


def test_interrupted_resume_cleared_only_by_a_later_message(tmp_path, monkeypatch):
    now = int(time.time())
    # the app was closed during the resume (no run_end_ts); the resume's own turn failed
    turns = [("r1", "failed", now - 1000, now - 990, '{"message": "boom"}')]
    w = _turns_watcher(tmp_path, monkeypatch, turns)
    w.cfg["jobs"][TID] = {"status": "failed", "note": core.INTERRUPTED_NOTE, "error_ts": now - 3600,
                          "run_start_ts": now - 1002, "started_at": "2026-12-08T00:00"}
    w.cancel_resolved_jobs()
    w.resolve_interrupted_jobs()
    assert w.cfg["jobs"][TID]["status"] == "failed"
    with sqlite3.connect(tmp_path / "codex" / "thread_history_1.sqlite") as c:
        c.execute("insert into thread_turns values (?,?,?,?,?,?,?)", (TID, "u1", 9, "completed", None, now - 60, now - 30))
    w.cancel_resolved_jobs()
    assert w.cfg["jobs"][TID]["status"] == "done"
