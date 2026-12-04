"""
Smoke-tests changelog_stats.py on a small changelog.

Run after editing the script:

    uv run --active --no-sync pytest \\
        .claude/skills/audit-changelog/test_changelog_stats.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

sys.path.insert(0, str(Path(__file__).parent))

import changelog_stats

OLD = """Changelog
=========

v0.2.0 (Unreleased)
-------------------

New
~~~

- ``riko``:

  - ``a`` and ``b``

Fixes
~~~~~

- Dates: one fix

v0.1.0 (2026-01-01)
-------------------

New
~~~

- released words here
"""
NEW = OLD.replace("- Dates: one fix", "- Dates: one fix, two\n- Fetching: another fix")


def test_counts_only_the_unreleased_sections() -> None:
    """Splits the first version into its sections and stops at the released one."""
    sections = list(changelog_stats._gen_sections(OLD))
    assert [s.name for s in sections] == ["New", "Fixes"]
    assert [(s.words, s.subs, list(s.groups)) for s in sections] == [
        (6, 1, ["``riko``"]),
        (4, 0, ["Dates"]),
    ]


def test_reports_a_new_top_level_group(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Names only the new group, not one whose inline list grew."""
    monkeypatch.setattr(changelog_stats, "load_text", lambda rev: OLD if rev else NEW)
    monkeypatch.setattr(sys, "argv", ["changelog_stats.py", "--rev", "HEAD"])
    assert changelog_stats.main() == 1
    out = capsys.readouterr().out
    assert "Fixes: words=9 groups=2 subs=0 long=0 delta=+5" in out
    assert [line for line in out.splitlines() if "NEW GROUP" in line] == [
        "NEW GROUP Fixes: Fetching"
    ]
