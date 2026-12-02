# vim: sw=4:ts=4:expandtab

"""Test runner helpers for the manage CLI."""

from __future__ import annotations

import json
import shutil
from contextlib import ExitStack
from os import environ
from subprocess import CalledProcessError, check_call
from sys import exit
from typing import TYPE_CHECKING

import click

from riko.base._paths import PYPROJECT
from riko.io._sync import get_temp_path

from ._ratchet import ratchet_ceiling

if TYPE_CHECKING:
    from pathlib import Path

_tox: str | None = shutil.which("tox")
_pytest: str | None = shutil.which("pytest")


def _ratchet_coverage(report: Path) -> int:
    """
    Checks a ``coverage json`` report's unexecuted statements against their ceiling.

    The ceiling counts the statements a full-suite run leaves unexecuted, so losing
    coverage of existing code and adding untested code both raise it; deleting code
    never does.
    """
    data = json.loads(report.read_text(encoding="utf-8"))
    uncovered = int(data["totals"]["missing_lines"])
    return ratchet_ceiling(
        PYPROJECT, "coverage", "uncovered", uncovered, "uncovered lines"
    )


def _build_pytest_opts(
    stop: bool | None, report: Path | None, /, *where: str, **flags: object
) -> list[str]:
    """Builds the pytest arguments for the test command's flags."""
    if flags.get("quiet"):
        verbosity = ["q"]
    elif flags.get("verbose"):
        verbosity = ["vv", "--tb=long", "-ra"]
    else:
        verbosity = ["v", "--tb=short", "-ra"]

    first, *rest = verbosity
    opts = [f"-x{first}" if stop else f"-{first}", *rest]
    cov = flags.get("cov") or flags.get("ratchet")
    opts.append("--cov=riko" if cov else "--no-cov")
    opts.extend([] if report is None else [f"--cov-report=json:{report}"])
    opts.extend([] if flags.get("capture") else ["-s"])
    opts.extend(["--last-failed"] if flags.get("failed") else [])

    if flags.get("watch") and flags.get("capture"):
        opts.append("--looponfail")

    if flags.get("debug"):
        opts.extend(["--pdb", "-s"])

    opts.extend(where)
    return opts


@click.command(name="test")
@click.argument("paths", nargs=-1)
@click.option("-w", "--where", help="test path (repeatable)", multiple=True)
@click.option("-x", "--stop", help="Stop after first error", is_flag=True)
@click.option(
    "-f",
    "--failed",
    help="Rerun the last failed tests (combines with --debug)",
    is_flag=True,
)
@click.option(
    "-D",
    "--debug",
    help="Drop into pdb on failure (combines with --failed)",
    is_flag=True,
)
@click.option("-W", "--watch", help="Rerun tests on file changes", is_flag=True)
@click.option("-c", "--cov/--no-cov", help="Add coverage report", default=True)
@click.option(
    "-R",
    "--ratchet",
    help="Fail when uncovered lines exceed the recorded ceiling; lower it on a gain; "
    "warn when it has held past [tool.riko.ratchet] stale-days",
    is_flag=True,
)
@click.option(
    "-C",
    "--capture/--no-capture",
    help="Capture stdout/stderr (--no-capture disables --watch)",
    default=True,
)
@click.option("-t", "--tox", help="Run tox tests", is_flag=True)
@click.option("-e", "--tox-env", help="Select tox test environment", default=None)
@click.option("-v", "--verbose", help="Use detailed errors", is_flag=True)
@click.option(
    "-q", "--quiet", help="Suppress per-test output (overridden by -v)", is_flag=True
)
@click.option(
    "-p", "--parallel", help="Run tests in parallel in multiple processes", is_flag=True
)
def _test_command(
    paths: tuple[str, ...] = (),
    where: tuple[str, ...] = (),
    stop: bool | None = None,
    **kwargs: object,
) -> None:
    """Run pytest, tox, and script tests."""
    _where = [*where, *paths]
    ratchet = bool(kwargs.get("ratchet"))

    if ratchet and (_where or kwargs.get("tox") or kwargs.get("failed")):
        msg = "--ratchet measures the whole suite under pytest; drop the paths, --tox, "
        raise click.UsageError(msg + "and --failed")

    stack = ExitStack()
    report = stack.enter_context(get_temp_path("coverage.json")) if ratchet else None

    opts = _build_pytest_opts(stop, report, *_where, **kwargs)

    with stack:
        try:
            if _tox and kwargs.get("tox"):
                runner = ["p"] if kwargs.get("parallel") else ["r"]
                tox_env = kwargs.get("tox_env")
                topts = ["-e", str(tox_env)] if tox_env else []
                check_call([_tox] + topts + runner)
            elif kwargs.get("tox"):
                raise RuntimeError("tox not found")
            elif _pytest:
                cmd = [*opts, "-n", "auto"] if kwargs.get("parallel") else opts

                if report is None:
                    env = None
                else:
                    coverage = str(report.with_name(".coverage"))
                    env = {**environ, "COVERAGE_FILE": coverage}

                check_call([_pytest, *cmd], env=env)

                if report is not None:
                    exit(_ratchet_coverage(report))
            else:
                raise RuntimeError("pytest not found")
        except CalledProcessError as e:
            exit(e.returncode)


TEST_COMMAND = _test_command
