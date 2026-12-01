"""P2 event extraction: signed ES triggers and SPY / NQ responses from MBP-1 (FR-02).

Reads the P1 files ``data/raw/market/<dataset>/<date>.<symbol>.dbn.zst`` and writes, per
pair, ``data/events/<pair>/<date>.parquet`` (contract ``EVENTS``):

* ``es_spy``: ES front-month triggers + SPY (Nasdaq) responses (required);
* ``es_nq``: the same ES triggers + NQ front-month responses (the zero-distance control;
  written only when the NQ file has been bought).

Definitions (PRECOMMIT.md, build spec "Events"), applied after a stable sort by
``ts_event`` (files are ``ts_recv``-ordered; ``ts_recv`` is never used for timing):

* Records sharing one ``ts_event`` form one *event group* (a sweep emits many records
  with one matching-engine time). The book after a group is the top of book carried by
  its last record.
* **Trigger** (trigger instrument): one per group at most. ``trigger_mid`` when the
  top-of-book mid differs from the previous valid mid; otherwise ``trigger_trade`` when
  the last trade price in the group differs from the previous trade price. Signed by
  the direction of the change.
* **Response** (response instrument): ``response_bbo`` when the mid changes (price
  changes only: size-only updates carry no sign); ``response_trade`` when the group
  contains aggressive trades, signed +1 for buyer- and -1 for seller-initiated
  (Databento ``side`` is the aggressor). A group with trades on both sides, or no
  aggressor side, has no trade response.
* Records with undefined timestamps are dropped; records with undefined or crossed
  prices, or flagged ``F_MAYBE_BAD_BOOK``, do not define a mid.

The stage also writes ``data/rv/<date>.parquet``: per-minute ES realized volatility
(PRECOMMIT.md, "Realized volatility"), so prices never leave this module, and logs the
Nasdaq aggressor-side check from the kill-test premortem (share of buyer-initiated
trades printing at or above the prior ask).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import polars as pl

from pipeline.cli import StageContext, run_stage
from pipeline.config import ProjectConfig, SessionConfig
from pipeline.contracts import EVENT_KIND_DTYPE, EVENTS, UTC_NS, EventKind, Pair
from pipeline.paths import Paths
from pipeline.stage_io import dbn_chunks, record_inputs, up_to_date, write_parquet_atomic

UNDEF_PRICE = np.iinfo(np.int64).max
UNDEF_TIMESTAMP = np.iinfo(np.uint64).max
F_MAYBE_BAD_BOOK = 1 << 2

ACTION_TRADE = b"T"
SIDE_BID = b"B"  # buyer is the aggressor
SIDE_ASK = b"A"  # seller is the aggressor

AGGRESSOR_CHECK_MIN = 0.95
"""Premortem check: at least this share of buyer-initiated trades print at/above the ask."""

NS_PER_S = 1_000_000_000

I64 = npt.NDArray[np.int64]
I8 = npt.NDArray[np.int8]
BOOL = npt.NDArray[np.bool_]

_FIELDS = (
    "ts_event",
    "ts_recv",
    "instrument_id",
    "action",
    "side",
    "flags",
    "price",
    "bid_px_00",
    "ask_px_00",
)


@dataclass(frozen=True)
class Book:
    """MBP-1 records of one instrument, sorted by ``ts_event`` (stable in file order)."""

    ts_event: I64
    action: npt.NDArray[np.bytes_]
    side: npt.NDArray[np.bytes_]
    flags: npt.NDArray[np.uint8]
    price: I64
    bid: I64
    ask: I64
    recv_minus_event_ns: int | None = None
    """Median ``ts_recv - ts_event``: a capture-latency diagnostic only, never used for
    timing; it should be flat from day to day for each venue."""

    @classmethod
    def from_records(cls, records: npt.NDArray[Any], instrument_id: int | None = None) -> Book:
        """Clean and sort raw MBP-1 records (a numpy structured array as Databento returns)."""
        rec = records
        if instrument_id is not None:
            rec = rec[rec["instrument_id"] == instrument_id]
        else:
            ids = np.unique(rec["instrument_id"])
            if len(ids) > 1:
                raise ValueError(f"expected one instrument in the file, found {ids.tolist()}")
        rec = rec[rec["ts_event"] != UNDEF_TIMESTAMP]
        ts = rec["ts_event"].astype(np.int64)
        order = np.argsort(ts, kind="stable")
        recv = rec["ts_recv"].astype(np.int64) if "ts_recv" in (rec.dtype.names or ()) else None
        latency = int(np.median(recv - ts)) if recv is not None and len(ts) else None
        return cls(
            ts_event=ts[order],
            action=rec["action"][order],
            side=rec["side"][order],
            flags=rec["flags"][order].astype(np.uint8),
            price=rec["price"][order].astype(np.int64),
            bid=rec["bid_px_00"][order].astype(np.int64),
            ask=rec["ask_px_00"][order].astype(np.int64),
            recv_minus_event_ns=latency,
        )

    def __len__(self) -> int:
        return len(self.ts_event)


@dataclass(frozen=True)
class Groups:
    """Per event group (distinct ``ts_event``): start index, end index, timestamp."""

    start: I64
    last: I64
    ts: I64


def event_groups(book: Book) -> Groups:
    """Split the sorted book into runs of equal ``ts_event``."""
    if not len(book):
        empty = np.empty(0, np.int64)
        return Groups(empty, empty, empty)
    boundary = np.flatnonzero(np.diff(book.ts_event)) + 1
    start = np.concatenate(([0], boundary)).astype(np.int64)
    last = np.concatenate((boundary - 1, [len(book) - 1])).astype(np.int64)
    return Groups(start, last, book.ts_event[start])


def _valid_mid2(book: Book) -> tuple[I64, BOOL]:
    """Twice the mid (bid + ask, exact integers) and whether the record defines one."""
    bid, ask = book.bid, book.ask
    ok = (
        (bid != UNDEF_PRICE)
        & (ask != UNDEF_PRICE)
        & (bid > 0)
        & (ask > 0)
        & (bid < ask)
        & ((book.flags & F_MAYBE_BAD_BOOK) == 0)
    )
    return np.where(ok, bid + ask, 0), ok


def _change_sign(values: I64, valid: BOOL) -> I8:
    """Sign of each valid value's change from the previous valid value (0 if none)."""
    out = np.zeros(len(values), np.int8)
    idx = np.flatnonzero(valid)
    if len(idx) > 1:
        out[idx[1:]] = np.sign(np.diff(values[idx])).astype(np.int8)
    return out


def group_mid2(book: Book, groups: Groups) -> tuple[I64, BOOL]:
    """Mid (x2) after each group: the last record in the group that defines a mid."""
    mid2, ok = _valid_mid2(book)
    # forward-fill the index of the last valid record, then read it at each group's end
    idx = np.where(ok, np.arange(len(book)), -1)
    idx = np.maximum.accumulate(idx) if len(idx) else idx
    at = idx[groups.last] if len(groups.last) else np.empty(0, np.int64)
    valid = (at >= groups.start) & (at >= 0)
    return np.where(valid, mid2[np.maximum(at, 0)], 0), valid


def mid_change_signs(book: Book, groups: Groups) -> I8:
    """Per group: sign of the mid change against the previous group with a valid mid."""
    mid2, valid = group_mid2(book, groups)
    return _change_sign(mid2, valid)


def trade_price_change_signs(book: Book, groups: Groups) -> I8:
    """Per group: sign of the change of the last trade price against the previous trade."""
    is_trade = (book.action == ACTION_TRADE) & (book.price != UNDEF_PRICE)
    idx = np.where(is_trade, np.arange(len(book)), -1)
    idx = np.maximum.accumulate(idx) if len(idx) else idx
    at = idx[groups.last] if len(groups.last) else np.empty(0, np.int64)
    has_trade = (at >= groups.start) & (at >= 0)
    price = np.where(has_trade, book.price[np.maximum(at, 0)], 0)
    return _change_sign(price, has_trade)


def aggressor_signs(book: Book, groups: Groups) -> I8:
    """Per group: +1 if all its trades are buyer-initiated, -1 if all seller, else 0."""
    is_trade = book.action == ACTION_TRADE
    buy = (is_trade & (book.side == SIDE_BID)).astype(np.int64)
    sell = (is_trade & (book.side == SIDE_ASK)).astype(np.int64)
    other = (is_trade & (book.side != SIDE_BID) & (book.side != SIDE_ASK)).astype(np.int64)
    if not len(book):
        return np.zeros(0, np.int8)
    n_buy = np.add.reduceat(buy, groups.start)
    n_sell = np.add.reduceat(sell, groups.start)
    n_other = np.add.reduceat(other, groups.start)
    out = np.zeros(len(groups.start), np.int8)
    out[(n_buy > 0) & (n_sell == 0) & (n_other == 0)] = 1
    out[(n_sell > 0) & (n_buy == 0) & (n_other == 0)] = -1
    return out


def _events(ts: I64, side: I8, kind: EventKind) -> pl.DataFrame:
    keep = side != 0
    return pl.DataFrame(
        {
            "ts_event": ts[keep],
            "side": side[keep],
            "kind": pl.Series([kind.value] * int(keep.sum()), dtype=EVENT_KIND_DTYPE),
        },
        schema={"ts_event": pl.Int64(), "side": pl.Int8(), "kind": EVENT_KIND_DTYPE},
    )


def extract_triggers(book: Book) -> pl.DataFrame:
    """At most one signed trigger per ``ts_event``: mid change first, else trade-price change."""
    groups = event_groups(book)
    mid = mid_change_signs(book, groups)
    trade = trade_price_change_signs(book, groups)
    trade = np.where(mid != 0, 0, trade).astype(np.int8)
    return pl.concat(
        [
            _events(groups.ts, mid, EventKind.TRIGGER_MID),
            _events(groups.ts, trade, EventKind.TRIGGER_TRADE),
        ]
    ).sort("ts_event", maintain_order=True)


def extract_responses(book: Book) -> pl.DataFrame:
    """Signed responses: BBO (mid) changes and aggressive trades, one of each per group."""
    groups = event_groups(book)
    bbo = mid_change_signs(book, groups)
    trade = aggressor_signs(book, groups)
    return pl.concat(
        [
            _events(groups.ts, bbo, EventKind.RESPONSE_BBO),
            _events(groups.ts, trade, EventKind.RESPONSE_TRADE),
        ]
    ).sort("ts_event", maintain_order=True)


def pair_events(triggers: pl.DataFrame, responses: pl.DataFrame) -> pl.DataFrame:
    """Triggers and responses of one pair, sorted by ``ts_event`` and validated."""
    df = pl.concat([triggers, responses]).sort("ts_event", maintain_order=True)
    return EVENTS.validate(df)


def aggressor_check(book: Book) -> float | None:
    """Share of buyer-initiated trades at/above, and seller-initiated at/below, the prior quote.

    The quote is the last valid top of book strictly before the trade's ``ts_event``.
    Returns None if there are no signed trades with a prior quote.
    """
    groups = event_groups(book)
    _, ok = _valid_mid2(book)
    rec_idx = np.where(ok, np.arange(len(book)), -1)
    rec_idx = np.maximum.accumulate(rec_idx) if len(rec_idx) else rec_idx
    # the quote before each group = last valid record before the group's first record
    prior = np.where(groups.start > 0, rec_idx[np.maximum(groups.start - 1, 0)], -1)
    group_of = np.repeat(np.arange(len(groups.start)), groups.last - groups.start + 1)
    is_trade = (book.action == ACTION_TRADE) & (book.price != UNDEF_PRICE)
    q = prior[group_of]
    has_q = q >= 0
    buy = is_trade & (book.side == SIDE_BID) & has_q
    sell = is_trade & (book.side == SIDE_ASK) & has_q
    n = int(buy.sum() + sell.sum())
    if n == 0:
        return None
    qi = np.maximum(q, 0)
    good = int(
        (book.price[buy] >= book.ask[qi][buy]).sum()
        + (book.price[sell] <= book.bid[qi][sell]).sum()
    )
    return good / n


# --- realized volatility ----------------------------------------------------------------


def realized_vol(
    book: Book, session: SessionConfig, day: date, sample_seconds: int
) -> pl.DataFrame:
    """Per untrimmed session minute: sqrt of the sum of squared ``sample_seconds`` log
    changes of the top-of-book mid (previous-tick sampling at each grid time).

    A minute's changes run from its start to its end, so they use the mid at the minute
    start as the first reference. Minutes without a mid at every grid time are null.
    """
    if 60 % sample_seconds:
        raise ValueError("rv_sample_seconds must divide 60")
    groups = event_groups(book)
    mid2, valid = group_mid2(book, groups)
    ts, mid2 = groups.ts[valid], mid2[valid]
    minutes = session.minutes_utc(day, trimmed=False)
    open_ns = _ns(minutes[0])
    n_min = len(minutes)
    per_min = 60 // sample_seconds
    grid = open_ns + np.arange(n_min * per_min + 1, dtype=np.int64) * sample_seconds * NS_PER_S
    pos = np.searchsorted(ts, grid, side="right") - 1
    has = pos >= 0
    logmid = np.where(
        has, np.log(np.where(has, mid2[np.maximum(pos, 0)], 1).astype(np.float64)), np.nan
    )
    r2 = np.diff(logmid) ** 2
    rv = np.sqrt(r2.reshape(n_min, per_min).sum(axis=1))
    return pl.DataFrame(
        {"minute_utc": minutes, "realized_vol": pl.Series(rv, dtype=pl.Float64).fill_nan(None)}
    )


def _ns(ts: Any) -> int:
    """Nanoseconds since the epoch for a polars/py datetime value (UTC)."""
    return int(pl.Series([ts], dtype=UTC_NS).cast(pl.Int64)[0])


# --- I/O and stage ----------------------------------------------------------------------


def read_book(path: Path, instrument_id: int | None = None) -> Book:
    """Read a P1 DBN file into a :class:`Book`."""
    chunks = [c[list(_FIELDS)] for c in dbn_chunks(path, schema="mbp-1")]
    if not chunks:
        raise ValueError(f"{path}: no records")
    return Book.from_records(np.concatenate(chunks), instrument_id)


def _manifest_instrument(paths: Paths, dataset: str, symbol: str, day: date) -> int | None:
    manifest = paths.market_manifest(dataset, symbol, day)
    if not manifest.exists():
        return None
    return int(json.loads(manifest.read_text(encoding="utf-8"))["instrument_id"])


@dataclass(frozen=True)
class Sources:
    """Raw-file locations of the instruments P2 needs."""

    es: tuple[str, str]
    nq: tuple[str, str]
    spy: tuple[str, str]

    @classmethod
    def from_config(cls, config: ProjectConfig) -> Sources:
        fut, eq = config.datasets.futures, config.datasets.equities
        es = next(s for s in fut.symbols if s.startswith("ES."))
        nq = next(s for s in fut.symbols if s.startswith("NQ."))
        spy = next(s for s in eq.symbols if s == "SPY")
        return cls((fut.dataset, es), (fut.dataset, nq), (eq.dataset, spy))


def available_dates(paths: Paths, config: ProjectConfig) -> list[date]:
    """Dates with an ES file on disk."""
    dataset, symbol = Sources.from_config(config).es
    folder = paths.data_dir / "raw" / "market" / dataset
    suffix = f".{symbol}.dbn.zst"
    return (
        sorted(date.fromisoformat(p.name.removesuffix(suffix)) for p in folder.glob(f"*{suffix}"))
        if folder.exists()
        else []
    )


def process_day(ctx: StageContext, day: date) -> None:
    """Write the event files and the realized-volatility file for one date."""
    src = Sources.from_config(ctx.config)
    paths, log = ctx.paths, ctx.log

    def raw(s: tuple[str, str]) -> Path:
        return paths.raw_market(s[0], day, s[1])

    es_path = raw(src.es)
    if not es_path.exists():
        raise FileNotFoundError(f"{es_path} missing; run ingest_market first")
    responders = {Pair.ES_SPY: src.spy, Pair.ES_NQ: src.nq}
    todo = {
        pair: s
        for pair, s in responders.items()
        if raw(s).exists()
        and (ctx.force or not up_to_date(paths.events(pair.value, day), [es_path, raw(s)]))
    }
    rv_out = paths.realized_vol(day)
    need_rv = ctx.force or not up_to_date(rv_out, [es_path])
    for pair, s in responders.items():
        if not raw(s).exists():
            level = logging.ERROR if pair is Pair.ES_SPY else logging.INFO
            log.log(level, "%s %s: %s not on disk; skipped", day, pair.value, raw(s).name)
    if not todo and not need_rv:
        log.info("%s: events and realized vol up to date", day)
        return

    es = read_book(es_path, _manifest_instrument(paths, *src.es, day))
    triggers = extract_triggers(es)
    log.info(
        "%s: ES %d records -> %d triggers; median ts_recv - ts_event %s ns",
        day,
        len(es),
        triggers.height,
        es.recv_minus_event_ns,
    )
    if need_rv:
        rv = realized_vol(es, ctx.config.session, day, ctx.config.matching.rv_sample_seconds)
        write_parquet_atomic(rv, rv_out)
        record_inputs(rv_out, [es_path])
        log.info(
            "%s: realized vol for %d minutes (%d null)",
            day,
            rv.height,
            rv["realized_vol"].null_count(),
        )
    for pair, s in todo.items():
        book = read_book(raw(s), _manifest_instrument(paths, *s, day))
        responses = extract_responses(book)
        share = aggressor_check(book)
        log.info(
            "%s %s: %s %d records -> %d responses; aggressor check %s; "
            "median ts_recv - ts_event %s ns",
            day,
            pair.value,
            s[1],
            len(book),
            responses.height,
            "n/a" if share is None else f"{share:.3f}",
            book.recv_minus_event_ns,
        )
        if share is not None and share < AGGRESSOR_CHECK_MIN:
            log.warning(
                "%s %s: aggressor check %.3f below %.2f", day, s[1], share, AGGRESSOR_CHECK_MIN
            )
        out = paths.events(pair.value, day)
        write_parquet_atomic(pair_events(triggers, responses), out)
        record_inputs(out, [es_path, raw(s)])


def run(ctx: StageContext) -> None:
    """Extract events for the selected dates."""
    days = ctx.select_dates(available_dates(ctx.paths, ctx.config))
    if not days:
        ctx.log.warning("no raw market files on disk")
    for day in days:
        process_day(ctx, day)


if __name__ == "__main__":
    raise SystemExit(run_stage("extract_events", run, description=__doc__))
