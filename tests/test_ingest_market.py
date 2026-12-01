"""P1 tests: cost guard, spend ledger, idempotence, symbology and request windows.

The Databento client is always the fake from ``tests.market_fixtures``: CI has no key.
"""

from __future__ import annotations

import csv
import json
import logging
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from pipeline.config import ProjectConfig, load_config
from pipeline.ingest_market import (
    API_KEY_ENV_VAR,
    LEDGER_COLUMNS,
    BudgetExceededError,
    CostGuard,
    DownloadCheckError,
    IngestError,
    MarketRequest,
    MissingApiKeyError,
    RebuyRefusedError,
    SpendLedger,
    SymbologyError,
    ingest_request,
    load_api_key,
    plan_requests,
    request_window,
)
from pipeline.paths import Paths
from tests.market_fixtures import PX, FakeClient, Rec

DAY = date(2024, 7, 10)
LOG = logging.getLogger("test.ingest")


@pytest.fixture
def cfg() -> ProjectConfig:
    return load_config()


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return Paths(root=tmp_path)


def _request(cfg: ProjectConfig, symbol: str = "SPY", day: date = DAY) -> MarketRequest:
    (req,) = plan_requests(cfg, day, [symbol])
    return req


def _guard(paths: Paths, ceiling: float | None = 25.0) -> CostGuard:
    return CostGuard(ceiling, SpendLedger(paths.spend_ledger))


# --- request windows and DST (FR-10) ----------------------------------------------------


@pytest.mark.parametrize(
    ("day", "start", "end"),
    [
        (date(2024, 3, 8), "14:25", "21:05"),  # Friday before the spring-forward switch
        (date(2024, 3, 11), "13:25", "20:05"),  # Monday after it
        (date(2024, 11, 1), "13:25", "20:05"),  # Friday before the fall-back switch
        (date(2024, 11, 4), "14:25", "21:05"),  # Monday after it
        (date(2024, 7, 10), "13:25", "20:05"),
    ],
)
def test_request_window_follows_dst(cfg: ProjectConfig, day: date, start: str, end: str) -> None:
    lo, hi = request_window(cfg.session, day)
    assert lo.tzinfo is not None
    assert lo.astimezone(UTC).strftime("%H:%M") == start
    assert hi.astimezone(UTC).strftime("%H:%M") == end
    assert lo.astimezone(UTC).date() == day == hi.astimezone(UTC).date()


def test_plan_requests_one_per_symbol(cfg: ProjectConfig) -> None:
    reqs = plan_requests(cfg, DAY)
    assert [(r.dataset, r.symbol, r.stype_in) for r in reqs] == [
        ("GLBX.MDP3", "ES.v.0", "continuous"),
        ("GLBX.MDP3", "NQ.v.0", "continuous"),
        ("XNAS.ITCH", "SPY", "raw_symbol"),
    ]
    assert all(r.schema == "mbp-1" for r in reqs)
    params = reqs[0].params()
    assert params["start"] == "2024-07-10T13:25:00+00:00"
    assert params["end"] == "2024-07-10T20:05:00+00:00"
    assert params["symbols"] == ["ES.v.0"]


def test_plan_requests_rejects_unknown_symbols(cfg: ProjectConfig) -> None:
    with pytest.raises(IngestError, match="not in config"):
        plan_requests(cfg, DAY, ["QQQ"])


@pytest.mark.parametrize(
    ("schema", "symbol"),
    [("trades", "SPY"), ("mbp-10", "SPY"), ("mbp-1", "ES.FUT"), ("mbp-1", "ALL_SYMBOLS")],
)
def test_forbidden_requests(schema: str, symbol: str) -> None:
    start = datetime(2024, 7, 10, 13, 25, tzinfo=UTC)
    end = datetime(2024, 7, 10, 20, 5, tzinfo=UTC)
    with pytest.raises(IngestError, match="refused"):
        MarketRequest(DAY, "XNAS.ITCH", schema, "raw_symbol", symbol, start, end)


def test_naive_window_refused() -> None:
    with pytest.raises(IngestError, match="explicit"):
        MarketRequest(
            DAY,
            "XNAS.ITCH",
            "mbp-1",
            "raw_symbol",
            "SPY",
            datetime(2024, 7, 10),
            datetime(2024, 7, 11),
        )


# --- cost guard and ledger (FR-01) ------------------------------------------------------


def test_cost_above_ceiling_raises_and_buys_nothing(cfg: ProjectConfig, paths: Paths) -> None:
    client = FakeClient(cost=25.01)
    with pytest.raises(BudgetExceededError, match="exceeds ceiling"):
        ingest_request(client, _request(cfg), paths, _guard(paths), LOG)
    assert client.count("get_range") == 0
    assert not paths.spend_ledger.exists()


def test_ledger_blocks_cumulative_overrun(cfg: ProjectConfig, paths: Paths) -> None:
    client = FakeClient(cost=10.0)
    guard = _guard(paths)
    for day in (date(2024, 7, 10), date(2024, 7, 11)):
        assert ingest_request(client, _request(cfg, day=day), paths, guard, LOG).status == "bought"
    assert guard.ledger.total() == pytest.approx(20.0)
    # the third $10 request alone is under the ceiling, but cumulative spend would be $30
    with pytest.raises(BudgetExceededError, match="spent"):
        ingest_request(client, _request(cfg, day=date(2024, 7, 12)), paths, guard, LOG)
    assert client.count("get_range") == 2


def test_ledger_persists_across_guards(cfg: ProjectConfig, paths: Paths) -> None:
    ingest_request(FakeClient(cost=20.0), _request(cfg), paths, _guard(paths), LOG)
    fresh = _guard(paths)  # e.g. a new process
    with pytest.raises(BudgetExceededError):
        ingest_request(
            FakeClient(cost=6.0), _request(cfg, day=date(2024, 7, 11)), paths, fresh, LOG
        )


def test_no_ceiling_refuses_everything(cfg: ProjectConfig, paths: Paths) -> None:
    with pytest.raises(BudgetExceededError, match="not set"):
        ingest_request(FakeClient(cost=0.01), _request(cfg), paths, _guard(paths, None), LOG)


def test_ledger_written_before_download(cfg: ProjectConfig, paths: Paths) -> None:
    client = FakeClient(cost=1.5)
    seen: list[int] = []
    original = client.timeseries.get_range

    def spy(**kw: object) -> None:
        seen.append(len(SpendLedger(paths.spend_ledger).rows()))
        original(**kw)  # type: ignore[arg-type]

    client.timeseries.get_range = spy  # type: ignore[method-assign]
    ingest_request(client, _request(cfg), paths, _guard(paths), LOG)
    assert seen == [1]
    with paths.spend_ledger.open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert tuple(rows[0]) == LEDGER_COLUMNS
    row = rows[0]
    assert (row["dataset"], row["schema"], row["symbols"], row["session_date"]) == (
        "XNAS.ITCH",
        "mbp-1",
        "SPY",
        "2024-07-10",
    )
    assert float(row["cost_usd"]) == pytest.approx(1.5)
    assert row["start_utc"] == "2024-07-10T13:25:00+00:00"
    assert len(row["job_id"]) == 32


def test_cached_date_never_requested_again(cfg: ProjectConfig, paths: Paths) -> None:
    client = FakeClient(cost=1.0)
    guard = _guard(paths)
    assert ingest_request(client, _request(cfg), paths, guard, LOG).status == "bought"
    calls = len(client.calls)
    assert ingest_request(client, _request(cfg), paths, guard, LOG).status == "cached"
    assert len(client.calls) == calls  # not even priced
    assert guard.ledger.total() == pytest.approx(1.0)


def test_interrupted_download_is_not_rebought(cfg: ProjectConfig, paths: Paths) -> None:
    client = FakeClient(cost=1.0)

    def fail(**kw: object) -> None:
        raise ConnectionError("dropped")

    client.timeseries.get_range = fail  # type: ignore[method-assign]
    with pytest.raises(ConnectionError):
        ingest_request(client, _request(cfg), paths, _guard(paths), LOG)
    assert SpendLedger(paths.spend_ledger).total() == pytest.approx(1.0)  # spend recorded
    retry = FakeClient(cost=1.0)
    with pytest.raises(RebuyRefusedError, match="allow-rebuy"):
        ingest_request(retry, _request(cfg), paths, _guard(paths), LOG)
    assert retry.calls == []
    result = ingest_request(retry, _request(cfg), paths, _guard(paths), LOG, allow_rebuy=True)
    assert result.status == "bought"
    assert SpendLedger(paths.spend_ledger).total() == pytest.approx(2.0)


def test_dry_run_prices_without_buying(cfg: ProjectConfig, paths: Paths) -> None:
    client = FakeClient(cost=99.0)  # over the ceiling: a dry run still only prices
    result = ingest_request(client, _request(cfg), paths, _guard(paths), LOG, dry_run=True)
    assert (result.status, result.cost_usd) == ("priced", 99.0)
    assert client.count("get_range") == 0
    assert not paths.spend_ledger.exists()


def test_invalid_cost_refused(cfg: ProjectConfig, paths: Paths) -> None:
    with pytest.raises(BudgetExceededError, match="invalid"):
        ingest_request(FakeClient(cost=float("nan")), _request(cfg), paths, _guard(paths), LOG)


# --- symbology and download checks ------------------------------------------------------


def test_symbology_requires_exactly_one_instrument(cfg: ProjectConfig, paths: Paths) -> None:
    two = [
        {"d0": "2024-07-10", "d1": "2024-07-11", "s": "118"},
        {"d0": "2024-07-10", "d1": "2024-07-11", "s": "119"},
    ]
    client = FakeClient(instrument_ids={"ES.v.0": two})
    with pytest.raises(SymbologyError, match="one instrument"):
        ingest_request(client, _request(cfg, "ES.v.0"), paths, _guard(paths), LOG)
    assert client.count("get_cost") == 0


def test_symbology_missing_date(cfg: ProjectConfig, paths: Paths) -> None:
    client = FakeClient(
        instrument_ids={"SPY": [{"d0": "2024-07-11", "d1": "2024-07-12", "s": "1"}]}
    )
    with pytest.raises(SymbologyError):
        ingest_request(client, _request(cfg), paths, _guard(paths), LOG)


def test_download_with_wrong_instrument_is_rejected(cfg: ProjectConfig, paths: Paths) -> None:
    client = FakeClient(
        records={"SPY": [Rec(ts_event=10, bid=99 * PX, ask=101 * PX, instrument_id=7)]}
    )
    with pytest.raises(DownloadCheckError, match="expected instrument 1"):
        ingest_request(client, _request(cfg), paths, _guard(paths), LOG)
    assert not paths.raw_market("XNAS.ITCH", DAY, "SPY").exists()


def test_manifest_contents(cfg: ProjectConfig, paths: Paths) -> None:
    recs = [Rec(ts_event=10 + i, bid=99 * PX, ask=101 * PX) for i in range(5)]
    client = FakeClient(cost=0.25, records={"SPY": recs})
    ingest_request(client, _request(cfg), paths, _guard(paths), LOG)
    raw = paths.raw_market("XNAS.ITCH", DAY, "SPY")
    doc = json.loads(paths.market_manifest("XNAS.ITCH", "SPY", DAY).read_text())
    assert doc["record_count"] == 5
    assert doc["instrument_id"] == 1
    assert doc["file"] == "raw/market/XNAS.ITCH/2024-07-10.SPY.dbn.zst"
    assert doc["file_bytes"] == raw.stat().st_size
    assert len(doc["sha256"]) == 64
    assert doc["request"]["schema"] == "mbp-1"
    assert doc["cost_usd"] == 0.25


# --- API key handling -------------------------------------------------------------------


def test_api_key_from_env(tmp_path: Path) -> None:
    env = {API_KEY_ENV_VAR: "db-env"}
    assert load_api_key(env, tmp_path / "missing.env") == "db-env"


def test_api_key_from_dotenv(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("# comment\nOTHER=1\nexport DATABENTO_API_KEY='db-file'\n")
    env: dict[str, str] = {}
    assert load_api_key(env, dotenv) == "db-file"
    assert env[API_KEY_ENV_VAR] == "db-file"


def test_missing_api_key_message_has_no_secret(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("SOMETHING_ELSE=db-secret\n")
    with pytest.raises(MissingApiKeyError) as exc:
        load_api_key({}, dotenv)
    assert "db-secret" not in str(exc.value)


def test_key_never_logged(
    cfg: ProjectConfig, paths: Paths, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "db-very-secret-key"
    env = {API_KEY_ENV_VAR: secret}
    assert load_api_key(env) == secret
    with caplog.at_level(logging.DEBUG):
        ingest_request(FakeClient(), _request(cfg), paths, _guard(paths), LOG)
    assert secret not in caplog.text
    for path in paths.root.rglob("*"):
        if path.is_file() and path.suffix in {".csv", ".json"}:
            assert secret not in path.read_text()
