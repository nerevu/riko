"""
Smoke-tests dump_doctests.py on a throwaway module.

Run after editing the audit-tests scripts:

    uv run --active --no-sync pytest .claude/skills/audit-tests/test_dump_doctests.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent / "dump_doctests.py"
PROSE = "    Explains the guard at length.\n" * 30

FIXTURE = f'''\
def first(value):
    """
    Requires a value.

    >>> first(1)
    1

{PROSE}
    Raises:
        TARGET
    """
    return value


def second(value):
    """
    Requires a callable value.

    >>> second(2)
    2
    """
    return value
'''


def _dump(tmp_path: Path, *targets: str) -> str:
    (tmp_path / "fixture_mod.py").write_text(FIXTURE)
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *targets],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _line_of(text: str) -> int:
    return FIXTURE.splitlines().index(text) + 1


def test_line_inside_a_docstring_dumps_that_docstring(tmp_path):
    line = _line_of("        TARGET")
    header = _dump(tmp_path, f"fixture_mod.py:{line}").splitlines()[0]
    assert header == f"===== fixture_mod.py:{line} fixture_mod.first"


def test_line_outside_every_docstring_falls_back_to_the_nearest(tmp_path):
    line = _line_of("def second(value):")
    out = _dump(tmp_path, f"fixture_mod.py:{line}")
    assert out.startswith(f"===== fixture_mod.py:{line} fixture_mod.second")
    assert ">>> second(2)" in out
