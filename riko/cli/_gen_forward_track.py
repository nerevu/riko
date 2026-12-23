# vim: sw=4:ts=4:expandtab
"""
Generates the forward-track view of the planning data as JSON or as one HTML page.

The forward track is one reviewer-facing view of the planning model: the planning
phases on the main track, the accepted milestones, the release history, and the open
planning phases as cards grouped into areas, each placed in a grid by its real
dependencies. It keeps only what its page contract can hold, so other tracks, edges to
work outside that track, chosen orders between cards, and the in-design state drop
out. Run as a module to print the view for the current commit, or with ``--html`` to
write it as a self-contained page instead; it exits 1 when the view breaks its schema
or one of the schema's cross-reference checks, and then writes no page.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from argparse import ArgumentParser
from collections import Counter, deque
from datetime import date
from functools import cached_property
from itertools import chain, count
from typing import TYPE_CHECKING, Literal, NamedTuple

import networkx as nx
from attrs import define
from fastjsonschema import JsonSchemaValueException
from fastjsonschema import compile as fjs_compile
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from riko.base._guards import require_listlike, require_mapping
from riko.base._iterutils import gen_instances, gen_non_null
from riko.base._paths import (
    GAMEPLANS_DIR,
    INTERNAL_DOCS_DIR,
    ROOT_DIR,
    SEQUENCE_PATH,
    TRACKER_PATH,
)
from riko.base._require_guards import require_instance

from ._gen_planning import Snapshot, build_plan_url, load_snapshot, read_git
from ._planning import Node, PlanFile, Section, get_natural_key, load_planning

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
    from collections.abc import Set as AbstractSet

    from ._planning import EdgeKind, PlanningData

type _WorkStatus = Literal["planned", "next_up", "in_progress", "complete", "deferred"]
type _Record = Mapping[str, object]
type _Entry = tuple[str, str, str, str | None]
type _Event = tuple[date, str, str, str, str | None]

_UNSAFE = re.compile(r"[^a-z0-9_-]+")
_PLAIN_RELEASE = re.compile(r"Version \S+ Release")
_TAG_FORMAT = "%(refname:short)|%(creatordate:short)|%(contents:subject)"
_STATUS_ORDER = ("in_progress", "next_up", "pending", "landed")
_WORK_ORDER = ("in_progress", "next_up", "planned", "deferred", "complete")
_SHELF_ORDER = ("in_progress", "ready", "waiting", "deferred", "complete")
_WORK_STATUSES: dict[str, _WorkStatus] = {
    "complete": "complete",
    "in_progress": "in_progress",
    "in_design": "in_progress",
    "deferred": "deferred",
}
_PREREQUISITE_STATUSES: dict[str, str] = {
    "complete": "landed",
    "settled": "landed",
    "in_progress": "in_progress",
    "in_design": "in_progress",
}

SCHEMA_PATH = INTERNAL_DOCS_DIR / "forward-track.schema.json"
PAGE_PATH = INTERNAL_DOCS_DIR / "forward-track.toml"
VIEW_DIR = INTERNAL_DOCS_DIR / "forward-track"
HTML_PATH = ROOT_DIR / "output" / "forward-track.html"


class Release(NamedTuple):
    """
    A tagged release shown in the history.

    Attributes:
        tag: The tag name.
        day: The tag's creation date.
        title: The tag's message subject, or the tag name when it has none.

    """

    tag: str
    day: date
    title: str


class _Placement(NamedTuple):
    row: int
    column: int
    span: tuple[int, int]
    bent: bool


class _Cell(NamedTuple):
    row: int
    column: int


@define(frozen=True, slots=True)
class _AreaLayout:
    """
    The page's areas: each one's column stack, row level, width, and span of columns.

    The page stacks each column's areas without gaps, so an area stacked below every
    area in the other columns takes the full width, since nothing shares its row. The
    areas in one row share its width evenly, left to right, and the leftmost take any
    columns left over.
    """

    boxes: Mapping[str, _Placement]

    @cached_property
    def stacks(self) -> dict[int, list[str]]:
        """Each column's areas, top to bottom."""
        stacks: dict[int, list[str]] = {}

        for key in sorted(self.boxes, key=lambda key: self.boxes[key].row):
            stacks.setdefault(self.boxes[key].column, []).append(key)

        return stacks

    @cached_property
    def levels(self) -> dict[str, int]:
        """Each area's place in its column's stack, counted from 0."""
        stacks = self.stacks.values()
        return {key: level for stack in stacks for level, key in enumerate(stack)}

    @cached_property
    def wide(self) -> frozenset[str]:
        """The areas stacked below every area in the other columns."""
        return frozenset(
            key
            for key, level in self.levels.items()
            if all(
                len(stack) <= level
                for column, stack in self.stacks.items()
                if column != self.boxes[key].column
            )
        )

    @cached_property
    def spans(self) -> dict[str, tuple[int, int]]:
        """Each area's first and last column of areas, counted from 0."""
        boxes, levels, wide = self.boxes, self.levels, self.wide
        order = sorted({boxes[key].column for key in levels if key not in wide})
        position = {column: index for index, column in enumerate(order)}
        total = len(order) or 1
        rows: dict[int, list[str]] = {}
        spans: dict[str, tuple[int, int]] = dict.fromkeys(wide, (0, total - 1))

        for key in levels:
            if key not in wide:
                rows.setdefault(levels[key], []).append(key)

        for keys in rows.values():
            keys.sort(key=lambda key: position[boxes[key].column])
            base, extra = divmod(total, len(keys))
            start = 0

            for index, key in enumerate(keys):
                width = base + (index < extra)
                spans[key] = (start, start + width - 1)
                start += width

        return spans


def _get_title(data: PlanningData, ref: str) -> str:
    """Gets a ref's Markdown title, or the ref itself while it has none."""
    section = data.sections.get(ref)
    title = None if section is None else section.title
    return ref if title is None else title


def _get_detail(data: PlanningData, ref: str) -> str:
    """Gets a ref's goal sentence or lead-in prose, or its title while it has none."""
    section = data.sections.get(ref)
    detail = None if section is None else section.detail
    return _get_title(data, ref) if detail is None or detail == "" else detail


def _normalize_id(text: str) -> str:
    """Normalizes text to a lowercase id of letters, digits, ``_``, and ``-``."""
    return _UNSAFE.sub("-", text.lower()).strip("-_")


def _build_edges(pairs: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
    """Builds the view's edge records from ``(upstream, downstream)`` ref pairs."""
    return [
        {"upstream": _normalize_id(u), "downstream": _normalize_id(v)} for u, v in pairs
    ]


def _get_plan_url(data: PlanningData, snapshot: Snapshot, node: Node) -> str:
    """Gets a node's Markdown home link, or its home file's link while it has none."""
    section = data.sections.get(node.id)
    fallback = Section("heading", node.id, node.home, "")
    return build_plan_url(snapshot, fallback if section is None else section)


def _get_link(snapshot: Snapshot, label: str, path: str) -> dict[str, object]:
    """Gets a labelled link to a repository file at the snapshot's commit."""
    url = f"{snapshot.repository}/blob/{snapshot.commit}/{path}"
    return {"label": label, "url": url}


def _get_when(day: date) -> str:
    """Gets a history event's display date, such as ``3 Nov 2026``."""
    return f"{day.day} {day:%b %Y}"


def _gen_release_events(repository: str, *history: Release) -> Iterator[_Event]:
    """
    Generates the history events for the tagged releases: each date, label, and link.

    The latest release and every release whose tag message says more than its version
    get a row each, linked to its release page; the other releases share one summary
    row dated at the last of them and linked to the release list.

    Examples:
        >>> from datetime import date
        >>>
        >>> tags = ("v1.0", "v1.1", "v2.0")
        >>> days = (date(2024, 1, 2), date(2025, 3, 4), date(2026, 5, 6))
        >>> pairs = zip(tags, days, strict=True)
        >>> history = [Release(t, d, f"Version {t} Release") for t, d in pairs]
        >>> for event in _gen_release_events("https://host/repo", *history):
        ...     print(*event[1:])
        2024–2025 v1.0–v1.1 2 earlier releases https://host/repo/releases
        6 May 2026 v2.0 Version v2.0 Release https://host/repo/releases/tag/v2.0

    """
    earlier = history[:-1]
    plain = [
        r for r in earlier if r.title == r.tag or _PLAIN_RELEASE.fullmatch(r.title)
    ]
    first, last = (plain[0], plain[-1]) if plain else (None, None)

    if first is not None and last is not None:
        years = sorted({first.day.year, last.day.year})
        count = f"{len(plain)} earlier release{'' if len(plain) == 1 else 's'}"
        span = first.tag if first is last else f"{first.tag}–{last.tag}"
        yield last.day, "–".join(map(str, years)), span, count, f"{repository}/releases"

    for release in (*(r for r in earlier if r not in plain), *history[-1:]):
        url = f"{repository}/releases/tag/{release.tag}"
        yield release.day, _get_when(release.day), release.tag, release.title, url


def _gen_work_entries(data: PlanningData, node: Node) -> Iterator[_Entry]:
    """
    Generates a planning phase's work entries: each ref, key, label, and tag.

    A phase lists its named slices, each followed by the plan-file slices that land
    with it; the plan-file slices that land with the phase itself follow its implicit
    slice. Each entry is labelled ``<ref> · <title>``: a rider takes the ref of the
    slice it rides beside its own tag.
    """
    riders = [
        item
        for item in data.slices.values()
        if isinstance(data.containers.get(item.container), PlanFile)
    ]
    seen: set[str] = set()

    for item in node.slices:
        if item.id is not None:
            yield item.ref, item.id, f"{item.ref} · {_get_title(data, item.ref)}", None

        for rider in riders:
            if item.ref in rider.lands_with and rider.ref not in seen:
                seen.add(rider.ref)
                tag = rider.ref if rider.id is None else rider.id
                label = f"{item.ref} · {_get_title(data, rider.ref)}"
                yield rider.ref, rider.ref, label, tag


def _get_home(snapshot: Snapshot, section: Section) -> dict[str, str]:
    """Gets a Markdown home's paragraph link and the location trail that names it."""
    place = section.heading if section.owner is None else section.owner
    parts = (section.doc, place, section.id)
    return {
        "planUrl": build_plan_url(snapshot, section),
        "location": " › ".join(gen_non_null(parts)),
    }


def _build_work_items(
    data: PlanningData, snapshot: Snapshot, focus: str, *entries: _Entry
) -> list[dict[str, object]]:
    """
    Builds a planning phase's work items from its work entries, ready ones first.

    Each item takes its status from the planning data, the focus slice and the next
    slices count as next up, as does a slice that lands with one of them, and an item
    with a Markdown home also links to its paragraph and names where it sits. Items in
    progress or next up come first, then planned and deferred ones, then complete ones;
    within each group, items a release needs come before the rest, each in entry order.
    """
    upcoming = frozenset((*data.next_slices, focus))
    items: list[tuple[bool, dict[str, object]]] = []

    for ref, key, label, tag in entries:
        found = _WORK_STATUSES.get(data.get_status(ref), "planned")
        section = data.sections.get(ref)
        home = {} if section is None else _get_home(snapshot, section)
        found_slice = data.slices.get(ref)
        hosts = () if found_slice is None else found_slice.lands_with
        is_next = ref in upcoming or not upcoming.isdisjoint(hosts)
        item: dict[str, object] = {
            "id": _normalize_id(key),
            **({} if tag is None else {"tag": tag}),
            "title": label,
            "status": "next_up" if is_next else found,
            "body": _get_detail(data, ref),
            **home,
        }
        items.append((data.get_gate(ref) is None, item))

    ranked = sorted(
        items, key=lambda pair: (_WORK_ORDER.index(pair[1]["status"]), pair[0])
    )
    return [item for _, item in ranked]


def _require_text(record: _Record, key: str) -> str:
    """Requires a view record's text under ``key``."""
    return require_instance(str, record.get(key), key, error=ValueError)


def _build_dependency(
    data: PlanningData, node: Node, shown: AbstractSet[str]
) -> dict[str, object]:
    """
    Builds what a planning phase unlocks, keeping only refs the view shows.

    A ref reached through a real dependency and a chosen order counts as a real
    dependency.
    """
    unlocks = [
        (container, unlock)
        for unlock in data.get_unlocks(node.id)
        if (container := unlock.ref.partition(".")[0]) != node.id and container in shown
    ]
    kinds: dict[str, EdgeKind] = {
        **{container: unlock.kind for container, unlock in unlocks},
        **{c: u.kind for c, u in unlocks if u.kind == "blocked_by"},
    }
    reasons = list(
        dict.fromkeys(
            title
            for _, u in unlocks
            if u.reason is not None and (title := u.reason.title) is not None
        )
    )

    ordered = sorted(kinds, key=data.order.index)
    real = [
        ref
        for ref in ordered
        if kinds[ref] == "blocked_by"
        and not (
            isinstance(target := data.containers.get(ref), Node) and target.proposed
        )
    ]
    chosen = [ref for ref in ordered if kinds[ref] == "scheduled_after"]

    if real:
        kind, badge = "unlocks", f"Unlocks {real[0]}"
    elif chosen:
        kind, badge = "scheduled_before", f"Before {chosen[0]}"
    else:
        kind = "proposed"
        badge = f"Unlocks {ordered[0]}" if ordered else "Unlocks nothing"

    titles = (_get_title(data, ref) for ref in ordered)
    return {
        "kind": kind,
        "badge": badge,
        "detail": "; ".join(reasons) if reasons else ", ".join(titles),
    }


def _get_container(data: PlanningData, ref: str) -> str:
    """Gets the container a slice or decision ref belongs to, or any other ref."""
    item = data.slices.get(ref)
    found = data.decisions.get(ref) if item is None else item
    return ref if found is None else found.container


def _get_plan_title(data: PlanningData, plan_id: str) -> str:
    """Gets a plan's title from its Markdown heading, or its id while it has none."""
    heading = data.docs.get(f"{plan_id}.md", "").partition("\n")[0]
    return heading.removeprefix("# ").removesuffix(" gameplan") or plan_id


def _get_plan_doc_url(snapshot: Snapshot, plan_id: str) -> str:
    """Gets the link to a plan's Markdown file at the snapshot commit."""
    path = (GAMEPLANS_DIR / f"{plan_id}.md").relative_to(ROOT_DIR).as_posix()
    return f"{snapshot.repository}/blob/{snapshot.commit}/{path}"


def _build_condensation(
    graph: nx.DiGraph[str],
) -> tuple[nx.DiGraph[int], dict[str, int]]:
    """Builds a graph's acyclic condensation, with each node's component index."""
    groups = [set(group) for group in nx.strongly_connected_components(graph)]
    members = {ref: index for index, group in enumerate(groups) for ref in group}
    return nx.condensation(graph, scc=groups), members


def _place(graph: nx.DiGraph[str], order: Sequence[str]) -> dict[str, _Placement]:
    """
    Places each node of a dependency graph in a grid cell, row by row in ``order``.

    A node's row is the longest path to it from a root, shared around a cycle. Its
    column is the smallest of its placed parents' columns, else the first, moved right
    while that cell is taken. Its span runs over its own and its descendants' columns,
    so a parent centres over its children, unless that span overlaps another span in
    its row (children shared between parents); then it keeps to its own column. It is
    bent when an arrow into it may bend: it has another parent, or a parent has another
    child.

    Examples:
        >>> import networkx as nx
        >>>
        >>> graph = nx.DiGraph([("a", "b"), ("a", "c")])
        >>> for ref, placement in _place(graph, "abc").items():
        ...     print(ref, *placement)
        a 0 0 (0, 1) False
        b 1 0 (0, 0) True
        c 1 1 (1, 1) True
        >>> shared = nx.DiGraph([("a", "c"), ("b", "c"), ("b", "d")])
        >>> for ref, placement in _place(shared, "abcd").items():
        ...     print(ref, *placement)
        a 0 0 (0, 0) False
        b 0 1 (1, 1) False
        c 1 0 (0, 0) True
        d 1 1 (1, 1) True
        >>> _place(nx.DiGraph([("a", "c"), ("b", "c")]), "abc")["c"].bent
        True

    """
    condensed, members = _build_condensation(graph)
    generations = enumerate(nx.topological_generations(condensed))
    depths = {index: depth for depth, found in generations for index in found}
    rows = {ref: depths[members[ref]] for ref in order}
    columns: dict[str, int] = {}
    taken: set[tuple[int, int]] = set()

    for ref in sorted(order, key=rows.__getitem__):
        parents = (columns[p] for p in graph.predecessors(ref) if p in columns)
        column = min(parents, default=0)

        while (rows[ref], column) in taken:
            column += 1

        columns[ref] = column
        taken.add((rows[ref], column))

    spans = {
        ref: [columns[other] for other in (ref, *nx.descendants(graph, ref))]
        for ref in order
    }
    bounds = {ref: (min(spans[ref]), max(spans[ref])) for ref in order}
    clashes = {
        ref
        for ref in order
        for other in order
        if other != ref
        and rows[other] == rows[ref]
        and bounds[other][0] <= bounds[ref][1]
        and bounds[ref][0] <= bounds[other][1]
    }
    return {
        ref: _Placement(
            row=rows[ref],
            column=columns[ref],
            span=(columns[ref], columns[ref]) if ref in clashes else bounds[ref],
            bent=graph.in_degree(ref) > 1
            or any(graph.out_degree(p) > 1 for p in graph.predecessors(ref)),
        )
        for ref in order
    }


def _build_areas(
    data: PlanningData,
    snapshot: Snapshot,
    focus: str,
    *nodes: Node | PlanFile,
    **statuses: str,
) -> tuple[nx.DiGraph[str], dict[str, dict[str, object]]]:
    """
    Builds the graph of areas, then each area's place and cards.

    A card is an open planning phase, or a plan with slices a milestone waits on,
    drawn from those slices alone. A plan card lists every slice no planning phase
    carries as its work, each tagged with the milestone waiting on it, if any, then the
    slices that ride a phase, each naming what it lands with. A card
    notes the open cards in other areas it really depends on, and an area lists the
    real dependencies between its own cards; a landed upstream, a done upstream slice, a
    settled decision, a chosen order, and an edge within one card are left out.
    The area graph keeps each real dependency between areas that a longer chain of
    areas does not already imply, and none inside a cycle of areas. The page stacks each
    column's areas without gaps, so an area stacked below every area in the other
    columns takes the full width, since nothing shares its row. An
    area's cards run next up first, then pending, each in work order. The areas in one
    row share its width evenly, so an area spans one or more columns of areas, and
    every card is as wide as one column. An area one column wide stacks its cards, an
    upstream card above the cards that depend on it. In a wider area, each connected
    group of cards is placed on its own and the groups are packed left to right into
    bands as many columns wide as the area spans; a group that would pass that starts a
    new band below the tallest group of the one before.
    """
    owners = {n.id: n.id if n.area is None else n.area for n in nodes}
    areas = list(dict.fromkeys(owners.values()))
    links: nx.DiGraph[str] = nx.DiGraph()
    in_plans = {
        ref
        for ref, item in data.slices.items()
        if isinstance(data.containers.get(item.container), PlanFile)
    }
    hidden = in_plans - data.gated_slices.keys()
    links.add_nodes_from(owners)
    links.add_edges_from(
        (upstream, downstream)
        for edge in data.blocking_edges
        if not hidden & {edge.upstream, edge.downstream}
        and (upstream := _get_container(data, edge.upstream)) in owners
        and (downstream := _get_container(data, edge.downstream)) in owners
        and upstream != downstream
        and data.get_status(edge.upstream) not in {"complete", "settled"}
    )
    crossing: nx.DiGraph[str] = nx.DiGraph()
    crossing.add_nodes_from(areas)
    crossing.add_edges_from(
        (owners[u], owners[v]) for u, v in links.edges if owners[u] != owners[v]
    )
    condensed, members = _build_condensation(crossing)
    reduced = nx.transitive_reduction(condensed)
    drawn: nx.DiGraph[str] = nx.DiGraph()
    drawn.add_nodes_from(areas)
    drawn.add_edges_from(
        (u, v) for u, v in crossing.edges if reduced.has_edge(members[u], members[v])
    )
    layout = _AreaLayout(_place(drawn, areas))
    ranked = sorted(owners, key=lambda ref: _STATUS_ORDER.index(statuses[ref]))
    groups = {area: [ref for ref in ranked if owners[ref] == area] for area in areas}
    cells: dict[str, _Placement] = {}

    for area, refs in groups.items():
        graph = links.subgraph(refs)
        columns = layout.spans[area][1] - layout.spans[area][0] + 1

        if columns == 1:
            condensed = nx.condensation(graph)
            cycles: dict[int, list[str]] = {}

            for ref in refs:
                cycles.setdefault(condensed.graph["mapping"][ref], []).append(ref)

            first = {key: refs.index(group[0]) for key, group in cycles.items()}
            stacked = nx.lexicographical_topological_sort(condensed, first.__getitem__)
            column = [ref for key in stacked for ref in cycles[key]]
            cells.update(
                (ref, _Placement(row, 0, (0, 0), False))
                for row, ref in enumerate(column)
            )
            continue

        undirected = graph.to_undirected(as_view=True)
        components = dict.fromkeys(
            frozenset(nx.node_connected_component(undirected, ref)) for ref in refs
        )
        left = top = height = 0

        for component in components:
            order = [ref for ref in refs if ref in component]
            placed = _place(graph.subgraph(component), order)
            width = max(p.span[1] for p in placed.values()) + 1

            if left and left + width > columns:
                left, top, height = 0, top + height, 0

            cells.update(
                (
                    ref,
                    p._replace(
                        row=p.row + top,
                        column=p.column + left,
                        span=(p.span[0] + left, p.span[1] + left),
                    ),
                )
                for ref, p in placed.items()
            )
            left += width
            height = max(height, *(p.row + 1 for p in placed.values()))

    plans = {n.id for n in nodes if isinstance(n, PlanFile)}
    open_legs = {
        n.id: {
            data.get_gate(item.ref)
            for item in n.slices
            if not item.deferred and data.get_status(item.ref) != "complete"
        }
        or {data.get_gate(n.id)}
        for n in nodes
        if n.id not in plans
    }
    open_legs.update(
        (
            plan,
            {
                leg
                for ref, leg in data.gated_slices.items()
                if data.slices[ref].container == plan
            },
        )
        for plan in plans
    )
    titles = {ref: _get_title(data, ref) for ref in owners} | {
        ref: _get_plan_title(data, ref) for ref in plans
    }
    plan_work = {
        n.id: [
            (
                item.ref,
                item.ref,
                f"{item.ref} · {_get_title(data, item.ref)}",
                data.get_release_tag(item.ref),
            )
            for item in n.slices
        ]
        for n in gen_instances(nodes, PlanFile)
    }
    plan_links: dict[str, dict[str, object]] = {}

    for ref in plans:
        hosts = {entry[0]: data.slices[entry[0]].lands_with for entry in plan_work[ref]}
        own = [entry for entry in plan_work[ref] if not hosts[entry[0]]]
        riding = [entry for entry in plan_work[ref] if hosts[entry[0]]]
        landing = {_normalize_id(key): list(v) for key, v in hosts.items() if v}
        riders = _build_work_items(data, snapshot, focus, *riding)
        plan_links[ref] = {
            "kind": "plan",
            "planUrl": _get_plan_doc_url(snapshot, ref),
            "work": [
                *_build_work_items(data, snapshot, focus, *own),
                *({**i, "landsWith": landing[_require_text(i, "id")]} for i in riders),
            ],
        }
    cards = {
        ref: {
            "id": _normalize_id(ref),
            "ref": ref,
            "kind": "phase",
            **plan_links.get(ref, {}),
            "title": titles[ref],
            "status": statuses[ref],
            "milestones": sorted(gen_non_null(open_legs[ref]), key=data.order.index),
            "needs": sorted(
                (u for u in links.predecessors(ref) if owners[u] != owners[ref]),
                key=data.order.index,
            ),
            "row": cells[ref].row,
            "column": cells[ref].column,
            "span": list(cells[ref].span),
            "bent": cells[ref].bent,
        }
        for ref in owners
    }

    return drawn, {
        area: {
            "id": _normalize_id(area),
            "title": _get_title(data, area),
            "cards": [cards[ref] for ref in refs],
            "edges": _build_edges(links.subgraph(refs).edges),
            "row": layout.boxes[area].row,
            "column": layout.boxes[area].column,
            "wide": area in layout.wide,
            "span": list(layout.spans[area]),
        }
        for area, refs in groups.items()
    }


def _place_shelf(graph: nx.DiGraph[str], order: Sequence[str]) -> dict[str, _Cell]:
    """
    Places a plan's slices: each row by depth, each column under the slice's parents.

    A depth-first walk from the roots, in ``order``, gives each leaf the next column. A
    child several parents lead to waits for the last of them and goes first among its
    siblings; the others sit with the child that has the most descendants in the
    middle. A parent takes the middle column of the children only it leads to, else of
    all its children.

    Examples:
        >>> import networkx as nx
        >>>
        >>> graph = nx.DiGraph([("a", "b"), ("a", "c"), ("c", "d"), ("a", "e")])
        >>> for ref, cell in _place_shelf(graph, "abcde").items():
        ...     print(ref, *cell)
        a 0 1
        b 1 0
        c 1 1
        d 2 1
        e 1 2

    """
    rows = {ref: placement.row for ref, placement in _place(graph, order).items()}
    sizes = {ref: len(nx.descendants(graph, ref)) for ref in order}
    positions = {ref: index for index, ref in enumerate(order)}
    columns: dict[str, int] = {}
    entered: set[str] = set()
    slots = count()

    def visit(ref: str) -> None:
        entered.add(ref)
        ready = sorted(
            (
                child
                for child in graph.successors(ref)
                if child not in columns
                and entered.issuperset(graph.predecessors(child))
            ),
            key=positions.__getitem__,
        )
        ranked = sorted(
            (child for child in ready if graph.in_degree(child) == 1),
            key=lambda child: -sizes[child],
        )
        arranged: deque[str] = deque()

        for index, child in enumerate(ranked):
            (arranged.appendleft if index % 2 else arranged.append)(child)

        for child in [*(c for c in ready if graph.in_degree(c) > 1), *arranged]:
            visit(child)

        children = list(graph.successors(ref))
        owned = [columns[c] for c in children if graph.in_degree(c) == 1]
        under = sorted(owned or [columns[c] for c in children if c in columns])
        columns[ref] = under[(len(under) - 1) // 2] if under else next(slots)

    for root in (ref for ref in order if graph.in_degree(ref) == 0):
        visit(root)

    return {ref: _Cell(rows[ref], columns[ref]) for ref in order}


def _build_shelf(
    data: PlanningData, snapshot: Snapshot, refs: Sequence[str], **head: str
) -> dict[str, object]:
    """
    Builds one shelf row: a plan's or lane's slices laid out by their own edges.

    Each slice notes its status, what it still needs, and its cell in a grid laid out
    from the row's own ``blocked_by`` edges. What it needs is the open decisions and
    unfinished work it waits on (a slice of its own row by label), then each external
    condition it waits for (``owner/repo#N`` or ``owner/repo``); a slice that needs
    anything is waiting. Slices go in work order, as a phase's work does: in progress,
    ready, waiting, deferred, then complete, keeping their declared order within each.
    """
    labels = {ref: ref.partition(".")[2] or ref for ref in refs}
    needs = {
        ref: [
            *(labels.get(need, need) for need in data.get_waiting(ref)),
            *map(str, data.slices[ref].waits_for),
        ]
        for ref in refs
    }
    statuses: dict[str, str] = {
        ref: _WORK_STATUSES.get(
            data.get_status(ref), "waiting" if needs[ref] else "ready"
        )
        for ref in refs
    }
    ordered = sorted(refs, key=lambda ref: _SHELF_ORDER.index(statuses[ref]))
    graph: nx.DiGraph[str] = nx.DiGraph()
    graph.add_nodes_from(ordered)
    graph.add_edges_from(
        (edge.upstream, edge.downstream)
        for edge in data.blocking_edges
        if edge.upstream in graph and edge.downstream in graph
    )
    cells = _place_shelf(graph, ordered)
    sections = {ref: data.sections.get(ref) for ref in ordered}
    return {
        **head,
        "slices": [
            {
                "id": _normalize_id(ref),
                "label": labels[ref],
                "title": _get_title(data, ref),
                "status": statuses[ref],
                "needs": needs[ref],
                **(
                    {}
                    if (section := sections[ref]) is None
                    else {"planUrl": build_plan_url(snapshot, section)}
                ),
                "row": cells[ref].row,
                "column": cells[ref].column,
            }
            for ref in ordered
        ],
        "edges": _build_edges(graph.edges),
    }


def _get_records(record: _Record, key: str) -> list[_Record]:
    """Gets a view record's list of records under ``key``."""
    values = require_listlike(record.get(key, ()), key, error=ValueError)
    return [require_mapping(value, key, error=ValueError) for value in values]


def _rank_shelf(row: _Record) -> tuple[bool, int, int, str]:
    """
    Ranks a shelf row: the most ready slices first, then the fewest remaining.

    A remaining slice is neither complete nor deferred. A row with none goes last, and
    the id breaks ties.

    Examples:
        >>> one = {"id": "a", "slices": [{"status": "ready"}, {"status": "complete"}]}
        >>> two = {"id": "b", "slices": [{"status": "ready"}, {"status": "pending"}]}
        >>> idle = {"id": "c", "slices": [{"status": "pending"}]}
        >>> done = {"id": "d", "slices": [{"status": "complete"}]}
        >>> [row["id"] for row in sorted([done, idle, two, one], key=_rank_shelf)]
        ['a', 'b', 'c', 'd']

    """
    slices = _get_records(row, "slices")
    statuses = Counter(_require_text(item, "status") for item in slices)
    left = len(slices) - statuses["complete"] - statuses["deferred"]
    return left == 0, -statuses["ready"], left, _require_text(row, "id")


def _gen_shelf_plans(
    data: PlanningData, snapshot: Snapshot
) -> Iterator[dict[str, object]]:
    """
    Generates the plans shelf: each plan file with no card and slices no phase carries.

    A slice that lands with a planning phase already shows in that phase's work, and a
    plan with a slice a milestone waits on shows all its other slices on its card, so
    such a plan and a plan whose slices all ride phases are left off.
    """
    plans = gen_instances(data.containers.values(), PlanFile)
    shelved = [
        (plan, refs)
        for plan in plans
        if (refs := [item.ref for item in plan.slices if not item.lands_with])
        and not any(item.ref in data.gated_slices for item in plan.slices)
    ]

    for plan, refs in shelved:
        yield _build_shelf(
            data,
            snapshot,
            refs,
            id=_normalize_id(plan.id),
            title=_get_plan_title(data, plan.id),
            planUrl=_get_plan_doc_url(snapshot, plan.id),
        )


def _gen_shelf_lanes(
    data: PlanningData, snapshot: Snapshot
) -> Iterator[dict[str, object]]:
    """
    Generates the lanes shelf: each open housekeeping lane with self-landing slices.

    A lane's riders already show in the work of the phase they land with, so a lane
    whose slices all ride phases is left off, as is a complete or deferred lane.
    """
    shelved = [
        (plan, lane, refs)
        for plan in data.plans
        for lane in plan.lanes
        if data.get_status(lane.id) not in {"complete", "deferred"}
        and (refs := [item.ref for item in lane.slices if not item.lands_with])
    ]

    for plan, lane, refs in shelved:
        section = data.sections.get(lane.id)
        fallback = Section("heading", lane.id, f"{plan.id}.md", "")
        yield _build_shelf(
            data,
            snapshot,
            refs,
            id=_normalize_id(lane.id),
            title=_get_title(data, lane.id),
            planUrl=build_plan_url(snapshot, fallback if section is None else section),
        )


def _build_gate_lanes(
    data: PlanningData, *milestones: Node
) -> dict[str, dict[str, object]]:
    """
    Builds each release gate's lane and the gate it follows, in display order.

    A gate follows the latest gate it waits on. The longest chain of gates is lane 0,
    the chain ending later in work order winning a tie. Every other gate continues the
    branch that ends in the gate it follows, or starts a branch, and branches that fork
    from the same gate share a lane. A lane lists its branches one after another, so a
    gate that continues a branch comes right after the gate it follows. The gates come
    in work order, so a gate always comes after the one it follows.
    """
    ids = {n.id for n in milestones}
    after = {
        n.id: max(
            (ref for ref in n.blocked_by if ref in ids),
            key=data.order.index,
            default=None,
        )
        for n in milestones
    }
    chains: dict[str, tuple[str, ...]] = {}

    for n in milestones:
        parent = after[n.id]
        chains[n.id] = (n.id,) if parent is None else (*chains[parent], n.id)

    longest = max(
        chains.values(), key=lambda c: (len(c), data.order.index(c[-1])), default=()
    )
    branches: list[tuple[int, list[str]]] = []
    ends: dict[str, list[str]] = {}
    forks: dict[str | None, int] = {}

    for n in (n for n in milestones if n.id not in longest):
        parent = after[n.id]
        branch = None if parent is None else ends.pop(parent, None)

        if branch is None:
            branch = []
            branches.append((forks.setdefault(parent, len(forks) + 1), branch))

        branch.append(n.id)
        ends[n.id] = branch

    lanes = dict.fromkeys(longest, 0) | {
        ref: lane
        for lane, branch in sorted(branches, key=lambda pair: pair[0])
        for ref in branch
    }
    return {
        ref: {"lane": lane, **({} if (a := after[ref]) is None else {"after": a})}
        for ref, lane in lanes.items()
    }


def _build_gate_row(
    data: PlanningData, ref: str, focus: str, detail: str, **statuses: str
) -> dict[str, object]:
    """Builds one release-gate row: a ref's title, status, detail, and open card."""
    upcoming = frozenset((*data.next_slices, focus))
    found = _PREREQUISITE_STATUSES.get(data.get_status(ref), "pending")
    guessed = "next_up" if ref in upcoming and found == "pending" else found
    shown = statuses.get(ref)
    phase = _get_container(data, ref)
    is_open = statuses.get(phase, "landed") != "landed"
    card = {"card": _normalize_id(phase)} if is_open else {}
    return {
        "ref": ref,
        "title": _get_title(data, ref),
        "status": guessed if shown is None else shown,
        "detail": detail,
        **card,
    }


def _gen_prerequisites(
    data: PlanningData, node: Node, focus: str, **statuses: str
) -> Iterator[dict[str, object]]:
    """
    Generates a milestone's prerequisites in work order, each with its Markdown reason.

    The prerequisites are everything the release needs that no earlier release brings:
    its direct prerequisites plus each ref it gates through them. A container drops out
    when its slices are listed. A prerequisite that is a planning phase the view shows
    takes that phase's status; any other counts as next up while it is in progress, in
    design, the focus slice, or one of the next slices. A prerequisite in an open
    planning phase names that phase's card. The reason is the milestone's prose for a
    direct prerequisite, or else the ref's goal sentence.
    """
    direct = set(node.blocked_by)
    gated = [r for r in data.order if r in direct or data.get_gate(r) == node.id]
    containers = {c for r in gated if (c := _get_container(data, r)) != r}

    for ref in (r for r in gated if r not in containers):
        reason = data.reasons.get((node.id, ref))
        parts = () if reason is None else (reason.detail, reason.title)
        found = (part for part in parts if part is not None and part != "")
        yield _build_gate_row(
            data, ref, focus, next(found, _get_detail(data, ref)), **statuses
        )


def _gen_followers(
    data: PlanningData, node: Node, focus: str, **statuses: str
) -> Iterator[dict[str, object]]:
    """
    Generates the open work a milestone's release enables, in work order.

    Each row is a slice that follows the release and no later one, described by its
    goal sentence, and takes its status and card the way a prerequisite does.
    """
    for ref, leg in data.following_slices.items():
        if leg == node.id:
            yield _build_gate_row(data, ref, focus, _get_detail(data, ref), **statuses)


def build_forward_track(
    data: PlanningData,
    snapshot: Snapshot,
    page: Mapping[str, object],
    history: Sequence[Release],
    *,
    track: str = "R",
    sources: Sequence[str] | None = None,
) -> dict[str, object]:
    """
    Builds the forward-track view of the planning data.

    The focus is the first ready slice that belongs to a main-track planning phase,
    with that planning phase's first open decision when it has one. Each open planning
    phase is a card in its area's grid, and the history runs newest first.

    Args:
        data: The planning data.
        snapshot: The commit the links point at, with its unreleased version.
        page: The page copy.
        history: The tagged releases, oldest first.

    Keyword Args:
        track: The leading letters of the main track's planning phase ids.
        sources: The repository-relative paths of the Markdown files the footer
            credits; by default, the phase tracker and the implementation sequence.

    Returns:
        The ``snapshot``, ``page``, ``focus``, ``phases``, ``milestones``,
        ``history``, ``areas``, ``areaEdges``, and ``plans`` of the view; each phase
        lists its ``work`` and the ``exits`` that close it, met once it lands.

    Raises:
        ValueError: If no ready slice belongs to a main-track planning phase.

    Examples:
        >>> from datetime import date
        >>> from riko.cli._gen_planning import Snapshot
        >>> from riko.cli._planning import PlanningData
        >>>
        >>> milestones = {"M90": {"blocked_by": ["R90"]}}
        >>> plan = {"phases": {"R90": {"area": "core"}}, "milestones": milestones}
        >>> data = PlanningData.from_documents({"plan": plan}, {})
        >>> snapshot = Snapshot("main", "abc1234", date(2026, 1, 1), "https://host/repo")
        >>> track = build_forward_track(data, snapshot, {}, [])
        >>> track["focus"]["phase"], track["areas"][0]["cards"][0]["milestones"]
        ('R90', ['M90'])

    """
    nodes = [n for ref in data.order if isinstance(n := data.containers.get(ref), Node)]
    phases = [n for n in nodes if n.kind == "phase" and n.track == track]
    milestones = [n for n in nodes if n.kind == "milestone"]
    accepted = [n for n in milestones if not n.proposed]
    finals = [n for n in accepted if data.get_gate(n.id) is None]
    shown = {n.id for n in [*phases, *milestones]}
    candidates = (
        ref
        for ref in data.ready_slices
        if data.slices[ref].container in {n.id for n in phases}
    )
    focus = next(candidates, None)

    if focus is None:
        raise ValueError("no ready slice belongs to a main-track planning phase")

    owner = data.slices[focus].container
    legs = (
        data.get_gate(focus),
        data.get_gate(owner),
        finals[-1].id if finals else None,
    )
    open_decisions = (
        ref
        for ref, item in data.decisions.items()
        if item.container == owner and item.settled is None
    )
    decision = next(open_decisions, None)
    landed = {n.id: "landed" for n in phases if data.get_status(n.id) == "complete"}
    current = {n.id: "next_up" for n in phases if n.id == owner}
    started = {
        n.id: "in_progress"
        for n in phases
        if data.get_status(n.id) in {"in_progress", "in_design"}
    }
    gated_plans = [
        plan
        for plan in gen_instances(data.containers.values(), PlanFile)
        if any(data.slices[ref].container == plan.id for ref in data.gated_slices)
    ]
    statuses = {
        **{n.id: "pending" for n in [*phases, *gated_plans]},
        **current,
        **started,
        **landed,
    }
    closed = {n.id: "complete" if n.id in landed else "planned" for n in phases}
    repository = snapshot.repository.rstrip("/")
    releases = _gen_release_events(repository, *history)
    landings = (
        (landed_on, _get_when(landed_on), n.id, _get_title(data, n.id), None)
        for n in phases
        if (landed_on := data.get_landed(n.id)) is not None
    )
    ranked = sorted(
        enumerate([*releases, *landings]),
        key=lambda pair: (pair[1][0], pair[0]),
        reverse=True,
    )
    events = [event for _, event in ranked]
    not_landed = (n for n in phases if statuses[n.id] != "landed")
    drawn, areas = _build_areas(
        data, snapshot, focus, *not_landed, *gated_plans, **statuses
    )
    entries = {n.id: list(_gen_work_entries(data, n)) for n in phases}
    gate_lanes = _build_gate_lanes(data, *accepted)
    gate_order = list(gate_lanes)

    if decision is None:
        open_decision: dict[str, dict[str, str]] = {}
    else:
        heading, body = _get_title(data, decision), _get_detail(data, decision)
        open_decision = {"decision": {"heading": heading, "body": body}}

    return {
        "snapshot": {
            "branch": snapshot.branch,
            "commit": snapshot.commit,
            "date": snapshot.today.isoformat(),
            "unreleasedVersion": snapshot.version,
            "repository": {
                "label": "/".join(repository.split("/")[-2:]),
                "url": snapshot.repository,
            },
            "sources": [
                _get_link(snapshot, path.rpartition("/")[2], path)
                for path in (
                    (
                        TRACKER_PATH.relative_to(ROOT_DIR).as_posix(),
                        SEQUENCE_PATH.relative_to(ROOT_DIR).as_posix(),
                    )
                    if sources is None
                    else sources
                )
            ],
        },
        "page": dict(page),
        "focus": {
            "phase": owner,
            "milestone": next(gen_non_null(legs), None),
            "heading": _get_title(data, focus),
            "summary": _get_detail(data, focus),
            **open_decision,
        },
        "phases": [
            {
                "id": n.id,
                "title": _get_title(data, n.id),
                "purpose": _get_detail(data, n.id),
                "status": statuses[n.id],
                "planUrl": _get_plan_url(data, snapshot, n),
                "dependency": _build_dependency(data, n, shown),
                "work": _build_work_items(data, snapshot, focus, *entries[n.id]),
                "exits": [
                    {
                        "id": _normalize_id(section.id.partition(".")[2]),
                        "title": _get_title(data, section.id),
                        "status": closed[n.id],
                        "body": _get_detail(data, section.id),
                        **_get_home(snapshot, section),
                    }
                    for section in data.get_exits(n.id)
                ],
            }
            for n in sorted(phases, key=lambda n: get_natural_key(n.id))
        ],
        "milestones": [
            {
                "id": n.id,
                "title": _get_title(data, n.id),
                "summary": _get_detail(data, n.id),
                "status": _PREREQUISITE_STATUSES.get(data.get_status(n.id), "pending"),
                "prerequisites": sorted(
                    _gen_prerequisites(data, n, focus, **statuses),
                    key=lambda row: _STATUS_ORDER.index(row["status"]),
                ),
                "enables": list(_gen_followers(data, n, focus, **statuses)),
                "planUrl": _get_plan_url(data, snapshot, n),
                **gate_lanes[n.id],
                **({} if n.landed is None else {"date": n.landed.isoformat()}),
            }
            for n in sorted(accepted, key=lambda n: gate_order.index(n.id))
        ],
        "history": [
            {
                "when": when,
                "badge": badge,
                "title": title,
                **({} if url is None else {"url": url}),
            }
            for _, when, badge, title, url in events
        ],
        "areas": list(areas.values()),
        "areaEdges": _build_edges(drawn.edges),
        "plans": sorted(_gen_shelf_plans(data, snapshot), key=_rank_shelf),
        "lanes": sorted(_gen_shelf_lanes(data, snapshot), key=_rank_shelf),
    }


def _gen_duplicates(kind: str, *ids: str) -> Iterator[str]:
    """Generates one message per id that appears more than once."""
    counts = Counter(ids)
    yield from (
        f"{kind} id {key} appears {n} times" for key, n in counts.items() if n > 1
    )


def gen_forward_track_problems(doc: _Record) -> Iterator[str]:
    """
    Finds the cross-reference problems a schema-valid forward-track view can still have.

    Args:
        doc: A forward-track view that already passes its schema.

    Yields:
        One message per repeated id, unresolved reference, or next-up phase other than
        the focus phase.

    Examples:
        >>> doc = {"phases": [{"id": "R90", "status": "next_up", "work": []}]}
        >>> next(gen_forward_track_problems({**doc, "focus": {"phase": "R91"}}))
        'focus phase R91 names no phase'

    """
    phases = _get_records(doc, "phases")
    milestones = _get_records(doc, "milestones")
    focus = require_mapping(doc.get("focus", {}), "focus", error=ValueError)
    areas = _get_records(doc, "areas")
    cards = [card for area in areas for card in _get_records(area, "cards")]
    phase_ids = [_require_text(phase, "id") for phase in phases]
    milestone_ids = [_require_text(item, "id") for item in milestones]
    area_ids = [_require_text(area, "id") for area in areas]
    card_ids = [_require_text(card, "id") for card in cards]
    card_refs = {_require_text(card, "ref") for card in cards}
    next_up = [_require_text(p, "id") for p in phases if p.get("status") == "next_up"]
    focus_status = next(
        (p.get("status") for p in phases if p.get("id") == focus.get("phase")), None
    )
    focus_phase, focus_milestone = focus.get("phase"), focus.get("milestone")
    needs = [
        (_require_text(card, "ref"), need)
        for card in cards
        for need in require_listlike(card.get("needs", ()), "needs", error=ValueError)
    ]
    named = [
        (_require_text(item, "id"), prerequisite.get("card"))
        for item in milestones
        for key in ("prerequisites", "enables")
        for prerequisite in _get_records(item, key)
    ]
    ends = [
        _require_text(edge, key)
        for edge in _get_records(doc, "areaEdges")
        for key in ("upstream", "downstream")
    ]
    plans = [*_get_records(doc, "plans"), *_get_records(doc, "lanes")]
    shelved = {
        _require_text(plan, "id"): [
            _require_text(s, "id") for s in _get_records(plan, "slices")
        ]
        for plan in plans
    }
    plan_ends = [
        (plan_id, _require_text(edge, key))
        for plan, plan_id in zip(plans, shelved, strict=True)
        for edge in _get_records(plan, "edges")
        for key in ("upstream", "downstream")
    ]
    yield from _gen_duplicates("node", *phase_ids, *milestone_ids)
    yield from _gen_duplicates("area", *area_ids, *shelved)
    yield from _gen_duplicates(
        "card", *card_ids, *chain.from_iterable(shelved.values())
    )

    for phase, phase_id in zip(phases, phase_ids, strict=True):
        work = (_require_text(item, "id") for item in _get_records(phase, "work"))
        yield from _gen_duplicates(f"phase {phase_id} work", *work)

    if focus_phase not in phase_ids:
        yield f"focus phase {focus_phase} names no phase"
    elif focus_status not in {"next_up", "in_progress"} or set(next_up) - {focus_phase}:
        yield f"next-up phases {next_up} are not the focus phase {focus_phase} alone"

    if focus_milestone not in milestone_ids:
        yield f"focus milestone {focus_milestone} names no milestone"

    yield from (
        f"card {ref} needs unknown card {need}"
        for ref, need in needs
        if need not in card_refs
    )
    yield from (
        f"milestone {milestone} names unknown card {card}"
        for milestone, card in named
        if card is not None and card not in card_ids
    )
    yield from (
        f"milestone {_require_text(item, 'id')} follows unknown milestone "
        f"{item['after']}"
        for item in milestones
        if "after" in item and item["after"] not in milestone_ids
    )
    yield from (
        f"area edge names unknown area {end}" for end in ends if end not in area_ids
    )
    yield from (
        f"plan {plan_id} edge names unknown slice {end}"
        for plan_id, end in plan_ends
        if end not in shelved[plan_id]
    )


def load_validator() -> Callable[[object], object]:
    """
    Loads the forward-track schema as a validator.

    Returns:
        A callable that returns a valid view and raises
        ``fastjsonschema.JsonSchemaValueException`` at the first violation.

    """
    schema: _Record = require_mapping(
        json.loads(SCHEMA_PATH.read_text()), SCHEMA_PATH.name, error=RuntimeError
    )
    return fjs_compile(dict(schema))


def build_forward_track_page(doc: _Record) -> str:
    """
    Builds the forward-track page from a forward-track view.

    The page inlines its style sheet and script and leaves out the document wrapper
    (``<html>``, ``<head>``, and ``<body>``), which the page's host supplies.

    Args:
        doc: A forward-track view that passes its schema and cross-reference checks.

    Returns:
        The page's HTML, starting with its ``<title>``.

    Examples:
        >>> from datetime import date
        >>> from riko.cli._gen_planning import Snapshot
        >>> from riko.cli._planning import PlanningData
        >>>
        >>> milestones = {"M90": {"blocked_by": ["R90"]}}
        >>> plan = {"phases": {"R90": {"area": "core"}}, "milestones": milestones}
        >>> data = PlanningData.from_documents({"plan": plan}, {})
        >>> snapshot = Snapshot("main", "abc1234", date(2026, 1, 1), "https://host/repo")
        >>> keys = ("title", "subtitle", "historyCaption", "outlook")
        >>> page = {**dict.fromkeys(keys, ""), "documentTitle": "Track"}
        >>> track = build_forward_track(data, snapshot, page, [])
        >>> build_forward_track_page(track).startswith("<title>Track</title>")
        True

    """
    env = Environment(
        loader=FileSystemLoader(VIEW_DIR),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["zip"] = zip
    env.filters["when"] = lambda text: _get_when(date.fromisoformat(text))
    css = (VIEW_DIR / "style.css").read_text()
    js = (VIEW_DIR / "controls.js").read_text()
    return env.get_template("index.html.j2").render(**doc, css=css, js=js)


def _load_forward_track() -> tuple[dict[str, object], list[str]]:
    """Loads the forward-track view for the current commit, with its problems."""
    snapshot = load_snapshot()
    page: _Record = tomllib.loads(PAGE_PATH.read_text())
    lines = read_git(
        "for-each-ref", "refs/tags", "--sort=creatordate", f"--format={_TAG_FORMAT}"
    )
    parts = (line.split("|", 2) for line in lines.splitlines() if line)
    history = [
        Release(tag, date.fromisoformat(day), subject or tag)
        for tag, day, subject in parts
    ]
    doc = build_forward_track(load_planning(), snapshot, page, history)

    try:
        load_validator()(doc)
    except JsonSchemaValueException as error:
        problems = [f"schema: {error.message}"]
    else:
        problems = list(gen_forward_track_problems(doc))

    return doc, problems


def main(html: bool = False) -> int:
    """
    Prints the forward-track view of the planning data for the current commit.

    The view is printed even when it breaks its schema or a cross-reference check;
    the problems go to standard error and the exit status is 1. With ``html``, the
    view is written as the forward-track page instead and its path printed, but only
    when it has no problems.

    Keyword Args:
        html: Whether to write the page rather than print the view.

    Returns:
        The exit status: 1 when the view has a problem, else 0.

    """
    doc, problems = _load_forward_track()

    for problem in problems:
        print(problem, file=sys.stderr)

    if not html:
        print(json.dumps(doc, indent=2))
    elif not problems:
        HTML_PATH.parent.mkdir(parents=True, exist_ok=True)
        HTML_PATH.write_text(build_forward_track_page(doc))
        print(HTML_PATH)

    return 1 if problems else 0


if __name__ == "__main__":
    parser = ArgumentParser(description="Generate the forward-track view.")
    parser.add_argument(
        "--html", action="store_true", help="write the view as a self-contained page"
    )
    raise SystemExit(main(html=parser.parse_args().html))
