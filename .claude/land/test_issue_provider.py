"""
Tests issue_provider.py on in-memory planning data and a throwaway plans folder.

Run after editing issue_provider.py:

    uv run --active --no-sync pytest .claude/land/test_issue_provider.py --no-cov
"""

from __future__ import annotations

import difflib
import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import issue_provider

from riko.cli._planning import PlanningData, load_planning

DAY = date(2026, 1, 1)
TEST_A = "tests/public/test_a.py::TestA"
TEST_B = "tests/public/test_a.py::test_b"
PLANNING = PlanningData.from_documents(
    {
        "plan": {
            "phases": {
                "X1": {
                    "slices": [
                        {"id": "a", "landed": DAY, "issues": [1, 5], "flips": [TEST_A]},
                        {"id": "b", "issues": [2], "flips": [TEST_A, TEST_B]},
                        {"id": "c", "issues": [5], "flips": [TEST_B]},
                        {"id": "d"},
                    ]
                },
                "X2": {"landed": DAY, "issues": [7]},
            }
        }
    },
    {},
)
PLAN_TOML = """[phases.X1]
slices = [{ id = "a", issues = [3], flips = ["tests/test_x.py::TestX"] }]
"""


class TestBuildIssues:
    """Owners and issues from planning data."""

    def test_every_slice_and_phase_is_an_owner(self):
        owners = issue_provider.build_issues(PLANNING)["owners"]
        landed = {ref for ref, owner in owners.items() if owner["landed"]}
        assert sorted(owners) == ["X1", "X1.a", "X1.b", "X1.c", "X1.d", "X2"]
        assert landed == {"X1.a", "X2"}

    def test_issues_join_their_owners_and_flips(self):
        issues = issue_provider.build_issues(PLANNING)["issues"]
        assert issues == {
            "1": {"owners": ["X1.a"], "tests": [TEST_A]},
            "2": {"owners": ["X1.b"], "tests": [TEST_A, TEST_B]},
            "5": {"owners": ["X1.a", "X1.c"], "tests": [TEST_A, TEST_B]},
            "7": {"owners": ["X2"], "tests": []},
        }


class TestMain:
    """The command line reads the plans under ``--root``."""

    def test_prints_the_root_tree_issues(self, tmp_path, capsys):
        plans = tmp_path / issue_provider.GAMEPLANS
        plans.mkdir(parents=True)
        (plans / "plan.toml").write_text(PLAN_TOML)
        assert issue_provider.main(["--root", str(tmp_path)]) == 0
        issues = json.loads(capsys.readouterr().out)["issues"]
        expected = {"owners": ["X1.a"], "tests": ["tests/test_x.py::TestX"]}
        assert issues == {"3": expected}

    def test_broken_plans_exit_2(self, tmp_path, capsys):
        plans = tmp_path / issue_provider.GAMEPLANS
        plans.mkdir(parents=True)
        (plans / "plan.toml").write_text("[phases.X1\n")
        assert issue_provider.main(["--root", str(tmp_path)]) == 2
        assert "does not parse" in capsys.readouterr().err


SLICES_TOML = """[[slices]]
id = "done"
landed = 2026-11-05
issues = [12]

[[slices]]
id = "open"

[[slices]]
id = "listed"
issues = [5, 40]
"""
PHASES_TOML = """[phases.X3]
doc = "plan.md"
issues = [9]

[phases.X4]
doc = "plan.md"
slices = [
  { id = "early", landed = 2026-10-13 },
  { id = "late", landed = 2026-10-14, issues = [3] },
  { id = "wide", scheduled_after = ["X3"], issues = [
    82,
    83,
  ], flips = [
    "tests/test_x.py::TestX",
  ] },
  { id = "bare" },
  { id = "split", scheduled_after = [
    "X3",
  ], landed = 2026-10-15, issues = [60] },
]

[phases.X5]
doc = "plan.md"
"""


@pytest.fixture
def plans(tmp_path):
    folder = tmp_path / issue_provider.GAMEPLANS
    folder.mkdir(parents=True)
    (folder / "plan.toml").write_text(SLICES_TOML)
    (folder / "seq.toml").write_text(PHASES_TOML)
    return folder


def _record(root, owner, number):
    return issue_provider.main(["--root", str(root), "record", owner, str(number)])


def _changes(old, new):
    diff = difflib.ndiff(old.splitlines(), new.splitlines())
    return [line for line in diff if line[:1] in "+-"]


class TestRecord:
    """``record`` adds one issue number and leaves every other byte alone."""

    @pytest.mark.parametrize(
        ("owner", "number", "name", "changes"),
        [
            pytest.param(
                "plan.open",
                7,
                "plan.toml",
                ["+ issues = [7]"],
                id="slices-table-new-key",
            ),
            pytest.param(
                "plan.listed",
                6,
                "plan.toml",
                ["- issues = [5, 40]", "+ issues = [5, 6, 40]"],
                id="slices-table-sorted",
            ),
            pytest.param(
                "X3",
                10,
                "seq.toml",
                ["- issues = [9]", "+ issues = [9, 10]"],
                id="implicit-phase-slice",
            ),
            pytest.param(
                "X5", 2, "seq.toml", ["+ issues = [2]"], id="implicit-phase-new-key"
            ),
            pytest.param(
                "X4.split",
                61,
                "seq.toml",
                [
                    "-   ], landed = 2026-10-15, issues = [60] },",
                    "+   ], landed = 2026-10-15, issues = [60, 61] },",
                ],
                id="multi-line-row-single-line-array",
            ),
            pytest.param(
                "X4.early",
                7,
                "seq.toml",
                [
                    '-   { id = "early", landed = 2026-10-13 },',
                    '+   { id = "early", landed = 2026-10-13, issues = [7] },',
                ],
                id="inline-row-new-key",
            ),
            pytest.param(
                "X4.late",
                1,
                "seq.toml",
                [
                    '-   { id = "late", landed = 2026-10-14, issues = [3] },',
                    '+   { id = "late", landed = 2026-10-14, issues = [1, 3] },',
                ],
                id="inline-row-sorted",
            ),
            pytest.param("X4.wide", 90, "seq.toml", ["+     90,"], id="multi-line-row"),
            pytest.param(
                "X4.bare",
                4,
                "seq.toml",
                ['-   { id = "bare" },', '+   { id = "bare", issues = [4] },'],
                id="bare-inline-row",
            ),
        ],
    )
    def test_only_the_issues_field_changes(
        self, plans, capsys, owner, number, name, changes
    ):
        path = plans / name
        old = path.read_text()
        assert _record(plans.parent.parent, owner, number) == 0
        assert _changes(old, path.read_text()) == changes
        assert number in load_planning(plans).slices[owner].issues
        assert capsys.readouterr().out == f"recorded #{number} on {owner} in {name}\n"

    def test_multi_line_row_keeps_its_layout(self, plans):
        path = plans / "seq.toml"
        assert _record(plans.parent.parent, "X4.wide", 50) == 0
        assert "issues = [\n    50,\n    82,\n    83,\n  ], flips" in path.read_text()

    def test_a_listed_number_changes_nothing(self, plans, capsys):
        before = {path: path.read_bytes() for path in plans.iterdir()}
        assert _record(plans.parent.parent, "X4.late", 3) == 0
        assert {path: path.read_bytes() for path in plans.iterdir()} == before
        assert "already on X4.late" in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("owner", "message"),
        [
            pytest.param("X9.nope", "unknown owner X9.nope", id="unknown"),
            pytest.param("X4", "X4 lists slices", id="container-with-slices"),
        ],
    )
    def test_bad_owner_exits_2(self, plans, capsys, owner, message):
        before = {path: path.read_bytes() for path in plans.iterdir()}
        assert _record(plans.parent.parent, owner, 7) == 2
        assert {path: path.read_bytes() for path in plans.iterdir()} == before
        assert message in capsys.readouterr().err

    def test_a_failed_reload_restores_the_text(self, plans, capsys, monkeypatch):
        path = plans / "plan.toml"
        old = path.read_text()
        loads = iter([load_planning(plans)])

        def load_once(folder):
            return next(loads, PlanningData((), {}))

        monkeypatch.setattr(issue_provider, "load_planning", load_once)
        assert _record(plans.parent.parent, "plan.open", 7) == 2
        assert path.read_text() == old
        assert "did not land on plan.open" in capsys.readouterr().err
