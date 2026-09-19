"""Delivery history per workspace, for the console's status strip.

"1 workspace is failing to deliver" was the whole of what the console could
say about the outage that began on 17 September: not which workspace, not since
when, not why, and not whether this was new or the tenth time. Each sweep now
leaves one `delivery` event per workspace, and this turns them into what a
status page shows - a bar a day, an uptime figure, how long the current
failure has lasted, and the error in words a person can act on.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

from sqlalchemy import select

from .db import Event, session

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
        re.compile(r"timed? ?out|timeout|ConnectionError|ConnectTimeout", re.I),
        "Slack did not answer in time. Usually temporary; worth a look if it "
        "repeats for more than a day.",
    ),
]


def explain(error: str | None) -> str:
    if not error:
        return ""
    for pattern, words in _EXPLAIN:
        if pattern.search(error):
            return words
    return "Foxy could not deliver to this workspace. The error below is what the sweep reported."


def history(install_ids: list[str], days: int = DAYS) -> dict[str, dict[str, Any]]:
    """For each workspace: a bar per day, uptime, and the current failure."""
    now = _utcnow()
    start = (now - dt.timedelta(days=days - 1)).date()
    since = dt.datetime.combine(start, dt.time.min)

    with session() as s:
        rows = (
            s.execute(
                select(Event.at, Event.subject, Event.ok, Event.detail)
                .where(Event.kind == "delivery", Event.at >= since)
                .order_by(Event.at.asc())
            )
            .all()
        )

    by_ws: dict[str, list[tuple[dt.datetime, bool, dict[str, Any]]]] = {i: [] for i in install_ids}
    for at, subject, ok, detail in rows:
        if subject not in by_ws:
            continue
        try:
            info = json.loads(detail or "{}")
        except ValueError:
            info = {}
        by_ws[subject].append((at, bool(ok), info))

    out: dict[str, dict[str, Any]] = {}
    for ws, runs in by_ws.items():
        bars = []
        for n in range(days):
            day = start + dt.timedelta(days=n)
            todays = [r for r in runs if r[0].date() == day]
            good = sum(1 for r in todays if r[1])
            bad = len(todays) - good
            sent = sum(int(r[2].get("sent") or 0) for r in todays)
            if not todays:
                state = "none"
            elif bad == 0:
                state = "ok"
            elif good == 0:
                state = "down"
            else:
                state = "partial"
            bars.append({"date": day, "state": state, "ok": good, "bad": bad, "sent": sent})

        total = len(runs)
        good = sum(1 for r in runs if r[1])

        # The current failure: the unbroken run of failed sweeps ending now.
        streak = 0
        first_bad: dt.datetime | None = None
        for at, ok, _info in reversed(runs):
            if ok:
                break
            streak += 1
            first_bad = at
        last_error = next((r[2].get("error") for r in reversed(runs) if not r[1]), None)

        out[ws] = {
            "bars": bars,
            "sweeps": total,
            "uptime": (good / total * 100) if total else None,
            "failing": streak > 0,
            "streak": streak,
            "since": first_bad,
            "last_error": last_error,
        }
    return out
