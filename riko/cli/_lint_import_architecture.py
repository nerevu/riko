"""
Checks Riko's package layer DAG with import-linter.

The ``[tool.importlinter]`` contracts in ``pyproject.toml`` own the layers, the
same-layer rule among them. ``ImportLayers`` reads the layers contract for the checks
that need each module's layer. Without import-linter installed, ``SameLayerContract``
is not defined.
"""

from __future__ import annotations

from functools import cache, cached_property
from itertools import chain, filterfalse
from pathlib import Path
from typing import TYPE_CHECKING

from attrs import define

from riko.base._guards import require_listlike, require_mapping
from riko.base._paths import PYPROJECT

from ._gen_blocks import load_pyproject

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from grimp import ImportGraph

type _Layer = tuple[str, ...]

try:
    from importlinter.application import output
    from importlinter.application.use_cases import lint_imports
    from importlinter.configuration import configure
    from importlinter.domain.contract import Contract, ContractCheck
except ImportError:
    configure = lint_imports = None
else:

    class SameLayerContract(Contract):
        """
        Keeps a module from importing a public module of its own layer.

        A package ``__init__`` is exempt, since re-exporting its own layer is its job.

        Examples:

            >>> from grimp import ImportGraph
            >>>
            >>> graph = ImportGraph()
            >>> line = "from riko.io.b import x"
            >>> graph.add_import(
            ...     importer="riko.io.a",
            ...     imported="riko.io.b",
            ...     line_number=3,
            ...     line_contents=line,
            ... )
            >>> check = SameLayerContract("same layer", {}, {}).check(graph, False)
            >>> check.kept
            False
            >>> check.metadata["issues"][0].partition(" (")[0]
            'riko/io/a.py:3: IAR001 riko.io.a'

        """

        def _check(
            self, graph: ImportGraph, get_layer: Callable[[str], str | None]
        ) -> Iterator[str]:
            imported_by = graph.find_modules_directly_imported_by
            get_details = graph.get_import_details
            msg = "{0}:{line_number}: IAR001 {1} ({2}) imports public same-layer module"

            for importer in filterfalse(graph.find_children, sorted(graph.modules)):
                if (layer := get_layer(importer)) is not None:
                    names = Path(*importer.split(".")).with_suffix(".py")
                    args = (names, importer, layer)

                    for target in sorted(imported_by(importer)):
                        private = (part[0] == "_" for part in target.split(".")[1:])

                        if get_layer(target) == layer and not any(private):
                            details = get_details(importer=importer, imported=target)

                            for detail in details:
                                yield msg.format(*args, **detail) + f" '{target}'"

        def check(self, graph: ImportGraph, verbose: bool) -> ContractCheck:
            """
            Checks the same-layer rule over ``graph``.

            Args:

                graph: The import graph the contracts share.
                verbose: Whether import-linter prints progress.

            Returns:

                The check, carrying one ``path:line: IAR001`` message per offending
                import.

            """
            get_layer = load_import_layers().get_layer
            issues = list(self._check(graph, get_layer))
            return ContractCheck(kept=not issues, metadata={"issues": issues})

        def render_broken_contract(self, check: ContractCheck) -> None:
            """
            Prints each offending import a broken check found.

            Args:

                check: The broken check.

            """
            for issue in check.metadata["issues"]:
                output.print_error(issue, bold=False)


def _get_layer_name(layer: _Layer) -> str:
    return layer[0].rpartition(".")[2]


def _gen_levels(contracts: object) -> Iterator[tuple[_Layer, ...]]:
    for contract in require_listlike(contracts, "contracts", error=ValueError):
        table: Mapping[str, object] = require_mapping(contract, "a contract")

        if table.get("type") == "layers" and "containers" not in table:
            _layers = table.get("layers")

            for level in require_listlike(_layers, "layers", error=ValueError):
                layers = str(level).split("|")
                yield tuple(tuple(p.strip() for p in x.split(":")) for x in layers)

            break


@define(frozen=True, slots=True)
class ImportLayers:
    """
    Describes the package layers the import-linter layers contract declares.

    A layer is named for the last part of its first module and may import the layers
    of every lower level.

    Attributes:

        levels: Each level's independent layers (grouped modules), top first.

    Examples:

        >>> layers = ImportLayers(((("pkg.cli",),), (("pkg.base", "pkg.util"),)))
        >>> layers.get_layer("pkg.util.text")
        'base'
        >>> sorted(layers.reachable["cli"])
        ['base', 'cli']

    """

    levels: tuple[tuple[_Layer, ...], ...]

    @classmethod
    def from_pyproject(cls, pyproject: Path) -> ImportLayers:
        """
        Builds the layers from the layers contract without ``containers``.

        Args:

            pyproject: The ``pyproject.toml`` that declares the contracts.

        Returns:

            The declared layers.

        """
        config = load_pyproject(pyproject)
        tool = require_mapping(config["tool"], "tool", error=ValueError)
        linter = require_mapping(tool["importlinter"], "importlinter", error=ValueError)
        return cls(tuple(_gen_levels(linter["contracts"])))

    @cached_property
    def layers(self) -> dict[str, str]:
        """Each layered module mapped to its layer's name."""
        layers = chain.from_iterable(self.levels)
        return {module: _get_layer_name(layer) for layer in layers for module in layer}

    @cached_property
    def reachable(self) -> dict[str, frozenset[str]]:
        """
        Each layer mapped to the layers it may import, itself included.

        The reach goes by level alone: the forbidden contracts narrow it further.
        """
        names = [[_get_layer_name(layer) for layer in level] for level in self.levels]

        return {
            name: frozenset({name}.union(*names[pos + 1 :]))
            for pos, level in enumerate(names)
            for name in level
        }

    def get_layer(self, module: str) -> str | None:
        """
        Gets the layer of ``module``, from its longest layered prefix.

        Args:

            module: The dotted module name.

        Returns:

            The layer's name, or ``None`` for a module outside every layer.

        Examples:

            >>> ImportLayers(((("pkg.base",),),)).get_layer("other")

        """
        prefixes = [p for p in self.layers if module == p or module.startswith(f"{p}.")]
        prefix = max(prefixes, key=len, default=None)
        return None if prefix is None else self.layers[prefix]


@cache
def load_import_layers() -> ImportLayers:
    """
    Loads the package layers ``pyproject.toml`` declares.

    Returns:

        The layers the import-linter layers contract declares.

    Examples:

        >>> load_import_layers().get_layer("riko.ext")
        'modules'

    """
    return ImportLayers.from_pyproject(PYPROJECT)


def lint_architecture(_root: Path) -> int:
    """
    Checks the import-linter contracts, the same-layer rule among them.

    Args:

        _root: Unused: the contracts always check the installed package.

    Returns:

        The exit code: ``0`` when every contract is kept.

    Raises:

        RuntimeError: If import-linter is not installed.

    """
    if configure is None or lint_imports is None:
        raise RuntimeError("import-linter not found")

    configure()
    return 0 if lint_imports(str(PYPROJECT), cache_dir=None) else 1
