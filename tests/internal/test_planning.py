# vim: sw=4:ts=4:expandtab
"""Provides internal tests for planning data and the planning page generators."""

from __future__ import annotations

import re
from datetime import date

import pytest

from riko.cli._gen_planning import generate_planning_blocks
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
from tests._planning import (
    DAY1,
    DAY2,
    DAY3,
    LANDED,
    RENDER_DOCS,
    RENDER_PLANS,
    REPO_WAIT,
    TODAY,
)

_HOMES_PLAN = {"phases": {"X1": {"slices": [{"id": "a"}]}}}
_LOCAL_PLAN = {"slices": [{"id": "S1"}]}
_LANE_PLAN = {"lanes": {"L1": {"owner": "user", "slices": [{"id": "D1"}]}}}
_X1_HEADING = "## X1: First\n\n"
_Q_RIDER = {"id": "a", "lands_with": ["X1.q"]}
_WATCH = {"repo": "a/b", "tracks": "c/d", "version_file": "package.json", "days": 30}
_SCAFFOLD_RULES = [
    re.compile(rule)
    for rule in ("has no Markdown home$", "unlocks nothing$", "names unknown area ")
]


_CORE = {"area": "core"}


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
    problems = data.gen_problems(TODAY)
    return [p for p in problems if not any(rule.search(str(p)) for rule in noise)]


PLANNING_STATUSES = [
    pytest.param(
        {"X1": LANDED, "X2": {"lands_with": ["X1"]}},
        {},
        "X2",
        "complete",
        id="rider-one-host",
    ),
    pytest.param(
        {"X1": LANDED, "X2": {"lands_with": ["X1", "X3"]}, "X3": {}},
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
                    {"id": "a", "landed": DAY1, "issues": [60, 82]},
                    {"id": "b", "landed": DAY1, "issues": [60]},
                ]
            }
        },
        {},
        "X1",
        "complete",
        id="shared-issue",
    ),
    pytest.param({"X1": {"designing": DAY1}}, {}, "X1", "in_design", id="in-design"),
    pytest.param(
        {"X1": {"designing": DAY1, "started": DAY2}},
        {},
        "X1",
        "in_progress",
        id="in-progress",
    ),
    pytest.param(
        {"X1": {"slices": [{"id": "a", "landed": DAY1}, {"id": "b"}]}},
        {},
        "X1",
        "in_progress",
        id="partly-landed",
    ),
    pytest.param(
        {"X1": LANDED},
        {"MX": {"blocked_by": ["X1"]}},
        "MX",
        "in_progress",
        id="milestone-done-prerequisite",
    ),
    pytest.param(
        {"X1": {"started": DAY1}},
        {"MX": {"blocked_by": ["X1"]}},
        "MX",
        "in_progress",
        id="milestone-started-prerequisite",
    ),
    pytest.param(
        {"X1": {"started": DAY1}},
        {"MX": {"blocked_by": ["X1"]}, "MY": {"blocked_by": ["MX"]}},
        "MY",
        "planned",
        id="milestone-started-milestone-prerequisite",
    ),
    pytest.param(
        {"X1": LANDED, "X2": {"blocked_by": ["X1"]}},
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
        {"X1": {"decisions": [{"id": "q", "settled": DAY1}]}},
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
        {"phases": {"X1": {}, "X2": {"blocked_by": ["X1"], "landed": DAY1}}},
        "",
        "X2 landed before X1 completed",
        id="landed-before-prerequisite",
    ),
    pytest.param(
        {
            "phases": {
                "X1": {"landed": DAY2},
                "X2": {"blocked_by": ["X1"], "landed": DAY1},
            }
        },
        "",
        "X2 landed on 2026-01-01, before X1 landed",
        id="landed-earlier",
    ),
    pytest.param(
        {"phases": {"X1": {"slices": [{"id": "a"}, {"id": "b", "landed": DAY1}]}}},
        "",
        "X1.b landed before X1.a completed",
        id="landed-before-chain",
    ),
    pytest.param(
        {
            "phases": {
                "X1": {"slices": [{"id": "a", **LANDED}, {"id": "b", "deferred": True}]}
            }
        },
        "",
        "X1 is complete but holds deferred X1.b",
        id="complete-holds-deferred",
    ),
    pytest.param(
        {
            "phases": {"X1": {}},
            "milestones": {"MX": {"blocked_by": ["X1"], "landed": DAY1}},
        },
        "",
        "MX landed before X1 completed",
        id="milestone-unmet",
    ),
    pytest.param(
        {
            "phases": {
                "X1": {"decisions": [{"id": "q"}]},
                "X2": {"blocked_by": ["X1.q"], "started": DAY1},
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
                    "slices": [{"id": "a"}, {"id": "b", "started": DAY1}],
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
        {"phases": {"X1": {"landed": DAY1, "flips": ["tests/x.py"]}}},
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
        {"R91": {**_CORE, **LANDED}, "X1": {}}, {}, id="complete-or-off-track"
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
    pytest.param({"X1": LANDED}, {}, id="complete"),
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
        {"X1": LANDED, "X2": {"blocked_by": ["X1"]}, "X3": {}},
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
        {"X1": {"waits_for": [REPO_WAIT]}, "X2": {}}, ("X2",), id="external-wait"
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
            "X1": LANDED,
            "X2": {"lands_with": ["X1", "X3"]},
            "X3": {"landed": DAY3},
        }
        assert _plan(phases).get_landed("X2") == DAY3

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
        slices = [{"id": "a", "deferred": True}, {"id": "b", **LANDED}, {"id": "c"}]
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
        problems = _plan(phases).gen_problems(TODAY)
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
        {"X1": {"landed": DAY1, "deferred": True}},
        "exclude each other",
        id="exclusive-landing",
    ),
    pytest.param(
        {"X1": {"started": DAY2, "landed": DAY1}},
        "dates must run",
        id="misordered-dates",
    ),
    pytest.param(
        {"X1": {"started": DAY1, "elapsed_days": 2}},
        "timing fields need",
        id="timing-unlanded",
    ),
    pytest.param(
        {"X1": {"landed": True}},
        "'landed' must be a date, not bool",
        id="undated-landing",
    ),
    pytest.param(
        {"X1": {"slices": [], "landed": DAY1}},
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
        {"X1": {"waits_for": [{**REPO_WAIT, "issue": "a/b#1"}]}},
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
        {"X1": {"waits_for": [REPO_WAIT, REPO_WAIT]}},
        "'waits_for' repeats ['a/b']",
        id="repeated-wait",
    ),
    pytest.param(
        {"X1": {"slices": [], "waits_for": [REPO_WAIT]}},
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
        data = PlanningData.from_documents(RENDER_PLANS, RENDER_DOCS)
        text = f"<!-- planning-{key} -->\n<!-- /planning-{key} -->\n"
        generated = generate_planning_blocks(text, data, doc)
        assert row in generated.splitlines()
        assert generate_planning_blocks(generated, data, doc) == generated
