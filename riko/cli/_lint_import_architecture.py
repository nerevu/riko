"""Generates and validates Riko's static package dependency architecture."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache
from itertools import chain
from operator import attrgetter
from typing import TYPE_CHECKING, Self

from riko.base._config import EXACT_LAYERS as _EXACT_LAYERS
from riko.base._config import LAYER_DEPENDENCIES as _RAW_LAYER_DEPENDENCIES
from riko.base._config import PREFIX_LAYERS as _PREFIX_LAYERS
from riko.base._funcutils import compose
from riko.base._graph import (
    AnyGraph,
    FrozenGraph,
    SetGraph,
    cyclic_nodes,
    descendants,
    gen_redundant_edges,
)
from riko.base._iterutils import gen_non_null, sort_stably
from riko.types._frozendict import freeze

from ._import_graph import (
    InvalidArchitectureError,
    ModuleInfo,
    collect_imports,
    gen_import_targets,
    load_modules,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from pathlib import Path

    from ._import_graph import _ImportRef

_FORBIDDEN_LAYER = "imports forbidden layer"
_PUBLIC_SAME_LAYER = "imports public same-layer module"
_LAYER_DEPENDENCIES: FrozenGraph[str] = freeze(
    _RAW_LAYER_DEPENDENCIES, mapping_value_func=frozenset
)


@dataclass(frozen=True, slots=True)
class ArchitectureViolation:
    path: Path
    line: int
    source_name: str
    target_name: str
    source_label: str
    target_label: str
    reason: str

    @classmethod
    def from_ref(
        cls, ref: _ImportRef, source_label: str, target_label: str, reason: str
    ) -> Self:
        """Builds the violation an import ``ref`` commits for ``reason``."""
        return cls(
            path=ref.path,
            line=ref.line,
            source_name=ref.importer,
            target_name=ref.imported,
            source_label=source_label,
            target_label=target_label,
            reason=reason,
        )

    @property
    def detail(self) -> str:
        return (
            f"{self.path}:{self.line}: IAR001 ResourceViolation: "
            f"{self.source_name} ({self.source_label}) {self.reason} "
            f"'{self.target_name}' ({self.target_label})"
        )


@dataclass(frozen=True, slots=True)
class UnclassifiedModule:
    module: str
    path: Path

    @property
    def detail(self) -> str:
        return f"IAR002 unclassified Riko module: {self.module}"


@dataclass(frozen=True, slots=True)
class ArchitectureReport:
    declared: FrozenGraph[str]
    observed: FrozenGraph[str]
    type_only: FrozenGraph[str]
    local_only: FrozenGraph[str]
    unclassified: tuple[UnclassifiedModule, ...]
    violations: tuple[ArchitectureViolation, ...]


@cache
def _layer_for(module: str) -> str | None:
    layer = _EXACT_LAYERS.get(module)

    if layer is None:
        matches = [
            (prefix, candidate)
            for prefix, candidate in _PREFIX_LAYERS.items()
            if module == prefix or module.startswith(f"{prefix}.")
        ]
        layer = max(matches, key=lambda item: len(item[0]))[1] if matches else None

    return layer


def _is_private_module(module: str) -> bool:
    return any(part.startswith("_") for part in module.split(".")[1:])


def _is_init_module(module: ModuleInfo) -> bool:
    return module.path.name.endswith("__init__.py")


def _issue_sort_key(issue: ArchitectureViolation) -> tuple[str, int, str, str, str]:
    return (
        str(issue.path),
        issue.line,
        issue.source_name,
        issue.target_name,
        issue.reason,
    )


def _module_sort_key(module: UnclassifiedModule) -> tuple[str, str]:
    return (str(module.path), module.module)


def _graph_sort_key(layer: str) -> int:
    return len(descendants(_LAYER_DEPENDENCIES, layer))


def _gen_remaining(
    source: str, target: set[str], graph: AnyGraph[str]
) -> Iterator[str]:
    remaining = target - {source}
    yield from remaining - descendants(graph, source)

    if counts := Counter({edge: len(descendants(graph, edge)) for edge in remaining}):
        max_freq = counts.most_common(1)[0][1]

        for layer, freq in counts.items():
            if freq == max_freq:
                remaining -= descendants(graph, layer)

        yield from remaining
    else:
        yield "<no layers>"


def _format_group(nodes: Iterable[str]) -> str | None:
    if len(ordered := sorted(nodes)) > 1:
        formatted = f"{{{' | '.join(ordered)}}}"
    else:
        formatted = next(iter(ordered), None)

    return formatted


def _render_from(
    start: frozenset[str], layers: Mapping[frozenset[str], set[str]]
) -> Iterator[str]:
    visited: set[frozenset[str]] = set()
    parts = [_format_group(start)]
    current = start

    while current in layers and current not in visited:
        visited.add(current)
        current = frozenset(layers[frozenset(current)])
        parts.append(_format_group(current))

    return gen_non_null(parts)


def _validate_graph(name: str, graph: AnyGraph[str]) -> None:
    declared = set(graph)
    referenced = set(chain.from_iterable(graph.values()))

    if dangling := referenced - declared:
        names = ", ".join(sorted(dangling))
        raise InvalidArchitectureError(f"undeclared layers: {names}")

    if cyclic := cyclic_nodes(graph):
        msg = f"cyclic layer graph '{name}' through: {', '.join(sorted(cyclic))}"
        raise InvalidArchitectureError(msg)

    if redundant := next(gen_redundant_edges(graph), None):
        source, target = redundant
        raise InvalidArchitectureError(f"redundant dependency: {source} -> {target}")


def _gen_layers(name: str, graph: AnyGraph[str], verbose: bool = True) -> Iterator[str]:
    """Render the dependency DAG as compact chained expressions."""
    _validate_graph(name, graph)
    layers: dict[frozenset[str], set[str]] = defaultdict(set)

    for target, dependencies in graph.items():
        layers[frozenset(dependencies)].add(target)

    if verbose:
        # A layer starts a line unless its LHS is exactly the RHS of another layer,
        # in which case it can be chained onto that layer.
        chained_groups = map(frozenset, layers.values())
        starts = set(layers).difference(chained_groups)

        for start in sorted(starts, key=sort_stably):
            parts = _render_from(start, layers)
            yield " < ".join(parts)
    else:
        parts = map(_format_group, layers.values())
        yield " < ".join(gen_non_null(parts))


def _gen_paired[T, R](
    func: Callable[[T], R | None], items: Iterable[T]
) -> Iterator[tuple[T, R]]:
    """Generates each item paired with ``func``'s result for it, unless ``None``."""
    for item in items:
        if (value := func(item)) is not None:
            yield item, value


def load_architecture_report(
    root: Path, dependencies: FrozenGraph[str] | None = None
) -> ArchitectureReport:

    if dependencies is None:
        dependencies, name = _LAYER_DEPENDENCIES, "_LAYER_DEPENDENCIES"
    else:
        name = "custom"

    _validate_graph(name, dependencies)
    observed: SetGraph[str] = {k: set() for k in dependencies}
    type_only: SetGraph[str] = {k: set() for k in dependencies}
    local_only: SetGraph[str] = {k: set() for k in dependencies}
    issues: list[ArchitectureViolation] = []
    violation_from_ref = ArchitectureViolation.from_ref

    modules = load_modules(root)
    module_names = {module.name for module in modules}
    get_module_layer = compose(_layer_for, attrgetter("name"))
    unclassified = tuple(
        UnclassifiedModule(module.name, module.path)
        for module in modules
        if get_module_layer(module) is None
    )

    for module, source_layer in _gen_paired(get_module_layer, modules):
        is_init_source = _is_init_module(module)

        for ref in collect_imports(module):
            targets = gen_import_targets(ref, module_names)

            for target, target_layer in _gen_paired(_layer_for, targets):
                if target_layer == source_layer:
                    is_private_target = _is_private_module(target)

                    if ref.kind != "type" and not (is_private_target or is_init_source):
                        args = (ref, source_layer, target_layer, _PUBLIC_SAME_LAYER)
                        issues.append(violation_from_ref(*args))
                elif ref.kind == "type":
                    type_only[source_layer].add(target_layer)
                    nodes = type_only[source_layer]
                    remaining = _gen_remaining(source_layer, nodes, dependencies)
                    type_only[source_layer] = set(remaining)
                else:
                    graph = local_only if ref.kind == "local" else observed
                    graph[source_layer].add(target_layer)
                    nodes = graph[source_layer]
                    remaining = _gen_remaining(source_layer, nodes, dependencies)
                    graph[source_layer] = set(remaining)
                    reachable = descendants(dependencies, source_layer)

                    if target_layer not in reachable:
                        args = (ref, source_layer, target_layer, _FORBIDDEN_LAYER)
                        issues.append(violation_from_ref(*args))

    return ArchitectureReport(
        declared=dependencies,
        observed=freeze(observed, key=_graph_sort_key),
        type_only=freeze(type_only, key=_graph_sort_key),
        local_only=freeze(local_only, key=_graph_sort_key),
        unclassified=sort_stably(unclassified, key=_module_sort_key),
        violations=sort_stably(issues, key=_issue_sort_key),
    )


def lint_architecture(report: ArchitectureReport) -> int:
    _validate_graph("declared", report.declared)
    _validate_graph("observed", report.observed)
    return 1 if report.violations or report.unclassified else 0


def _gen_dependency_lines(msg: str, **nodes: frozenset[str]) -> Iterator[str]:
    yield ""
    yield msg

    for source, _remaining in nodes.items():
        remaining = f"{{{', '.join(_remaining)}}}" if _remaining else "NONE"
        yield f"  {source} > {remaining}"


def render_architecture(report: ArchitectureReport) -> str:
    layers = _gen_layers("declared", report.declared)
    lines = [f"layers: {'\n        '.join(layers)}"]

    lines.extend(
        _gen_dependency_lines("observed dependency frontier:", **report.observed)
    )
    lines.extend(_gen_dependency_lines("typing-only dependencies:", **report.type_only))
    lines.extend(_gen_dependency_lines("local-only dependencies:", **report.local_only))

    if report.unclassified:
        lines.extend(["", "unclassified modules:"])
        lines.extend(f"  {module}" for module in report.unclassified)

    if issues := report.violations:
        lines.extend(["", "architecture violations:"])

        for issue in issues:
            line = f"  {issue.source_name} ({issue.source_label}) -> "
            line += f"{issue.target_name} ({issue.target_label})"
            lines.append(line)

    if report.unclassified or report.violations:
        lines.append("\nviolation details:")
        lines.extend(f"  {module.detail}" for module in report.unclassified)
        lines.extend(f"  {issue.detail}" for issue in report.violations)

    lines.append("")
    return "\n".join(lines)
