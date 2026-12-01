"""P1 market ingest: cost-guarded Databento MBP-1 download (FR-01, FR-02).

For each session date and each configured symbol this stage:

1. builds an explicit UTC request window, the ET session (DST-aware, from
   ``SessionConfig.bounds_utc``) padded by ``REQUEST_PAD`` on both sides;
2. asserts with the free ``symbology.resolve`` that the symbol maps to exactly one
   ``instrument_id`` on that date (``ES.v.0``/``NQ.v.0`` front month, ``SPY``);
3. prices the request with the free ``metadata.get_cost`` (and logs the billable size
   and the unit price);
4. refuses the request if its cost exceeds what is left of ``budget_usd_ceiling`` after
   every purchase already in the spend ledger (``manifests/spend_ledger.csv``);
5. appends the purchase to the ledger and flushes it to disk **before** downloading;
6. downloads with ``timeseries.get_range`` to a temporary file, checks the records, moves
   the file to ``data/raw/market/<dataset>/<date>.<symbol>.dbn.zst`` and writes a
   manifest (request parameters, record count, sha256) to ``manifests/market/``.

A date already on disk is skipped and never priced or bought again. A date that the
ledger shows as bought but whose file is missing (an interrupted download) is refused
unless ``--allow-rebuy`` is given, so no retry loop can buy the same data twice.
``--dry-run`` resolves and prices every request and logs the total without buying.

The API key comes only from ``DATABENTO_API_KEY``; if unset, it is loaded from
``~/.config/rain-gauge/.env`` into the process environment. It is never logged, printed
or written anywhere.

One request is made per symbol so that an optional symbol (the ES->NQ control) can be
bought later without re-buying the others; Databento bills by bytes, so splitting the
request does not change the cost.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import uuid
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.cli import StageContext, run_stage
from pipeline.config import DatasetSpec, ProjectConfig, SessionConfig
from pipeline.paths import Paths
from pipeline.stage_io import dbn_chunks, sha256_file

API_KEY_ENV_VAR = "DATABENTO_API_KEY"
DOTENV_PATH = Path.home() / ".config" / "rain-gauge" / ".env"
"""Optional fallback for the API key (``KEY=value`` lines); never committed."""

REQUEST_PAD = timedelta(minutes=5)
"""Padding on each side of the untrimmed session, e.g. 13:25-20:05 UTC in summer."""

ALLOWED_SCHEMA = "mbp-1"
"""MBP-1 already carries trades; no other schema is ever bought (PRECOMMIT.md)."""

FORBIDDEN_SYMBOL_MARKERS = ("ALL_SYMBOLS", ".FUT", ".OPT")
"""Parent and all-symbol requests pull every outright and spread; never allowed."""

LEDGER_COLUMNS = (
    "recorded_utc",
    "job_id",
    "session_date",
    "dataset",
    "schema",
    "stype_in",
    "symbols",
    "start_utc",
    "end_utc",
    "cost_usd",
)
"""Header of the append-only spend ledger."""

_RECORD_CHUNK = 1_000_000


class IngestError(RuntimeError):
    """Base class for refusals and failures in P1."""


class MissingApiKeyError(IngestError):
    """No Databento API key in the environment or the fallback file."""


class BudgetExceededError(IngestError):
    """A request would take cumulative spend above ``budget_usd_ceiling``."""


class SymbologyError(IngestError):
    """A symbol does not resolve to exactly one instrument on the session date."""


class RebuyRefusedError(IngestError):
    """The ledger shows this request was already bought; it is not bought again."""


class DownloadCheckError(IngestError):
    """The downloaded file does not contain what was requested."""


# --- API key ----------------------------------------------------------------------------


def _parse_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        values[key] = value.strip().strip("'\"")
    return values


def load_api_key(env: MutableMapping[str, str] | None = None, dotenv: Path | None = None) -> str:
    """Return the Databento API key from ``DATABENTO_API_KEY`` or the fallback ``.env``.

    A key read from the file is put into ``env`` (default ``os.environ``) for this process
    only. The key itself never appears in any message or log line.
    """
    env = os.environ if env is None else env
    key = env.get(API_KEY_ENV_VAR, "").strip()
    if key:
        return key
    dotenv = DOTENV_PATH if dotenv is None else dotenv
    if dotenv.is_file():
        key = _parse_dotenv(dotenv).get(API_KEY_ENV_VAR, "").strip()
        if key:
            env[API_KEY_ENV_VAR] = key
            return key
    raise MissingApiKeyError(f"set {API_KEY_ENV_VAR} (or add it to {dotenv}) to buy market data")


# --- requests ---------------------------------------------------------------------------


def request_window(
    session: SessionConfig, day: date, pad: timedelta = REQUEST_PAD
) -> tuple[datetime, datetime]:
    """Explicit UTC ``[start, end)`` of the request for ``day``: the untrimmed session ± pad."""
    start, end = session.bounds_utc(day, trimmed=False)
    return start - pad, end + pad


@dataclass(frozen=True)
class MarketRequest:
    """One Databento request: one symbol, one dataset, one explicit UTC window."""

    session_date: date
    dataset: str
    schema: str
    stype_in: str
    symbol: str
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if self.schema != ALLOWED_SCHEMA:
            raise IngestError(f"schema {self.schema!r} refused: only {ALLOWED_SCHEMA} is bought")
        if any(marker in self.symbol.upper() for marker in FORBIDDEN_SYMBOL_MARKERS):
            raise IngestError(f"parent or all-symbol request refused: {self.symbol!r}")
        if self.start.tzinfo is None or self.end.tzinfo is None or not self.start < self.end:
            raise IngestError("request window must be explicit, timezone-aware and non-empty")

    def params(self) -> dict[str, Any]:
        """Keyword arguments shared by ``get_cost``, ``get_billable_size`` and ``get_range``."""
        return {
            "dataset": self.dataset,
            "schema": self.schema,
            "stype_in": self.stype_in,
            "symbols": [self.symbol],
            "start": self.start.astimezone(UTC).isoformat(),
            "end": self.end.astimezone(UTC).isoformat(),
        }

    def describe(self) -> str:
        """Short human-readable description for logs."""
        fmt = "%Y-%m-%dT%H:%MZ"
        return (
            f"{self.dataset} {self.schema} {self.symbol} "
            f"{self.start.astimezone(UTC):{fmt}}-{self.end.astimezone(UTC):{fmt}}"
        )


def plan_requests(
    config: ProjectConfig, day: date, symbols: Iterable[str] | None = None
) -> list[MarketRequest]:
    """All requests for ``day``: every configured symbol, or the ``symbols`` subset."""
    specs: list[DatasetSpec] = [config.datasets.futures, config.datasets.equities]
    configured = [s for spec in specs for s in spec.symbols]
    wanted = list(configured) if symbols is None else list(symbols)
    unknown = sorted(set(wanted) - set(configured))
    if unknown:
        raise IngestError(f"symbols not in config: {unknown} (configured: {configured})")
    start, end = request_window(config.session, day)
    return [
        MarketRequest(
            session_date=day,
            dataset=spec.dataset,
            schema=spec.record_schema,
            stype_in=spec.stype_in.value,
            symbol=symbol,
            start=start,
            end=end,
        )
        for spec in specs
        for symbol in spec.symbols
        if symbol in wanted
    ]


# --- spend ledger and cost guard --------------------------------------------------------


class SpendLedger:
    """Append-only CSV of every purchase; the source of truth for cumulative spend."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def rows(self) -> list[dict[str, str]]:
        """All ledger rows (empty if the ledger does not exist yet)."""
        if not self.path.exists():
            return []
        with self.path.open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            if tuple(reader.fieldnames or ()) != LEDGER_COLUMNS:
                raise IngestError(f"{self.path}: unexpected header {reader.fieldnames}")
            return list(reader)

    def total(self) -> float:
        """Cumulative recorded spend in USD."""
        return sum(float(row["cost_usd"]) for row in self.rows())

    def bought(self, request: MarketRequest) -> bool:
        """True if the ledger already holds this dataset, symbol and session date."""
        return any(
            row["dataset"] == request.dataset
            and row["symbols"] == request.symbol
            and row["session_date"] == request.session_date.isoformat()
            for row in self.rows()
        )

    def append(self, request: MarketRequest, cost_usd: float, job_id: str) -> None:
        """Record a purchase and force it to disk before anything is downloaded."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = not self.path.exists() or self.path.stat().st_size == 0
        row = {
            "recorded_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "job_id": job_id,
            "session_date": request.session_date.isoformat(),
            "dataset": request.dataset,
            "schema": request.schema,
            "stype_in": request.stype_in,
            "symbols": request.symbol,
            "start_utc": request.start.astimezone(UTC).isoformat(),
            "end_utc": request.end.astimezone(UTC).isoformat(),
            "cost_usd": f"{cost_usd:.6f}",
        }
        with self.path.open("a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=LEDGER_COLUMNS)
            if new:
                writer.writeheader()
            writer.writerow(row)
            fh.flush()
            os.fsync(fh.fileno())


@dataclass(frozen=True)
class CostGuard:
    """Refuses any request whose price exceeds what is left of the budget ceiling."""

    ceiling_usd: float | None
    ledger: SpendLedger

    def remaining(self) -> float:
        """Budget left after every recorded purchase (0 when no ceiling is configured)."""
        if self.ceiling_usd is None:
            return 0.0
        return self.ceiling_usd - self.ledger.total()

    def check(self, request: MarketRequest, cost_usd: float) -> None:
        """Raise :class:`BudgetExceededError` unless ``cost_usd`` fits in the remaining budget."""
        if self.ceiling_usd is None:
            raise BudgetExceededError("budget_usd_ceiling is not set; refusing every purchase")
        if not np.isfinite(cost_usd) or cost_usd < 0:
            raise BudgetExceededError(f"invalid quoted cost {cost_usd!r} for {request.describe()}")
        spent = self.ledger.total()
        if spent + cost_usd > self.ceiling_usd:
            raise BudgetExceededError(
                f"refusing {request.describe()}: cost ${cost_usd:.4f} + spent ${spent:.4f} "
                f"exceeds ceiling ${self.ceiling_usd:.2f}"
            )


# --- symbology and download checks ------------------------------------------------------


def resolve_instrument(client: Any, request: MarketRequest) -> int:
    """Assert the symbol maps to exactly one ``instrument_id`` on the session date."""
    day = request.session_date
    result: Mapping[str, Any] = client.symbology.resolve(
        dataset=request.dataset,
        symbols=[request.symbol],
        stype_in=request.stype_in,
        stype_out="instrument_id",
        start_date=day.isoformat(),
        end_date=(day + timedelta(days=1)).isoformat(),
    )
    if result.get("not_found") or result.get("partial"):
        raise SymbologyError(
            f"{request.symbol} on {day}: not_found={result.get('not_found')} "
            f"partial={result.get('partial')}"
        )
    mappings = result.get("result", {}).get(request.symbol, [])
    covering = [
        m for m in mappings if date.fromisoformat(m["d0"]) <= day < date.fromisoformat(m["d1"])
    ]
    ids = {str(m["s"]) for m in covering}
    if len(ids) != 1:
        raise SymbologyError(f"{request.symbol} on {day}: expected one instrument, got {ids}")
    return int(ids.pop())


@dataclass(frozen=True)
class DbnSummary:
    """What a downloaded DBN file contains."""

    record_count: int
    instrument_ids: frozenset[int]
    first_ts_recv: int | None
    last_ts_recv: int | None


def summarize_dbn(path: Path) -> DbnSummary:
    """Count records and collect instrument ids, reading the file in chunks."""
    count = 0
    ids: set[int] = set()
    first: int | None = None
    last: int | None = None
    for chunk in dbn_chunks(path, _RECORD_CHUNK):
        count += len(chunk)
        ids.update(int(i) for i in np.unique(chunk["instrument_id"]))
        if first is None:
            first = int(chunk["ts_recv"][0])
        last = int(chunk["ts_recv"][-1])
    return DbnSummary(count, frozenset(ids), first, last)


# --- one request ------------------------------------------------------------------------


@dataclass(frozen=True)
class IngestResult:
    """Outcome of one request."""

    request: MarketRequest
    status: str
    """``cached``, ``priced`` (dry run) or ``bought``."""
    cost_usd: float | None = None


def ingest_request(
    client: Any,
    request: MarketRequest,
    paths: Paths,
    guard: CostGuard,
    log: logging.Logger,
    *,
    dry_run: bool = False,
    allow_rebuy: bool = False,
    summarize: Callable[[Path], DbnSummary] = summarize_dbn,
) -> IngestResult:
    """Run the guarded ingest for one request (see the module docstring for the steps)."""
    out = paths.raw_market(request.dataset, request.session_date, request.symbol)
    if out.exists():
        log.info("cached %s -> %s; not requested again", request.describe(), out)
        return IngestResult(request, "cached")
    if guard.ledger.bought(request) and not allow_rebuy:
        raise RebuyRefusedError(
            f"{request.describe()} is in the spend ledger but {out} is missing; "
            "pass --allow-rebuy to buy it again"
        )

    instrument_id = resolve_instrument(client, request)
    cost = float(client.metadata.get_cost(**request.params()))
    size = int(client.metadata.get_billable_size(**request.params()))
    log.info(
        "priced %s: instrument_id=%d billable=%.3f GB cost=$%.4f (spent $%.4f, remaining $%.4f)",
        request.describe(),
        instrument_id,
        size / 1e9,
        cost,
        guard.ledger.total(),
        guard.remaining(),
    )
    if dry_run:
        return IngestResult(request, "priced", cost)

    guard.check(request, cost)
    job_id = uuid.uuid4().hex
    guard.ledger.append(request, cost, job_id)
    log.info("ledger: recorded job %s ($%.4f) before download", job_id, cost)

    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    client.timeseries.get_range(**request.params(), path=part)
    summary = summarize(part)
    if summary.record_count == 0:
        raise DownloadCheckError(f"{request.describe()}: downloaded file has no records")
    if summary.instrument_ids != {instrument_id}:
        raise DownloadCheckError(
            f"{request.describe()}: expected instrument {instrument_id}, "
            f"file has {sorted(summary.instrument_ids)}"
        )
    part.replace(out)
    write_manifest(paths, request, job_id, instrument_id, cost, size, summary, out)
    log.info("bought %s: %d records -> %s", request.describe(), summary.record_count, out)
    return IngestResult(request, "bought", cost)


def write_manifest(
    paths: Paths,
    request: MarketRequest,
    job_id: str,
    instrument_id: int,
    cost_usd: float,
    billable_bytes: int,
    summary: DbnSummary,
    out: Path,
) -> Path:
    """Write the per-request manifest JSON (no prices, no key)."""
    manifest = paths.market_manifest(request.dataset, request.symbol, request.session_date)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    params = request.params()
    doc = {
        "job_id": job_id,
        "ingested_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "request": {**params, "session_date": request.session_date.isoformat()},
        "instrument_id": instrument_id,
        "cost_usd": round(cost_usd, 6),
        "billable_bytes": billable_bytes,
        "record_count": summary.record_count,
        "first_ts_recv": summary.first_ts_recv,
        "last_ts_recv": summary.last_ts_recv,
        "file": out.relative_to(paths.data_dir).as_posix(),
        "file_bytes": out.stat().st_size,
        "sha256": sha256_file(out),
    }
    manifest.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return manifest


# --- stage ------------------------------------------------------------------------------


def configured_dates(config: ProjectConfig) -> list[date]:
    """Every date in ``dates`` (kill test and extended sample)."""
    d = config.dates
    return [*d.killtest_storm, *d.killtest_dry, *d.extended_storm, *d.extended_dry]


def make_client(env: MutableMapping[str, str] | None = None) -> Any:
    """A Databento Historical client with the key from :func:`load_api_key`."""
    import databento as db

    return db.Historical(key=load_api_key(env))


def log_unit_prices(client: Any, datasets: Iterable[str], log: logging.Logger) -> None:
    """Log the free unit-price table for the MBP-1 schema of each dataset."""
    for dataset in sorted(set(datasets)):
        for entry in client.metadata.list_unit_prices(dataset=dataset):
            price = entry.get("unit_prices", {}).get(ALLOWED_SCHEMA)
            log.info(
                "unit price %s %s %s: $%s/GB", dataset, entry.get("mode"), ALLOWED_SCHEMA, price
            )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Stage-specific options."""
    parser.add_argument(
        "--dry-run", action="store_true", help="resolve and price every request; buy nothing"
    )
    parser.add_argument(
        "--symbols",
        type=lambda s: [x.strip() for x in s.split(",") if x.strip()],
        help="comma-separated subset of the configured symbols (default: all)",
    )
    parser.add_argument(
        "--allow-rebuy",
        action="store_true",
        help="re-buy a request the ledger shows as bought but whose file is missing",
    )


def run(ctx: StageContext, client: Any = None) -> None:
    """Ingest every selected date and symbol under the cost guard."""
    days = ctx.select_dates(configured_dates(ctx.config))
    if not days:
        ctx.log.warning("no dates selected (dates in config are empty)")
        return
    symbols: list[str] | None = getattr(ctx.args, "symbols", None)
    dry_run: bool = getattr(ctx.args, "dry_run", False)
    requests = [r for day in days for r in plan_requests(ctx.config, day, symbols)]
    client = make_client() if client is None else client
    log_unit_prices(client, {r.dataset for r in requests}, ctx.log)
    guard = CostGuard(ctx.config.budget_usd_ceiling, SpendLedger(ctx.paths.spend_ledger))
    results = [
        ingest_request(
            client,
            request,
            ctx.paths,
            guard,
            ctx.log,
            dry_run=dry_run,
            allow_rebuy=getattr(ctx.args, "allow_rebuy", False),
        )
        for request in requests
    ]
    priced = sum(r.cost_usd or 0.0 for r in results)
    counts = {s: sum(r.status == s for r in results) for s in ("cached", "priced", "bought")}
    ctx.log.info(
        "%s: %s; total $%.4f; ledger total $%.4f of ceiling %s",
        "dry run" if dry_run else "ingest",
        counts,
        priced,
        guard.ledger.total(),
        ctx.config.budget_usd_ceiling,
    )
    if dry_run:
        ctx.log.info("dry-run plan: %s", json.dumps([_plan_row(r) for r in results]))


def _plan_row(result: IngestResult) -> dict[str, Any]:
    row = asdict(result.request)
    row = {k: v.isoformat() if isinstance(v, date | datetime) else v for k, v in row.items()}
    return {**row, "status": result.status, "cost_usd": result.cost_usd}


if __name__ == "__main__":
    raise SystemExit(
        run_stage("ingest_market", run, description=__doc__, add_arguments=add_arguments)
    )
