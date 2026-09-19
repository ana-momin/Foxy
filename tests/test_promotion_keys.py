"""The row that stopped the YC workspace.

From 17 September 2026 every hosted sweep failed. A promotion - the reply in
an old thread saying "YC has now listed this company" - was stored with the
key `i:qWSzO1_pFNtiDR3_fdgEGcnM:promo:i:qWSzO1_pFNtiDR3_fdgEGcnM:perit`: the
workspace namespace twice, 65 characters, for a VARCHAR(64) column. Postgres
refused the insert, the sweep for that workspace died on it before delivering
anything, and every sweep after retried the same row. The YC channel sat at 88
alerts. Worse, the Slack reply was posted before the insert failed, so each
failed sweep posted it again.

No test caught it because the tests run on SQLite, and SQLite does not enforce
VARCHAR lengths. So these tests enforce them, the way Postgres does.
"""

from __future__ import annotations

import datetime as dt
import pathlib
import tempfile

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session as OrmSession

from app.keys import LIMIT, fit

# The real workspace, as it appeared in the failing sweep's log.
NS = "i:qWSzO1_pFNtiDR3_fdgEGcnM:"


# --- the helper --------------------------------------------------------------


def test_a_key_that_fits_is_left_exactly_as_it_is():
    """Every existing fingerprint is part of the duplicate guard. Changing one
    would make Foxy alert again about something it already reported."""
    key = NS + "a" * 32
    assert len(key) <= LIMIT
    assert fit(key) == key


def test_a_key_that_does_not_fit_is_shortened_stably_and_uniquely():
    long_a = NS + "promo:" + NS + "perit"
    long_b = NS + "promo:" + NS + "peritx"
    assert len(long_a) > LIMIT
    assert len(fit(long_a)) <= LIMIT
    assert fit(long_a) == fit(long_a), "the same input must give the same key every sweep"
    assert fit(long_a) != fit(long_b), "different inputs must not collide"
    assert fit(long_a).startswith(NS), "still readable in the database"


def test_the_old_promotion_key_really_was_too_long():
    """Pins what went wrong, so the explanation above stays true: this is the
    key exactly as it appears in the failing sweep's log."""
    from_the_log = "i:qWSzO1_pFNtiDR3_fdgEGcnM:promo:i:qWSzO1_pFNtiDR3_fdgEGcnM:perit"
    assert f"{NS}promo:{NS}perit" == from_the_log
    assert len(from_the_log) == 65 > LIMIT


# --- the sweep ---------------------------------------------------------------


@pytest.fixture()
def world(monkeypatch):
    tmp = pathlib.Path(tempfile.mkdtemp()) / "promotion.db"

    from app.config import settings

    monkeypatch.setattr(settings, "database_url", f"sqlite:///{tmp}")
    monkeypatch.setattr(settings, "min_confidence", 0.5)
    monkeypatch.setattr(settings, "backfill_days", 7)

    import app.db as db

    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_schema_ready", False)
    from app import installs  # noqa: F401

    db.init_db()

    # Postgres's rule, on SQLite: a string longer than its column is an error
    # at flush time, not a silent success.
    def enforce(session, _ctx, _instances):
        for obj in list(session.new) + list(session.dirty):
            for col in obj.__table__.columns:
                length = getattr(col.type, "length", None)
                value = getattr(obj, col.key, None)
                if length and isinstance(value, str) and len(value) > length:
                    raise ValueError(
                        f"value too long for {obj.__tablename__}.{col.name} "
                        f"character varying({length}): {len(value)} characters"
                    )

    event.listen(OrmSession, "before_flush", enforce)

    posted: list[dict] = []

    class Slack:
        usable = True

        def __init__(self, *a, **k):
            pass

        def post(self, blocks, text, **kw):
            posted.append({"text": text, **kw})
            return {"ok": True, "channel": "C1", "ts": f"{len(posted)}.0"}

    yield {"posted": posted, "Slack": Slack, "db": db}
    event.remove(OrmSession, "before_flush", enforce)


def _perit_waiting_for_promotion(db):
    """Perit, called early, since confirmed by YC, not yet announced."""
    with db.session() as s:
        s.add(
            db.Entity(
                entity_key=f"{NS}perit",
                name="Perit",
                first_signal_source="speedrun",
                first_signal_at=dt.datetime(2026, 9, 8),
                was_early=True,
                confirmed=True,
                confirmed_at=dt.datetime(2026, 9, 17),
                confirm_notified=False,
            )
        )
        s.add(
            db.Alert(
                fingerprint=fit(f"{NS}early-perit"),
                entity_key=f"{NS}perit",
                source="speedrun",
                kind="early",
                channel="C0BTR553PH9",
                ts="1788000000.000100",
                payload={},
            )
        )


def _new_company():
    from app.models import Signal

    return Signal(
        source="yc_directory",
        external_id="fresh-1",
        title="Fresh Co",
        url="https://www.ycombinator.com/companies/fresh-co",
        description="Does a thing.",
        company_name="Fresh Co",
        batch="Fall 2026",
        posted_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2),
        confirmed=True,
    )


def _sweep(world):
    from app.engine import Engine

    engine = Engine(slack=world["Slack"](), namespace=NS)
    return engine.sweep(prefetched={"yc_directory": [_new_company()]})


def test_the_promotion_that_stopped_yc_now_goes_through(world):
    db = world["db"]
    _perit_waiting_for_promotion(db)

    result = _sweep(world)

    assert not result.delivery_errors, result.delivery_errors
    with db.session() as s:
        promo = s.execute(select(db.Alert).where(db.Alert.kind == "promotion")).scalar_one()
        perit = s.execute(select(db.Entity).where(db.Entity.name == "Perit")).scalar_one()
        assert len(promo.fingerprint) <= LIMIT
        assert promo.fingerprint.count(NS) == 1, "the namespace once, not twice"
        assert perit.confirm_notified is True


def test_it_is_announced_once_and_not_again(world):
    db = world["db"]
    _perit_waiting_for_promotion(db)

    _sweep(world)
    _sweep(world)

    replies = [p for p in world["posted"] if p.get("thread_ts") == "1788000000.000100"]
    assert len(replies) == 1


def test_every_key_the_sweep_writes_fits_its_column(world):
    """The general version: SQLite would have let any of them through."""
    db = world["db"]
    _perit_waiting_for_promotion(db)
    _sweep(world)  # the enforcement above raises on any oversized value

    with db.session() as s:
        for row in s.execute(select(db.Seen)).scalars():
            assert len(row.fingerprint) <= LIMIT


def test_a_broken_promotion_cannot_stop_delivery(world, monkeypatch):
    """Whatever goes wrong with a courtesy reply, new alerts still go out."""
    db = world["db"]
    _perit_waiting_for_promotion(db)

    import app.engine as engine_mod

    def boom(*a, **k):
        raise RuntimeError("promotion builder exploded")

    monkeypatch.setattr(engine_mod, "build_promotion", boom)
    result = _sweep(world)

    delivered = [p for p in world["posted"] if "Fresh Co" in p["text"]]
    assert delivered, "the new company must still be delivered"
    assert not any("Fresh Co" in e for e in result.delivery_errors)


def test_a_reply_already_in_slack_is_never_posted_again(world, monkeypatch):
    """The part that made the outage noisy as well as silent: the reply went
    out, the database write failed, the flag rolled back, and the next sweep
    posted it again. Now the flag is set whenever the reply was posted."""
    db = world["db"]
    _perit_waiting_for_promotion(db)

    import app.engine as engine_mod

    # Put a too-long promotion key back, so the write fails after the post
    # exactly as it did in production. Every other key stays correct.
    real_fit = engine_mod.fit
    monkeypatch.setattr(
        engine_mod,
        "fit",
        lambda key, limit=LIMIT: key + "x" * 70 if ":promo:" in key else real_fit(key, limit),
    )

    _sweep(world)
    _sweep(world)

    replies = [p for p in world["posted"] if p.get("thread_ts") == "1788000000.000100"]
    assert len(replies) == 1, f"posted {len(replies)} times"
