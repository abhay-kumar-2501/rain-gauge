"""End-to-end market chain on synthetic data: P1 (fake client) -> P2 -> P6 -> P7."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from pipeline import extract_events, features, histograms, ingest_market
from pipeline.cli import EXIT_OK, StageContext, run_stage
from pipeline.config import load_config
from pipeline.contracts import EVENTS, FEATURES, Pair, histogram_contract
from pipeline.histograms import pooled_counts
from pipeline.ingest_market import SpendLedger
from pipeline.paths import Paths
from tests.market_fixtures import PX, FakeClient, Rec

DAY = date(2024, 7, 10)
SPY_LAG_NS = 4_020_000
NQ_LAG_NS = 60_000


def _books() -> dict[str, list[Rec]]:
    """ES moves once a second; SPY follows 4.02 ms later and NQ 60 us later."""
    cfg = load_config()
    start, end = ingest_market.request_window(cfg.session, DAY)
    t0 = int(start.timestamp()) * 1_000_000_000
    n = int((end - start).total_seconds())
    rng = np.random.default_rng(4)
    steps = rng.choice([-1, 1], n)
    mid = 5000 + np.cumsum(steps)
    es, spy, nq = [], [], []
    for i in range(n):
        t = t0 + i * 1_000_000_000 + 1000
        m = int(mid[i])
        es.append(Rec(t, m * PX, (m + 1) * PX))
        spy.append(Rec(t + SPY_LAG_NS, (m // 10) * PX, (m // 10) * PX + m % 10 * PX // 10 + PX))
        nq.append(Rec(t + NQ_LAG_NS, (3 * m) * PX, (3 * m + 1) * PX))
        if i % 7 == 0:  # some aggressive SPY trades in the direction of the move
            side = "B" if steps[i] > 0 else "A"
            ask = spy[-1].ask
            bid = spy[-1].bid
            spy.append(
                Rec(
                    t + SPY_LAG_NS + 10,
                    bid,
                    ask,
                    action="T",
                    side=side,
                    price=ask if side == "B" else bid,
                )
            )
    return {"ES.v.0": es, "SPY": spy, "NQ.v.0": nq}


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Paths, FakeClient]:
    paths = Paths(root=tmp_path_factory.mktemp("repo"))
    (paths.root / "config").mkdir()
    (paths.root / "config" / "exclusions.csv").write_text(
        Path("config/exclusions.csv").read_text(encoding="utf-8"), encoding="utf-8"
    )
    client = FakeClient(cost=0.5, records=_books())
    argv = ["--date", DAY.isoformat()]

    def ingest(ctx: StageContext) -> None:
        ingest_market.run(ctx, client=client)

    assert (
        run_stage(
            "ingest_market",
            ingest,
            argv=argv,
            paths=paths,
            add_arguments=ingest_market.add_arguments,
        )
        == EXIT_OK
    )
    assert run_stage("extract_events", extract_events.run, argv=argv, paths=paths) == EXIT_OK
    assert (
        run_stage(
            "histograms",
            histograms.run,
            argv=[*argv, "--replicates", "20"],
            paths=paths,
            add_arguments=histograms.add_arguments,
        )
        == EXIT_OK
    )
    assert run_stage("features", features.run, argv=argv, paths=paths) == EXIT_OK
    return paths, client


def test_ingest_outputs(built: tuple[Paths, FakeClient]) -> None:
    paths, client = built
    assert client.count("get_range") == 3
    assert SpendLedger(paths.spend_ledger).total() == pytest.approx(1.5)
    for dataset, symbol in [("GLBX.MDP3", "ES.v.0"), ("GLBX.MDP3", "NQ.v.0"), ("XNAS.ITCH", "SPY")]:
        assert paths.raw_market(dataset, DAY, symbol).exists()
        doc = json.loads(paths.market_manifest(dataset, symbol, DAY).read_text())
        assert doc["record_count"] > 20_000


def test_events_and_histograms(built: tuple[Paths, FakeClient]) -> None:
    paths, _ = built
    cfg = load_config()
    for pair in (Pair.ES_SPY, Pair.ES_NQ):
        EVENTS.validate(pl.read_parquet(paths.events(pair.value, DAY)))
    hist = histogram_contract(cfg.histogram.n_bins).validate(
        pl.read_parquet(paths.histograms(Pair.ES_SPY.value, DAY))
    )
    assert hist.height == 390 * 21
    counts, n = pooled_counts(hist)
    assert n == 390 * 60
    lag_bin = (SPY_LAG_NS - cfg.histogram.lag_min_ns) // cfg.histogram.bin_ns
    assert int(np.argmax(counts)) == lag_bin
    nq_counts, _ = pooled_counts(pl.read_parquet(paths.histograms(Pair.ES_NQ.value, DAY)))
    nq_mode_ms = (cfg.histogram.lag_min_ns + np.argmax(nq_counts) * cfg.histogram.bin_ns) / 1e6
    assert 0 <= nq_mode_ms < 0.1  # zero-distance control: mode under 0.1 ms
    fine = pl.read_parquet(paths.histograms_fine(Pair.ES_SPY.value, DAY))
    assert fine.height == 390
    assert paths.realized_vol(DAY).exists()


def test_features_output(built: tuple[Paths, FakeClient]) -> None:
    paths, _ = built
    df = FEATURES.validate(pl.read_parquet(paths.features(DAY)))
    assert df.height == 2 * 380
    spy = df.filter(pl.col("pair") == Pair.ES_SPY.value)
    assert spy["peak_loc"].median() == pytest.approx(4.025)
    assert spy["n"].min() == 60
    assert not spy["fallback"].any()
    assert spy.filter(pl.col("excluded")).height == 8  # release windows at 10:00 and 14:00
    assert spy["L50"].null_count() == spy.height  # no weather file yet
    assert spy["realized_vol"].null_count() == 0
    assert spy["session_date"].unique().to_list() == [DAY]


def test_rerun_is_idempotent(built: tuple[Paths, FakeClient]) -> None:
    paths, client = built
    outputs = [
        paths.events(Pair.ES_SPY.value, DAY),
        paths.histograms(Pair.ES_SPY.value, DAY),
        paths.features(DAY),
    ]
    before = [p.stat().st_mtime_ns for p in outputs]
    calls = len(client.calls)
    argv = ["--date", DAY.isoformat()]

    def ingest(ctx: StageContext) -> None:
        ingest_market.run(ctx, client=client)

    assert run_stage("ingest_market", ingest, argv=argv, paths=paths) == EXIT_OK
    assert client.count("get_range") == 3  # cached: nothing bought again
    assert all(name == "list_unit_prices" for name, _ in client.calls[calls:])
    assert run_stage("extract_events", extract_events.run, argv=argv, paths=paths) == EXIT_OK
    assert run_stage("histograms", histograms.run, argv=argv, paths=paths) == EXIT_OK
    assert run_stage("features", features.run, argv=argv, paths=paths) == EXIT_OK
    assert [p.stat().st_mtime_ns for p in outputs] == before
    assert SpendLedger(paths.spend_ledger).total() == pytest.approx(1.5)
