# vim: sw=4:ts=4:expandtab
"""Provides internal tests for planning data and the planning page generators."""

from __future__ import annotations

import json
import re
from datetime import date
from typing import TYPE_CHECKING

import pytest

import riko.cli._gen_forward_track
from riko.base._paths import GAMEPLANS_DIR, ROOT_DIR
from riko.cli._gen_forward_track import (
    Release,
    build_forward_track,
    build_forward_track_page,
    gen_forward_track_problems,
    load_validator,
)
from riko.cli._gen_planning import Snapshot, build_export, generate_planning_blocks
from riko.cli._planning import (
    PlanFile,
    PlanningData,
    PlanningError,
    Problem,
    Unlock,
    Wait,
    Watch,
    gen_sections,
)

if TYPE_CHECKING:
    from pathlib import Path

_DAY1, _DAY2, _DAY3 = date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3)
_HOMES_PLAN = {"phases": {"X1": {"slices": [{"id": "a"}]}}}
_LOCAL_PLAN = {"slices": [{"id": "S1"}]}
_LANE_PLAN = {"lanes": {"L1": {"owner": "user", "slices": [{"id": "D1"}]}}}
_X1_HEADING = "## X1: First\n\n"
_Q_RIDER = {"id": "a", "lands_with": ["X1.q"]}
_REPO_WAIT = {"repo": "a/b"}
_WATCH = {"repo": "a/b", "tracks": "c/d", "version_file": "package.json", "days": 30}
_SCAFFOLD_RULES = [
    re.compile(rule)
    for rule in ("has no Markdown home$", "unlocks nothing$", "names unknown area ")
]

_RENDER_TEXT = """## Areas

**core: Core work.** Context.

## Lanes

**tidy: Tidy lane.** Context.

### R20: First phase

**R20.q: A question.** Prose.

### R21: Second phase

**R20: needs the base.** Detail.

### M20: Preview
"""

_RENDER_PLANS = {
    "plan": {
        "phases": {
            "R20": {
                "area": "core",
                "doc": "plan.md",
                "slices": [{"id": "a", "landed": _DAY1}, {"id": "b"}],
                "decisions": [{"id": "q"}],
            },
            "R21": {"area": "core", "doc": "plan.md", "blocked_by": ["R20"]},
            "P20": {"doc": "../tracker.md", "scheduled_after": ["R21"]},
        },
        "milestones": {
            "M20": {"doc": "plan.md", "blocked_by": ["R21"], "proposed": True}
        },
        "lanes": {
            "tidy": {
                "owner": "user",
                "trigger": "weekly",
                "slices": [{"id": "D1", "lands_with": ["R21"]}],
            }
        },
    },
    "stream": {"slices": [{"id": "S1", "lands_with": ["R21"]}]},
}

_RENDER_DOCS = {
    "plan.md": _RENDER_TEXT,
    "../tracker.md": "### P20: Track item\n",
    "stream.md": "**S1: Local slice.** Prose.\n",
}

_TRACK_TEXT = """## Areas

**core: Core work.** Context.

**edge: Edge work.** Context.

### R90: Base

Lay the base.

**R90.add: Add the base.** Prose.

**R90.migrate: Move to the base.** Prose.

**R90.delete: Drop the old base.** Prose.

### R91: Split

Split it.

**R91.a: First slice.** Prose.

**R91.b: Second slice.** Prose.

**R91.q: Split question.** Why split.

**R91.add: Add the split.** Prose.

### R92: Side

**R90: needs the base.** Detail.

**R92.add: Add the side.** Prose.

**R92.migrate: Move to the side.** Prose.

**R92.delete: Drop the old side.** Prose.

### R93: Later

### M90: First release

### M91: Final release

**R92: needs the side.** Detail.

### M93: Preview

### R95: Fork

### R97: Right
"""

_TODAY = date(2026, 6, 1)
_LANDED = {"landed": _DAY1}
_CORE = {"area": "core"}

_TRACK_DOCS = {
    "plan.md": _TRACK_TEXT,
    "stream.md": "**S90: Riding slice.** Prose.\n\n**S91: Later rider.** Prose.\n",
    "shelf.md": (
        "# Shelf gameplan\n\n**a: First shelf slice.** Prose.\n\n"
        "**d: Outside slice.** Prose.\n"
    ),
    "feed.md": (
        "# Feed gameplan\n\n**x: Gated slice.** Prose.\n\n**y: Loose slice.** Prose.\n"
        "\n**z: Following slice.** Prose.\n\n**w: Riding slice.** Prose.\n"
    ),
}

_TRACK_PAGE = {
    "documentTitle": "document",
    "title": "title",
    "subtitle": "subtitle",
    "historyCaption": "caption",
    "outlook": "outlook",
}

_TRACK_SNAPSHOT = Snapshot(
    "main", "abc1234", _TODAY, "https://example.com/org/repo", "v9.9.9"
)

_TRACK_RELEASES = [
    Release("v8.0.0", _DAY1, "v8.0.0"),
    Release("v9.0.0", _DAY2, "Release"),
]

_LANE_REFS = [f"L1.{key}" for key in "abcde"]

_FOCUS_PLAN = {
    "phases": {"R90": {"area": "core", "slices": [{"id": "a"}]}},
    "milestones": {"M90": {"blocked_by": _LANE_REFS}, "M91": {"blocked_by": ["R90.a"]}},
    "lanes": {"L1": {"owner": "user", "slices": [{"id": key} for key in "abcde"]}},
}
_EXIT_PLAN = {
    "phases": {
        "R80": {
            "doc": "plan.md",
            "area": "core",
            "blocked_by": ["R81"],
            "slices": [{"id": "a"}],
        },
        "R81": {"area": "core"},
    },
    "milestones": {"M80": {"blocked_by": ["R80"]}},
}
_R80_HEADING = "### R80: Main\n\n"
_R80_EXITS = "**R80.add: A.** a\n\n**R80.migrate: B.** b\n\n**R80.delete: C.** c\n\n"
_R80_SLICE = "**R80.a: S.** s\n\n"
_R80_CLOSURE = (
    "planning phase R80 exit lead-ins must be its last three, ordered add, migrate, "
    "delete"
)


def _plan(phases: dict[str, object], **tables: object) -> PlanningData:
    """Builds planning data from one plan file and an empty Markdown file."""
    plan = {"phases": phases, **tables}
    return PlanningData.from_documents({"plan": plan}, {"plan.md": ""})


def _get_problems(data: PlanningData, *tested: str) -> list[Problem]:
    """Gets a plan's problems but those of scaffold rules no tested message matches."""
    noise = [rule for rule in _SCAFFOLD_RULES if not any(map(rule.search, tested))]
    problems = data.gen_problems(_TODAY)
    return [p for p in problems if not any(rule.search(str(p)) for rule in noise)]


PLANNING_STATUSES = [
    pytest.param(
        {"X1": _LANDED, "X2": {"lands_with": ["X1"]}},
        {},
        "X2",
        "complete",
        id="rider-one-host",
    ),
    pytest.param(
        {"X1": _LANDED, "X2": {"lands_with": ["X1", "X3"]}, "X3": {}},
        {},
        "X2",
        "planned",
        id="rider-one-of-two-hosts",
    ),
    pytest.param(
        {
            "X1": {
                "slices": [{"id": "a", "deferred": True}, {"id": "b", "deferred": True}]
            }
        },
        {},
        "X1",
        "deferred",
        id="all-deferred",
    ),
    pytest.param(
        {
            "X1": {
                "slices": [
                    {"id": "a", "landed": _DAY1, "issues": [60, 82]},
                    {"id": "b", "landed": _DAY1, "issues": [60]},
                ]
            }
        },
        {},
        "X1",
        "complete",
        id="shared-issue",
    ),
    pytest.param({"X1": {"designing": _DAY1}}, {}, "X1", "in_design", id="in-design"),
    pytest.param(
        {"X1": {"designing": _DAY1, "started": _DAY2}},
        {},
        "X1",
        "in_progress",
        id="in-progress",
    ),
    pytest.param(
        {"X1": {"slices": [{"id": "a", "landed": _DAY1}, {"id": "b"}]}},
        {},
        "X1",
        "in_progress",
        id="partly-landed",
    ),
    pytest.param(
        {"X1": _LANDED},
        {"MX": {"blocked_by": ["X1"]}},
        "MX",
        "in_progress",
        id="milestone-done-prerequisite",
    ),
    pytest.param(
        {"X1": {"started": _DAY1}},
        {"MX": {"blocked_by": ["X1"]}},
        "MX",
        "in_progress",
        id="milestone-started-prerequisite",
    ),
    pytest.param(
        {"X1": {"started": _DAY1}},
        {"MX": {"blocked_by": ["X1"]}, "MY": {"blocked_by": ["MX"]}},
        "MY",
        "planned",
        id="milestone-started-milestone-prerequisite",
    ),
    pytest.param(
        {"X1": _LANDED, "X2": {"blocked_by": ["X1"]}},
        {"MX": {"blocked_by": ["X2"]}},
        "MX",
        "planned",
        id="milestone-transitive-prerequisite",
    ),
    pytest.param(
        {"X1": {}},
        {"MX": {"blocked_by": ["X1"]}},
        "MX",
        "planned",
        id="milestone-planned",
    ),
    pytest.param(
        {"X1": {"decisions": [{"id": "q", "settled": _DAY1}]}},
        {},
        "X1.q",
        "settled",
        id="settled-decision",
    ),
    pytest.param(
        {"X1": {"decisions": [{"id": "q"}]}}, {}, "X1.q", "open", id="open-decision"
    ),
]


PLANNING_HOMES = [
    pytest.param(
        _HOMES_PLAN,
        "### X1: Some title\n\n**X1.a: Slice title.** More.",
        "X1.a",
        "Slice title",
        "x1-some-title",
        "More.",
        id="own-prefix-slice",
    ),
    pytest.param(
        _HOMES_PLAN,
        "### X1: Some title\n\n**X1.a: Slice title.** More.\n1) Not more.",
        "X1.a",
        "Slice title",
        "x1-some-title",
        "More.",
        id="paren-list-item-after-lead-in",
    ),
    pytest.param(
        _LOCAL_PLAN,
        "**S1: Local title.** More.",
        "plan.S1",
        "Local title",
        "",
        "More.",
        id="plan-local-slice",
    ),
    pytest.param(
        _LANE_PLAN,
        "**L1.D1: Ratchet.** More.",
        "L1.D1",
        "Ratchet",
        "",
        "More.",
        id="lane-slice",
    ),
    pytest.param(
        _HOMES_PLAN,
        "### X1: Some title\n\n**X1.a: Builds X2.b and e.g. 1.0 support.** More.",
        "X1.a",
        "Builds X2.b and e.g. 1.0 support",
        "x1-some-title",
        "More.",
        id="dotted-title",
    ),
    pytest.param(
        _HOMES_PLAN,
        "### X1: Some title\n\n**X1.a: Slice title** More.",
        "X1.a",
        "Slice title",
        "x1-some-title",
        "More.",
        id="unclosed-title",
    ),
    pytest.param(
        {"phases": {"R80": {"doc": "plan.md", "area": "core"}}},
        "### R80: Main\n\n**R80.add: Add it.** More.",
        "R80.add",
        "Add it",
        "r80-main",
        "More.",
        id="exit-lead-in",
    ),
]


PLANNING_PROBLEMS = [
    pytest.param(
        {"phases": {"X1": {"blocked_by": ["S5"]}}},
        "",
        "X1 names unknown ref S5 in blocked_by",
        id="unknown-ref",
    ),
    pytest.param(
        {"phases": {"X1": {}}, "milestones": {"X1": {}}},
        "",
        "id X1 is declared 2 times",
        id="duplicate-id",
    ),
    pytest.param(
        {"phases": {"X1": {"slices": [{"id": "a"}, {"id": "a"}]}}},
        "",
        ("id X1.a is declared more than once", "refs X1.a form a cycle"),
        id="duplicate-slice",
    ),
    pytest.param(
        {"phases": {"X1": {"blocked_by": ["X2"]}, "X2": {"blocked_by": ["X1"]}}},
        "",
        "refs X1, X2 form a cycle",
        id="cycle",
    ),
    pytest.param(
        {"phases": {"X1": {}, "X2": {"blocked_by": ["X1"], "landed": _DAY1}}},
        "",
        "X2 landed before X1 completed",
        id="landed-before-prerequisite",
    ),
    pytest.param(
        {
            "phases": {
                "X1": {"landed": _DAY2},
                "X2": {"blocked_by": ["X1"], "landed": _DAY1},
            }
        },
        "",
        "X2 landed on 2026-01-01, before X1 landed",
        id="landed-earlier",
    ),
    pytest.param(
        {"phases": {"X1": {"slices": [{"id": "a"}, {"id": "b", "landed": _DAY1}]}}},
        "",
        "X1.b landed before X1.a completed",
        id="landed-before-chain",
    ),
    pytest.param(
        {
            "phases": {
                "X1": {
                    "slices": [{"id": "a", **_LANDED}, {"id": "b", "deferred": True}]
                }
            }
        },
        "",
        "X1 is complete but holds deferred X1.b",
        id="complete-holds-deferred",
    ),
    pytest.param(
        {
            "phases": {"X1": {}},
            "milestones": {"MX": {"blocked_by": ["X1"], "landed": _DAY1}},
        },
        "",
        "MX landed before X1 completed",
        id="milestone-unmet",
    ),
    pytest.param(
        {
            "phases": {
                "X1": {"decisions": [{"id": "q"}]},
                "X2": {"blocked_by": ["X1.q"], "started": _DAY1},
            }
        },
        "",
        "X2 started while X1.q is open",
        id="started-under-open-decision",
    ),
    pytest.param(
        {
            "phases": {
                "X1": {"decisions": [{"id": "q"}]},
                "X2": {
                    "blocked_by": ["X1.q"],
                    "slices": [{"id": "a"}, {"id": "b", "started": _DAY1}],
                },
            }
        },
        "",
        "X2.b started while X1.q is open",
        id="later-slice-started-under-open-decision",
    ),
    pytest.param(
        {"phases": {"X1": {"landed": date(2027, 1, 1)}}},
        "",
        "X1 has a future landed date, 2027-01-01",
        id="future-date",
    ),
    pytest.param(
        {"phases": {"X1": {"doc": "plan.md"}}},
        "",
        "planning phase X1 has no Markdown home",
        id="node-without-home",
    ),
    pytest.param(
        {"phases": {"X1": {"doc": "plan.md", "slices": [{"id": "a"}]}}},
        _X1_HEADING,
        "slice X1.a has no Markdown home",
        id="slice-without-home",
    ),
    pytest.param(
        {"phases": {"X1": {"doc": "plan.md", "decisions": [{"id": "q"}]}}},
        _X1_HEADING,
        "decision X1.q has no Markdown home",
        id="decision-without-home",
    ),
    pytest.param(
        {"lanes": {"L1": {"owner": "user"}}},
        "",
        "lane L1 has no Markdown home",
        id="lane-without-home",
    ),
    pytest.param(
        {"phases": {"X1": {"area": "core"}}},
        "",
        "planning phase X1 names unknown area core",
        id="unknown-area",
    ),
    pytest.param(
        {},
        "## X9: Stray\n",
        "heading 'X9' in plan.md names no planning id",
        id="stray-heading",
    ),
    pytest.param(
        {"phases": {"X1": {"doc": "plan.md"}}},
        f"{_X1_HEADING}**X1.z: Nothing.** Text.",
        "lead-in 'X1.z' in plan.md names no planning id",
        id="stray-lead-in",
    ),
    pytest.param(
        {"phases": {"X1": {"doc": "plan.md", "slices": [{"id": "a"}]}}},
        f"{_X1_HEADING}**X1.a: Slice title** Text.",
        "lead-in 'X1.a' in plan.md needs a bold title ending with a period",
        id="unclosed-lead-in",
    ),
    pytest.param(
        {"phases": {"X1": {"doc": "plan.md"}, "X2": {}}},
        f"{_X1_HEADING}**X2: Needs it.** Text.",
        "lead-in 'X2' in plan.md gives a reason for an edge X1 does not have",
        id="reason-without-edge",
    ),
    pytest.param(
        {"phases": {"X1": {"doc": "plan.md"}}},
        "**X1: Stray.** Text.",
        "lead-in 'X1' in plan.md names no planning id",
        id="bare-id-lead-in",
    ),
    pytest.param(
        {"phases": {"P20": {"doc": "plan.md"}}},
        "## P20: Track\n\n**P20.add: Add it.** Text.",
        "lead-in 'P20.add' in plan.md names no planning id",
        id="exit-lead-in-off-the-main-track",
    ),
    pytest.param(
        {"phases": {"X1": {}, "X2": {"blocked_by": ["X1"]}}},
        "",
        "planning phase X2 unlocks nothing",
        id="dead-end",
    ),
    pytest.param(
        {"phases": {"X1": {}}},
        None,
        "plan.toml has no sibling Markdown file plan.md",
        id="no-sibling-markdown",
    ),
    pytest.param(
        {"phases": {"X1": {"landed": _DAY1, "flips": ["tests/x.py"]}}},
        "",
        "X1 names malformed test id 'tests/x.py'",
        id="malformed-flip",
    ),
    pytest.param(
        {"phases": {"X1": {"decisions": [{"id": "q"}], "slices": [_Q_RIDER]}}},
        "",
        "X1.a names decision X1.q in lands_with, which never lands",
        id="decision-host",
    ),
    pytest.param(
        {
            "phases": {"R91": {"area": "core", "slices": [{"id": "a"}, {"id": "b"}]}},
            "milestones": {"MX": {"blocked_by": ["R91.a"]}},
        },
        "",
        "R91.b gates no milestone",
        id="slice-outside-a-narrowed-milestone-edge",
    ),
    pytest.param(
        {"milestones": {"MX": {"blocked_by": ["plan.a"]}}, "slices": [{"id": "a"}]},
        "",
        "plan plan has slices a milestone waits on but no area",
        id="gated-plan-without-area",
    ),
]

RELEASE_REACHES = [
    pytest.param({"R91": _CORE}, {"MX": {"blocked_by": ["R91"]}}, id="phase-edge"),
    pytest.param(
        {
            "R91": {
                **_CORE,
                "slices": [{"id": "a"}, {"id": "b", "lands_with": ["R91.a"]}],
            }
        },
        {"MX": {"blocked_by": ["R91.a"]}},
        id="rider-of-a-gating-slice",
    ),
    pytest.param(
        {"R91": _CORE, "R92": {**_CORE, "blocked_by": ["R91"]}},
        {"MX": {"blocked_by": ["R92"], "proposed": True}},
        id="through-a-phase-to-a-proposed-milestone",
    ),
    pytest.param(
        {"R91": {**_CORE, **_LANDED}, "X1": {}}, {}, id="complete-or-off-track"
    ),
    pytest.param(
        {
            "R91": {**_CORE, "slices": [{"id": "a"}]},
            "R92": {**_CORE, "blocked_by": ["R91.a"], "slices": [{"id": "b"}]},
        },
        {"MX": {"blocked_by": ["R92.b"]}},
        id="slice-edge-into-a-gating-slice",
    ),
]


LIVE_PHASES = [
    pytest.param({"X1": _LANDED}, {}, id="complete"),
    pytest.param(
        {"X1": {}}, {"MX": {"blocked_by": ["X1"], "proposed": True}}, id="proposed"
    ),
]


NEXT_SLICES = [
    pytest.param(
        {"X1": {}, "X2": {}},
        {
            "MA": {"blocked_by": ["X2"]},
            "MB": {"blocked_by": ["X1"], "scheduled_after": ["MA"]},
        },
        ("X2", "X1"),
        id="earlier-milestone-first",
    ),
    pytest.param(
        {"X0": {}, "X1": {}},
        {"MA": {"blocked_by": ["X1"]}},
        ("X1", "X0"),
        id="no-milestone-last",
    ),
]


NEXT_WAITING = [
    pytest.param(
        {"X1": {"decisions": [{"id": "q"}]}, "X2": {"blocked_by": ["X1.q"]}, "X3": {}},
        ("X1", "X3"),
        id="open-decision",
    ),
    pytest.param(
        {"X1": {}, "X2": {"blocked_by": ["X1"]}, "X3": {}},
        ("X1", "X3"),
        id="unfinished-blocker",
    ),
    pytest.param(
        {"X1": _LANDED, "X2": {"blocked_by": ["X1"]}, "X3": {}},
        ("X2", "X3"),
        id="landed-blocker",
    ),
    pytest.param(
        {"X1": {}, "X2": {"scheduled_after": ["X1"]}},
        ("X1", "X2"),
        id="chosen-order-never-waits",
    ),
    pytest.param(
        {"X1": {}, "X2": {"blocked_by": ["X1"], "slices": [{"id": "a"}, {"id": "b"}]}},
        ("X1",),
        id="phase-blocker-holds-every-slice",
    ),
    pytest.param(
        {"X1": {"waits_for": [_REPO_WAIT]}, "X2": {}}, ("X2",), id="external-wait"
    ),
]


PLANNING_UNLOCKS = [
    pytest.param(
        {"X1": {"slices": [{"id": "a"}]}, "X2": {"blocked_by": ["X1.a"]}},
        "X1",
        (Unlock("X2", "X1.a", "blocked_by", None),),
        id="slice-upstream",
    ),
    pytest.param(
        {"X1": {}, "X2": {"scheduled_after": ["X1"]}},
        "X1",
        (Unlock("X2", "X1", "scheduled_after", None),),
        id="scheduled-after",
    ),
    pytest.param(
        {"X1": {}, "X2": {"blocked_by": ["X1"]}}, "X2", (), id="prerequisites-excluded"
    ),
]


EXIT_CLOSURES = [
    pytest.param(
        f"{_R80_HEADING}{_R80_SLICE}{_R80_EXITS}**R81: Needs it.** r\n",
        False,
        id="closed-before-an-edge-reason",
    ),
    pytest.param(
        f"{_R80_HEADING}{_R80_SLICE}**R80.add: A.** a\n\n**R80.migrate: B.** b\n",
        True,
        id="missing-one",
    ),
    pytest.param(
        f"{_R80_HEADING}{_R80_SLICE}**R80.delete: C.** c\n\n**R80.migrate: B.** b\n\n"
        "**R80.add: A.** a\n",
        True,
        id="unordered",
    ),
    pytest.param(f"{_R80_HEADING}{_R80_EXITS}{_R80_SLICE}", True, id="not-last"),
]


MILESTONE_GATES = [
    pytest.param(
        {"X1": {"scheduled_after": ["X2"]}, "X2": {}},
        {"MA": {"blocked_by": ["X1"]}},
        "X2",
        None,
        id="chosen-order-stays-out",
    ),
    pytest.param(
        {"X0": {}, "X1": {"blocked_by": ["X0"], "slices": [{"id": "a"}, {"id": "b"}]}},
        {"MA": {"blocked_by": ["X1.b"]}},
        "X0",
        "MA",
        id="container-blocker-reaches-each-slice",
    ),
    pytest.param(
        {"X1": {}, "X2": {"lands_with": ["X1"]}},
        {"MA": {"blocked_by": ["X1"]}},
        "X2",
        "MA",
        id="host-carries-its-rider",
    ),
]

MISSING_HOMES = [
    pytest.param(
        {"X1": {"doc": "plan.md"}}, "planning phase X1 has no Markdown home", id="phase"
    ),
    pytest.param(
        {"X1": {"area": "core"}}, "planning phase X1 names unknown area core", id="area"
    ),
]


class TestPlanningData:
    """Planning data joined from TOML facts and Markdown homes, and its views."""

    @pytest.mark.parametrize(
        ("phases", "milestones", "ref", "status"), PLANNING_STATUSES
    )
    def test_status_derives_from_its_slices_and_hosts(
        self, phases, milestones, ref, status
    ):
        assert _plan(phases, milestones=milestones).get_status(ref) == status

    def test_rider_lands_with_its_latest_host(self):
        phases = {
            "X1": _LANDED,
            "X2": {"lands_with": ["X1", "X3"]},
            "X3": {"landed": _DAY3},
        }
        assert _plan(phases).get_landed("X2") == _DAY3

    def test_scheduled_after_reorders(self):
        data = _plan({"X1": {"scheduled_after": ["X2"]}, "X2": {}})
        assert data.order == ("X2", "X1")

    def test_ties_use_natural_sort(self):
        assert _plan({"X10": {}, "X4B": {}, "X4A": {}}).order == ("X4A", "X4B", "X10")

    @pytest.mark.parametrize(("phases", "refs"), NEXT_WAITING)
    def test_next_slices_wait_for_their_blockers(self, phases, refs):
        assert _plan(phases).next_slices == refs

    def test_every_own_slice_waits_on_its_container(self):
        slices = [{"id": "a"}, {"id": "b"}, {"id": "c", "lands_with": ["X2.a"]}]
        data = _plan({"X1": {}, "X2": {"blocked_by": ["X1"], "slices": slices}})
        waiting = [data.get_waiting(f"X2.{key}") for key in "abc"]
        assert waiting == [("X1",), ("X1",), ()]

    def test_slice_docs_are_the_plans_with_top_level_slices(self):
        tomls = {"plan": {"phases": {"X1": {}}}, "feeds": {"slices": [{"id": "a"}]}}
        assert PlanningData.from_documents(tomls, {}).slice_docs == {"feeds.md"}

    @pytest.mark.parametrize(("phases", "milestones", "refs"), NEXT_SLICES)
    def test_next_slices_rank_by_the_milestone_they_feed(
        self, phases, milestones, refs
    ):
        assert _plan(phases, milestones=milestones).next_slices == refs

    @pytest.mark.parametrize(("phases", "milestones", "ref", "gate"), MILESTONE_GATES)
    def test_gate_follows_prerequisites_only(self, phases, milestones, ref, gate):
        assert _plan(phases, milestones=milestones).get_gate(ref) == gate

    def test_unlocks_carry_the_short_reason_and_detail(self):
        plan = {"phases": {"X1": {"doc": "plan.md", "blocked_by": ["X2"]}, "X2": {}}}
        text = "## X1: First\n\n**X2: Needs it.** Badly. Detail.\n"
        data = PlanningData.from_documents({"plan": plan}, {"plan.md": text})
        reason = data.reasons["X1", "X2"]
        assert data.get_unlocks("X2") == (Unlock("X1", "X2", "blocked_by", reason),)
        assert (reason.title, reason.detail) == ("Needs it", "Badly. Detail.")

    @pytest.mark.parametrize(("phases", "ref", "unlocks"), PLANNING_UNLOCKS)
    def test_unlocks_point_downstream(self, phases, ref, unlocks):
        assert _plan(phases).get_unlocks(ref) == unlocks

    @pytest.mark.parametrize(
        ("plan", "text", "key", "title", "anchor", "detail"), PLANNING_HOMES
    )
    def test_markdown_homes_classify_by_section(
        self, plan, text, key, title, anchor, detail
    ):
        data = PlanningData.from_documents({"plan": plan}, {"plan.md": text})
        section = data.sections[key]
        assert (section.title, section.anchor, section.detail) == (
            title,
            anchor,
            detail,
        )

    @pytest.mark.parametrize(("phases", "milestones"), LIVE_PHASES)
    def test_live_phase_is_no_dead_end(self, phases, milestones):
        data = _plan(phases, milestones=milestones)
        assert _get_problems(data, "unlocks nothing") == []

    @pytest.mark.parametrize(("phases", "milestones"), RELEASE_REACHES)
    def test_slice_a_milestone_waits_for_is_no_orphan(self, phases, milestones):
        assert _get_problems(_plan(phases, milestones=milestones)) == []

    def test_deferred_slice_leaves_the_chain(self):
        slices = [{"id": "a", "deferred": True}, {"id": "b", **_LANDED}, {"id": "c"}]
        assert _get_problems(_plan({"X1": {"slices": slices}})) == []

    @pytest.mark.parametrize(("plan", "text", "problem"), PLANNING_PROBLEMS)
    def test_problems_name_the_offending_id(self, plan, text, problem):
        docs = {} if text is None else {"plan.md": text}
        data = PlanningData.from_documents({"plan": plan}, docs)
        expected = [problem] if isinstance(problem, str) else [*problem]
        assert list(map(str, _get_problems(data, *expected))) == expected

    @pytest.mark.parametrize(("text", "is_open"), EXIT_CLOSURES)
    def test_exits_must_close_the_phase(self, text, is_open):
        data = PlanningData.from_documents({"plan": _EXIT_PLAN}, {"plan.md": text})
        closure = [Problem(_R80_CLOSURE, "missing_home")] if is_open else []
        assert _get_problems(data) == closure

    @pytest.mark.parametrize(("phases", "problem"), MISSING_HOMES)
    def test_missing_homes_have_their_own_kind(self, phases, problem):
        problems = _plan(phases).gen_problems(_TODAY)
        assert Problem(problem, "missing_home") in problems


SECTION_DETAILS = [
    pytest.param(
        "### X1: Parent\n\n#### X2: Child\n\nChild goal. More.\n",
        [("X1", None), ("X2", "Child goal.")],
        id="summary-stays-with-its-heading",
    ),
    pytest.param(
        "### X1: Title\n\n```\nNot this.\n```\n\nThis one. Not more.\n",
        [("X1", "This one.")],
        id="summary-skips-code",
    ),
    pytest.param(
        "### X1: Title\n\n**X1.a: Slice `**` title.** More.\n",
        [("X1", None), ("X1.a", "More.")],
        id="lead-in-bold-holds-code-span",
    ),
]


REPEATED_ANCHORS = [
    pytest.param(
        "## X1: A\n\n```\n## X2: B\n```\n\n## X1: A\n",
        ["x1-a", "x1-a-1"],
        id="fenced-heading-skipped",
    ),
    pytest.param(
        "## X1: A b\n\n## X1: A b-1\n\n## X1: A b\n",
        ["x1-a-b", "x1-a-b-1", "x1-a-b-2"],
        id="repeat-skips-taken-suffix",
    ),
    pytest.param(
        "## X1: [Link](http://u) `code`\n\n## #60: X\n",
        ["x1-link-code"],
        id="link-heading-slugs-rendered-text",
    ),
]


class TestGenSections:
    """Planning headings and lead-ins parsed from Markdown."""

    @pytest.mark.parametrize(("text", "expected"), REPEATED_ANCHORS)
    def test_fenced_headings_and_repeated_anchors(self, text, expected):
        anchors = [section.anchor for section in gen_sections("plan.md", text)]
        assert anchors == expected

    @pytest.mark.parametrize(("text", "expected"), SECTION_DETAILS)
    def test_each_heading_and_its_own_summary(self, text, expected):
        sections = gen_sections("plan.md", text)
        assert [(section.id, section.detail) for section in sections] == expected


PLAN_FILE_ERRORS = [
    pytest.param(
        {"X1": {"landed": _DAY1, "deferred": True}},
        "exclude each other",
        id="exclusive-landing",
    ),
    pytest.param(
        {"X1": {"started": _DAY2, "landed": _DAY1}},
        "dates must run",
        id="misordered-dates",
    ),
    pytest.param(
        {"X1": {"started": _DAY1, "elapsed_days": 2}},
        "timing fields need",
        id="timing-unlanded",
    ),
    pytest.param(
        {"X1": {"landed": True}},
        "'landed' must be a date, not bool",
        id="undated-landing",
    ),
    pytest.param(
        {"X1": {"slices": [], "landed": _DAY1}},
        "['landed'] belong on them",
        id="container-slice-keys",
    ),
    pytest.param({"X1": {"issues": ["60"]}}, "phases.X1 'issues'", id="non-int-issue"),
    pytest.param(
        {"X1": {"issues": [0]}},
        "'issues' must hold positive issue numbers, not [0]",
        id="zero-issue",
    ),
    pytest.param(
        {"X1": {"issues": [True]}},
        "'issues' must hold positive issue numbers, not [True]",
        id="bool-issue",
    ),
    pytest.param(
        {"X1": {"issues": [60, 60]}}, "'issues' repeats [60]", id="repeated-issue"
    ),
    pytest.param(
        {"X1": {"waits_for": "a/b"}},
        "phases.X1 'waits_for' must be a list",
        id="unlisted-wait",
    ),
    pytest.param(
        {"X1": {"waits_for": ["a/b"]}},
        "phases.X1.waits_for[0] must be a mapping, not str",
        id="untabled-wait",
    ),
    pytest.param(
        {"X1": {"waits_for": [{"url": "a/b"}]}},
        "unknown plan.toml phases.X1.waits_for[0] key(s): ['url']",
        id="unknown-wait-key",
    ),
    pytest.param(
        {"X1": {"waits_for": [{**_REPO_WAIT, "issue": "a/b#1"}]}},
        "waits_for[0] must hold exactly one of 'issue' or 'repo'",
        id="issue-and-repo-wait",
    ),
    pytest.param(
        {"X1": {"waits_for": [{}]}},
        "waits_for[0] must hold exactly one of 'issue' or 'repo'",
        id="empty-wait",
    ),
    *(
        pytest.param(
            {"X1": {"waits_for": [{"issue": ref}]}},
            f"'issue' {ref!r} must look like 'owner/repo#N'",
            id=f"malformed-issue-{ref}",
        )
        for ref in ("b#1", "a/b#0", "a/b#x")
    ),
    pytest.param(
        {"X1": {"waits_for": [{"repo": "a"}]}},
        "'repo' 'a' must look like 'owner/repo'",
        id="malformed-repo",
    ),
    pytest.param(
        {"X1": {"waits_for": [_REPO_WAIT, _REPO_WAIT]}},
        "'waits_for' repeats ['a/b']",
        id="repeated-wait",
    ),
    pytest.param(
        {"X1": {"slices": [], "waits_for": [_REPO_WAIT]}},
        "['waits_for'] belong on them",
        id="container-wait",
    ),
    pytest.param(
        {"X1": {"watch": _WATCH}},
        "unknown plan.toml phases.X1 key(s): ['watch']",
        id="phase-watch",
    ),
    pytest.param(
        {"X1": {"priority": 1}},
        "unknown plan.toml phases.X1 key(s): ['priority']",
        id="unknown-key",
    ),
    pytest.param(
        {"X1": {"title": "First"}}, "plan.toml phases.X1 has ['title']", id="title-key"
    ),
    pytest.param(
        {"R80": {"area": "core", "slices": [{"id": "add"}]}},
        "plan.toml phases.R80: slice 'add' is an exit criterion",
        id="exit-slice",
    ),
]


LANE_WATCH_ERRORS = [
    pytest.param(
        {**_WATCH, "branch": "main"},
        "unknown plan.toml lanes.L1.watch key(s): ['branch']",
        id="unknown-watch-key",
    ),
    pytest.param(
        {key: value for key, value in _WATCH.items() if key != "days"},
        "missing plan.toml lanes.L1.watch key(s): ['days']",
        id="missing-watch-key",
    ),
    pytest.param(
        {**_WATCH, "days": True},
        "lanes.L1.watch 'days' must be of type int, not bool",
        id="bool-days",
    ),
    pytest.param(
        {**_WATCH, "days": 0},
        "lanes.L1.watch 'days' must be at least 1, not 0",
        id="zero-days",
    ),
    pytest.param(
        {**_WATCH, "tracks": "c"},
        "lanes.L1.watch ['tracks'] must look like 'owner/repo'",
        id="malformed-tracks",
    ),
    pytest.param(
        {**_WATCH, "version_file": ""},
        "lanes.L1.watch 'version_file' must not be empty",
        id="empty-version-file",
    ),
]


class TestPlanFile:
    """Planning TOML files and the shapes that break the schema."""

    @pytest.mark.parametrize(("phases", "message"), PLAN_FILE_ERRORS)
    def test_malformed_shape_raises(self, phases, message):
        with pytest.raises(PlanningError, match=re.escape(message)):
            PlanFile.from_toml("plan", {"phases": phases})

    @pytest.mark.parametrize(("watch", "message"), LANE_WATCH_ERRORS)
    def test_malformed_lane_watch_raises(self, watch, message):
        lanes = {"L1": {"owner": "user", "watch": watch}}
        with pytest.raises(PlanningError, match=re.escape(message)):
            PlanFile.from_toml("plan", {"lanes": lanes})

    def test_lane_reads_its_watch_and_waits(self):
        waits = [{"issue": "a/b#1"}, {"repo": "c/d.e"}]
        lane = {"owner": "user", "watch": _WATCH, "waits_for": waits}
        (found,) = PlanFile.from_toml("plan", {"lanes": {"L1": lane}}).lanes
        (item,) = found.slices
        assert found.watch == Watch("a/b", "c/d", "package.json", 30)
        assert item.waits_for == (Wait("a/b", 1), Wait("c/d.e"))
        assert list(map(str, item.waits_for)) == ["a/b#1", "c/d.e"]


PLANNING_BLOCKS = [
    pytest.param(
        "track-r",
        "plan.md",
        "| [R20 · First phase](#r20-first-phase) | In progress |  | "
        "R21 (needs the base) |",
        id="track-row",
    ),
    pytest.param(
        "track-r",
        "plan.md",
        "| [R21 · Second phase](#r21-second-phase) | Planned |  | M20, before P20 |",
        id="track-scheduled-after",
    ),
    pytest.param(
        "track-r",
        "plan.md",
        "| [M20 · Preview](#m20-preview) (proposed) | Planned |  |  |",
        id="track-proposed-milestone",
    ),
    pytest.param(
        "track-p",
        "plan.md",
        "| [P20 · Track item](../tracker.md#p20-track-item) | Planned |  |  |",
        id="track-relative-link",
    ),
    pytest.param(
        "graph", "plan.md", '    subgraph a_core["Core work"]', id="graph-area"
    ),
    pytest.param("graph", "plan.md", "    n_R20 --> n_R21", id="graph-blocked-by"),
    pytest.param(
        "graph", "plan.md", "    n_R21 -.-> n_P20", id="graph-scheduled-after"
    ),
    pytest.param(
        "graph", "plan.md", "    class n_M20 proposed", id="graph-proposed-class"
    ),
    pytest.param(
        "next",
        "plan.md",
        "| R20.b | [R20 · First phase](#r20-first-phase) | Planned |  |",
        id="next",
    ),
    pytest.param(
        "lanes",
        "plan.md",
        "| [tidy · Tidy lane](#lanes) | user | weekly | R21 | Planned |",
        id="lanes",
    ),
    pytest.param(
        "decisions",
        "plan.md",
        "| [R20.q · A question](#r20-first-phase) | "
        "[R20 · First phase](#r20-first-phase) | Open |  |",
        id="decisions",
    ),
    pytest.param(
        "slices", "stream.md", "| S1 · Local slice | R21 | Planned |", id="slices"
    ),
]


class TestGeneratePlanningBlocks:
    """Planning tables and graph generated from the planning data."""

    @pytest.mark.parametrize(("key", "doc", "row"), PLANNING_BLOCKS)
    def test_block_renders_its_row_and_is_idempotent(self, key, doc, row):
        data = PlanningData.from_documents(_RENDER_PLANS, _RENDER_DOCS)
        text = f"<!-- planning-{key} -->\n<!-- /planning-{key} -->\n"
        generated = generate_planning_blocks(text, data, doc)
        assert row in generated.splitlines()
        assert generate_planning_blocks(generated, data, doc) == generated


_SNAPSHOT = Snapshot("main", "abc123", _TODAY, "https://example.com/repo")

_TRACK_PHASES = {
    "R90": {"area": "core", **_LANDED},
    "R91": {
        "area": "core",
        "blocked_by": ["R90"],
        "decisions": [{"id": "q"}],
        "slices": [{"id": "a"}, {"id": "b"}, {"id": "c", "deferred": True}],
    },
    "R92": {
        "area": "edge",
        "blocked_by": ["R90"],
        "decisions": [{"id": "s", "settled": _DAY1}],
    },
    "R93": {"area": "edge", "blocked_by": ["R91.b"], "scheduled_after": ["R94"]},
    "R94": {"area": "edge"},
    "R95": {"area": "tail", "blocked_by": ["R91", "R92"]},
    "R96": {"area": "tail", "blocked_by": ["R95", "R91.q"]},
    "R97": {"area": "tail", "blocked_by": ["R95"]},
}


class TestBuildExport:
    """The JSON export of the planning model."""

    def test_export_links_each_home_at_the_commit(self):
        data = PlanningData.from_documents(_RENDER_PLANS, _RENDER_DOCS)
        exported = json.loads(json.dumps(build_export(data, _SNAPSHOT)))
        keys = ["snapshot", "order", "next", "areas", "nodes", "slices", "decisions"]
        assert list(exported) == [*keys, "lanes"]
        node = next(node for node in exported["nodes"] if node["ref"] == "P20")
        docs = GAMEPLANS_DIR.parent.relative_to(ROOT_DIR).as_posix()
        url = f"https://example.com/repo/blob/abc123/{docs}/tracker.md#p20-track-item"
        assert node["plan_url"] == url
        assert exported["snapshot"]["commit"] == "abc123"

    def test_export_pins_a_lead_in_to_its_line(self):
        data = PlanningData.from_documents(_TRACK_PLANS, _TRACK_DOCS)
        exported = build_export(data, _SNAPSHOT)
        found = exported["slices"]
        assert isinstance(found, list)
        item = next(item for item in found if item["ref"] == "R91.a")
        docs = GAMEPLANS_DIR.relative_to(ROOT_DIR).as_posix()
        url = f"https://example.com/repo/blob/abc123/{docs}/plan.md?plain=1#L21"
        location = (item["doc"], item["section"], item["line"], item["plan_url"])
        assert location == ("plan.md", "R91: Split", 21, url)


_TRACK_PLANS = {
    "plan": {
        "phases": {
            key: {**phase, "doc": "plan.md"} for key, phase in _TRACK_PHASES.items()
        },
        "milestones": {
            "M90": {"doc": "plan.md", "blocked_by": ["R91.a"]},
            "M91": {"doc": "plan.md", "blocked_by": ["M90", "R91.b", "R92"]},
            "M92": {"doc": "plan.md", "blocked_by": ["M90", "feed.x"]},
            "M94": {"doc": "plan.md", "blocked_by": ["M90"]},
            "M93": {
                "doc": "plan.md",
                "blocked_by": ["R93", "R96", "R97"],
                "proposed": True,
            },
        },
        "lanes": {
            "later": {"owner": "user", "waits_for": [_REPO_WAIT]},
            "chores": {
                "owner": "user",
                "slices": [
                    {"id": "z", "landed": _DAY1},
                    {"id": "a"},
                    {"id": "b", "waits_for": [{"issue": "c/d#7"}]},
                    {"id": "c", "lands_with": ["R91.a"]},
                ],
            },
            "done": {"owner": "user", "landed": _DAY1},
        },
    },
    "stream": {
        "slices": [
            {"id": "S90", "lands_with": ["R91.a"]},
            {"id": "S91", "lands_with": ["R93"], "designing": _DAY1},
        ]
    },
    "shelf": {
        "slices": [
            {"id": "a"},
            {"id": "b", "blocked_by": ["shelf.a"]},
            {"id": "c", "blocked_by": ["R93"]},
            {"id": "d", "waits_for": [_REPO_WAIT]},
        ]
    },
    "feed": {
        "area": "core",
        "slices": [
            {"id": "x"},
            {"id": "y"},
            {"id": "z", "blocked_by": ["M92"]},
            {"id": "w", "lands_with": ["R94"]},
        ],
    },
}


FORWARD_TRACK_FIELDS = [
    pytest.param(("focus", "phase"), "R91", id="focus-phase"),
    pytest.param(("plans", "ids"), ["shelf"], id="shelf-skips-riding-and-carded-plans"),
    pytest.param(("plans", "shelf", "title"), "Shelf", id="shelf-title"),
    pytest.param(
        ("plans", "shelf", "slices", "shelf-a", "status"), "ready", id="shelf-ready"
    ),
    pytest.param(
        ("plans", "shelf", "slices", "shelf-b", "status"), "waiting", id="shelf-waiting"
    ),
    pytest.param(
        ("plans", "shelf", "slices", "shelf-d", "status"),
        "waiting",
        id="shelf-external-wait",
    ),
    pytest.param(
        ("plans", "shelf", "slices", "shelf-d", "needs"), ["a/b"], id="shelf-needs-repo"
    ),
    pytest.param(
        ("plans", "shelf", "slices", "shelf-b", "needs"), ["a"], id="shelf-needs-own"
    ),
    pytest.param(
        ("lanes", "ids"), ["chores", "later"], id="lanes-ready-first-closed-skipped"
    ),
    pytest.param(
        ("lanes", "chores", "slices", "ids"),
        ["chores-a", "chores-b", "chores-z"],
        id="lane-slices-landed-last-riders-skipped",
    ),
    pytest.param(
        ("lanes", "chores", "slices", "chores-b", "needs"),
        ["c/d#7"],
        id="lanes-need-issue",
    ),
    pytest.param(
        ("plans", "shelf", "slices", "shelf-c", "needs"), ["R93"], id="shelf-needs"
    ),
    pytest.param(("plans", "shelf", "slices", "shelf-b", "row"), 1, id="shelf-row"),
    pytest.param(
        ("plans", "shelf", "edges"),
        [{"upstream": "shelf-a", "downstream": "shelf-b"}],
        id="shelf-edges",
    ),
    pytest.param(("focus", "milestone"), "M90", id="focus-milestone"),
    pytest.param(
        ("focus", "decision"),
        {"heading": "Split question", "body": "Why split."},
        id="focus-own-decision",
    ),
    pytest.param(("phases", "R90", "status"), "landed", id="phase-landed"),
    pytest.param(("phases", "R91", "status"), "next_up", id="phase-next-up"),
    pytest.param(("phases", "R92", "status"), "pending", id="phase-pending"),
    pytest.param(
        ("phases", "R90", "exits", "add", "status"), "complete", id="exit-complete"
    ),
    pytest.param(
        ("phases", "R91", "work", "a", "status"), "next_up", id="work-next-up"
    ),
    pytest.param(
        ("phases", "R91", "exits", "add", "status"), "planned", id="exit-never-next-up"
    ),
    pytest.param(
        ("phases", "R93", "work", "stream-s91", "status"),
        "in_progress",
        id="work-in-design",
    ),
    pytest.param(("phases", "R92", "work"), [], id="unsliced-work"),
    pytest.param(
        ("phases", "R91", "work", "c", "status"), "deferred", id="work-deferred"
    ),
    pytest.param(
        ("phases", "R92", "exits", "add", "title"), "Add the side", id="exit-title"
    ),
    pytest.param(
        ("phases", "R92", "exits", "add", "location"),
        "plan.md › R92 › R92.add",
        id="exit-location",
    ),
    pytest.param(
        ("phases", "R92", "exits", "ids"), ["add", "migrate", "delete"], id="exit-order"
    ),
    pytest.param(
        ("phases", "R91", "work", "a", "title"), "R91.a · First slice", id="work-label"
    ),
    pytest.param(
        ("phases", "R91", "work", "stream-s90", "title"),
        "R91.a · Riding slice",
        id="rider-label",
    ),
    pytest.param(
        ("phases", "R91", "work", "a", "location"),
        "plan.md › R91 › R91.a",
        id="work-location",
    ),
    pytest.param(
        ("phases", "R93", "work", "stream-s91", "title"),
        "R93 · Later rider",
        id="rider-on-a-bare-phase",
    ),
    pytest.param(
        ("phases", "R91", "work", "stream-s90", "location"),
        "stream.md › S90",
        id="rider-location",
    ),
    pytest.param(
        ("phases", "R91", "work", "ids"),
        ["a", "stream-s90", "b", "c"],
        id="plan-slice-after-its-host",
    ),
    pytest.param(
        ("phases", "R91", "work", "stream-s90", "tag"), "S90", id="plan-slice-tag"
    ),
    pytest.param(
        ("phases", "R90", "dependency"),
        {"kind": "unlocks", "badge": "Unlocks R91", "detail": "needs the base"},
        id="dependency-unlocks",
    ),
    pytest.param(
        ("phases", "R94", "dependency"),
        {"kind": "scheduled_before", "badge": "Before R93", "detail": "Later"},
        id="dependency-scheduled",
    ),
    pytest.param(
        ("phases", "R93", "dependency"),
        {"kind": "proposed", "badge": "Unlocks M93", "detail": "Preview"},
        id="dependency-proposed",
    ),
    pytest.param(
        ("areas", "core", "cards", "r91", "milestones"),
        ["M90", "M91"],
        id="card-milestones-from-each-leg",
    ),
    pytest.param(
        ("areas", "edge", "cards", "r93", "needs"), ["R91"], id="card-needs-other-area"
    ),
    pytest.param(
        ("areas", "edge", "cards", "r92", "needs"), [], id="card-skips-landed-upstream"
    ),
    pytest.param(
        ("areas", "tail", "cards", "r96", "needs"),
        ["R91"],
        id="card-needs-open-decision-phase",
    ),
    pytest.param(
        ("areas", "tail", "cards", "r97", "needs"), [], id="card-skips-settled-decision"
    ),
    pytest.param(
        ("areas", "edge", "cards", "r94", "needs"), [], id="chosen-order-needs-nothing"
    ),
    pytest.param(("areas", "edge", "edges"), [], id="chosen-order-is-no-edge"),
    pytest.param(
        ("areas", "tail", "edges"),
        [
            {"upstream": "r95", "downstream": "r96"},
            {"upstream": "r95", "downstream": "r97"},
        ],
        id="edges-within-area",
    ),
    pytest.param(
        ("areaEdges",),
        [
            {"upstream": "core", "downstream": "edge"},
            {"upstream": "edge", "downstream": "tail"},
        ],
        id="area-edges-reduced",
    ),
    pytest.param(("areas", "tail", "row"), 2, id="area-row-longest-path"),
    pytest.param(
        ("areas", "tail", "cards", "r95"),
        {
            "id": "r95",
            "ref": "R95",
            "kind": "phase",
            "title": "Fork",
            "status": "pending",
            "milestones": [],
            "needs": ["R91", "R92"],
            "row": 0,
            "column": 0,
            "span": [0, 1],
            "bent": False,
        },
        id="card-spans-its-fork",
    ),
    pytest.param(("areas", "tail", "cards", "r97", "column"), 1, id="fork-side"),
    pytest.param(("areas", "tail", "cards", "r97", "bent"), True, id="fork-bends"),
    pytest.param(("areas", "edge", "cards", "r93", "column"), 2, id="side-by-side"),
    pytest.param(
        ("milestones", "M91", "prerequisites"),
        [
            {
                "ref": "R91.b",
                "title": "Second slice",
                "status": "next_up",
                "detail": "Prose.",
                "card": "r91",
            },
            {
                "ref": "M90",
                "title": "First release",
                "status": "pending",
                "detail": "First release",
            },
            {
                "ref": "R92",
                "title": "Side",
                "status": "pending",
                "detail": "Detail.",
                "card": "r92",
            },
        ],
        id="milestone-prerequisites",
    ),
    pytest.param(("milestones", "M92", "lane"), 0, id="tie-goes-to-later-chain"),
    pytest.param(("milestones", "M91", "after"), "M90", id="gate-follows-its-gate"),
    pytest.param(("milestones", "M91", "lane"), 1, id="branch-gate-own-lane"),
    pytest.param(("milestones", "M94", "lane"), 1, id="branches-share-their-fork"),
    pytest.param(
        ("areas", "core", "cards", "feed"),
        {
            "id": "feed",
            "ref": "feed",
            "kind": "plan",
            "planUrl": "https://example.com/org/repo/blob/abc1234/"
            f"{GAMEPLANS_DIR.relative_to(ROOT_DIR).as_posix()}/feed.md",
            "work": [
                {
                    "id": "feed-x",
                    "tag": "M92",
                    "title": "feed.x · Gated slice",
                    "status": "next_up",
                    "body": "Prose.",
                    "planUrl": "https://example.com/org/repo/blob/abc1234/"
                    f"{GAMEPLANS_DIR.relative_to(ROOT_DIR).as_posix()}"
                    "/feed.md?plain=1#L3",
                    "location": "feed.md › Feed gameplan › x",
                },
                {
                    "id": "feed-y",
                    "title": "feed.y · Loose slice",
                    "status": "planned",
                    "body": "Prose.",
                    "planUrl": "https://example.com/org/repo/blob/abc1234/"
                    f"{GAMEPLANS_DIR.relative_to(ROOT_DIR).as_posix()}"
                    "/feed.md?plain=1#L5",
                    "location": "feed.md › Feed gameplan › y",
                },
                {
                    "id": "feed-z",
                    "tag": "After M92",
                    "title": "feed.z · Following slice",
                    "status": "planned",
                    "body": "Prose.",
                    "planUrl": "https://example.com/org/repo/blob/abc1234/"
                    f"{GAMEPLANS_DIR.relative_to(ROOT_DIR).as_posix()}"
                    "/feed.md?plain=1#L7",
                    "location": "feed.md › Feed gameplan › z",
                },
                {
                    "id": "feed-w",
                    "title": "feed.w · Riding slice",
                    "status": "next_up",
                    "body": "Prose.",
                    "planUrl": "https://example.com/org/repo/blob/abc1234/"
                    f"{GAMEPLANS_DIR.relative_to(ROOT_DIR).as_posix()}"
                    "/feed.md?plain=1#L9",
                    "location": "feed.md › Feed gameplan › w",
                    "landsWith": ["R94"],
                },
            ],
            "title": "Feed",
            "status": "pending",
            "milestones": ["M92"],
            "needs": [],
            "row": 0,
            "column": 1,
            "span": [1, 1],
            "bent": False,
        },
        id="gated-plan-card-riders-last",
    ),
    pytest.param(
        ("milestones", "M92", "prerequisites", 0, "card"),
        "feed",
        id="gate-row-links-plan-card",
    ),
    pytest.param(
        ("milestones", "M92", "enables"),
        [
            {
                "ref": "feed.z",
                "title": "Following slice",
                "status": "pending",
                "detail": "Prose.",
                "card": "feed",
            }
        ],
        id="gate-lists-what-it-enables",
    ),
    pytest.param(
        ("history",),
        [
            {
                "when": "2 Jan 2026",
                "badge": "v9.0.0",
                "title": "Release",
                "url": "https://example.com/org/repo/releases/tag/v9.0.0",
            },
            {"when": "1 Jan 2026", "badge": "R90", "title": "Base"},
            {
                "when": "2026",
                "badge": "v8.0.0",
                "title": "1 earlier release",
                "url": "https://example.com/org/repo/releases",
            },
        ],
        id="history-newest-first",
    ),
]


def _find(value: object, *path: str | int) -> object:
    """Finds a view value by key, list index, or record id; ``ids`` lists the ids."""
    for key in path:
        if key == "ids" and isinstance(value, list):
            value = [item["id"] for item in value]
        elif isinstance(value, list) and isinstance(key, str):
            value = next(item for item in value if item["id"] == key)
        elif isinstance(value, list):
            value = value[int(key)]
        elif isinstance(value, dict):
            value = value[key]

    return value


def _build_track() -> dict[str, object]:
    """Builds the forward-track view of the synthetic plans."""
    data = PlanningData.from_documents(_TRACK_PLANS, _TRACK_DOCS)
    return build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, _TRACK_RELEASES)


class TestBuildForwardTrack:
    """The forward-track view of the planning data and its cross-reference checks."""

    def test_track_validates_against_the_committed_schema(self):
        track = _build_track()
        assert load_validator()(track) == track
        assert list(gen_forward_track_problems(track)) == []

    @pytest.mark.parametrize(("path", "expected"), FORWARD_TRACK_FIELDS)
    def test_field_maps_from_the_planning_data(self, path, expected):
        track = _build_track()
        assert _find(track, *path) == expected

    def test_focus_reaches_past_the_next_slices(self):
        data = PlanningData.from_documents({"plan": _FOCUS_PLAN}, {})
        track = build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])
        assert data.next_slices == tuple(_LANE_REFS)
        assert _find(track, "focus", "phase") == "R90"
        assert _find(track, "phases", "R90", "work", "a", "status") == "next_up"
        assert (
            _find(track, "milestones", "M91", "prerequisites", 0, "status") == "next_up"
        )

    def test_started_phase_shows_in_progress_on_its_card_row_and_gate(self):
        slices = [{"id": "a", "started": _DAY1}, {"id": "b"}]
        phases = {
            "R89": {"area": "core", **_LANDED},
            "R90": {"area": "core", "slices": slices},
        }
        milestones = {"M90": {"blocked_by": ["R89", "R90"]}}
        plan = {"phases": phases, "milestones": milestones}
        data = PlanningData.from_documents({"plan": plan}, {})
        track = build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])
        shown = (
            _find(track, "phases", "R90", "status"),
            _find(track, "areas", "core", "cards", 0, "status"),
            _find(track, "milestones", "M90", "prerequisites", 0, "status"),
            _find(track, "milestones", "M90", "status"),
        )
        assert shown == ("in_progress",) * 4
        load_validator()(track)
        assert list(gen_forward_track_problems(track)) == []

    def test_cards_put_next_up_first_and_phases_go_by_number(self):
        slices = [{"id": "a"}]
        phases = {
            "R90": {"area": "core", "slices": slices, "scheduled_after": ["R91"]},
            "R91": {"area": "core", "slices": slices},
            "R100": {"area": "core", "slices": slices},
        }
        plan = {"phases": phases, "milestones": {"M90": {"blocked_by": ["R91"]}}}
        data = PlanningData.from_documents({"plan": plan}, {})
        track = build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])
        cards = _find(track, "areas", "core", "cards")
        found = track["phases"]
        assert isinstance(cards, list)
        assert isinstance(found, list)
        assert [card["ref"] for card in cards] == ["R91", "R90", "R100"]
        assert [phase["id"] for phase in found] == ["R90", "R91", "R100"]

    def test_gate_lists_what_its_prerequisites_bring(self):
        phases = {
            "R90": {"area": "core", "slices": [{"id": "a"}, {"id": "b"}]},
            "R91": {"area": "core", "blocked_by": ["R90"]},
        }
        plan = {"phases": phases, "milestones": {"M90": {"blocked_by": ["R91"]}}}
        data = PlanningData.from_documents({"plan": plan}, {})
        track = build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])
        rows = _find(track, "milestones", "M90", "prerequisites")
        assert isinstance(rows, list)
        assert sorted(row["ref"] for row in rows) == ["R90.a", "R90.b", "R91"]

    def test_work_lists_ready_then_pending_then_done(self):
        slices = [
            {"id": "a", "landed": _DAY3},
            {"id": "b"},
            {"id": "c", "blocked_by": ["R90.b"]},
        ]
        plan = {"phases": {"R90": {"area": "core", "slices": slices}}}
        data = PlanningData.from_documents({"plan": plan}, {})
        track = build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])
        work = _find(track, "phases", "R90", "work")
        assert isinstance(work, list)
        assert [(item["id"], item["status"]) for item in work] == [
            ("b", "next_up"),
            ("c", "planned"),
            ("a", "complete"),
        ]

    def test_work_lists_released_slices_first_within_a_status(self):
        slices = [{"id": "a"}, {"id": "b"}, {"id": "c", "blocked_by": ["R90.b"]}]
        phases = {"R90": {"area": "core", "slices": slices}}
        milestones = {"M90": {"blocked_by": ["R90.c"]}}
        plan = {"phases": phases, "milestones": milestones}
        data = PlanningData.from_documents({"plan": plan}, {})
        track = build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])
        work = _find(track, "phases", "R90", "work")
        assert isinstance(work, list)
        assert [(item["id"], item["status"]) for item in work] == [
            ("b", "next_up"),
            ("a", "next_up"),
            ("c", "planned"),
        ]

    def test_area_cards_wrap_into_bands_by_area_width(self):
        slices = [{"id": "a"}]
        phases = {f"R{90 + n}": {"area": "wide", "slices": slices} for n in range(7)}
        phases["R90"]["blocked_by"] = ["R70", "R80"]
        phases["R92"]["blocked_by"] = ["R91"]
        side = {"R70": "right", "R80": "left", "R81": "left", "R82": "left"}
        phases |= {ref: {"area": area, "slices": slices} for ref, area in side.items()}
        data = PlanningData.from_documents({"plan": {"phases": phases}}, {})
        track = build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])
        found = track["areas"]
        assert isinstance(found, list)
        cells = {
            area["id"]: {
                card["ref"]: (card["row"], card["column"]) for card in area["cards"]
            }
            for area in found
        }
        assert [area["wide"] for area in found] == [False, False, True]
        assert cells["left"] == {"R80": (0, 0), "R81": (0, 1), "R82": (1, 0)}
        assert cells["wide"] == {
            "R90": (0, 0),
            "R91": (0, 1),
            "R92": (1, 1),
            "R93": (0, 2),
            "R94": (0, 3),
            "R95": (0, 4),
            "R96": (2, 0),
        }

    def test_an_area_alone_on_its_stacked_row_takes_the_full_width(self):
        links = {
            "R90": ("top", []),
            "R91": ("state", ["R90"]),
            "R92": ("config", ["R91"]),
            "R93": ("bottom", ["R92", "R94"]),
            "R94": ("runtime", ["R91"]),
            "R95": ("side", ["R94"]),
            "R96": ("loose", []),
        }
        phases = {
            ref: {"area": area, "slices": [{"id": "a"}], "blocked_by": upstreams}
            for ref, (area, upstreams) in links.items()
        }
        data = PlanningData.from_documents({"plan": {"phases": phases}}, {})
        track = build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])
        found = track["areas"]
        assert isinstance(found, list)
        rows = {area["id"]: (area["row"], area["wide"]) for area in found}
        assert (rows["bottom"], rows["side"]) == ((3, True), (3, False))

    def test_doubled_next_up_is_a_problem(self):
        track = _build_track()
        found = track["phases"]
        assert isinstance(found, list)
        phases = [
            {**phase, "status": "next_up"} if phase["id"] == "R92" else phase
            for phase in found
        ]
        problems = gen_forward_track_problems({**track, "phases": phases})
        assert list(problems) == [
            "next-up phases ['R91', 'R92'] are not the focus phase R91 alone"
        ]

    def test_unknown_area_edge_end_is_a_problem(self):
        edges = [{"upstream": "core", "downstream": "nowhere"}]
        problems = gen_forward_track_problems({**_build_track(), "areaEdges": edges})
        assert list(problems) == ["area edge names unknown area nowhere"]

    def test_unknown_plan_edge_end_is_a_problem(self):
        track = _build_track()
        found = track["plans"]
        assert isinstance(found, list)
        edges = [{"upstream": "shelf-a", "downstream": "nowhere"}]
        plans = [{**p, "edges": edges} if p["id"] == "shelf" else p for p in found]
        problems = gen_forward_track_problems({**track, "plans": plans})
        assert list(problems) == ["plan shelf edge names unknown slice nowhere"]

    @pytest.mark.xfail(
        strict=True,
        raises=ValueError,
        reason="a progress view without a focus is not yet implemented",
    )
    def test_track_without_a_ready_main_track_slice_has_no_focus(self):
        phases = {"R90": {"area": "core", **_LANDED}}
        data = PlanningData.from_documents({"plan": {"phases": phases}}, {})
        build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])


FORWARD_TRACK_PAGE_MARKUP = [
    pytest.param(
        '<a href="https://example.com/org/repo/blob/abc1234/'
        f'{GAMEPLANS_DIR.relative_to(ROOT_DIR).as_posix()}/plan.md?plain=1#L21" '
        'target="_blank" rel="noopener" title="plan.md › R91 › R91.a">'
        "R91.a · First slice</a>",
        id="work-links-its-paragraph",
    ),
    pytest.param(
        "needs the side</p><h3>Not sliced yet</h3><h3>Closes when</h3>",
        id="unsliced-phase",
    ),
    pytest.param('<span class="tag">S90</span>', id="rider-tag"),
    pytest.param('<span class="w-status">Deferred</span>', id="deferred-label"),
    pytest.param(
        '<section class="lane area" id="area-core" '
        'style="grid-column:1 / -1;grid-row:1"><h3>Core work</h3>',
        id="area-box",
    ),
    pytest.param('<span class="needs">Depends on R91, R92</span>', id="needs-pill"),
    pytest.param(
        '<details class="shelf-plan" id="plan-shelf"><summary class="shelf-row">'
        '<span class="plan-name"><b>Shelf</b></span><span class="num">4</span>'
        '<span class="num">1</span>',
        id="shelf-row",
    ),
    pytest.param('<p class="blockers">Needs R93.</p>', id="shelf-blockers-note"),
    pytest.param(
        '<article class="card shelf-card ready next" id="shelf-a"',
        id="shelf-ready-shares-next-tier",
    ),
    pytest.param(
        '<span class="badges"><span class="badge m90">M90</span>'
        '<span class="badge m91">M91</span></span>',
        id="milestone-badges",
    ),
    pytest.param('<a href="#r92"><b>R92</b> Side</a>', id="gate-row-links-card"),
    pytest.param('<p class="enables">Enables feed.z</p>', id="gate-enables"),
    pytest.param(
        '<section class="lane"><details class="fold" open><summary><h3>After M90</h3>'
        '<span class="fold-badges"><span class="badge m94">M94</span>',
        id="branch-gate-lane",
    ),
    pytest.param(
        '</article><article class="gate pending open" id="gate-m91"',
        id="sibling-branch-unchained",
    ),
    pytest.param(
        '<article class="card plan-card pending open" id="feed" '
        'data-open="detail-feed" '
        'tabindex="0" role="button" aria-haspopup="dialog"><div class="card-top"><h4>'
        '<a href="https://example.com/org/repo/blob/abc1234/',
        id="plan-card-links-its-plan",
    ),
    pytest.param(
        '<small>feed · Plan</small><h2 id="title-feed">Feed</h2><h3>Slices</h3>',
        id="plan-card-opens-its-dialog",
    ),
    pytest.param(
        '<article class="gate pending open" id="gate-m91" data-open="detail-M91"',
        id="gate-opens-its-dialog",
    ),
    pytest.param(
        '<a class="plan" href="https://example.com/org/repo/blob/abc1234/'
        f'{GAMEPLANS_DIR.relative_to(ROOT_DIR).as_posix()}/plan.md#m91-final-release" '
        'target="_blank" rel="noopener">'
        "Read the plan ↗</a></dialog>",
        id="milestone-dialog-links-its-plan",
    ),
    pytest.param(
        '<a href="#r92"><b>R92</b> Side</a><p>Detail.</p></li>',
        id="milestone-dialog-prerequisite-detail",
    ),
    pytest.param(
        "<aside><b>Split question</b><p>Why split.</p></aside>", id="focus-decision"
    ),
    pytest.param(
        '<time>1 Jun 2026</time><span class="badge here-badge">You are here</span>'
        "<span><b>main</b> · abc1234 · v9.9.9 unreleased</span>",
        id="you-are-here",
    ),
    pytest.param(
        '<a href="https://example.com/org/repo/releases/tag/v9.0.0" '
        'target="_blank" rel="noopener">Release</a>',
        id="release-links-its-page",
    ),
    pytest.param("</title><style>", id="inline-style"),
    pytest.param("<script>const SVG =", id="inline-script"),
]


FORWARD_TRACK_PAGE_WRAPPERS = [
    pytest.param("<!doctype", id="doctype"),
    pytest.param("<html", id="html"),
    pytest.param("<head>", id="head"),
    pytest.param("<head ", id="head-attrs"),
    pytest.param("<body", id="body"),
    pytest.param("<link", id="link"),
    pytest.param("<script src", id="script-src"),
]


FORWARD_TRACK_PAGE_RUNS = [
    pytest.param([], 0, True, id="writes-a-valid-view"),
    pytest.param(["broken"], 1, False, id="refuses-a-broken-view"),
]


class TestBuildForwardTrackPage:
    """The forward-track page built from the forward-track view."""

    @pytest.mark.parametrize("needle", FORWARD_TRACK_PAGE_MARKUP)
    def test_page_shows_the_view(self, needle):
        assert needle in build_forward_track_page(_build_track())

    def test_gate_shows_three_rows_until_expanded(self):
        track = _build_track()
        found = track["milestones"]
        assert isinstance(found, list)
        gate = found[0]
        row = {"title": "Row", "status": "pending", "detail": ""}
        rows = [{**row, "ref": f"X{n}"} for n in range(7)]
        milestones = [{**gate, "prerequisites": rows}, *found[1:]]
        page = build_forward_track_page({**track, "milestones": milestones})
        button = f'aria-controls="rows-{gate["id"].lower()}" data-more="Show 4 more">'
        assert page.count('<li class="open extra">') == 4
        assert f"{button}Show 4 more</button>" in page

    def test_page_ids_are_unique_and_every_reference_resolves(self):
        page = build_forward_track_page(_build_track()).partition("<script>")[0]
        ids = re.findall(r'\bid="([^"]+)"', page)
        edges = re.findall(r'data-edges="([^"]*)"', page)
        refs = {
            *re.findall(r'data-open="([^"]+)"', page),
            *re.findall(r'href="#([^"]+)"', page),
            *(
                end
                for spec in edges
                for pair in spec.split()
                for end in pair.split(">")
            ),
        }
        assert (len(ids), refs - set(ids)) == (len(set(ids)), set())

    @pytest.mark.parametrize("needle", FORWARD_TRACK_PAGE_WRAPPERS)
    def test_page_leaves_the_wrapper_to_its_host(self, needle):
        assert needle not in build_forward_track_page(_build_track()).lower()

    def test_text_is_escaped_and_code_spans_render(self):
        track = _build_track()
        found = track["phases"]
        assert isinstance(found, list)
        work = {"title": "<b>bold</b>", "body": "Uses `x`."}
        phases = [
            {**phase, "work": [{**phase["work"][0], **work}, *phase["work"][1:]]}
            if phase["id"] == "R91"
            else phase
            for phase in found
        ]
        page = build_forward_track_page({**track, "phases": phases})
        assert "&lt;b&gt;bold&lt;/b&gt;" in page
        assert "Uses <code>x</code>." in page

    @pytest.mark.parametrize(("problems", "status", "written"), FORWARD_TRACK_PAGE_RUNS)
    def test_main_writes_only_a_valid_view(
        self, problems, status, written, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        module = riko.cli._gen_forward_track
        path = tmp_path / "output" / "page.html"
        loaded = (_build_track(), problems)
        monkeypatch.setattr(module, "HTML_PATH", path)
        monkeypatch.setattr(module, "_load_forward_track", lambda: loaded)
        assert (module.main(html=True), path.exists()) == (status, written)
