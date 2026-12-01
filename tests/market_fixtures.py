"""Synthetic market data for the P1/P2/P6/P7 tests: DBN files, events and a fake client.

Nothing here touches the network; the fake Databento client records every call so tests
can assert what would have been requested and bought.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import databento_dbn
import numpy as np
import polars as pl
import zstandard

from pipeline.contracts import EVENT_KIND_DTYPE, EventKind

dbn: Any = databento_dbn  # runtime API differs from the bundled stubs (enum vs str)

PX = 1_000_000_000  # Databento fixed-point price scale
UNDEF_PRICE = np.iinfo(np.int64).max


@dataclass(frozen=True)
class Rec:
    """One MBP-1 record (prices in fixed-point units)."""

    ts_event: int
    bid: int
    ask: int
    action: str = "A"
    side: str = "N"
    price: int = UNDEF_PRICE
    ts_recv: int | None = None
    instrument_id: int = 1
    flags: int = 128


_ACTIONS = {
    "A": dbn.Action.ADD,
    "C": dbn.Action.CANCEL,
    "M": dbn.Action.MODIFY,
    "T": dbn.Action.TRADE,
}
_SIDES = {"A": dbn.Side.ASK, "B": dbn.Side.BID, "N": dbn.Side.NONE}


def write_dbn(path: Path, records: Sequence[Rec], dataset: str, symbol: str, stype_in: Any) -> Path:
    """Write ``records`` (in the given order) as a zstd-compressed MBP-1 DBN file."""
    metadata = dbn.Metadata(
        dataset=dataset,
        schema=dbn.Schema.MBP_1,
        start=min((r.ts_event for r in records), default=1),
        stype_in=stype_in,
        stype_out=dbn.SType.INSTRUMENT_ID,
        end=max((r.ts_event for r in records), default=1) + 1,
        symbols=[symbol],
        partial=[],
        not_found=[],
        mappings=[],
    )
    raw = bytearray(metadata.encode())
    for seq, r in enumerate(records):
        msg = dbn.MBP1Msg(
            publisher_id=1,
            instrument_id=r.instrument_id,
            ts_event=r.ts_event,
            price=r.price,
            size=1,
            action=_ACTIONS[r.action],
            side=_SIDES[r.side],
            depth=0,
            flags=r.flags,
            ts_recv=r.ts_recv if r.ts_recv is not None else r.ts_event + 1000,
            ts_in_delta=0,
            sequence=seq,
            levels=dbn.BidAskPair(
                bid_px=r.bid, ask_px=r.ask, bid_sz=1, ask_sz=1, bid_ct=1, ask_ct=1
            ),
        )
        raw += bytes(msg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(zstandard.ZstdCompressor().compress(bytes(raw)))
    return path


def events_frame(
    ts: Sequence[int] | np.ndarray, side: Sequence[int] | np.ndarray, kind: EventKind
) -> pl.DataFrame:
    """An unvalidated events frame (any order)."""
    n = len(ts)
    return pl.DataFrame(
        {
            "ts_event": pl.Series(np.asarray(ts, dtype=np.int64)),
            "side": pl.Series(np.asarray(side, dtype=np.int8)),
            "kind": pl.Series([kind.value] * n, dtype=EVENT_KIND_DTYPE),
        }
    )


@dataclass(frozen=True)
class PlantedModes:
    """Synthetic trigger/response events with responses at planted lags."""

    events: pl.DataFrame
    n_triggers: int


def planted_events(
    start_ns: int,
    n_minutes: int,
    triggers_per_minute: int,
    modes_ms: dict[float, float],
    *,
    noise_per_trigger: float = 2.0,
    jitter_us: float = 10.0,
    seed: int = 1,
) -> PlantedModes:
    """Triggers spread over ``n_minutes``; each spawns a same-signed response at lag
    ``L`` with probability ``modes_ms[L]`` (lag of the planted mode in ms, uniform jitter
    of ``jitter_us`` around it) plus random-signed noise responses uniform in -5..15 ms.
    """
    rng = np.random.default_rng(seed)
    n = n_minutes * triggers_per_minute
    span = n_minutes * 60_000_000_000
    trig_ts = start_ns + np.sort(rng.integers(0, span, n))
    trig_side = rng.choice(np.array([-1, 1], np.int8), n)
    resp_ts: list[np.ndarray] = []
    resp_side: list[np.ndarray] = []
    jitter = int(jitter_us * 1000)
    for lag_ms, prob in modes_ms.items():
        hit = rng.random(n) < prob
        lag_ns = round(lag_ms * 1e6)
        resp_ts.append(trig_ts[hit] + lag_ns + rng.integers(-jitter, jitter + 1, hit.sum()))
        resp_side.append(trig_side[hit])
    n_noise = int(noise_per_trigger * n)
    resp_ts.append(start_ns - 5_000_000 + rng.integers(0, span + 20_000_000, n_noise))
    resp_side.append(rng.choice(np.array([-1, 1], np.int8), n_noise))
    events = pl.concat(
        [
            events_frame(trig_ts, trig_side, EventKind.TRIGGER_MID),
            events_frame(
                np.concatenate(resp_ts), np.concatenate(resp_side), EventKind.RESPONSE_BBO
            ),
        ]
    )
    return PlantedModes(events, n)


# --- fake Databento client --------------------------------------------------------------


@dataclass
class FakeClient:
    """Stands in for ``databento.Historical``; no network, every call recorded."""

    cost: float = 1.0
    instrument_ids: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    records: dict[str, list[Rec]] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.metadata = _Metadata(self)
        self.symbology = _Symbology(self)
        self.timeseries = _Timeseries(self)

    def count(self, name: str) -> int:
        return sum(1 for n, _ in self.calls if n == name)


class _Metadata:
    def __init__(self, parent: FakeClient) -> None:
        self.p = parent

    def get_cost(self, **kw: Any) -> float:
        self.p.calls.append(("get_cost", kw))
        return self.p.cost

    def get_billable_size(self, **kw: Any) -> int:
        self.p.calls.append(("get_billable_size", kw))
        return 123_456

    def list_unit_prices(self, **kw: Any) -> list[dict[str, Any]]:
        self.p.calls.append(("list_unit_prices", kw))
        return [{"mode": "historical-streaming", "unit_prices": {"mbp-1": 1.0}}]


class _Symbology:
    def __init__(self, parent: FakeClient) -> None:
        self.p = parent

    def resolve(self, **kw: Any) -> dict[str, Any]:
        self.p.calls.append(("resolve", kw))
        (symbol,) = kw["symbols"]
        day = date.fromisoformat(kw["start_date"])
        default = [{"d0": day.isoformat(), "d1": kw["end_date"], "s": "1"}]
        return {
            "result": {symbol: self.p.instrument_ids.get(symbol, default)},
            "not_found": [],
            "partial": [],
        }


class _Timeseries:
    def __init__(self, parent: FakeClient) -> None:
        self.p = parent

    def get_range(self, *, path: Path, **kw: Any) -> None:
        self.p.calls.append(("get_range", kw))
        (symbol,) = kw["symbols"]
        stype = dbn.SType.CONTINUOUS if kw["stype_in"] == "continuous" else dbn.SType.RAW_SYMBOL
        recs = self.p.records.get(symbol) or [Rec(ts_event=10, bid=99 * PX, ask=101 * PX)]
        write_dbn(Path(path), recs, kw["dataset"], symbol, stype)
