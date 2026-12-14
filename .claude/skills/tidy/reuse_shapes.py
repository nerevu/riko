"""
Clusters near-identical constructions for reuse_scan.py --shapes.

See reuse_scan.py's docstring for scopes, outputs and gaps.
"""

from __future__ import annotations

import argparse
import ast
import copy
import re
import sys
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, NamedTuple

from reuse_index import (
    ROOT,
    SITE_ROOTS,
    SKIP_FIELDS,
    TEST_ROOTS,
    Source,
    gen_paths,
    get_ok_names,
    get_roots,
    load_source,
    resolve_diff,
)

from riko.base._graph import gen_components

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

type Shape = tuple[str, tuple[str, ...]]
type Shaped = ast.Dict | ast.Call | ast.List | ast.Tuple | ast.Set

_PLAIN = re.compile(r"[\w.:/-]{1,24}")
MIN_COUNT = 3
SHAPE_MIN_SIZE = 6
MAX_SAMPLES = 5
MAX_VALUES = 4
MAX_WIDTH = 120
MAX_SLOTS = 6
SHAPED = (ast.Dict, ast.Call, ast.List, ast.Tuple, ast.Set)
CONTAINERS = (ast.Dict, ast.List, ast.Tuple, ast.Set)
IDIOM_CALLEES = frozenset(
    {
        "field",
        "define",
        "dataclass",
        "processor",
        "operator",
        "splitter",
        "click.option",
        "click.argument",
        "ArgumentParser",
        "parser.add_argument",
        "re.compile",
        "pytest.raises",
        "pytest.param",
        "pytest.mark.xfail",
        "pytest.mark.parametrize",
    }
)


class Shaper:
    """Builds and caches the values shape and size of each node in one tree."""

    def __init__(self) -> None:
        self.texts: dict[int, str] = {}
        self.sizes: dict[int, int] = {}

    def get_text(self, node: object) -> str:
        if isinstance(node, list):
            text = f"[{','.join(self.get_text(n) for n in node)}]"
        elif isinstance(node, ast.AST):
            text = self.get_node_text(node)
        else:
            text = repr(node)

        return text

    def get_key(self, key: ast.expr | None) -> str:
        if key is None:
            text = "**"
        elif isinstance(key, ast.Constant):
            text = repr(key.value)
        else:
            text = self.get_text(key)

        return text

    def get_node_text(self, node: ast.AST) -> str:
        text = self.texts.get(id(node))

        if text is None:
            match node:
                case ast.Constant(value=value):
                    text = f"<{type(value).__name__}>"
                case ast.JoinedStr():
                    text = "<fstr>"
                case ast.Dict(keys=keys, values=values):
                    pairs = zip(keys, values, strict=True)
                    entries = (
                        f"{self.get_key(k)}:{self.get_text(v)}" for k, v in pairs
                    )
                    text = f"{{{','.join(entries)}}}"
                case _:
                    fields = (
                        self.get_text(getattr(node, field, None))
                        for field in node._fields
                        if field not in SKIP_FIELDS
                    )
                    text = f"{type(node).__name__}({','.join(fields)})"

            self.texts[id(node)] = text

        return text

    def get_size(self, node: ast.AST) -> int:
        size = self.sizes.get(id(node))

        if size is None and isinstance(node, ast.JoinedStr):
            size = 1
        elif size is None:
            children = ast.iter_child_nodes(node)
            size = 1 + sum(
                self.get_size(child)
                for child in children
                if not isinstance(child, (ast.expr_context, ast.operator, ast.cmpop))
            )
            self.sizes[id(node)] = size

        return size

    def get_shape(self, node: Shaped) -> Shape:
        """Gets a node's head and its ``key=value-shape`` entries, in order."""
        match node:
            case ast.Dict(keys=keys, values=values):
                head = "dict"
                pairs = list(zip(map(self.get_key, keys), values, strict=True))
            case ast.Call(func=func, args=args, keywords=keywords):
                head = f"{self.get_text(func)}({self.get_text(args)})"
                pairs = [(kw.arg or "**", kw.value) for kw in keywords]
            case _:
                head, pairs = self.get_text(node), []

        return head, tuple(f"{key}={self.get_text(value)}" for key, value in pairs)


class Member(NamedTuple):
    """One shape candidate: its node, shape, container, and enclosing members."""

    source: Source
    node: Shaped
    shape: Shape
    size: int
    container: int | None
    ancestors: frozenset[int]

    @property
    def where(self) -> str:
        return f"{self.source.path.relative_to(ROOT)}:{self.node.lineno}"

    @property
    def end(self) -> int:
        return self.node.end_lineno or self.node.lineno

    @property
    def root(self) -> str:
        return self.source.module.partition(".")[0]

    @property
    def labels(self) -> frozenset[str]:
        return frozenset(entry.partition("=")[0] for entry in self.shape[1])


class Cluster(NamedTuple):
    """Members whose values shapes are equal or linked at the keys level."""

    members: tuple[Member, ...]

    @property
    def shapes(self) -> Counter[Shape]:
        return Counter(member.shape for member in self.members)

    @property
    def is_keys(self) -> bool:
        return len(self.shapes) > 1

    @property
    def size(self) -> int:
        return max(member.size for member in self.members)

    @property
    def ids(self) -> frozenset[int]:
        return frozenset(id(member.node) for member in self.members)

    @property
    def is_table(self) -> bool:
        containers = {member.container for member in self.members}
        return len(containers) == 1 and None not in containers

    @property
    def roots(self) -> frozenset[str]:
        return frozenset(member.root for member in self.members)


class Spans(NamedTuple):
    """The roots a cluster must span: required, allowed, and whether mixed."""

    spec: str
    required: frozenset[str]
    allowed: frozenset[str]
    mixed: bool

    @classmethod
    def parse(cls, spec: str) -> Spans:
        terms = [term.strip() for term in spec.split(",") if term.strip()]
        known = {*SITE_ROOTS, *TEST_ROOTS}
        allowed = {t.removeprefix("only:") for t in terms if t.startswith("only:")}
        required = {t for t in terms if t != "mixed" and not t.startswith("only:")}
        unknown = sorted((allowed | required) - known)

        if not terms or unknown:
            choices = ", ".join(sorted(known))
            message = f"unknown roots {unknown} (choose from {choices})"
            raise argparse.ArgumentTypeError(message if unknown else "empty spec")

        return cls(spec, frozenset(required), frozenset(allowed), "mixed" in terms)

    def is_spanned(self, cluster: Cluster) -> bool:
        roots = cluster.roots
        return (
            self.required <= roots
            and (not self.allowed or roots <= self.allowed)
            and (not self.mixed or len(roots) > 1)
        )


class Abstractor(ast.NodeTransformer):
    """Replaces constants (dict keys aside) and f-strings with type placeholders."""

    def visit_Constant(self, node: ast.Constant) -> ast.expr:
        return ast.Name(id=f"<{type(node.value).__name__}>")

    def visit_JoinedStr(self, node: ast.JoinedStr) -> ast.expr:
        return ast.Name(id="<fstr>")

    def visit_Dict(self, node: ast.Dict) -> ast.expr:
        node.values = [self.visit(value) for value in node.values]
        return node


def is_plain(node: ast.AST) -> bool:
    """Checks for a constant or a collection of constants, data rather than a build."""
    match node:
        case ast.Constant():
            found = True
        case ast.List(elts=elts) | ast.Tuple(elts=elts) | ast.Set(elts=elts):
            found = all(isinstance(elt, ast.Constant) for elt in elts)
        case ast.Call(args=args, keywords=[]):
            found = all(map(is_plain, args))
        case _:
            found = False

    return found


def is_candidate(node: ast.AST, shaper: Shaper, min_size: int) -> bool:
    match node:
        case ast.Call(args=args, keywords=keywords):
            entries = len(args) + len(keywords)
            least = 1
        case ast.Dict(keys=keys):
            entries, least = len(keys), 2
        case ast.List(elts=elts) | ast.Tuple(elts=elts) | ast.Set(elts=elts):
            entries, least = len(elts), 2
        case _:
            entries, least = 0, 1

    is_load = not isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del))
    return (
        is_load
        and not is_plain(node)
        and entries >= least
        and shaper.get_size(node) >= min_size
        and any(isinstance(n, (ast.Constant, ast.JoinedStr)) for n in ast.walk(node))
    )


def is_idiom(node: ast.AST, idioms: frozenset[str]) -> bool:
    """Checks for a call to a listed callee: a dotted name, or an undotted leaf."""
    match node:
        case ast.Call(func=ast.Name(id=name) | ast.Attribute(attr=name) as func):
            found = name in idioms or ast.unparse(func) in idioms
        case _:
            found = False

    return found


def gen_shape_children(node: ast.AST) -> Iterator[ast.AST]:
    match node:
        case ast.arg(annotation=skipped) | ast.AnnAssign(annotation=skipped):
            pass
        case ast.FunctionDef(returns=skipped) | ast.AsyncFunctionDef(returns=skipped):
            pass
        case ast.Subscript(slice=skipped) | ast.TypeAlias(value=skipped):
            pass
        case _:
            skipped = None

    yield from (child for child in ast.iter_child_nodes(node) if child is not skipped)


def gen_members(
    source: Source, min_size: int, idioms: frozenset[str] = IDIOM_CALLEES
) -> Iterator[Member]:
    shaper = Shaper()
    pending: list[tuple[ast.AST, int | None, frozenset[int]]] = [
        (source.tree, None, frozenset())
    ]

    while pending:
        node, container, ancestors = pending.pop()

        if (
            isinstance(node, SHAPED)
            and is_candidate(node, shaper, min_size)
            and not is_idiom(node, idioms)
        ):
            shape, size = shaper.get_shape(node), shaper.get_size(node)
            yield Member(source, node, shape, size, container, ancestors)
            ancestors |= {id(node)}

        inner = id(node) if isinstance(node, CONTAINERS) else None
        pending.extend((child, inner, ancestors) for child in gen_shape_children(node))


def link_shapes(shapes: list[Shape]) -> list[list[Shape]]:
    """Groups shapes one added, removed, or re-keyed entry apart."""
    by_key: dict[Shape, list[tuple[int, str | None]]] = defaultdict(list)
    edges: list[tuple[int, int]] = []

    for index, (head, entries) in enumerate(shapes):
        ordered = tuple(sorted(entries))
        by_key[head, ordered].append((index, None))

        if len(ordered) > 1:
            for skip, entry in enumerate(ordered):
                label = entry.partition("=")[0]
                variant = ordered[:skip] + ordered[skip + 1 :]
                by_key[head, variant].append((index, label))

    for bucket in by_key.values():
        labels = {label for _, label in bucket}

        if None in labels or len(labels) > 1:
            first, *rest = (index for index, _ in bucket)
            edges.extend((first, index) for index in rest)

    components = gen_components(edges, range(len(shapes)))
    return [[shapes[index] for index in sorted(group)] for group in components]


def is_shape_ok(member: Member) -> bool:
    return get_ok_names(member.source, member.node.lineno, member.end) is not None


def get_place(member: Member) -> tuple[str, int, int]:
    return str(member.source.path), member.node.lineno, member.node.col_offset


def build_clusters(
    members: list[Member], min_count: int
) -> tuple[list[Cluster], Counter[str]]:
    """Builds the reported clusters and counts the skipped tables and nested ones."""
    by_shape: dict[Shape, list[Member]] = defaultdict(list)

    for member in members:
        by_shape[member.shape].append(member)

    groups = link_shapes(list(by_shape))
    found = [
        Cluster(tuple(sorted((m for s in group for m in by_shape[s]), key=get_place)))
        for group in groups
    ]
    outers: list[Cluster] = []
    skipped: Counter[str] = Counter()

    for cluster in sorted(found, key=lambda c: -c.size):
        if len(cluster.members) < min_count:
            continue

        if any(
            all(member.ancestors & outer.ids for member in cluster.members)
            for outer in outers
        ):
            skipped["nested"] += 1
        else:
            outers.append(cluster)
            skipped["table"] += cluster.is_table

    return [cluster for cluster in outers if not cluster.is_table], skipped


def format_value(value: object) -> str:
    text = value if isinstance(value, str) and _PLAIN.fullmatch(value) else repr(value)
    return text if len(text) <= 24 else f"{text[:23]}…"


def join_slot(path: str, label: str) -> str:
    return f"{path}{label}" if label.startswith("[") or not path else f"{path}.{label}"


def get_slot_label(key: ast.expr | None) -> str:
    if key is None:
        label = "**"
    elif isinstance(key, ast.Constant):
        label = str(key.value)
    else:
        label = ast.unparse(key)

    return label


def get_slot_children(node: ast.AST) -> list[tuple[str | None, ast.AST]]:
    match node:
        case ast.Dict(keys=keys, values=values):
            children = list(zip(map(get_slot_label, keys), values, strict=True))
        case ast.Call(args=args, keywords=keywords):
            children = [(f"[{i}]", arg) for i, arg in enumerate(args)]
            children.extend((kw.arg or "**", kw.value) for kw in keywords)
        case ast.List(elts=elts) | ast.Tuple(elts=elts) | ast.Set(elts=elts):
            children = [(f"[{i}]", elt) for i, elt in enumerate(elts)]
        case _:
            children = [(None, child) for child in ast.iter_child_nodes(node)]

    return children


def gen_slots(node: ast.AST, path: str) -> Iterator[tuple[str, str]]:
    match node:
        case ast.Constant(value=value):
            yield path or "value", format_value(value)
        case ast.JoinedStr():
            yield path or "value", format_value(ast.unparse(node))
        case _:
            for label, child in get_slot_children(node):
                inner = path if label is None else join_slot(path, label)
                yield from gen_slots(child, inner)


def get_slot_values(cluster: Cluster) -> dict[str, Counter[str]]:
    values: dict[str, Counter[str]] = {}

    for member in cluster.members:
        seen: Counter[str] = Counter()

        for path, value in gen_slots(member.node, ""):
            seen[path] += 1
            key = path if seen[path] == 1 else f"{path}~{seen[path]}"
            values.setdefault(key, Counter())[value] += 1

    return values


def get_slot_summary(cluster: Cluster) -> str:
    total = len(cluster.members)
    slots = get_slot_values(cluster).items()
    varying = [(p, c) for p, c in slots if len(c) > 1 or c.total() < total]
    varying.sort(key=lambda slot: -slot[1].total())
    parts = []

    for path, counter in varying[:MAX_SLOTS]:
        absent = total - counter.total()
        common = counter.most_common(MAX_VALUES)
        shown = [f"{value}×{count}" for value, count in common]
        rest = len(counter) - len(common)
        shown.extend([f"(+{rest} more)"] if rest else [])
        shown.extend([f"absent×{absent}"] if absent else [])
        parts.append(f"{path}: {', '.join(shown)}")

    extra = len(varying) - MAX_SLOTS
    parts.extend([f"(+{extra} more slots)"] if extra > 0 else [])
    return "; ".join(parts) or "none vary"


def get_extra_entry(label: str, is_dict: bool) -> str:
    if label == "**":
        text = "**…"
    elif is_dict:
        text = f"{label}: …"
    else:
        text = "…" if label.startswith("[") else f"{label}=…"

    return f"[{text}]"


def get_skeleton(cluster: Cluster) -> str:
    """Gets a cluster's most common member with placeholders; ``[...]`` is optional."""
    shape = cluster.shapes.most_common(1)[0][0]
    node = next(m.node for m in cluster.members if m.shape == shape)
    total = len(cluster.members)
    presence = Counter(label for m in cluster.members for label in m.labels)
    optional = {label for label, count in presence.items() if count < total}
    own = {entry.partition("=")[0] for entry in shape[1]}
    abstracted = Abstractor().visit(copy.deepcopy(node))

    match abstracted:
        case ast.Dict(keys=keys, values=values):
            parts = [
                (
                    "**" if k is None else Shaper().get_key(k),
                    f"**{ast.unparse(v)}"
                    if k is None
                    else f"{ast.unparse(k)}: {ast.unparse(v)}",
                )
                for k, v in zip(keys, values, strict=True)
            ]
            opener, closer, is_dict = "{", "}", True
        case ast.Call(func=func, args=args, keywords=keywords):
            parts = [(f"[{i}]", ast.unparse(arg)) for i, arg in enumerate(args)]
            parts.extend((kw.arg or "**", ast.unparse(kw)) for kw in keywords)
            opener, closer, is_dict = f"{ast.unparse(func)}(", ")", False
        case _:
            parts, opener, closer, is_dict = [], ast.unparse(abstracted), "", False

    texts = [f"[{text}]" if label in optional else text for label, text in parts]
    texts.extend(
        get_extra_entry(label, is_dict) for label in sorted(optional - own) if parts
    )
    text = f"{opener}{', '.join(texts)}{closer}"
    return text if len(text) <= MAX_WIDTH else f"{text[: MAX_WIDTH - 1]}…"


def touches(cluster: Cluster, lines: dict[Path, set[int]]) -> bool:
    return any(
        lines.get(m.source.path, set()) & set(range(m.node.lineno, m.end + 1))
        for m in cluster.members
    )


def scan_shapes(args: argparse.Namespace) -> list[Cluster]:
    sources = [
        s for s in map(load_source, gen_paths(*get_roots(args))) if s is not None
    ]
    idioms = frozenset() if args.all_callees else IDIOM_CALLEES
    candidates = [
        m for s in sources for m in gen_members(s, args.shape_min_size, idioms)
    ]
    members = [m for m in candidates if not is_shape_ok(m)]
    clusters, skipped = build_clusters(members, args.min_count)
    keys = sum(cluster.is_keys for cluster in clusters)
    summary = (
        f"shape candidates: {len(candidates)}; reuse-ok: "
        f"{len(candidates) - len(members)}; clusters: {len(clusters)} "
        f"(values {len(clusters) - keys}, keys {keys}); members: "
        f"{sum(len(c.members) for c in clusters)}; skipped nested: "
        f"{skipped['nested']}, tables: {skipped['table']}"
    )

    if not args.all:
        lines = resolve_diff(args)
        clusters = [cluster for cluster in clusters if touches(cluster, lines)]
        summary += f"; touching the diff: {len(clusters)}"

    if args.spans is not None:
        clusters = [c for c in clusters if args.spans.is_spanned(c)]
        summary += f"; spanning {args.spans.spec}: {len(clusters)}"

    print(summary, file=sys.stderr)
    return clusters


def report_shapes(clusters: list[Cluster]) -> None:
    order = sorted(clusters, key=lambda c: (-len(c.members), get_skeleton(c)))

    for cluster in order:
        members = cluster.members
        variants = Counter(ast.unparse(m.node) for m in members)
        exact, count = variants.most_common(1)[0]
        exact = exact if len(exact) <= MAX_WIDTH else f"{exact[: MAX_WIDTH - 1]}…"
        level = f"keys, {len(cluster.shapes)} shapes" if cluster.is_keys else "values"
        roots = Counter(m.root for m in members)
        files = len({m.source.path for m in members})
        spread = ", ".join(f"{root}×{n}" for root, n in roots.most_common())
        print(f"## {get_skeleton(cluster)}: {len(members)} members ({level})")
        print(f"variants: {len(variants)}; most common ×{count}: {exact}")
        print(f"slots: {get_slot_summary(cluster)}")
        print(f"spans: {spread}; files: {files}")
        print(*(m.where for m in members[:MAX_SAMPLES]), sep="\n")
