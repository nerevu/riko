"""
Smoke-tests fit_bounds.py on a durations excerpt and a throwaway test module.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_fit_bounds.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import fit_bounds

_SLOW = "tests/internal/test_x.py::TestY::test_slow"
DURATIONS = f"""\
============================= slowest durations ==============================
0.53s call     {_SLOW}[row-one]
1.20s call     {_SLOW}[row two]
9.00s setup    {_SLOW}[row-one]
4.00s teardown tests/internal/test_x.py::TestY::test_fast
0.01s call     tests/internal/test_x.py::TestY::test_fast
(12 durations < 0.005s hidden.  Use -vv to show these durations.)
"""
MORE_DURATIONS = f"0.90s call     {_SLOW}[row-one]\n"
FLAGS = [
    pytest.param(1, 0.01, "ok", "1", id="floor"),
    pytest.param(2, 0.01, "LOOSE", "1", id="loose"),
    pytest.param(2, 0.3, "ok", "2", id="fits"),
    pytest.param(3, 0.3, "LOOSE", "2", id="loose-above-fit"),
    pytest.param(5, 1.2, "TIGHT", "8", id="tight"),
    pytest.param(30, 7.0, "TIGHT", ">30", id="beyond-ladder"),
    pytest.param(0.05, 0.01, "subject?", "1", id="subject"),
    pytest.param(5, None, "unmeasured", "-", id="unmeasured"),
]
MODULE = """\
import pytest


@pytest.mark.timeout(30)
class TestY:
    @pytest.mark.timeout(2)
    def test_slow(self):
        pass

    def test_fast(self):
        pass
"""


def test_parse_durations() -> None:
    worst = fit_bounds.parse_durations(DURATIONS, MORE_DURATIONS)
    assert worst == {_SLOW: 1.2, "tests/internal/test_x.py::TestY::test_fast": 0.01}


@pytest.mark.parametrize(("seconds", "worst", "flag", "fit"), FLAGS)
def test_get_flag(seconds: float, worst: float | None, flag: str, fit: str) -> None:
    assert fit_bounds.get_flag(seconds, worst) == flag
    assert fit_bounds.get_fit_text(worst) == fit


def test_end_to_end(tmp_path: Path) -> None:
    path = tmp_path / "test_x.py"
    path.write_text(MODULE)
    durations = {
        "test_x.py::TestY::test_slow": 1.2,
        "test_x.py::TestY::test_fast": 0.01,
    }
    lines = list(fit_bounds.gen_report([path], durations, root=tmp_path))
    assert [line.split()[0] for line in lines] == ["LOOSE", "TIGHT"]


CAPPED_MODULE = """\
import pytest

_STOP = 8
_BLOCK = 10


def _block():
    sleep(_BLOCK)


class TestZ:
    @pytest.mark.timeout(2)
    def test_capped(self):
        t.join(timeout=1)

    def test_block(self):
        with fail_after(2):
            t.join(timeout=1)

    @pytest.mark.timeout(15)
    def test_chain(self):
        start = perf_counter()
        _block()
        assert perf_counter() - start < _STOP
"""


def test_capped_bounds_and_chains(tmp_path: Path) -> None:
    path = tmp_path / "test_z.py"
    path.write_text(CAPPED_MODULE)
    durations = {
        "test_z.py::TestZ::test_capped": 0.3,
        "test_z.py::TestZ::test_block": 0.3,
        "test_z.py::TestZ::test_chain": 0.99,
    }
    lines = list(fit_bounds.gen_report([path], durations, root=tmp_path))
    rows = [(line.split()[0], line.split()[-1]) for line in lines]
    assert rows == [
        ("ok", "fit=2"),
        ("ok", "cap=timeout(2)"),
        ("ok", "fit=2"),
        ("ok", "cap=fail_after(2)"),
        ("LOOSE", "fit=10"),
        ("LOOSE", "fit=5<8<10"),
    ]


XFAIL_MODULE = """\
import pytest

_PENDING = pytest.mark.xfail(strict=True, raises=TimeoutError, reason="pending")


class TestP:
    @_PENDING
    def test_named(self):
        with fail_after(1):
            pass

    @pytest.mark.xfail(strict=True, reason="pending")
    def test_direct(self):
        t.join(timeout=1)

    @_PENDING
    def test_quick(self):
        t.join(timeout=8)

    def test_plain(self):
        t.join(timeout=1)
"""
HELPER_MODULE = "def join_worker(t):\n    t.join(timeout=2)\n"
CALLER_MODULE = """\
from tests._h import join_worker


def _local(t):
    t.join(timeout=1)


def test_calls(t):
    join_worker(t)
    _local(t)
"""


def test_a_strict_xfail_that_reaches_its_bound_is_not_listed(tmp_path: Path) -> None:
    path = tmp_path / "test_p.py"
    path.write_text(XFAIL_MODULE)
    durations = {
        f"test_p.py::TestP::{name}": 1.0
        for name in ("test_named", "test_direct", "test_quick", "test_plain")
    }
    lines = list(fit_bounds.gen_report([path], durations, root=tmp_path))
    assert [(line.split()[0], line.split()[2]) for line in lines] == [
        ("LOOSE", "TestP::test_quick"),
        ("TIGHT", "TestP::test_plain"),
    ]


def test_a_helper_bound_is_charged_to_its_callers(tmp_path: Path) -> None:
    tier = tmp_path / "tests" / "public"
    tier.mkdir(parents=True)
    helper, caller = tmp_path / "tests" / "_h.py", tier / "test_c.py"
    helper.write_text(HELPER_MODULE)
    caller.write_text(CALLER_MODULE)
    (tmp_path / "tests" / "__init__.py").write_text("")
    durations = {"tests/public/test_c.py::test_calls": 0.3}
    lines = list(fit_bounds.gen_report([helper, caller], durations, root=tmp_path))
    rows = [(line.split()[0], line.split()[2], line.split()[4]) for line in lines]
    assert rows == [
        ("ok", "join_worker", "worst=0.30"),
        ("TIGHT", "_local", "worst=0.30"),
    ]
    assert set(fit_bounds.gen_default_paths(tmp_path / "tests")) == {helper, caller}
