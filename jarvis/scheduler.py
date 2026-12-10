"""Scheduled jobs: WhatsApp calls and meetings, timers, alarms and reminders.

Jobs live in data/schedule.json, so they survive a restart. Jarvis has to be running on the PC at the time.
A job that's more than `grace` late (the PC was off or asleep) isn't run; the user is told instead.
Approval happens when the job is scheduled. At the set time it runs without asking again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
from datetime import datetime, timedelta
from typing import Awaitable, Callable

from .config import ROOT_DIR

log = logging.getLogger(__name__)

PATH = ROOT_DIR / "data" / "schedule.json"
RINGS = ("timer", "alarm", "reminder")        # jobs that ring on this PC (and the phone) instead of calling


def next_time(when: datetime, repeat: str) -> datetime | None:
    """The next occurrence of a repeating alarm / reminder after `when`."""
    if repeat in ("", "none", None):
        return None
    step = timedelta(days=7 if repeat == "weekly" else 1)
    nxt = when + step
    now = datetime.now()
    while nxt <= now:                          # the PC was off for a while: the next one still ahead
        nxt += step
    if repeat == "weekdays":
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
    elif repeat == "weekends":
        while nxt.weekday() < 5:
            nxt += timedelta(days=1)
    return nxt


def parse_when(when: str) -> datetime:
    """ISO 8601 local time ('2026-12-10T10:00'); a time zone, if given, is converted to local time."""
    try:
        dt = datetime.fromisoformat(when.strip().replace("Z", "+00:00"))
    except ValueError as e:
        raise ValueError(f"'{when}' isn't a date and time like 2026-12-10T10:00") from e
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


class Scheduler:
    def __init__(self, run: Callable[[dict], Awaitable[None]], notify: Callable[[str, str], None],
                 grace_min: float = 15):
        self.run, self.notify = run, notify
        self.grace = timedelta(minutes=grace_min)
        self._lock = threading.Lock()
        self.jobs: list[dict] = self._load()

    def _load(self) -> list[dict]:
        try:
            return json.loads(PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except Exception:
            log.exception("couldn't read %s", PATH)
            return []

    def _save(self):
        PATH.parent.mkdir(exist_ok=True)
        tmp = PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.jobs, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(PATH)

    def add(self, job: dict) -> dict:
        job = dict(job, id=secrets.token_hex(3), created=datetime.now().isoformat(timespec="seconds"))
        with self._lock:
            self.jobs.append(job)
            self.jobs.sort(key=lambda j: j["when"])
            self._save()
        log.info("scheduled %s", job)
        return job

    def cancel(self, job_id: str) -> dict | None:
        with self._lock:
            for j in self.jobs:
                if j["id"] == job_id.strip():
                    self.jobs.remove(j)
                    self._save()
                    return j
        return None

    def upcoming(self) -> list[dict]:
        with self._lock:
            return list(self.jobs)

    async def loop(self):
        while True:
            try:
                await self._tick()
            except Exception:
                log.exception("scheduler tick failed")
            await asyncio.sleep(1)                   # timers need to be on time

    async def _tick(self):
        now = datetime.now()
        due, missed = [], []
        with self._lock:
            for j in list(self.jobs):
                when = parse_when(j["when"])
                if when <= now:
                    self.jobs.remove(j)
                    (missed if now - when > self.grace else due).append(j)
                    nxt = next_time(when, j.get("repeat", ""))
                    if nxt is not None:                  # a repeating alarm: book the next one now
                        self.jobs.append(dict(j, when=nxt.isoformat(timespec="minutes")))
            if due or missed:
                self.jobs.sort(key=lambda j: j["when"])
                self._save()
        for j in missed:
            log.warning("missed scheduled job (PC was off or asleep): %s", j)
            if j["kind"] in RINGS:
                self.notify("Missed " + j["kind"], f"{j.get('label') or j['kind']} ({j['when']}): the PC was "
                                                    "off or asleep then.")
            else:
                self.notify("Missed", f"Didn't run the {j['kind']} planned for {j['when']} "
                                      f"with {', '.join(j['contacts'])}: Jarvis wasn't running then.")
        for j in due:
            asyncio.create_task(self.run(j))
