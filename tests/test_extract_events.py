"""P2 tests: trigger and response definitions, ts_event ordering, realized volatility."""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path

import databento_dbn
import numpy as np
import polars as pl
import pytest

from pipeline.config import load_config
from pipeline.contracts import EVENTS
from pipeline.extract_events import (
    aggressor_check,
    extract_responses,
    extract_triggers,
    pair_events,
    read_book,
    realized_vol,
)
from tests.market_fixtures import PX, UNDEF_PRICE, Rec, write_dbn

RAW = databento_dbn.SType.RAW_SYMBOL
DAY = date(2024, 7, 10)


def _rows(df: pl.DataFrame) -> list[tuple[int, int, str]]:
    return [(t, s, str(k)) for t, s, k in df.iter_rows()]


def test_triggers(tmp_path: Path) -> None:
    recs = [
        Rec(1000, 100 * PX, 101 * PX),  # first quote: nothing to compare with
        Rec(2000, 101 * PX, 102 * PX),  # mid up
        Rec(3000, 101 * PX, 102 * PX, action="T", side="A", price=101 * PX),  # first trade
        Rec(4000, 101 * PX, 102 * PX, action="T", side="B", price=102 * PX),  # trade price up
        Rec(5000, 100 * PX, 102 * PX),  # sweep: two records, one ts_event, net mid down
        Rec(5000, 100 * PX, 101 * PX),
        Rec(6000, 100 * PX, 101 * PX, action="T", side="A", price=100 * PX),  # trade down and
        Rec(6000, 99 * PX, 101 * PX),  # mid down at once: one trigger, the mid change
        Rec(7000, 50 * PX, 51 * PX, flags=128 | 4),  # maybe-bad book: no mid
        Rec(8000, 99 * PX, UNDEF_PRICE),  # undefined ask: no mid
        # received (file order) before the 9000 record, but later in ts_event
        Rec(10000, 100 * PX, 102 * PX, ts_recv=8500),  # mid up vs 9000
        Rec(9000, 99 * PX, 101 * PX, ts_recv=9100),  # mid unchanged vs 6000
    ]
    path = write_dbn(tmp_path / "es.dbn.zst", recs, "GLBX.MDP3", "ES.v.0", RAW)
    triggers = extract_triggers(read_book(path))
    assert _rows(triggers) == [
        (2000, 1, "trigger_mid"),
        (4000, 1, "trigger_trade"),
        (5000, -1, "trigger_mid"),
        (6000, -1, "trigger_mid"),
        (10000, 1, "trigger_mid"),
    ]


def test_responses_and_aggressor_check(tmp_path: Path) -> None:
    recs = [
        Rec(1000, 10 * PX, 11 * PX),
        Rec(2000, 10 * PX, 11 * PX, action="T", side="B", price=11 * PX),  # buy at the ask
        Rec(3000, 10 * PX, 12 * PX),  # ask up: mid up
        Rec(4000, 10 * PX, 12 * PX, action="M"),  # size-only: no sign, no response
        Rec(5000, 10 * PX, 12 * PX, action="T", side="B", price=12 * PX),  # mixed sides
        Rec(5000, 10 * PX, 12 * PX, action="T", side="A", price=10 * PX),
        Rec(6000, 10 * PX, 12 * PX, action="T", side="A", price=10 * PX),  # sell at the bid
        Rec(6000, 9 * PX, 12 * PX),  # and the bid drops
        Rec(7000, 9 * PX, 12 * PX, action="T", side="N", price=10 * PX),  # no aggressor
    ]
    path = write_dbn(tmp_path / "spy.dbn.zst", recs, "XNAS.ITCH", "SPY", RAW)
    book = read_book(path)
    assert _rows(extract_responses(book)) == [
        (2000, 1, "response_trade"),
        (3000, 1, "response_bbo"),
        (6000, -1, "response_bbo"),
        (6000, -1, "response_trade"),
    ]
    assert aggressor_check(book) == pytest.approx(1.0)


def test_aggressor_check_detects_inverted_side(tmp_path: Path) -> None:
    recs = [Rec(1000, 10 * PX, 11 * PX)] + [
        Rec(2000 + i, 10 * PX, 11 * PX, action="T", side="B", price=10 * PX) for i in range(5)
    ]
    path = write_dbn(tmp_path / "spy.dbn.zst", recs, "XNAS.ITCH", "SPY", RAW)
    assert aggressor_check(read_book(path)) == 0.0


def test_pair_events_sorted_and_valid(tmp_path: Path) -> None:
    es = write_dbn(
        tmp_path / "es.dbn.zst",
        [Rec(1000, 1 * PX, 3 * PX), Rec(5000, 2 * PX, 4 * PX), Rec(9000, 1 * PX, 3 * PX)],
        "GLBX.MDP3",
        "ES.v.0",
        RAW,
    )
    spy = write_dbn(
        tmp_path / "spy.dbn.zst",
        [Rec(500, 1 * PX, 3 * PX), Rec(7000, 2 * PX, 3 * PX)],
        "XNAS.ITCH",
        "SPY",
        RAW,
    )
    events = pair_events(extract_triggers(read_book(es)), extract_responses(read_book(spy)))
    EVENTS.validate(events)
    assert events["ts_event"].to_list() == [5000, 7000, 9000]
    assert events["side"].to_list() == [1, 1, -1]
    assert read_book(es).recv_minus_event_ns == 1000  # diagnostic only


def test_wrong_instrument_filtered_or_rejected(tmp_path: Path) -> None:
    recs = [Rec(1000, 1 * PX, 3 * PX, instrument_id=1), Rec(2000, 2 * PX, 4 * PX, instrument_id=2)]
    path = write_dbn(tmp_path / "x.dbn.zst", recs, "GLBX.MDP3", "ES.v.0", RAW)
    with pytest.raises(ValueError, match="one instrument"):
        read_book(path)
    assert len(read_book(path, instrument_id=2)) == 1


def _open_ns(day: date) -> int:
    cfg = load_config()
    return int(cfg.session.minutes_utc(day, trimmed=False).cast(pl.Int64)[0])


def test_realized_vol(tmp_path: Path) -> None:
    cfg = load_config()
    t0 = _open_ns(DAY)
    s = 1_000_000_000
    recs = [
        Rec(t0 - s, 100 * PX, 101 * PX),  # mid before the open
        Rec(t0 + 30 * s + s // 2, 101 * PX, 102 * PX),  # one jump in minute 0
        Rec(t0 + 90 * s, 101 * PX, 102 * PX),  # no change in minute 1
        # minute 2: up and back down between two grid seconds: no 1 s change
        Rec(t0 + 125 * s + s // 5, 102 * PX, 103 * PX),
        Rec(t0 + 125 * s + s // 2, 101 * PX, 102 * PX),
        Rec(t0 + 150 * s, 102 * PX, 103 * PX),  # minute 2: a real change at a grid time
    ]
    path = write_dbn(tmp_path / "es.dbn.zst", recs, "GLBX.MDP3", "ES.v.0", RAW)
    rv = realized_vol(read_book(path), cfg.session, DAY, cfg.matching.rv_sample_seconds)
    assert rv.height == 390
    vals = rv["realized_vol"].to_list()
    assert vals[0] == pytest.approx(abs(math.log(203 / 201)))
    assert vals[1] == 0.0
    assert vals[2] == pytest.approx(abs(math.log(205 / 203)))
    assert vals[3] == 0.0
    assert np.isfinite(vals[-1])


def test_realized_vol_null_without_quote(tmp_path: Path) -> None:
    cfg = load_config()
    t0 = _open_ns(DAY)
    recs = [Rec(t0 + 30_000_000_000, 100 * PX, 101 * PX)]
    path = write_dbn(tmp_path / "es.dbn.zst", recs, "GLBX.MDP3", "ES.v.0", RAW)
    rv = realized_vol(read_book(path), cfg.session, DAY, 1)
    assert rv["realized_vol"][0] is None
    assert rv["realized_vol"][1] == 0.0
