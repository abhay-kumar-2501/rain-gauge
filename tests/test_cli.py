"""Tests for the shared stage CLI helper."""

from __future__ import annotations

import argparse
import logging
from datetime import date
from pathlib import Path

import pytest

from pipeline.cli import EXIT_FAILURE, EXIT_OK, StageContext, run_stage
from pipeline.config import CONFIG_ENV_VAR
from pipeline.paths import Paths


def test_date_argument(tmp_path: Path) -> None:
    seen: list[StageContext] = []

    def run(ctx: StageContext) -> None:
        seen.append(ctx)

    code = run_stage("demo", run, argv=["--date", "2024-07-10"], paths=Paths(root=tmp_path))
    assert code == EXIT_OK
    ctx = seen[0]
    assert ctx.day == date(2024, 7, 10)
    assert not ctx.all_dates
    assert ctx.select_dates([date(2024, 1, 1)]) == [date(2024, 7, 10)]
    assert ctx.paths.root == tmp_path
    assert ctx.config.histogram.n_bins == 400
    assert ctx.log.name == "pipeline.demo"


def test_all_argument_selects_available_dates() -> None:
    seen: list[StageContext] = []

    def run(ctx: StageContext) -> None:
        seen.append(ctx)

    assert run_stage("demo", run, argv=["--all", "--force"]) == EXIT_OK
    ctx = seen[0]
    assert ctx.all_dates
    assert ctx.force
    days = [date(2024, 7, 16), date(2024, 7, 10), date(2024, 7, 16)]
    assert ctx.select_dates(days) == [date(2024, 7, 10), date(2024, 7, 16)]


@pytest.mark.parametrize(
    "argv",
    [[], ["--date", "2024-07-10", "--all"], ["--date", "10/07/2024"], ["--bogus", "--all"]],
)
def test_bad_arguments_exit_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        run_stage("demo", lambda ctx: None, argv=argv)
    assert exc.value.code == 2


def test_stage_specific_arguments() -> None:
    seen: list[StageContext] = []

    def run(ctx: StageContext) -> None:
        seen.append(ctx)

    def add(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--dry-run", action="store_true")

    assert run_stage("demo", run, add_arguments=add, argv=["--all", "--dry-run"]) == EXIT_OK
    assert seen[0].args.dry_run is True


def test_bad_config_returns_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONFIG_ENV_VAR, str(tmp_path / "missing.yaml"))
    assert run_stage("demo", lambda ctx: None, argv=["--all"]) == EXIT_FAILURE


def test_exception_is_logged_and_returns_failure(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "demo.log"

    def run(ctx: StageContext) -> None:
        raise RuntimeError("boom")

    code = run_stage("demo", run, argv=["--all", "--log-file", str(log_file)])
    assert code == EXIT_FAILURE
    text = log_file.read_text()
    assert "demo failed" in text
    assert "RuntimeError: boom" in text
    assert "Z ERROR" in text  # UTC ISO timestamp precedes the level


def test_verbosity_levels() -> None:
    run_stage("demo", lambda ctx: None, argv=["--all", "-v"])
    assert logging.getLogger().level == logging.DEBUG
    run_stage("demo", lambda ctx: None, argv=["--all", "-q"])
    assert logging.getLogger().level == logging.WARNING
