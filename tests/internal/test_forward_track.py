# vim: sw=4:ts=4:expandtab
"""Provides internal tests for the planning export and the forward-track generator."""

from __future__ import annotations

import json
import re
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
from riko.cli._gen_planning import Snapshot, build_export
from riko.cli._planning import PlanningData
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

if TYPE_CHECKING:
    from pathlib import Path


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


_SNAPSHOT = Snapshot("main", "abc123", TODAY, "https://example.com/repo")

_TRACK_PHASES = {
    "R90": {"area": "core", **LANDED},
    "R91": {
        "area": "core",
        "blocked_by": ["R90"],
        "decisions": [{"id": "q"}],
        "slices": [{"id": "a"}, {"id": "b"}, {"id": "c", "deferred": True}],
    },
    "R92": {
        "area": "edge",
        "blocked_by": ["R90"],
        "decisions": [{"id": "s", "settled": DAY1}],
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
        data = PlanningData.from_documents(RENDER_PLANS, RENDER_DOCS)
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
    "main", "abc1234", TODAY, "https://example.com/org/repo", "v9.9.9"
)

_TRACK_RELEASES = [
    Release("v8.0.0", DAY1, "v8.0.0"),
    Release("v9.0.0", DAY2, "Release"),
]

_LANE_REFS = [f"L1.{key}" for key in "abcde"]

_FOCUS_PLAN = {
    "phases": {"R90": {"area": "core", "slices": [{"id": "a"}]}},
    "milestones": {"M90": {"blocked_by": _LANE_REFS}, "M91": {"blocked_by": ["R90.a"]}},
    "lanes": {"L1": {"owner": "user", "slices": [{"id": key} for key in "abcde"]}},
}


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
            "later": {"owner": "user", "waits_for": [REPO_WAIT]},
            "chores": {
                "owner": "user",
                "slices": [
                    {"id": "z", "landed": DAY1},
                    {"id": "a"},
                    {"id": "b", "waits_for": [{"issue": "c/d#7"}]},
                    {"id": "c", "lands_with": ["R91.a"]},
                ],
            },
            "done": {"owner": "user", "landed": DAY1},
        },
    },
    "stream": {
        "slices": [
            {"id": "S90", "lands_with": ["R91.a"]},
            {"id": "S91", "lands_with": ["R93"], "designing": DAY1},
        ]
    },
    "shelf": {
        "slices": [
            {"id": "a"},
            {"id": "b", "blocked_by": ["shelf.a"]},
            {"id": "c", "blocked_by": ["R93"]},
            {"id": "d", "waits_for": [REPO_WAIT]},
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
            "span": [0, 0],
            "bent": False,
        },
        id="one-column-area-card-spans-one-column",
    ),
    pytest.param(("areas", "tail", "cards", "r97", "column"), 0, id="fork-stacks"),
    pytest.param(("areas", "tail", "cards", "r97", "row"), 2, id="fork-below"),
    pytest.param(("areas", "edge", "cards", "r93", "row"), 2, id="stacked"),
    pytest.param(("areas", "tail", "span"), [0, 0], id="one-column-page-area-span"),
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
            "row": 1,
            "column": 0,
            "span": [0, 0],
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
        slices = [{"id": "a", "started": DAY1}, {"id": "b"}]
        phases = {
            "R89": {"area": "core", **LANDED},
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
            {"id": "a", "landed": DAY3},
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

    def test_area_cards_wrap_into_bands_as_wide_as_the_area(self):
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
        assert [area["span"] for area in found] == [[0, 0], [1, 1], [0, 1]]
        assert cells["left"] == {"R80": (0, 0), "R81": (1, 0), "R82": (2, 0)}
        assert cells["wide"] == {
            "R90": (0, 0),
            "R91": (0, 1),
            "R92": (1, 1),
            "R93": (2, 0),
            "R94": (2, 1),
            "R95": (3, 0),
            "R96": (3, 1),
        }

    def test_areas_in_a_row_share_its_columns(self):
        links = {
            "R90": ("a1", []),
            "R91": ("a2", ["R90"]),
            "R92": ("b1", []),
            "R93": ("b2", ["R92"]),
            "R94": ("c1", []),
            "R95": ("a2", ["R91"]),
        }
        phases = {
            ref: {"area": area, "slices": [{"id": "a"}], "blocked_by": upstreams}
            for ref, (area, upstreams) in links.items()
        }
        data = PlanningData.from_documents({"plan": {"phases": phases}}, {})
        track = build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])
        found = track["areas"]
        assert isinstance(found, list)
        spans = {area["id"]: area["span"] for area in found}
        cards = {
            card["ref"]: (card["row"], card["column"])
            for area in found
            for card in area["cards"]
        }
        assert spans == {
            "a1": [0, 0],
            "b1": [1, 1],
            "c1": [2, 2],
            "a2": [0, 1],
            "b2": [2, 2],
        }
        assert (cards["R91"], cards["R95"]) == ((0, 0), (1, 0))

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
        phases = {"R90": {"area": "core", **LANDED}}
        data = PlanningData.from_documents({"plan": {"phases": phases}}, {})
        build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, [])


def _build_track() -> dict[str, object]:
    """Builds the forward-track view of the synthetic plans."""
    data = PlanningData.from_documents(_TRACK_PLANS, _TRACK_DOCS)
    return build_forward_track(data, _TRACK_SNAPSHOT, _TRACK_PAGE, _TRACK_RELEASES)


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
