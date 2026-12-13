# vim: sw=4:ts=4:expandtab
"""
Loads the planning data: planning phases, milestones, lanes, and their slices.

Structured facts (dates, edges, areas, flags) live in TOML files beside the plans, and
titles and prose live in their Markdown homes. ``PlanningData`` joins the two by id,
derives each status, landing date, and the work order, and reports every problem it
finds. A TOML file whose shape breaks the schema raises ``PlanningError`` while it
builds.
"""

from __future__ import annotations

import re
import tomllib
from collections import Counter
from datetime import date, datetime
from functools import cache, cached_property
from itertools import chain, pairwise
from os.path import relpath
from typing import TYPE_CHECKING, ClassVar, Literal, NamedTuple

import networkx as nx
from attrs import define, field

from riko.base._exceptions import build_type_message
from riko.base._guards import require_listlike, require_mapping
from riko.base._iterutils import gen_instances, gen_non_null
from riko.base._paths import GAMEPLANS_DIR, SEQUENCE_PATH, TRACKER_PATH
from riko.base._require_guards import (
    require_from_form,
    require_from_keys,
    require_instance,
    require_instances,
)
from riko.types._frozendict import FrozenDict

from ._lint_rst import gen_anchors

try:
    import wenmode.ast
    import wenmode.nodes
    import wenmode.presets
except ImportError:
    wenmode = None

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping
    from pathlib import Path

    from wenmode.nodes import Root

type Status = Literal["planned", "in_design", "in_progress", "complete", "deferred"]
type DecisionStatus = Literal["open", "settled"]
type EdgeKind = Literal["blocked_by", "scheduled_after"]
type NodeKind = Literal["phase", "milestone"]
type Estimate = Literal["S", "M", "L"]
type SectionKind = Literal["heading", "lead_in"]
type Container = Node | Lane | PlanFile
type ProblemKind = Literal[
    "ids", "graph", "progress", "date", "markdown", "missing_home"
]
type _HomeKind = Literal["home", "area", "exit", "reason", "problem"]

_ID = re.compile(r"[A-Za-z0-9-]+")
_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
_ISSUE = re.compile(r"(?P<repo>[A-Za-z0-9-]+/[A-Za-z0-9._-]+)#(?P<number>[1-9]\d*)")
_TRACK = re.compile(r"[A-Za-z]*")
_DIGITS = re.compile(r"(\d+)")
_NODE_HEADING = re.compile(r"(?P<id>[A-Za-z0-9-]+): (?P<title>.+)")
_LEAD_IN = re.compile(r"(?P<id>[A-Za-z0-9.-]+): (?P<bold>.+)")
_SENTENCE = re.compile(r".+?\.(?=\s|$)")
_FLIP = re.compile(r"tests/\w+/test_\w+\.py::\w+(?:::\w+)?")
_EDGE_KEYS: tuple[EdgeKind, ...] = ("blocked_by", "scheduled_after")
_TIMING_KEYS = frozenset({"elapsed_days", "active_days", "session_hours"})
_SLICE_ONLY_KEYS = _TIMING_KEYS.union(
    {
        "designing",
        "started",
        "landed",
        "deferred",
        "lands_with",
        "estimate",
        "flips",
        "issues",
        "waits_for",
    }
)
_SLICE_KEYS = _SLICE_ONLY_KEYS.union({"id", *_EDGE_KEYS})
_TITLE_KEYS = frozenset({"title", "name", "summary", "for"})
_CONTAINER_KEYS = _SLICE_ONLY_KEYS.union({"slices", *_EDGE_KEYS})
_PHASE_KEYS = _CONTAINER_KEYS.union({"area", "doc", "decisions"})
_LANE_KEYS = _CONTAINER_KEYS.union({"owner", "trigger", "watch"})
_MILESTONE_KEYS = frozenset({*_EDGE_KEYS, "doc", "landed", "proposed"})
_DECISION_KEYS = frozenset({"id", "settled"})
_WAIT_KEYS = frozenset({"issue", "repo"})
_WATCH_KEYS = frozenset({"repo", "tracks", "version_file", "days"})
_FILE_KEYS = frozenset({"area", "phases", "milestones", "lanes", "slices"})
_SEQUENCE_DOC = SEQUENCE_PATH.name
_TRACKER_DOC = relpath(TRACKER_PATH, GAMEPLANS_DIR)
_AREAS_HEADING = "Areas"
_STARTED: frozenset[Status] = frozenset({"in_progress", "complete"})
_DONE: frozenset[Status] = frozenset({"complete", "deferred"})
_MET = frozenset({"complete", "settled"})

EXIT_IDS = ("add", "migrate", "delete")
NEXT_COUNT = 5


class PlanningError(ValueError):
    """A planning TOML file that does not parse or breaks the planning schema."""


class Progress(NamedTuple):
    """
    A derived status and, once complete, its landing date.

    Attributes:
        status: The derived status.
        landed: The landing date, set only when complete.

    """

    status: Status
    landed: date | None = None


class Edge(NamedTuple):
    """
    A declared dependency between two refs.

    Attributes:
        upstream: The ref that comes first.
        downstream: The ref that declares the edge.
        kind: Whether it is a real dependency or only a chosen order.

    """

    upstream: str
    downstream: str
    kind: EdgeKind


class Unlock(NamedTuple):
    """
    One edge out of a ref, with its Markdown reason when one exists.

    Attributes:
        ref: The downstream ref that names the upstream one.
        upstream: The ref it names: the unlocking ref or one of its slices.
        kind: Whether it is a real dependency or only a chosen order.
        reason: The lead-in paragraph in the downstream section explaining the edge.

    """

    ref: str
    upstream: str
    kind: EdgeKind
    reason: Section | None


class Problem(NamedTuple):
    """
    One planning problem.

    Attributes:
        message: A one-line message naming the offending id.
        kind: What sort of problem it is; ``missing_home`` marks an id, area, or
            exit lead-in whose Markdown home is not written yet or not in place.

    """

    message: str
    kind: ProblemKind

    def __str__(self) -> str:
        """Gets the message."""
        return self.message


class _Heading(NamedTuple):
    level: int
    text: str
    anchor: str
    node_id: str | None


class _Homes(NamedTuple):
    sections: Mapping[str, Section]
    reasons: Mapping[tuple[str, str], Section]
    areas: frozenset[str]
    problems: tuple[str, ...]


def get_natural_key(ref: str) -> tuple[str | int, ...]:
    """Gets a sort key that orders digit runs by value, so ``X4A < X4B < X10``."""
    parts = _DIGITS.split(ref)
    return tuple(int(part) if index % 2 else part for index, part in enumerate(parts))


def _get_track(node_id: str) -> str:
    """Gets the leading letters of a planning phase or milestone id."""
    match = _TRACK.match(node_id)
    return "" if match is None else match[0]


def _require_id(value: object, what: str) -> str:
    """Requires an id made of letters, digits, and hyphens."""
    text = require_instance(str, value, what, error=PlanningError)

    if _ID.fullmatch(text) is None:
        raise PlanningError(f"{what} {text!r} must use only letters, digits, and '-'")

    return text


def _require_table(
    value: object, what: str, keys: Collection[str], required: Collection[str] = ()
) -> Mapping[str, object]:
    """Requires a TOML table holding only known keys and no titles."""
    table: Mapping[str, object] = require_mapping(value, what, error=PlanningError)

    if titled := sorted(_TITLE_KEYS.intersection(table)):
        msg = f"{what} has {titled}: titles, names, and reasons belong in Markdown"
        raise PlanningError(msg)

    return require_from_keys(required, keys, what, error=PlanningError)(table)


def _require_optional[T](
    cls: type[T], table: Mapping[str, object], key: str, what: str
) -> T | None:
    """Requires an optional value of one type, rejecting a bool posing as a number."""
    value = table.get(key)
    where = f"{what} {key!r}"

    if isinstance(value, bool) and cls is not bool:
        raise PlanningError(f"{where} must be of type {cls.__name__}, not bool")
    elif isinstance(value, int) and cls is float:
        value = float(value)

    if value is None:
        found = None
    else:
        found = require_instance(cls, value, where, error=PlanningError)

    return found


def _require_date(table: Mapping[str, object], key: str, what: str) -> date | None:
    """Requires an optional TOML local date, rejecting a datetime or a bare flag."""
    value = table.get(key)

    if isinstance(value, datetime) or not (value is None or isinstance(value, date)):
        raise PlanningError(build_type_message(f"{what} {key!r}", "a date", value))

    return value


def _require_refs(table: Mapping[str, object], key: str, what: str) -> tuple[str, ...]:
    """Requires an optional list of refs."""
    where = f"{what} {key!r}"
    values = require_listlike(table.get(key, ()), where, error=PlanningError)
    return tuple(require_instances(str, values, where, error=PlanningError))


def _require_issues(table: Mapping[str, object], what: str) -> tuple[int, ...]:
    """Requires an optional list of distinct, positive GitHub issue numbers."""
    where = f"{what} 'issues'"
    values = require_listlike(table.get("issues", ()), where, error=PlanningError)
    numbers = tuple(require_instances(int, values, where, error=PlanningError))
    repeated = sorted(number for number, count in Counter(numbers).items() if count > 1)

    if bad := [n for n in numbers if isinstance(n, bool) or n < 1]:
        raise PlanningError(f"{where} must hold positive issue numbers, not {bad}")
    elif repeated:
        raise PlanningError(f"{where} repeats {repeated}")

    return numbers


class Wait(NamedTuple):
    """
    An external condition a slice waits for.

    Attributes:
        repo: The GitHub repository, as ``owner/repo``.
        number: The issue it waits to see closed as completed, or ``None`` when it
            waits for the repository to exist.

    """

    repo: str
    number: int | None = None

    def __str__(self) -> str:
        """Gets the ``owner/repo#N`` issue ref, or the bare repository name."""
        return self.repo if self.number is None else f"{self.repo}#{self.number}"

    @classmethod
    def from_table(cls, value: object, what: str) -> Wait:
        """
        Builds a wait from its TOML table.

        Raises:
            PlanningError: If the table does not hold exactly one of ``issue`` or
                ``repo``, or its value is not an ``owner/repo#N`` issue ref or an
                ``owner/repo`` name.

        """
        table = _require_table(value, what, _WAIT_KEYS)

        if len(table) != 1:
            raise PlanningError(f"{what} must hold exactly one of 'issue' or 'repo'")

        ((key, given),) = table.items()
        where = f"{what} {key!r}"
        text = require_instance(str, given, where, error=PlanningError)
        form = "owner/repo" if key == "repo" else "owner/repo#N"
        match = (_REPO if key == "repo" else _ISSUE).fullmatch(text)

        if match is None:
            raise PlanningError(f"{where} {text!r} must look like {form!r}")

        number = None if key == "repo" else int(match["number"])
        return cls(text.partition("#")[0], number)


class Watch(NamedTuple):
    """
    A release lag a lane watches.

    Attributes:
        repo: The downstream GitHub repository, as ``owner/repo``.
        tracks: The upstream GitHub repository it bundles, as ``owner/repo``.
        version_file: The path in ``repo`` to a JSON file whose ``version`` is the
            bundled upstream version.
        days: How many days the bundled version may trail the upstream release.

    """

    repo: str
    tracks: str
    version_file: str
    days: int

    @classmethod
    def from_table(cls, value: object, what: str) -> Watch:
        """
        Builds a watch from its TOML table.

        Raises:
            PlanningError: If the table lacks a key or holds an unknown one, a
                repository is not an ``owner/repo`` name, ``version_file`` is empty,
                or ``days`` is not a whole number of at least 1.

        """
        table = _require_table(value, what, _WATCH_KEYS, _WATCH_KEYS)
        texts = {
            key: require_instance(
                str, table[key], f"{what} {key!r}", error=PlanningError
            )
            for key in ("repo", "tracks", "version_file")
        }
        days = _require_optional(int, table, "days", what)
        bad = [key for key in ("repo", "tracks") if _REPO.fullmatch(texts[key]) is None]

        if bad:
            raise PlanningError(f"{what} {bad} must look like 'owner/repo'")
        elif not texts["version_file"]:
            raise PlanningError(f"{what} 'version_file' must not be empty")
        elif days is None or days < 1:
            raise PlanningError(f"{what} 'days' must be at least 1, not {days}")

        return cls(texts["repo"], texts["tracks"], texts["version_file"], days)


def _require_waits(table: Mapping[str, object], what: str) -> tuple[Wait, ...]:
    """Requires an optional list of distinct external conditions to wait for."""
    where = f"{what} 'waits_for'"
    entries = require_listlike(table.get("waits_for", ()), where, error=PlanningError)
    waits = tuple(
        Wait.from_table(entry, f"{what}.waits_for[{index}]")
        for index, entry in enumerate(entries)
    )
    counts = Counter(map(str, waits))
    repeated = sorted(text for text, count in counts.items() if count > 1)

    if repeated:
        raise PlanningError(f"{where} repeats {repeated}")

    return waits


def _require_tables(
    table: Mapping[str, object], key: str, what: str
) -> Iterable[tuple[str, object]]:
    """Requires the id-keyed subtables of a TOML table."""
    tables: Mapping[str, object] = require_mapping(
        table.get(key, {}), f"{what} {key!r}", error=PlanningError
    )
    return tables.items()


def _build_slices(container: str, what: str, **table: object) -> tuple[Slice, ...]:
    """Builds a container's slices, or its one implicit slice when it lists none."""
    if "slices" in table:
        if carried := sorted(_SLICE_ONLY_KEYS.intersection(table)):
            raise PlanningError(f"{what} lists slices, so {carried} belong on them")

        where = f"{what} 'slices'"
        entries = require_listlike(table["slices"], where, error=PlanningError)
        whats = (
            (f"{what}.slices[{index}]", entry) for index, entry in enumerate(entries)
        )
        slices = tuple(
            Slice.from_table(container, _require_table(e, w, _SLICE_KEYS, ("id",)), w)
            for w, e in whats
        )
    else:
        implicit = {k: v for k, v in table.items() if k in _SLICE_ONLY_KEYS}
        slices = (Slice.from_table(container, implicit, what),)

    return slices


def _freeze_docs(docs: Mapping[str, str]) -> FrozenDict[str, str]:
    """Freezes the Markdown texts keyed by path."""
    return FrozenDict(docs)


def _combine(*progresses: Progress) -> Progress:
    """Combines slice progress into its container's progress."""
    statuses = {progress.status for progress in progresses}
    dates = (progress.landed for progress in progresses)
    landed = max(gen_non_null(dates), default=None)

    if "complete" in statuses and statuses <= _DONE:
        result = Progress("complete", landed)
    elif statuses == {"deferred"}:
        result = Progress("deferred")
    elif statuses & _STARTED:
        result = Progress("in_progress")
    elif "in_design" in statuses:
        result = Progress("in_design")
    else:
        result = Progress("planned")

    return result


@cache
def parse_markdown(text: str) -> Root:
    """
    Parses GitHub-flavored Markdown, once per text, into nodes with source offsets.

    Args:
        text: The Markdown.

    Returns:
        The document's root node.

    Raises:
        RuntimeError: If wenmode is not installed.

    Examples:
        >>> [node.type for node in parse_markdown("# Title\\n\\nText\\n").children]
        ['heading', 'paragraph']

    """
    if wenmode is None:
        raise RuntimeError("wenmode not found: install the test or lint group")

    return wenmode.Wenmode(rules=wenmode.presets.github(), positions=True).parse(text)


def gen_sections(doc: str, text: str) -> Iterator[Section]:
    """
    Generates the planning headings and lead-ins of a Markdown file.

    Only top-level headings and paragraphs count, so code, comments, and lists are
    skipped. A heading's summary is the first sentence of the paragraph right after
    it unless that paragraph is a lead-in. A lead-in is a paragraph opening with
    bold ``<id>: <title>``, and it belongs to the innermost planning heading above it.

    Args:
        doc: The file's path relative to the plans directory.
        text: The file's Markdown.

    Yields:
        Each heading shaped ``<id>: <title>`` and each lead-in, in file order.

    Raises:
        RuntimeError: On first read, if wenmode is not installed.

    Examples:
        >>> text = "### X1: Some title\\n\\nShip it. Then rest.\\n"
        >>> heading = next(gen_sections("plan.md", text))
        >>> heading.id, heading.anchor, heading.line, heading.detail
        ('X1', 'x1-some-title', 1, 'Ship it.')

    """
    if wenmode is None:
        raise RuntimeError("wenmode not found: install the test or lint group")

    kinds = (wenmode.nodes.Heading, wenmode.nodes.Paragraph)
    blocks = [
        (at, node)
        for node in parse_markdown(text).children
        if isinstance(node, kinds) and (at := node.position) is not None
    ]
    headings = (n for _, n in blocks if isinstance(n, wenmode.nodes.Heading))
    anchors = gen_anchors(*map(wenmode.ast.plain_text, headings))
    enclosing: tuple[_Heading, ...] = ()

    for index, (at, node) in enumerate(blocks):
        line = text.count("\n", 0, at.start) + 1

        if isinstance(node, wenmode.nodes.Heading):
            spans = [c.position for c in node.children if c.position is not None]
            heading = text[spans[0].start : spans[-1].end] if spans else ""
            anchor = next(anchors)
            match = _NODE_HEADING.fullmatch(heading) if 2 <= node.depth <= 4 else None
            node_id = None if match is None else match["id"]
            outer = (h for h in enclosing if h.level < node.depth)
            enclosing = (*outer, _Heading(node.depth, heading, anchor, node_id))
            paragraphs = (
                " ".join(text[a.start : a.end].split())
                for a, n in blocks[index + 1 : index + 2]
                if isinstance(n, wenmode.nodes.Paragraph)
            )
            sentences = (
                _SENTENCE.match(paragraph)
                for paragraph in paragraphs
                if not (paragraph.startswith("**") and _LEAD_IN.match(paragraph[2:]))
            )
            summary = next(gen_non_null(sentences), None)

            if match is not None:
                yield Section(
                    kind="heading",
                    id=match["id"],
                    doc=doc,
                    anchor=anchor,
                    title=match["title"].strip(),
                    detail=None if summary is None else summary[0],
                    line=line,
                    heading=heading,
                )
        else:
            first = node.children[0]
            bold = first.position if isinstance(first, wenmode.nodes.Strong) else None
            source = "" if bold is None else text[bold.start + 2 : bold.end - 2]
            lead_in = _LEAD_IN.fullmatch(" ".join(source.split()))
            owners = [h.node_id for h in enclosing if h.node_id is not None]

            if lead_in is not None and bold is not None:
                title = lead_in["bold"].strip()
                yield Section(
                    kind="lead_in",
                    id=lead_in["id"],
                    doc=doc,
                    anchor=enclosing[-1].anchor if enclosing else "",
                    title=title.removesuffix(".").strip(),
                    detail=" ".join(text[bold.end : at.end].split()),
                    owner=owners[-1] if owners else None,
                    in_areas=any(
                        h.level == 2 and h.text == _AREAS_HEADING for h in enclosing
                    ),
                    closed=title.endswith("."),
                    line=line,
                    heading=enclosing[-1].text if enclosing else None,
                )


@define(frozen=True, slots=True)
class Section:
    """
    A titled piece of planning prose in a Markdown file.

    A heading is a planning phase or milestone's home, and a lead-in paragraph is a
    slice, decision, area, lane, edge reason, or ``R`` track exit criterion's home.

    Attributes:
        kind: Whether it is a heading or a lead-in paragraph.
        id: The id it names.
        doc: Its file's path relative to the plans directory.
        anchor: The GitHub anchor of its heading, or of the heading it sits under.
        title: Its title, a lead-in's being its bold text minus the final period; for
            an edge reason, the short reason.
        detail: A heading's summary sentence, or the prose after a lead-in's bold text.
        owner: The id of the planning heading whose section holds it.
        in_areas: Whether it sits under the areas heading.
        closed: Whether a lead-in's bold text ends with a period.
        line: The 1-based line it starts on, or ``None`` for a home not read from
            Markdown.
        heading: The text of its heading, or of the heading it sits under.

    """

    kind: SectionKind
    id: str
    doc: str
    anchor: str
    title: str | None = None
    detail: str | None = None
    owner: str | None = None
    in_areas: bool = False
    closed: bool = True
    line: int | None = None
    heading: str | None = None


@define(frozen=True, slots=True)
class Slice:
    """
    A piece of planned work with its own status.

    Attributes:
        container: The id of the planning phase, lane, or plan that holds it.
        id: Its id within the container, or ``None`` for a container's implicit slice.
        designing: When design began.
        started: When the build began.
        landed: When it merged.
        deferred: Whether it is explicitly unscheduled.
        lands_with: The refs it rides with; it lands when every one lands.
        blocked_by: The refs it cannot start without.
        scheduled_after: The refs it is only scheduled after.
        estimate: Its reserved size estimate.
        elapsed_days: Its reserved elapsed time, in days.
        active_days: Its reserved active time, in days.
        session_hours: Its reserved session time, in hours.
        flips: The reserved test ids it flips.
        issues: The nerevu/riko GitHub issue numbers it tracks; more than one slice
            may track an issue.
        waits_for: The external conditions it waits for before it is ready.

    """

    label: ClassVar[str] = "slice"

    container: str
    id: str | None
    designing: date | None = None
    started: date | None = None
    landed: date | None = None
    deferred: bool = False
    lands_with: tuple[str, ...] = ()
    blocked_by: tuple[str, ...] = ()
    scheduled_after: tuple[str, ...] = ()
    estimate: Estimate | None = None
    elapsed_days: int | None = None
    active_days: int | None = None
    session_hours: float | None = None
    flips: tuple[str, ...] = ()
    issues: tuple[int, ...] = ()
    waits_for: tuple[Wait, ...] = ()

    @cached_property
    def ref(self) -> str:
        """The full ref, which is the container's id for an implicit slice."""
        return self.container if self.id is None else f"{self.container}.{self.id}"

    @property
    def is_chained(self) -> bool:
        """Whether it lands on its own and is scheduled, so it joins the slice chain."""
        return not (self.lands_with or self.deferred)

    @cached_property
    def dates(self) -> tuple[tuple[str, date], ...]:
        """The named dates that are present."""
        named = (
            ("designing", self.designing),
            ("started", self.started),
            ("landed", self.landed),
        )
        return tuple((name, value) for name, value in named if value is not None)

    @classmethod
    def from_table(
        cls, container: str, table: Mapping[str, object], what: str
    ) -> Slice:
        """
        Builds a slice from its key-checked TOML table.

        Raises:
            PlanningError: If its landing keys conflict, its dates are out of order, it
                carries timing without landing, a value has the wrong type, its
                issue numbers repeat or are not positive, or a ``waits_for`` entry is
                malformed or repeats.

        """
        slice_id = table.get("id")
        given = table.get("estimate")
        require_estimate = require_from_form(Estimate, error=PlanningError)

        if given is None:
            estimate = None
        else:
            estimate = require_estimate(given, f"{what} 'estimate'")

        built = cls(
            container=container,
            id=None if slice_id is None else _require_id(slice_id, f"{what} 'id'"),
            designing=_require_date(table, "designing", what),
            started=_require_date(table, "started", what),
            landed=_require_date(table, "landed", what),
            deferred=_require_optional(bool, table, "deferred", what) is True,
            lands_with=_require_refs(table, "lands_with", what),
            blocked_by=_require_refs(table, "blocked_by", what),
            scheduled_after=_require_refs(table, "scheduled_after", what),
            estimate=estimate,
            elapsed_days=_require_optional(int, table, "elapsed_days", what),
            active_days=_require_optional(int, table, "active_days", what),
            session_hours=_require_optional(float, table, "session_hours", what),
            flips=_require_refs(table, "flips", what),
            issues=_require_issues(table, what),
            waits_for=_require_waits(table, what),
        )
        landings = (built.landed is not None, bool(built.lands_with), built.deferred)
        days = [value for _, value in built.dates]

        if sum(landings) > 1:
            msg = f"{what}: 'landed', 'lands_with', and 'deferred' exclude each other"
            raise PlanningError(msg)
        elif days != sorted(days):
            msg = f"{what}: dates must run designing, then started, then landed"
            raise PlanningError(msg)
        elif built.landed is None and _TIMING_KEYS.intersection(table):
            raise PlanningError(f"{what}: timing fields need a 'landed' date")

        return built

    def get_progress(self, lookup: Mapping[str, Progress]) -> Progress:
        """
        Gets its progress, reading each host's progress from ``lookup``.

        A rider is complete once every host is, and lands on the latest host landing.
        """
        hosts = [lookup.get(host) for host in self.lands_with]
        done = [host for host in gen_non_null(hosts) if host.status == "complete"]
        host_dates = [host.landed for host in done if host.landed is not None]

        if self.landed is not None:
            result = Progress("complete", self.landed)
        elif hosts and len(done) == len(hosts):
            result = Progress("complete", max(host_dates, default=None))
        elif self.deferred:
            result = Progress("deferred")
        elif self.started is not None:
            result = Progress("in_progress")
        elif self.designing is not None:
            result = Progress("in_design")
        else:
            result = Progress("planned")

        return result


@define(frozen=True, slots=True)
class Decision:
    """
    An open question that work may wait on.

    Attributes:
        container: The id of the planning phase that holds it.
        id: Its id within the container.
        settled: When it was settled; absent while it is open.

    """

    label: ClassVar[str] = "decision"

    container: str
    id: str
    settled: date | None = None

    @cached_property
    def ref(self) -> str:
        """The full ref."""
        return f"{self.container}.{self.id}"

    @property
    def status(self) -> DecisionStatus:
        """Whether it is open or settled."""
        return "open" if self.settled is None else "settled"

    @classmethod
    def from_table(cls, container: str, value: object, what: str) -> Decision:
        """Builds a decision from its TOML table."""
        table = _require_table(value, what, _DECISION_KEYS, ("id",))
        decision_id = _require_id(table["id"], f"{what} 'id'")
        return cls(container, decision_id, _require_date(table, "settled", what))


@define(frozen=True, slots=True)
class Node:
    """
    A planning phase or milestone.

    Attributes:
        kind: Whether it is a planning phase or a milestone.
        id: Its id.
        doc: The file holding its heading, when not its track's default.
        area: Its area key.
        blocked_by: The refs it cannot start without.
        scheduled_after: The refs it is only scheduled after.
        slices: A planning phase's slices, or its one implicit slice.
        decisions: A planning phase's open or settled questions.
        landed: When a milestone landed.
        proposed: Whether a milestone is not yet an accepted plan.

    """

    kind: NodeKind
    id: str
    doc: str | None = None
    area: str | None = None
    blocked_by: tuple[str, ...] = ()
    scheduled_after: tuple[str, ...] = ()
    slices: tuple[Slice, ...] = ()
    decisions: tuple[Decision, ...] = ()
    landed: date | None = None
    proposed: bool = False

    @property
    def label(self) -> str:
        """The kind in plain English."""
        return "planning phase" if self.kind == "phase" else "milestone"

    @property
    def track(self) -> str:
        """The leading letters of its id."""
        return _get_track(self.id)

    @cached_property
    def home(self) -> str:
        """The file holding its heading, relative to the plans directory."""
        if self.doc is not None:
            result = self.doc
        elif self.kind == "phase" and self.track == "P":
            result = _TRACKER_DOC
        else:
            result = _SEQUENCE_DOC

        return result

    @classmethod
    def from_phase_table(cls, phase_id: str, value: object, what: str) -> Node:
        """
        Builds a planning phase from its TOML table.

        Raises:
            PlanningError: If the table breaks the schema, or an ``R`` track planning
                phase has no area or lists an exit criterion as a slice.

        """
        table = _require_table(value, what, _PHASE_KEYS)
        node_id = _require_id(phase_id, what)
        area = _require_optional(str, table, "area", what)
        where = f"{what} 'decisions'"
        decisions = require_listlike(
            table.get("decisions", ()), where, error=PlanningError
        )
        slices = _build_slices(node_id, what, **table)
        exits = [item.id for item in slices if item.id in EXIT_IDS]
        is_main = _get_track(node_id) == "R"

        if area is None and is_main:
            raise PlanningError(f"{what}: missing 'area'")
        elif exits and is_main:
            msg = (
                f"{what}: slice {exits[0]!r} is an exit criterion; write it as a "
                "lead-in, not a slice"
            )
            raise PlanningError(msg)

        return cls(
            kind="phase",
            id=node_id,
            doc=_require_optional(str, table, "doc", what),
            area=area,
            blocked_by=_require_refs(table, "blocked_by", what),
            scheduled_after=_require_refs(table, "scheduled_after", what),
            slices=slices,
            decisions=tuple(
                Decision.from_table(node_id, entry, f"{what}.decisions[{index}]")
                for index, entry in enumerate(decisions)
            ),
        )

    @classmethod
    def from_milestone_table(cls, milestone_id: str, value: object, what: str) -> Node:
        """Builds a milestone from its TOML table."""
        table = _require_table(value, what, _MILESTONE_KEYS)
        return cls(
            kind="milestone",
            id=_require_id(milestone_id, what),
            doc=_require_optional(str, table, "doc", what),
            blocked_by=_require_refs(table, "blocked_by", what),
            scheduled_after=_require_refs(table, "scheduled_after", what),
            landed=_require_date(table, "landed", what),
            proposed=_require_optional(bool, table, "proposed", what) is True,
        )

    def get_progress(self, lookup: Mapping[str, Progress]) -> Progress:
        """
        Gets its progress, reading its slices' hosts and prerequisites from ``lookup``.

        A milestone is complete once landed and in progress once any prerequisite in
        ``lookup`` has started. A milestone's ``lookup`` holds no milestones, so only
        its work prerequisites count. A planning phase combines its slices.
        """
        found = (lookup.get(ref) for ref in self.blocked_by)
        statuses = {progress.status for progress in gen_non_null(found)}

        if self.kind == "phase":
            result = _combine(*(item.get_progress(lookup) for item in self.slices))
        elif self.landed is not None:
            result = Progress("complete", self.landed)
        elif statuses & _STARTED:
            result = Progress("in_progress")
        else:
            result = Progress("planned")

        return result


@define(frozen=True, slots=True)
class Lane:
    """
    Housekeeping work beside the dependency graph.

    Attributes:
        id: Its id.
        owner: Who lands it; required when it or one of its slices self-lands.
        trigger: When it lands.
        blocked_by: The refs it cannot start without.
        scheduled_after: The refs it is only scheduled after.
        slices: Its slices, or its one implicit slice.
        watch: The upstream release lag it watches, if any.

    """

    label: ClassVar[str] = "lane"
    decisions: ClassVar[tuple[Decision, ...]] = ()

    id: str
    owner: str | None = None
    trigger: str | None = None
    blocked_by: tuple[str, ...] = ()
    scheduled_after: tuple[str, ...] = ()
    slices: tuple[Slice, ...] = ()
    watch: Watch | None = None

    @classmethod
    def from_table(cls, lane_id: str, value: object, what: str) -> Lane:
        """
        Builds a lane from its TOML table.

        Raises:
            PlanningError: If the table breaks the schema, its ``watch`` is malformed,
                or it self-lands without an ``owner``.

        """
        table = _require_table(value, what, _LANE_KEYS)
        node_id = _require_id(lane_id, what)
        owner = _require_optional(str, table, "owner", what)
        slices = _build_slices(node_id, what, **table)
        given = table.get("watch")

        if owner is None and any(not item.lands_with for item in slices):
            raise PlanningError(f"{what}: missing 'owner' for a self-landing slice")

        return cls(
            id=node_id,
            owner=owner,
            trigger=_require_optional(str, table, "trigger", what),
            blocked_by=_require_refs(table, "blocked_by", what),
            scheduled_after=_require_refs(table, "scheduled_after", what),
            slices=slices,
            watch=None if given is None else Watch.from_table(given, f"{what}.watch"),
        )

    def get_progress(self, lookup: Mapping[str, Progress]) -> Progress:
        """Gets its progress by combining its slices'."""
        return _combine(*(item.get_progress(lookup) for item in self.slices))


@define(frozen=True, slots=True)
class PlanFile:
    """
    One planning TOML file.

    A file that lists top-level slices is itself a container whose id is its stem.

    Attributes:
        id: The file's stem.
        area: Its area key, which places its gated slices on the forward track.
        phases: The planning phases it declares.
        milestones: The milestones it declares.
        lanes: The lanes it declares.
        slices: Its own top-level slices.

    """

    label: ClassVar[str] = "plan"
    decisions: ClassVar[tuple[Decision, ...]] = ()
    blocked_by: ClassVar[tuple[str, ...]] = ()
    scheduled_after: ClassVar[tuple[str, ...]] = ()

    id: str
    area: str | None = None
    phases: tuple[Node, ...] = ()
    milestones: tuple[Node, ...] = ()
    lanes: tuple[Lane, ...] = ()
    slices: tuple[Slice, ...] = ()

    @cached_property
    def docs(self) -> frozenset[str]:
        """The Markdown files it needs, relative to the plans directory."""
        homes = (node.home for node in chain(self.phases, self.milestones))
        return frozenset({f"{self.id}.md", _SEQUENCE_DOC, *homes})

    @classmethod
    def from_toml(cls, stem: str, data: Mapping[str, object]) -> PlanFile:
        """
        Builds a plan file from its parsed TOML.

        Raises:
            PlanningError: If the file breaks the schema; the message names the file
                and key.

        """
        what = f"{stem}.toml"
        table = _require_table(data, what, _FILE_KEYS)
        phases = _require_tables(table, "phases", what)
        milestones = _require_tables(table, "milestones", what)
        lanes = _require_tables(table, "lanes", what)
        return cls(
            id=stem,
            area=_require_optional(str, table, "area", what),
            phases=tuple(
                Node.from_phase_table(key, value, f"{what} phases.{key}")
                for key, value in phases
            ),
            milestones=tuple(
                Node.from_milestone_table(key, value, f"{what} milestones.{key}")
                for key, value in milestones
            ),
            lanes=tuple(
                Lane.from_table(key, value, f"{what} lanes.{key}")
                for key, value in lanes
            ),
            slices=_build_slices(stem, what, **table) if "slices" in table else (),
        )

    def get_progress(self, lookup: Mapping[str, Progress]) -> Progress:
        """Gets its progress by combining its slices'."""
        return _combine(*(item.get_progress(lookup) for item in self.slices))


@define(frozen=True, slots=True)
class PlanningData:
    """
    Every planning file and Markdown home, joined by id, with their derived views.

    Attributes:
        plans: The planning TOML files.
        docs: The Markdown text of each home, keyed by its path relative to the plans
            directory.

    Examples:
        >>> from datetime import date
        >>>
        >>> phase = {"doc": "plan.md", "landed": date(2026, 1, 2)}
        >>> milestone = {"doc": "plan.md", "blocked_by": ["X1"]}
        >>> plan = {"phases": {"X1": phase}, "milestones": {"MX": milestone}}
        >>> text = "## X1: First\\n\\n## MX: Done\\n"
        >>> data = PlanningData.from_documents({"plan": plan}, {"plan.md": text})
        >>> data.get_status("X1"), data.get_landed("X1"), data.get_leg("X1")
        ('complete', datetime.date(2026, 1, 2), 'MX')
        >>> list(data.gen_problems(date(2026, 1, 3)))
        []

    """

    plans: tuple[PlanFile, ...]
    docs: Mapping[str, str] = field(
        factory=FrozenDict[str, str], converter=_freeze_docs
    )

    @classmethod
    def from_documents(
        cls, tomls: Mapping[str, Mapping[str, object]], docs: Mapping[str, str]
    ) -> PlanningData:
        """
        Builds planning data from parsed TOML and Markdown text.

        Args:
            tomls: Each planning file's parsed TOML, keyed by file stem.
            docs: Each Markdown home's text, keyed by its path relative to the plans
                directory.

        Returns:
            The joined planning data.

        Raises:
            PlanningError: If a TOML file breaks the schema.

        """
        plans = tuple(PlanFile.from_toml(stem, data) for stem, data in tomls.items())
        return cls(plans, docs)

    @cached_property
    def _owners(self) -> tuple[Container, ...]:
        groups = (
            (
                *plan.phases,
                *plan.milestones,
                *plan.lanes,
                *([plan] if plan.slices else []),
            )
            for plan in self.plans
        )
        return tuple(chain.from_iterable(groups))

    @cached_property
    def containers(self) -> Mapping[str, Container]:
        by_id: dict[str, Container] = {}

        for owner in self._owners:
            by_id.setdefault(owner.id, owner)

        return by_id

    @cached_property
    def slice_docs(self) -> frozenset[str]:
        """Each slice-listing plan's Markdown file, relative to the plans directory."""
        return frozenset(f"{plan.id}.md" for plan in self.plans if plan.slices)

    @cached_property
    def slices(self) -> Mapping[str, Slice]:
        """Every slice, implicit ones included, keyed by ref."""
        slices: dict[str, Slice] = {}

        for item in chain.from_iterable(owner.slices for owner in self._owners):
            slices.setdefault(item.ref, item)

        return slices

    @cached_property
    def decisions(self) -> Mapping[str, Decision]:
        """Every decision, keyed by ref."""
        decisions: dict[str, Decision] = {}

        for item in chain.from_iterable(owner.decisions for owner in self._owners):
            decisions.setdefault(item.ref, item)

        return decisions

    @cached_property
    def refs(self) -> frozenset[str]:
        """Every known ref: containers, milestones, slices, and decisions."""
        return frozenset(chain(self.containers, self.slices, self.decisions))

    @cached_property
    def edges(self) -> tuple[Edge, ...]:
        """Every declared ``blocked_by`` and ``scheduled_after`` edge."""
        declaring = chain(
            self._owners, chain.from_iterable(owner.slices for owner in self._owners)
        )
        return tuple(
            Edge(upstream, item.ref if isinstance(item, Slice) else item.id, kind)
            for item in declaring
            for kind, upstreams in zip(
                _EDGE_KEYS, (item.blocked_by, item.scheduled_after), strict=True
            )
            for upstream in upstreams
        )

    @cached_property
    def blocking_edges(self) -> tuple[Edge, ...]:
        """Every declared ``blocked_by`` edge, without the chosen orders."""
        return tuple(edge for edge in self.edges if edge.kind == "blocked_by")

    @cached_property
    def _entries(self) -> Mapping[str, str]:
        """Each container's first self-landing slice, which its own edges apply to."""
        firsts = (
            (owner.id, next((s.ref for s in owner.slices if s.is_chained), owner.id))
            for owner in self._owners
        )
        return dict(firsts)

    def _get_blockers(self, item: Slice) -> tuple[str, ...]:
        """Gets a slice's blockers, with its container's when it lands on its own."""
        owner = self.containers.get(item.container)
        inherited = () if owner is None or item.lands_with else owner.blocked_by
        return (*item.blocked_by, *inherited)

    def _build_graph(self, *edges: Edge, chained: bool) -> nx.DiGraph[str]:
        """
        Builds the ref graph of slice membership, riders, and ``edges``.

        A chained graph also runs each container's self-landing slices in order and
        points a container's edges at its first one. Otherwise a container's edges
        reach each of its self-landing slices, as its blockers do, and a rider also
        leads to its hosts, since it ships with them.
        """
        graph: nx.DiGraph[str] = nx.DiGraph()
        graph.add_nodes_from(chain(self.containers, self.slices))
        landers = {
            owner.id: [item.ref for item in owner.slices if item.is_chained]
            for owner in self._owners
        }

        for owner in self._owners:
            refs = [item.ref for item in owner.slices if item.ref != owner.id]
            graph.add_edges_from((ref, owner.id) for ref in refs)

            if chained:
                graph.add_edges_from(pairwise(landers[owner.id]))

        for item in self.slices.values():
            hosts = [host for host in item.lands_with if host in graph]
            graph.add_edges_from((host, item.ref) for host in hosts)

            if not chained:
                graph.add_edges_from((item.ref, host) for host in hosts)

        for edge in edges:
            down = edge.downstream
            first = [self._entries.get(down, down)]
            targets = first if chained else landers.get(down) or [down]
            if edge.upstream in graph:
                graph.add_edges_from((edge.upstream, target) for target in targets)

        return graph

    @cached_property
    def _graph(self) -> nx.DiGraph[str]:
        return self._build_graph(*self.edges, chained=True)

    @cached_property
    def _gate_graph(self) -> nx.DiGraph[str]:
        return self._build_graph(*self.blocking_edges, chained=False)

    @cached_property
    def _groups(self) -> list[list[str]]:
        components = nx.strongly_connected_components(self._graph)
        return [sorted(group, key=get_natural_key) for group in components]

    @cached_property
    def order(self) -> tuple[str, ...]:
        """
        Every planning phase, milestone, lane, plan, and slice ref in work order.

        Refs follow their ``blocked_by`` and ``scheduled_after`` edges and the chain of
        each container's self-landing slices; ties sort by natural id, so ``X4A`` comes
        before ``X10``. Refs on a cycle stay together.
        """
        groups = self._groups
        condensed = nx.condensation(self._graph, scc=[set(group) for group in groups])
        indexes = nx.lexicographical_topological_sort(
            condensed, key=lambda index: get_natural_key(groups[index][0])
        )
        return tuple(chain.from_iterable(groups[index] for index in indexes))

    @cached_property
    def _positions(self) -> Mapping[str, int]:
        return {ref: index for index, ref in enumerate(self.order)}

    def _is_milestone(self, ref: str) -> bool:
        """Checks whether a ref is a milestone."""
        node = self.containers.get(ref)
        return isinstance(node, Node) and node.kind == "milestone"

    @cached_property
    def _progress(self) -> Mapping[str, Progress]:
        progress: dict[str, Progress] = {}
        work: dict[str, Progress] = {}

        for ref in self.order:
            owner = self.containers.get(ref)
            record = self.slices[ref] if owner is None else owner
            is_milestone = self._is_milestone(ref)
            progress[ref] = record.get_progress(work if is_milestone else progress)

            if not is_milestone:
                work[ref] = progress[ref]

        return progress

    def get_status(self, ref: str) -> Status | DecisionStatus:
        """
        Gets a ref's derived status.

        Args:
            ref: A planning phase, milestone, lane, plan, slice, or decision ref.

        Returns:
            The status; a decision's is ``open`` or ``settled``.

        Raises:
            KeyError: If ``ref`` is unknown.

        """
        decision = self.decisions.get(ref)
        return self._progress[ref].status if decision is None else decision.status

    def get_landed(self, ref: str) -> date | None:
        """Gets a ref's derived landing date, or ``None`` until it is complete."""
        progress = self._progress.get(ref)
        return None if progress is None else progress.landed

    def _get_unmet(self, *refs: str) -> tuple[str, ...]:
        """Gets the known refs not yet complete or, for a decision, settled."""
        return tuple(
            ref for ref in refs if ref in self.refs and self.get_status(ref) not in _MET
        )

    @cached_property
    def ready_slices(self) -> tuple[str, ...]:
        """
        Every slice ready to work on, earliest milestone first.

        A slice qualifies when it is self-landing, neither complete nor deferred,
        waits for no external condition, and every ``blocked_by`` ref of its own and of
        its container is complete or, for a decision, settled. A ``scheduled_after``
        ref, like the order of a container's slices, only orders work and never holds a
        slice back. Slices rank by the
        earliest accepted milestone each one feeds (its leg), then by work order, which
        already breaks ties by natural id; a slice that feeds no milestone ranks after
        every slice that does.
        """
        positions = self._positions
        legs = {
            ref: self.get_leg(ref)
            for ref in self.order
            if (item := self.slices.get(ref)) is not None
            and not item.lands_with
            and not item.waits_for
            and self._progress[ref].status not in _DONE
            and not self.get_waiting(ref)
        }
        refs = sorted(
            legs,
            key=lambda ref: (
                len(positions) if (leg := legs[ref]) is None else positions[leg],
                positions[ref],
            ),
        )
        return tuple(refs)

    @cached_property
    def gated_slices(self) -> Mapping[str, str]:
        """
        Each open plan slice an accepted milestone waits on, mapped to that milestone.

        A plan slice is a top-level slice of a plan file. It counts while it is
        self-landing and neither complete nor deferred, and its milestone is its gate.
        """
        plans = gen_instances(self._owners, PlanFile)
        legs = {
            item.ref: self.get_gate(item.ref)
            for plan in plans
            for item in plan.slices
            if not item.lands_with and self._progress[item.ref].status not in _DONE
        }
        return {ref: leg for ref, leg in legs.items() if leg is not None}

    def _gen_accepted(self, *refs: str) -> Iterator[str]:
        """Generates the accepted milestones among refs."""
        for ref in refs:
            node = self.containers.get(ref)

            if (
                isinstance(node, Node)
                and node.kind == "milestone"
                and not node.proposed
            ):
                yield ref

    @cached_property
    def following_slices(self) -> Mapping[str, str]:
        """
        Each open slice that follows a release, mapped to the latest one it follows.

        A slice follows a release when it waits on an accepted milestone and no accepted
        milestone waits on it, like a post that announces a release or another
        repository's adoption of it. It counts while it is self-landing, neither
        complete nor deferred, and outside a milestone.

        Examples:
            >>> milestone = {"doc": "plan.md"}
            >>> post = {"owner": "user", "blocked_by": ["MX"]}
            >>> plan = {"milestones": {"MX": milestone}, "lanes": {"post": post}}
            >>> data = PlanningData.from_documents({"plan": plan}, {})
            >>> dict(data.following_slices), data.get_gate("post")
            ({'post': 'MX'}, None)

        """
        graph = self._gate_graph
        follows = {
            ref: max(
                self._gen_accepted(*nx.ancestors(graph, ref)),
                key=self._positions.__getitem__,
                default=None,
            )
            for ref in self.order
            if (item := self.slices.get(ref)) is not None
            and not item.lands_with
            and self._progress[ref].status not in _DONE
            and not self._is_milestone(item.container)
            and self.get_gate(ref) is None
        }
        return {ref: leg for ref, leg in follows.items() if leg is not None}

    def get_release_tag(self, ref: str) -> str | None:
        """
        Gets the release a slice ships in, or ``After <release>`` for one it follows.

        Examples:
            >>> slices = [{"id": "a"}, {"id": "b"}]
            >>> milestone = {"doc": "plan.md", "blocked_by": ["feed.b"]}
            >>> post = {"owner": "user", "blocked_by": ["MX"]}
            >>> plan = {"milestones": {"MX": milestone}, "lanes": {"post": post}}
            >>> feed = {"area": "core", "slices": slices}
            >>> data = PlanningData.from_documents({"plan": plan, "feed": feed}, {})
            >>> [data.get_release_tag(ref) for ref in ("feed.b", "post", "feed.a")]
            ['MX', 'After MX', None]

        """
        gate = self.gated_slices.get(ref)
        after = self.following_slices.get(ref)

        if gate is None and after is not None:
            tag = f"After {after}"
        else:
            tag = gate

        return tag

    @cached_property
    def next_slices(self) -> tuple[str, ...]:
        """The first few slices to work on next: the head of ``ready_slices``."""
        return self.ready_slices[:NEXT_COUNT]

    @cached_property
    def _unlocks(self) -> Mapping[str, tuple[Unlock, ...]]:
        """Each container's outgoing edges, keyed by the upstream container."""
        unlocks: dict[str, list[Unlock]] = {}

        for edge in self.edges:
            reason = self.reasons.get(
                (edge.downstream.partition(".")[0], edge.upstream)
            )
            unlock = Unlock(edge.downstream, edge.upstream, edge.kind, reason)
            unlocks.setdefault(edge.upstream.partition(".")[0], []).append(unlock)

        return {container: tuple(found) for container, found in unlocks.items()}

    def get_unlocks(self, ref: str) -> tuple[Unlock, ...]:
        """
        Gets what a ref unlocks, each with its Markdown reason when one exists.

        Args:
            ref: The upstream ref: a container, slice, or decision.

        Returns:
            One entry per downstream ref whose ``blocked_by`` or ``scheduled_after``
            names ``ref`` or, for a container, one of its slices or decisions.

        """
        found = self._unlocks.get(ref.partition(".")[0], ())
        return tuple(
            unlock
            for unlock in found
            if unlock.upstream == ref or unlock.upstream.startswith(f"{ref}.")
        )

    def get_waiting(self, ref: str) -> tuple[str, ...]:
        """
        Gets the open decisions and unfinished blockers a slice still waits on.

        A self-landing slice waits on its container's blockers too.
        """
        item = self.slices.get(ref)
        return self._get_unmet(*(() if item is None else self._get_blockers(item)))

    def _get_milestone(self, graph: nx.DiGraph[str], ref: str) -> str | None:
        """Gets the earliest accepted milestone ``graph`` leads to from a ref."""
        later = nx.descendants(graph, ref) if ref in graph else set()
        legs = self._gen_accepted(*later)
        return min(legs, key=self._positions.__getitem__, default=None)

    def get_leg(self, ref: str) -> str | None:
        """
        Gets the earliest accepted milestone that transitively depends on a ref.

        Chosen orders count, so a ref ranks with the milestone work it is scheduled
        among; the milestone whose release needs the ref is ``get_gate``.
        """
        return self._get_milestone(self._graph, ref)

    def get_gate(self, ref: str) -> str | None:
        """
        Gets the earliest accepted milestone whose release needs a ref.

        Only prerequisites count: ``blocked_by`` edges, a container waiting on its
        slices, and a host carrying its riders. A chosen order, including the order of a
        container's slices, never pulls a ref into a release.

        Examples:
            >>> slices = [{"id": "a"}, {"id": "b"}]
            >>> milestone = {"doc": "plan.md", "blocked_by": ["feed.b"]}
            >>> plan = {"milestones": {"MX": milestone}}
            >>> feed = {"area": "core", "slices": slices}
            >>> data = PlanningData.from_documents({"plan": plan, "feed": feed}, {})
            >>> data.get_leg("feed.a"), data.get_gate("feed.a"), data.get_gate("feed.b")
            ('MX', None, 'MX')

        """
        return self._get_milestone(self._gate_graph, ref)

    def _gen_homes(self) -> Iterator[tuple[_HomeKind, str, Section]]:  # noqa: C901
        """Generates each parsed section's role, or a problem naming it."""
        found = (gen_sections(doc, text) for doc, text in self.docs.items())
        pairs = {
            (edge.downstream.partition(".")[0], edge.upstream) for edge in self.edges
        }

        for section in chain.from_iterable(found):
            ref, owner, doc = section.id, section.owner, section.doc
            local = f"{doc.removesuffix('.md')}.{ref}"
            node = self.containers.get(ref)
            where = f"{section.kind.replace('_', '-')} {ref!r} in {doc}"

            if not section.closed:
                msg = f"{where} needs a bold title ending with a period"
                yield "problem", msg, section

            match section.kind:
                case "heading" if isinstance(node, Node) and node.home == doc:
                    yield "home", ref, section
                case "heading" if isinstance(node, Node):
                    pass
                case "heading":
                    yield "problem", f"{where} names no planning id", section
                case "lead_in" if (
                    owner is not None
                    and _get_track(owner) == "R"
                    and isinstance(self.containers.get(owner), Node)
                    and ref in {f"{owner}.{slug}" for slug in EXIT_IDS}
                ):
                    yield "exit", ref, section
                case "lead_in" if owner is not None and ref.startswith(f"{owner}."):
                    if ref in self.slices or ref in self.decisions:
                        yield "home", ref, section
                    else:
                        yield "problem", f"{where} names no planning id", section
                case "lead_in" if owner is not None and ref in self.refs:
                    if (owner, ref) in pairs:
                        yield "reason", ref, section
                    else:
                        msg = (
                            f"{where} gives a reason for an edge {owner} does not have"
                        )
                        yield "problem", msg, section
                case "lead_in" if owner is None and section.in_areas:
                    yield "area", ref, section
                case "lead_in" if (
                    owner is None
                    and (item := self.slices.get(ref)) is not None
                    and item.id is not None
                    and isinstance(self.containers.get(item.container), Lane)
                ):
                    yield "home", ref, section
                case "lead_in" if owner is None and local in self.slices:
                    yield "home", local, section
                case "lead_in" if owner is None and isinstance(node, Lane):
                    yield "home", ref, section
                case _:
                    yield "problem", f"{where} names no planning id", section

    @cached_property
    def _homes(self) -> _Homes:
        sections: dict[str, Section] = {}
        reasons: dict[tuple[str, str], Section] = {}
        areas: set[str] = set()
        problems: list[str] = []

        for kind, key, section in self._gen_homes():
            if kind == "problem":
                problems.append(key)
            elif kind == "reason" and section.owner is not None:
                reasons[section.owner, key] = section
            elif key in sections:
                problems.append(f"{key} has more than one Markdown home")
            else:
                sections[key] = section
                areas.update([key] if kind == "area" else [])

        return _Homes(sections, reasons, frozenset(areas), tuple(problems))

    @property
    def sections(self) -> Mapping[str, Section]:
        """Each Markdown home keyed by planning phase, slice, area, lane, or exit id."""
        return self._homes.sections

    @property
    def reasons(self) -> Mapping[tuple[str, str], Section]:
        """Each edge reason keyed by (downstream container, upstream ref)."""
        return self._homes.reasons

    @property
    def areas(self) -> frozenset[str]:
        """The area keys declared in Markdown; each one's home is in ``sections``."""
        return self._homes.areas

    def get_exits(self, ref: str) -> tuple[Section, ...]:
        """
        Gets an ``R`` track planning phase's exit lead-ins, in ``EXIT_IDS`` order.

        An exit criterion has no status of its own: it is met when its planning phase
        lands.

        Args:
            ref: The planning phase id.

        Returns:
            The exit lead-ins present in Markdown, missing ones skipped.

        """
        found = (self.sections.get(f"{ref}.{slug}") for slug in EXIT_IDS)
        return tuple(gen_non_null(found))

    def _gen_id_problems(self) -> Iterator[str]:
        """Generates duplicate ids, unknown refs, decision hosts, and bad flips."""
        counts = Counter(owner.id for owner in self._owners)
        yield from (
            f"id {key} is declared {n} times" for key, n in counts.items() if n > 1
        )

        for owner in self._owners:
            local = Counter(item.ref for item in chain(owner.slices, owner.decisions))
            dupes = (key for key, n in local.items() if n > 1 and key != owner.id)
            yield from (f"id {key} is declared more than once" for key in dupes)

        for edge in self.edges:
            if edge.upstream not in self.refs:
                ref, kind = edge.upstream, edge.kind
                yield f"{edge.downstream} names unknown ref {ref} in {kind}"

        for item in chain.from_iterable(owner.slices for owner in self._owners):
            unknown = (host for host in item.lands_with if host not in self.refs)
            yield from (
                f"{item.ref} names unknown ref {h} in lands_with" for h in unknown
            )
            riding = (host for host in item.lands_with if host in self.decisions)
            yield from (
                f"{item.ref} names decision {h} in lands_with, which never lands"
                for h in riding
            )
            bad = (flip for flip in item.flips if _FLIP.fullmatch(flip) is None)
            yield from (f"{item.ref} names malformed test id {flip!r}" for flip in bad)

    def _gen_graph_problems(self) -> Iterator[str]:
        """Generates cycles and unfinished planning phases that unlock nothing."""
        for group in self._groups:
            if len(group) > 1 or self._graph.has_edge(group[0], group[0]):
                yield f"refs {', '.join(group)} form a cycle"

        for owner in self._owners:
            downstreams = (
                self.containers.get(unlock.ref.partition(".")[0])
                for unlock in self._unlocks.get(owner.id, ())
            )
            consumers = (
                node for node in gen_non_null(downstreams) if node is not owner
            )

            if (
                isinstance(owner, Node)
                and owner.kind == "phase"
                and self._progress[owner.id].status != "complete"
                and next(consumers, None) is None
            ):
                yield f"planning phase {owner.id} unlocks nothing"

    def _gen_release_problems(self) -> Iterator[str]:
        """
        Generates open ``R`` track slices no milestone waits for, and arealess plans.

        A slice holds back its container and the hosts it lands with. A plan with
        slices a milestone waits on needs an area to place its forward-track card.
        """
        graph = self._gate_graph
        milestones = {
            owner.id
            for owner in self._owners
            if isinstance(owner, Node) and owner.kind == "milestone"
        }

        for owner in self._owners:
            if isinstance(owner, Node) and owner.kind == "phase" and owner.track == "R":
                open_refs = (
                    item.ref
                    for item in owner.slices
                    if self._progress[item.ref].status not in _DONE
                )
                yield from (
                    f"{ref} gates no milestone"
                    for ref in open_refs
                    if nx.descendants(graph, ref).isdisjoint(milestones)
                )

        gated = {self.slices[ref].container for ref in self.gated_slices}
        yield from (
            f"plan {owner.id} has slices a milestone waits on but no area"
            for owner in self._owners
            if isinstance(owner, PlanFile) and owner.id in gated and owner.area is None
        )

    def _gen_progress_problems(self) -> Iterator[str]:
        """
        Generates landings out of step with their prerequisites and decisions.

        A complete planning phase, plan, or lane holding a deferred slice is one too:
        the slice moves to the work its revival condition belongs to first.
        """
        open_decisions = {
            ref for ref, item in self.decisions.items() if item.settled is None
        }

        for ref, item in self.slices.items():
            progress = self._progress[ref]
            blockers = [b for b in self._get_blockers(item) if b in open_decisions]
            landed = progress.landed
            befores = () if landed is None else self._graph.predecessors(ref)

            if progress.status in _STARTED:
                yield from (f"{ref} started while {b} is open" for b in blockers)

            for before in befores:
                prior = self._progress.get(before)

                if prior is None or prior.status != "complete":
                    yield f"{ref} landed before {before} completed"
                elif (
                    landed is not None
                    and prior.landed is not None
                    and prior.landed > landed
                ):
                    yield f"{ref} landed on {landed}, before {before} landed"

        for owner in self._owners:
            if isinstance(owner, Node) and owner.landed is not None:
                unmet = self._get_unmet(*owner.blocked_by)
                yield from (f"{owner.id} landed before {r} completed" for r in unmet)

            if self._progress[owner.id].status == "complete":
                deferred = (item.ref for item in owner.slices if item.deferred)
                yield from (
                    f"{owner.id} is complete but holds deferred {r}" for r in deferred
                )

    def _gen_date_problems(self, today: date) -> Iterator[str]:
        """Generates dates after ``today``."""
        slice_dates = (
            (item.ref, name, value)
            for item in self.slices.values()
            for name, value in item.dates
        )
        decision_dates = (
            (item.ref, "settled", item.settled) for item in self.decisions.values()
        )
        node_dates = (
            (owner.id, "landed", owner.landed)
            for owner in self._owners
            if isinstance(owner, Node) and owner.kind == "milestone"
        )

        for ref, name, value in chain(slice_dates, decision_dates, node_dates):
            if value is not None and value > today:
                yield f"{ref} has a future {name} date, {value}"

    def _gen_markdown_problems(self) -> Iterator[str]:
        """Generates stray or malformed Markdown and missing Markdown files."""
        yield from self._homes.problems

        for plan in self.plans:
            if f"{plan.id}.md" not in self.docs:
                yield f"{plan.id}.toml has no sibling Markdown file {plan.id}.md"

    def _gen_missing_homes(self) -> Iterator[str]:
        """Generates ids and areas with no Markdown home."""
        for owner in self._owners:
            named = (
                *([] if isinstance(owner, PlanFile) else [(owner.label, owner.id)]),
                *((s.label, s.ref) for s in owner.slices if s.id is not None),
                *((d.label, d.ref) for d in owner.decisions),
            )
            missing = ((label, ref) for label, ref in named if ref not in self.sections)
            yield from (f"{label} {ref} has no Markdown home" for label, ref in missing)
            area = owner.area if isinstance(owner, Node | PlanFile) else None

            if area is not None and area not in self.areas:
                yield f"{owner.label} {owner.id} names unknown area {area}"

    def _gen_exit_problems(self) -> Iterator[str]:
        """Generates ``R`` track planning phases whose exits do not close them."""
        for owner in self._owners:
            home = self.sections.get(owner.id)

            if isinstance(owner, Node) and owner.track == "R" and home is not None:
                items = chain(owner.slices, owner.decisions)
                refs = (item.ref for item in items if item.id is not None)
                found = gen_non_null(self.sections.get(ref) for ref in refs)
                others = gen_non_null(s.line for s in found if s.doc == home.doc)
                lines = list(gen_non_null(s.line for s in self.get_exits(owner.id)))

                if (
                    len(lines) < len(EXIT_IDS)
                    or lines != sorted(lines)
                    or max(others, default=0) > lines[0]
                ):
                    yield (
                        f"planning phase {owner.id} exit lead-ins must be its last "
                        "three, ordered add, migrate, delete"
                    )

    def gen_problems(self, today: date) -> Iterator[Problem]:
        """
        Generates every planning problem as a one-line message naming its id.

        Args:
            today: Dates after this are reported as future dates.

        Yields:
            Duplicate ids, unknown refs, malformed test ids, cycles, planning phases
            that unlock nothing, open ``R`` track slices no milestone waits for,
            plans a milestone waits on with no area,
            landings out of step with their prerequisites, work
            started under an open decision, complete containers holding a deferred
            slice, future dates, Markdown naming no planning
            id, lead-ins whose bold title lacks a final period, plan files with no
            Markdown file, ids or areas with no Markdown home, and ``R`` track
            planning phases whose last three lead-ins are not their exits ordered
            add, migrate, delete, each tagged with its kind.

        """
        found: tuple[tuple[ProblemKind, Iterable[str]], ...] = (
            ("ids", self._gen_id_problems()),
            ("graph", self._gen_graph_problems()),
            ("graph", self._gen_release_problems()),
            ("progress", self._gen_progress_problems()),
            ("date", self._gen_date_problems(today)),
            ("markdown", self._gen_markdown_problems()),
            ("missing_home", self._gen_missing_homes()),
            ("missing_home", self._gen_exit_problems()),
        )

        for kind, messages in found:
            yield from (Problem(message, kind) for message in messages)


def load_planning(directory: Path = GAMEPLANS_DIR) -> PlanningData:
    """
    Loads every planning TOML file in a directory and the Markdown homes it names.

    Keyword Args:
        directory: The plans directory.

    Returns:
        The joined planning data.

    Raises:
        PlanningError: If a TOML file does not parse or breaks the schema.

    """
    plans: list[PlanFile] = []

    for path in sorted(directory.glob("*.toml")):
        try:
            table = tomllib.loads(path.read_text())
        except tomllib.TOMLDecodeError as error:
            raise PlanningError(f"{path.name} does not parse: {error}") from error

        plans.append(PlanFile.from_toml(path.stem, table))

    names = sorted(set(chain.from_iterable(plan.docs for plan in plans)))
    docs = {
        name: (directory / name).read_text()
        for name in names
        if (directory / name).is_file()
    }
    return PlanningData(tuple(plans), docs)
