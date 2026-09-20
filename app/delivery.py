"""One status strip for the whole of Foxy.

"1 workspace is failing to deliver" was the whole of what the console could say
about the outage that began on 17 September: not which workspace, not since
when, not why, and not whether this was new or the tenth time.

Every sweep now leaves one `delivery` event per workspace, and the sources
already leave a run each. This turns both into what a status page shows: one
bar a day for all of Foxy, a health figure, and - when something is wrong -
which part, since when, and the error in words a person can act on.

A day is green only if everything that ran that day worked: every delivery to
every workspace, and every source. One red bar means that day had a stretch
where Foxy was not doing its job.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

from sqlalchemy import select

from .db import Event, SourceRun, session

# Three months, as a status page shows: long enough to tell a bad week from a
# bad habit.
DAYS = 90


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


# Raw errors, as the sweep records them, mapped to what they mean and what to
# do. The raw text stays visible underneath; this is the line that gets read.
_EXPLAIN: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"value too long for type character varying", re.I),
        "A record Foxy tried to save was longer than its database column allows, "
        "so the sweep stopped before sending anything. This is a Foxy bug, not "
        "something the workspace did.",
    ),
    (
        re.compile(r"invalid_auth|token_revoked|account_inactive|not_authed", re.I),
        "Slack no longer accepts Foxy's token for this workspace - usually the app "
        "was removed or the workspace changed its settings. It needs reinstalling.",
    ),
    (
        re.compile(r"channel_not_found|not_in_channel|is_archived", re.I),
        "Foxy cannot post to the chosen channel: it was deleted, archived, or Foxy "
        "was removed from it. Invite Foxy back or choose another channel.",
    ),
    (
        re.compile(r"could not be decrypted|ENCRYPTION_KEY", re.I),
        "The stored Slack token cannot be read with the current encryption key, so "
        "nothing can be sent. Reinstalling the workspace stores a fresh one.",
    ),
    (
        re.compile(r"ratelimited|rate_limited|429", re.I),
        "Slack asked Foxy to slow down. This usually clears on its own by the next "
        "sweep.",
    ),
    (
        re.compile(r"timed? ?out|timeout|ConnectionError|ConnectTimeout|ReadTimeout", re.I),
        "Something Foxy depends on did not answer in time. Usually temporary; worth "
        "a look if it repeats for more than a day.",
    ),
]


def explain(error: str | None) -> str:
    if not error:
        return ""
    for pattern, words in _EXPLAIN:
        if pattern.search(error):
            return words
    return "The error below is what the sweep reported."


def status(install_ids: list[str], days: int = DAYS) -> dict[str, Any]:
    """Foxy's health, as one strip.

    Every check that ran in the window counts once: a delivery to a workspace,
    a read of a source. A day is green when all of them worked.
    """
    now = _utcnow()
    start = (now - dt.timedelta(days=days - 1)).date()
    since = dt.datetime.combine(start, dt.time.min)
    wanted = set(install_ids)

    with session() as s:
        events = s.execute(
            select(Event.at, Event.subject, Event.ok, Event.detail)
            .where(Event.kind == "delivery", Event.at >= since)
            .order_by(Event.at.asc())
        ).all()
        runs = s.execute(
            select(SourceRun.ran_at, SourceRun.source, SourceRun.ok, SourceRun.error)
            .where(SourceRun.ran_at >= since)
            .order_by(SourceRun.ran_at.asc())
        ).all()

    # (when, ok, part, name, error) - one row per thing that ran.
    checks: list[tuple[dt.datetime, bool, str, str, str | None]] = []
    for at, subject, ok, detail in events:
        if subject not in wanted:
            continue  # a workspace that has since been removed
        try:
            info = json.loads(detail or "{}")
        except ValueError:
            info = {}
        checks.append((at, bool(ok), "delivery", info.get("team") or "a workspace", info.get("error")))
    for ran_at, source, ok, error in runs:
        checks.append((ran_at, bool(ok), "source", source.replace("_", " "), error))

    checks.sort(key=lambda c: c[0])

    bars = []
    for n in range(days):
        day = start + dt.timedelta(days=n)
        todays = [c for c in checks if c[0].date() == day]
        good = sum(1 for c in todays if c[1])
        bad = len(todays) - good
        if not todays:
            state = "none"
        elif bad == 0:
            state = "ok"
        elif good == 0:
            state = "down"
        else:
            state = "partial"
        parts = sorted({c[3] for c in todays if not c[1]})
        bars.append({"date": day, "state": state, "ok": good, "bad": bad, "parts": parts})

    total = len(checks)
    good = sum(1 for c in checks if c[1])

    # What is wrong now: the unbroken run of failures at the end, per part.
    failures = [c for c in checks if not c[1]]
    broken: dict[str, dict[str, Any]] = {}
    for at, _ok, part, name, error in failures:
        # Only count it as current if nothing of the same name has succeeded since.
        later_ok = any(c[0] > at and c[1] and c[3] == name for c in checks)
        if later_ok:
            continue
        entry = broken.setdefault(name, {"part": part, "name": name, "since": at, "times": 0, "error": error})
        entry["times"] += 1
        entry["since"] = min(entry["since"], at)
        entry["error"] = entry["error"] or error

    return {
        "bars": bars,
        "checks": total,
        "health": (good / total * 100) if total else None,
        "ok": not broken,
        "broken": sorted(broken.values(), key=lambda b: b["since"]),
        "workspaces": len(wanted),
        "sources": len({c[3] for c in checks if c[2] == "source"}),
    }
