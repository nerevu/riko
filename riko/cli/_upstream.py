# vim: sw=4:ts=4:expandtab
"""
Checks whether the dependency defects riko works around are still present.

``manage upstream`` calls each dependency directly, never through riko, and checks for
the behavior riko needs. A check through riko would pass already, because the
workaround hides the defect. Every check reports one state:

- ``present``: the dependency still shows the defect, so the workaround stays;
- ``fixed``: the dependency behaves as riko needs, so the workaround, the check, and
  its ledger entry can go once the dependency floor reaches that release;
- ``error``: the check failed some other way, so the check itself needs a look;
- ``skipped``: the dependency is not installed.

The command exits nonzero when any check is ``fixed`` or ``error``. ``manage upgrade``
runs the same checks after a successful upgrade and warns about each such check.
"""

from __future__ import annotations

import asyncio
import shutil
from contextlib import suppress
from functools import partial
from importlib.resources import files
from inspect import GEN_CLOSED, getgeneratorstate
from io import BytesIO, StringIO, UnsupportedOperation
from pathlib import Path
from subprocess import run
from sys import exit
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal, NamedTuple

import click
from meza import convert as cv
from meza.fntools import Objectify, chunk
from meza.io import IterStringIO, Reencoder, read_csv, write

try:
    import anyio
    import anyio.itertools
except ImportError:
    anyio = None

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Iterable

    from anyio import TaskInfo
    from anyio.itertools import Chain

type Batched = Callable[[Iterable[int], int], AsyncGenerator[tuple[int, ...]]]
type UpstreamState = Literal["present", "fixed", "error", "skipped"]

_ACTIONABLE: frozenset[UpstreamState] = frozenset({"fixed", "error"})
_TIMEOUT = 60
_QUALIFIED_ANY_PROBE = "import typing\nfrom typing import Any\nx: typing.Any\ny: Any\n"
_basedpyright: str | None = shutil.which("basedpyright")


class UpstreamReport(NamedTuple):
    """
    The state of one dependency defect check.

    Attributes:
        state: Whether the defect is ``present``, ``fixed``, ``error``, or
            ``skipped``.

        dependency: The dependency the check calls.
        check: The check's name.
        evidence: The exception the check raised, if any.

    """

    state: UpstreamState
    dependency: str
    check: str
    evidence: str

    def __str__(self) -> str:
        """Renders the report as one aligned ``state dependency check`` line."""
        line = f"{self.state:8} {self.dependency:13} {self.check} {self.evidence}"
        return line.rstrip()

    @property
    def is_actionable(self) -> bool:
        """Whether the check is ``fixed`` or ``error``, so someone has to act on it."""
        return self.state in _ACTIONABLE


class UpstreamCheck(NamedTuple):
    """
    One dependency defect check.

    Attributes:
        check: The check's name.
        dependency: The dependency the check calls.
        probe: Calls the dependency and returns whether it behaves as riko needs.
        defects: The exceptions the probe raises while the defect is present. A probe
            returning ``False`` counts as an ``AssertionError``.

        installed: Whether the dependency is installed.

    """

    check: str
    dependency: str
    probe: Callable[[], bool]
    defects: tuple[type[Exception], ...]
    installed: bool = True

    def load_report(self) -> UpstreamReport:
        """
        Loads the check's report by running its probe.

        Returns:
            The report.

        """
        state: UpstreamState
        evidence = ""

        if not self.installed:
            state = "skipped"
        else:
            try:
                holds = self.probe()
            except self.defects as error:
                state, evidence = "present", type(error).__name__
            except Exception as error:  # noqa: BLE001 (reported as an error)
                state, evidence = "error", repr(error)
            else:
                if holds:
                    state = "fixed"
                elif AssertionError in self.defects:
                    state, evidence = "present", "returned False"
                else:
                    state, evidence = "error", "returned False"

        return UpstreamReport(state, self.dependency, self.check, evidence)


def _probe_reencoder(
    data: bytes, fromenc: str, expected: str, *, n: int | None = None
) -> bool:
    """Checks that meza's ``Reencoder`` decodes a source and removes its mark."""
    f = BytesIO(data)
    reencoder = Reencoder(f, fromenc=fromenc, remove_BOM=True, decode=True)
    return reencoder.read(n) == expected


def _probe_read_csv() -> bool:
    """Checks that meza's ``read_csv`` yields nothing for an empty source."""
    return list(read_csv(StringIO(""))) == []


def _probe_reencoder_closing() -> bool:
    """Checks that closing meza's ``Reencoder`` closes its source."""
    f = BytesIO(b"x\n")
    Reencoder(f, decode=True).close()
    return f.closed


def _probe_objectify_length() -> bool:
    """Checks that meza's ``Objectify`` has a length."""
    return len(Objectify({"a": 1})) == 1  # pyright: ignore[reportArgumentType]


def _probe_iterstringio_buffer() -> bool:
    """Checks that meza's ``IterStringIO`` supports the buffer protocol."""
    stream = IterStringIO(iter(["ab", "c"]))
    return bytes(stream) == b"abc"  # pyright: ignore[reportArgumentType]


def _probe_type_information() -> bool:
    """Checks that meza ships type information."""
    return (files("meza") / "py.typed").is_file()


def _probe_records2json_sets() -> bool:
    """Checks that meza's ``records2json`` writes sets sorted."""
    return cv.records2json([{"t": {1, 8}}]).read() == '[{"t": [1, 8]}]'


def _probe_chunk_str() -> bool:
    """Checks that meza's ``chunk`` splits a str into strs."""
    return list(chunk("abcdef", 3)) == ["abc", "def"]


def _probe_write_bytes_written() -> bool:
    """Checks that meza's ``write`` returns the number of bytes written."""
    with TemporaryDirectory() as folder:
        path = Path(folder) / "out.txt"
        written = write(str(path), StringIO("é"), chunksize=8)

    return written == 2


def _probe_chunked_write_mark() -> bool:
    """Checks that a chunked meza ``write`` writes one byte order mark."""
    with TemporaryDirectory() as folder:
        path = Path(folder) / "out.txt"
        write(str(path), StringIO("abcdefgh"), encoding="utf-16", chunksize=4)
        content = path.read_bytes()

    return content == "abcdefgh".encode("utf-16")


def _probe_records2csv_mark() -> bool:
    """Checks that meza's ``records2csv`` adds no second byte order mark."""
    content = cv.records2csv([{"x": 1}], encoding="utf-16", bom=True)
    return not content.getvalue().startswith("﻿")


def _probe_chunked_bytes_write() -> bool:
    """Checks that a chunked bytes meza ``write`` to a text file keeps characters."""
    with TemporaryDirectory() as folder:
        path = Path(folder) / "out.txt"
        write(str(path), BytesIO("é".encode()), "w", chunksize=1)
        content = path.read_text(encoding="utf-8")

    return content == "é"


async def _probe_chain_aclose(chain: Chain) -> bool:
    """Checks that closing AnyIO's ``chain`` closes the iterable it is reading."""
    tracked = (number for number in (1, 2))
    stream = chain([0], tracked)
    await anext(stream)
    await anext(stream)
    await stream.aclose()
    return getgeneratorstate(tracked) == GEN_CLOSED


async def _probe_batched_aclose(batched: Batched) -> bool:
    """Checks that closing AnyIO's ``batched`` early closes its source."""
    tracked = (number for number in range(4))
    stream = batched(tracked, 2)
    await anext(stream)
    await stream.aclose()
    return getgeneratorstate(tracked) == GEN_CLOSED


async def _probe_pending_cancellation(get_current_task: Callable[[], TaskInfo]) -> bool:
    """Checks that AnyIO sees a cancellation asyncio has already delivered."""
    seen = False

    with suppress(TimeoutError):
        async with asyncio.timeout(0):
            try:
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                seen = get_current_task().has_pending_cancellation()
                raise

    return seen


def _probe_qualified_any() -> bool:
    """
    Checks that basedpyright's ``reportExplicitAny`` reports a qualified ``Any``.

    The probe module's bare ``Any`` is the control: a run that does not report it
    raises, since then the rule is not active.
    """
    if _basedpyright is None:
        raise RuntimeError("basedpyright not found")

    with TemporaryDirectory() as folder:
        Path(folder, "probe.py").write_text(_QUALIFIED_ANY_PROBE, encoding="utf-8")
        args = [_basedpyright, "probe.py"]
        done = run(
            args,
            check=False,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            cwd=folder,
        )

    reported = {
        line.split("probe.py:")[1].split(":")[0]
        for line in done.stdout.splitlines()
        if "probe.py:" in line and "reportExplicitAny" in line
    }

    if "4" not in reported:
        raise RuntimeError(f"basedpyright did not report the bare Any:\n{done.stdout}")

    return "3" in reported


def _run_chain_aclose() -> bool:
    """Runs the AnyIO ``chain`` probe in an event loop."""
    if anyio is None:
        raise RuntimeError("anyio not installed")

    return anyio.run(_probe_chain_aclose, anyio.itertools.chain)


def _run_batched_aclose() -> bool:
    """Runs the AnyIO ``batched`` probe in an event loop."""
    if anyio is None:
        raise RuntimeError("anyio not installed")

    return anyio.run(_probe_batched_aclose, anyio.itertools.batched)


def _run_pending_cancellation() -> bool:
    """Runs the AnyIO pending cancellation probe in an asyncio event loop."""
    if anyio is None:
        raise RuntimeError("anyio not installed")

    probe = _probe_pending_cancellation
    return anyio.run(probe, anyio.get_current_task, backend="asyncio")


CHECKS: tuple[UpstreamCheck, ...] = (
    UpstreamCheck(
        "reencoder_decodes_with_bom_removal[bom-latin-1]",
        "meza",
        partial(_probe_reencoder, b"hi\n", "latin-1", "hi\n"),
        (UnicodeEncodeError,),
    ),
    UpstreamCheck(
        "reencoder_decodes_with_bom_removal[bom-utf-16]",
        "meza",
        partial(_probe_reencoder, "a\n".encode("utf-16"), "utf-16", "a\n"),
        (UnicodeError,),
    ),
    UpstreamCheck(
        "reencoder_decodes_with_bom_removal[utf-16-le]",
        "meza",
        partial(_probe_reencoder, "a\nb\n".encode("utf-16-le"), "utf-16-le", "a\nb\n"),
        (AssertionError,),
    ),
    UpstreamCheck(
        "reencoder_decodes_with_bom_removal[read-n]",
        "meza",
        partial(_probe_reencoder, b"abcdef\n", "utf-8", "ab", n=2),
        (AssertionError,),
    ),
    UpstreamCheck(
        "read_csv_yields_nothing_for_an_empty_source",
        "meza",
        _probe_read_csv,
        (RuntimeError,),
    ),
    UpstreamCheck(
        "reencoder_close_closes_its_source",
        "meza",
        _probe_reencoder_closing,
        (AssertionError,),
    ),
    UpstreamCheck(
        "objectify_has_a_length", "meza", _probe_objectify_length, (TypeError,)
    ),
    UpstreamCheck(
        "iterstringio_supports_the_buffer_protocol",
        "meza",
        _probe_iterstringio_buffer,
        (TypeError,),
    ),
    UpstreamCheck(
        "meza_ships_type_information",
        "meza",
        _probe_type_information,
        (AssertionError,),
    ),
    UpstreamCheck(
        "records2json_writes_sets_sorted",
        "meza",
        _probe_records2json_sets,
        (AssertionError,),
    ),
    UpstreamCheck(
        "chunk_splits_a_str_into_strs", "meza", _probe_chunk_str, (AssertionError,)
    ),
    UpstreamCheck(
        "write_returns_the_bytes_written",
        "meza",
        _probe_write_bytes_written,
        (AssertionError,),
    ),
    UpstreamCheck(
        "chunked_write_has_one_byte_order_mark",
        "meza",
        _probe_chunked_write_mark,
        (AssertionError,),
    ),
    UpstreamCheck(
        "records2csv_leaves_the_mark_to_an_encoding_that_writes_one",
        "meza",
        _probe_records2csv_mark,
        (AssertionError,),
    ),
    UpstreamCheck(
        "chunked_bytes_write_to_a_text_file_keeps_multibyte_characters",
        "meza",
        _probe_chunked_bytes_write,
        (UnsupportedOperation,),
    ),
    UpstreamCheck(
        "chain_aclose_closes_the_iterable_it_is_reading",
        "anyio",
        _run_chain_aclose,
        (AssertionError,),
        anyio is not None,
    ),
    UpstreamCheck(
        "batched_aclose_closes_its_source",
        "anyio",
        _run_batched_aclose,
        (AssertionError,),
        anyio is not None,
    ),
    UpstreamCheck(
        "has_pending_cancellation_sees_a_delivered_cancel",
        "anyio",
        _run_pending_cancellation,
        (AssertionError,),
        anyio is not None,
    ),
    UpstreamCheck(
        "reportexplicitany_reports_a_qualified_any",
        "basedpyright",
        _probe_qualified_any,
        (AssertionError,),
        _basedpyright is not None,
    ),
)


def load_upstream_reports() -> list[UpstreamReport]:
    """
    Loads the report of every dependency defect check, in table order.

    Returns:
        One report per check.

    """
    return [check.load_report() for check in CHECKS]


@click.command(name="upstream")
def _upstream_command() -> None:
    """
    Check whether the dependency defects riko works around are still present.

    Prints one line per check: its state, dependency, and name. Exits
    nonzero when any check is fixed (the workaround can go) or errors.
    """
    reports = load_upstream_reports()

    for report in reports:
        click.echo(report)

    exit(1 if any(report.is_actionable for report in reports) else 0)


UPSTREAM_COMMAND = _upstream_command
