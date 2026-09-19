"""The console's delivery status: what it knows, and what it says.

"1 workspace is failing to deliver" was everything the console could offer
during the September outage. These pin what replaced it: a history per
workspace, the start of the current failure, and the error in plain words.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import tempfile

import pytest

ERR = (
    "DataError: (psycopg.errors.StringDataRightTruncation) value too long for type "
    "character varying(64)"
)


@pytest.fixture()
def db(monkeypatch):
    tmp = pathlib.Path(tempfile.mkdtemp()) / "status.db"
    from app.config import settings

    monkeypatch.setattr(settings, "database_url", f"sqlite:///{tmp}")
    monkeypatch.setattr(settings, "admin_key", "k")
    monkeypatch.setattr(settings, "encryption_key", "test-key-for-the-suite")
    import app.db as dbm

    monkeypatch.setattr(dbm, "_engine", None)
    monkeypatch.setattr(dbm, "_schema_ready", False)
    from app import installs  # noqa: F401

    dbm.init_db()
    return dbm


def _run(db, ws: str, at: dt.datetime, error: str | None, sent: int = 2):
    with db.session() as s:
        s.add(
            db.Event(
                kind="delivery",
                actor="schedule",
                subject=ws,
                at=at,
                ok=error is None,
                detail=json.dumps({"team": ws, "sent": 0 if error else sent, "error": error}),
            )
        )


def test_a_healthy_workspace_is_all_green(db):
    from app import delivery

    now = dt.datetime.utcnow()
    for d in range(3):
        _run(db, "A", now - dt.timedelta(days=d, hours=1), None)

    h = delivery.history(["A"], days=5)["A"]
    assert [b["state"] for b in h["bars"]][-3:] == ["ok", "ok", "ok"]
    assert h["uptime"] == 100
    assert h["failing"] is False


def test_a_failing_workspace_says_since_when_and_how_many_in_a_row(db):
    from app import delivery

    now = dt.datetime.utcnow()
    _run(db, "B", now - dt.timedelta(days=3), None)
    first_bad = now - dt.timedelta(days=2)
    _run(db, "B", first_bad, ERR)
    _run(db, "B", now - dt.timedelta(days=1), ERR)
    _run(db, "B", now - dt.timedelta(hours=1), ERR)

    h = delivery.history(["B"], days=5)["B"]
    assert h["failing"] is True
    assert h["streak"] == 3
    assert abs((h["since"] - first_bad).total_seconds()) < 1
    assert h["bars"][-1]["state"] == "down"
    assert h["uptime"] == 25


def test_a_day_with_some_failures_is_amber_not_red(db):
    from app import delivery

    day = dt.datetime.utcnow().replace(hour=12, minute=0, second=0, microsecond=0) - dt.timedelta(days=1)
    _run(db, "C", day.replace(hour=4), None)
    _run(db, "C", day.replace(hour=13), "ReadTimeout")

    bars = delivery.history(["C"], days=3)["C"]["bars"]
    assert "partial" in [b["state"] for b in bars]


def test_the_error_is_explained_in_words():
    from app import delivery

    assert "longer than its database column" in delivery.explain(ERR)
    assert "reinstall" in delivery.explain("invalid_auth").lower()
    assert "channel" in delivery.explain("channel_not_found")
    assert delivery.explain(None) == ""


def test_the_console_shows_it(db):
    from fastapi.testclient import TestClient

    from app import installs
    from app.main import app

    with db.session() as s:
        row = installs.upsert(s, team_id="T9", team_name="YC alert", token="xoxb-x")
        row.channel_id, row.channel_name = "C9", "yc-alert"
        row.last_error = ERR
        s.flush()
        wid = str(row.id)

    now = dt.datetime.utcnow()
    _run(db, wid, now - dt.timedelta(days=1), None)
    _run(db, wid, now - dt.timedelta(hours=2), ERR)

    page = TestClient(app).get("/admin?key=k").text
    assert 'id="delivery"' in page
    assert "YC alert is failing to deliver" in page, "the headline names the workspace"
    assert "See why" in page
    assert "Failing since" in page
    assert "longer than its database column" in page
    assert "value too long" in page, "the raw error is still there underneath"
