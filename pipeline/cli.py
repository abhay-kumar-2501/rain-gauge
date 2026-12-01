"""Shared command-line entry point for pipeline stages.

Every stage is a CLI taking ``--date YYYY-MM-DD`` or ``--all`` (build spec,
"Conventions"). A stage module defines ``run(ctx: StageContext) -> None`` and ends with::

    if __name__ == "__main__":
        raise SystemExit(run_stage("extract_events", run, description=__doc__))

``run_stage`` parses arguments, sets up logging, loads the validated config and calls
``run``. Stages resolve ``--all`` themselves via :meth:`StageContext.select_dates`, because
"all" means different things per stage (configured dates, files present upstream, ...).
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pipeline.config import ConfigError, ProjectConfig, load_config
from pipeline.paths import Paths, default_paths

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

EXIT_OK = 0
EXIT_FAILURE = 1


@dataclass(frozen=True)
class StageContext:
    """Everything a stage needs; built by :func:`run_stage`."""

    stage: str
    config: ProjectConfig
    paths: Paths
    day: date | None
    """The ``--date`` value, or None when ``--all`` was given."""
    force: bool
    """Recompute outputs even if they are up to date."""
    args: argparse.Namespace
    """All parsed arguments, including stage-specific ones."""
    log: logging.Logger

    @property
    def all_dates(self) -> bool:
        """True when the stage was invoked with ``--all``."""
        return self.day is None

    def select_dates(self, available: Iterable[date]) -> list[date]:
        """Dates to process: ``[--date]``, or every ``available`` date sorted for ``--all``."""
        if self.day is not None:
            return [self.day]
        return sorted(set(available))


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {value!r}") from exc


def build_parser(
    stage: str,
    *,
    description: str | None = None,
    add_arguments: Callable[[argparse.ArgumentParser], None] | None = None,
) -> argparse.ArgumentParser:
    """Parser with the shared stage options plus any stage-specific ones."""
    parser = argparse.ArgumentParser(prog=f"python -m pipeline.{stage}", description=description)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--date", type=_iso_date, help="process one session date (YYYY-MM-DD)")
    which.add_argument("--all", action="store_true", help="process every applicable date")
    parser.add_argument(
        "--config",
        type=Path,
        help="config file (default: $RAIN_GAUGE_CONFIG or config/project.yaml)",
    )
    parser.add_argument(
        "--force", action="store_true", help="recompute even if outputs are up to date"
    )
    parser.add_argument("-v", "--verbose", action="count", default=0, help="-v for DEBUG")
    parser.add_argument("-q", "--quiet", action="store_true", help="only warnings and errors")
    parser.add_argument("--log-file", type=Path, help="also append log lines to this file")
    if add_arguments is not None:
        add_arguments(parser)
    return parser


def setup_logging(level: int = logging.INFO, log_file: Path | None = None) -> None:
    """Configure root logging: UTC ISO timestamps to stderr and optionally a file.

    UTC timestamps make data-pull logs comparable with the pre-commitment tag (FR-14).
    """
    formatter = logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
    formatter.converter = time.gmtime
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    for handler in handlers:
        handler.setFormatter(formatter)
    logging.basicConfig(level=level, handlers=handlers, force=True)


def run_stage(
    stage: str,
    run: Callable[[StageContext], None],
    *,
    description: str | None = None,
    add_arguments: Callable[[argparse.ArgumentParser], None] | None = None,
    argv: Sequence[str] | None = None,
    paths: Paths | None = None,
) -> int:
    """Parse ``argv``, set up logging and config, call ``run`` and return an exit code.

    Returns 0 on success and 1 on a config error or any exception (logged with its
    traceback). Bad arguments exit with argparse's code 2.
    """
    parser = build_parser(stage, description=description, add_arguments=add_arguments)
    args = parser.parse_args(argv)
    level = logging.WARNING if args.quiet else logging.DEBUG if args.verbose else logging.INFO
    setup_logging(level, args.log_file)
    log = logging.getLogger(f"pipeline.{stage}")
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        log.error("%s", exc)
        return EXIT_FAILURE
    ctx = StageContext(
        stage=stage,
        config=config,
        paths=paths if paths is not None else default_paths(),
        day=args.date,
        force=args.force,
        args=args,
        log=log,
    )
    log.info("start %s (%s)", stage, "all dates" if ctx.all_dates else ctx.day)
    try:
        run(ctx)
    except Exception:
        log.exception("%s failed", stage)
        return EXIT_FAILURE
    log.info("done %s", stage)
    return EXIT_OK
