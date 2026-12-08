# vim: sw=4:ts=4:expandtab
"""
Provides resolution for stored workflows.

Concepts:

    workflow (``Workflow``): An in-memory graph of nodes and edges.

    workflow document (``WorkflowDocument``): A serialized ``Workflow``.

    workflow module (``WorkflowModule``): Python source defining ``pipe`` and/or
        ``async_pipe`` functions that take an item, a stream, or nothing, plus a
        ``context``. Use ``compile_workflow`` to generate one from a ``Workflow``.

    resolved workflow (``ResolvedWorkflow``): A Python module exposing ``pipe`` and/or
        ``async_pipe`` functions. They take an item, a stream, or nothing, plus a
        ``context``.

    workflow store (``WorkflowStore``): Holds stored workflows and loads one by its
        ``pipe_<id>`` name, or returns ``None``. A store is one of two kinds, depending
        on what ``load`` returns:

        module store (``ModuleStore``): Returns a ``ResolvedWorkflow``.

            ``PackageStore``: Lazily imports a package's ``pipe_<id>.py`` file (i.e., a
                saved ``WorkflowModule``) as a ``ResolvedWorkflow``.

            ``MappingStore``: Returns a ``ResolvedWorkflow`` from a mapping its caller
                supplies, keyed by ``pipe_<id>`` name.

            ``CompositeStore``: Combines several ``ModuleStore`` objects. The first one
                that has the name wins.

        document store (``DocumentStore``): Returns the ``Workflow`` a
            ``WorkflowDocument`` describes.

            ``DirectoryStore``: Reads a ``WorkflowDocument``, stored as a
                ``pipe_<id>.json`` file in a directory, when its name is looked up.

    stored workflow: A ``WorkflowStore`` entry looked up by its ``pipe_<id>`` name. It
        has no type of its own. Depending on the store, it is a ``WorkflowDocument``, a
        file imported as a ``ResolvedWorkflow``, or a ``ResolvedWorkflow`` in a mapping.

    workflow resolver (``WorkflowResolver``): Converts a stored workflow's ``pipe_<id>``
        name, or its ``pipe:<id>`` alias, to a ``ResolvedWorkflow``. A ``PackageStore``
        imports it and a ``MappingStore`` returns it as is. For a ``DocumentStore``, the
        resolver creates a ``ResolvedWorkflow`` whose ``pipe`` runs the store's
        ``Workflow``.

        If a name exists in both store kinds, the ``ModuleStore`` wins.

Attributes:
    workflow_resolver: Process-global resolver. Core ships it with no stores
        registered, since a bare install has no stored workflows.

Examples:
    Basic usage::

        >>> from riko import Pipeline, get_temp_path
        >>> from riko.ext import register_workflow_store, temporary_registrations
        >>>
        >>> document = '{"nodes": [{"name": "forever"}]}'
        >>>
        >>> with get_temp_path("pipe_demo.json") as path, temporary_registrations():
        ...     _ = path.write_text(document)
        ...     register_workflow_store(directory=path.parent, replace=True)
        ...     with Pipeline.from_module("pipe:demo").open() as stream:
        ...         next(stream)
        {'forever': True}

"""

from __future__ import annotations

from contextlib import contextmanager
from functools import partial
from types import ModuleType
from typing import TYPE_CHECKING, Literal, overload

from riko.base._exceptions import InvalidPipelineError, UnsupportedWorkflowError
from riko.base._graph import get_cycle
from riko.definitions._module_definition import ModuleDefinition
from riko.types._pipedef import PipeId, is_pipe_id
from riko.types._workflow import ResolvedWorkflow
from riko.types._wrappers import is_subpipe, is_wrapper_meta

from ._importutils import load_interfaces, require_interface
from ._workflow_pipes import build_workflow_pipes, workflow
from ._workflow_stores import DirectoryStore, PackageStore

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Iterator
    from pathlib import Path

    from riko.definitions._workflow_definition import Workflow
    from riko.types._enums import ModuleNameLike
    from riko.types._pipedef import PipeIdLike
    from riko.types._wrappers import (
        AsyncModuleWrapper,
        Dispatcher,
        Interface,
        ModuleWrapper,
        SyncModuleWrapper,
    )

    from ._resolver import ResolverDispatcher
    from ._workflow_stores import DocumentStore, ModuleStore


def _normalize_pipe_id(name: str) -> PipeId:
    """Normalizes a ``pipe:<id>`` alias to its ``pipe_<id>`` name."""
    unaliased = name.removeprefix("pipe:")
    return PipeId(name if unaliased == name else f"pipe_{unaliased}")


def _gen_stored_names(names: Iterable[str]) -> Iterator[PipeId]:
    """Gets the stored workflows' ``pipe_<id>`` names among ``names``."""
    yield from map(_normalize_pipe_id, filter(is_pipe_id, names))


def _gen_dependencies(resolved_flow: ResolvedWorkflow | None) -> Iterator[PipeId]:
    """
    Gets the names of a stored workflow's declared dependencies.

    These are what the module's pipe reports to ``describe_module``. Only
    ``@workflow``-tagged pipes are able to declare dependencies.
    """
    if resolved_flow is not None:
        definition = ModuleDefinition.from_module(resolved_flow)

        if (declared := definition.dependencies) is not None:
            yield from _gen_stored_names(declared)


def _build_resolved_workflow(
    name: str, flow: Workflow, dispatcher: Dispatcher
) -> ResolvedWorkflow:
    """
    Builds a ``ResolvedWorkflow`` whose ``pipe``/``async_pipe`` run ``flow``.

    ``flow`` is the ``Workflow`` a ``WorkflowDocument`` (serialized ``Workflow``)
    describes. Building the module plans ``flow`` but runs nothing. Its ``pipe`` runs
    ``flow`` when called.

    Args:
        name: The stored workflow's ``pipe_<id>`` name.

        flow: The ``Workflow`` the pipes run.

        dispatcher: Finds each node's pipe by name, whether a module such as ``fetch``
            or a stored workflow's ``pipe_<id>``.

    Returns:
        The ``ResolvedWorkflow`` (a module exposing ``pipe`` and ``async_pipe``).

    Raises:
        InvalidPipelineError: If ``flow`` cannot be planned.

    Examples:
        >>> from riko import Workflow
        >>> from riko.runtime._resolver import dispatcher
        >>>
        >>> flow = Workflow.parse('{"nodes": [{"name": "forever"}]}')
        >>> resolved_flow = _build_resolved_workflow("pipe_demo", flow, dispatcher)
        >>> resolved_flow.pipe.dependencies
        ('forever',)
        >>> next(iter(resolved_flow.pipe()))
        {'forever': True}

    """
    pipes = build_workflow_pipes(flow, dispatcher, name=name)
    module = ModuleType(name, f"Pipe {name} built from its workflow document.")
    resolved_flow = ResolvedWorkflow(module)

    vars(resolved_flow).update(
        flow=flow, pipe=pipes.sync_pipe, async_pipe=pipes.async_pipe
    )
    return resolved_flow


class WorkflowResolver:
    """
    Converts a stored workflow's ``pipe_<id>`` name to a ``ResolvedWorkflow``.

    ``pipe:<id>`` is accepted as an alias. A stored workflow is a ``WorkflowStore``
    entry looked up by its ``pipe_<id>`` name.

    A ``ModuleStore`` returns a ``ResolvedWorkflow`` (a module exposing ``pipe`` and/or
    ``async_pipe``) as is. For a ``DocumentStore``, the resolver creates a
    ``ResolvedWorkflow`` whose ``pipe`` runs the store's ``Workflow``. If a name exists
    in both store kinds, the ``ModuleStore`` wins. Built-in and registered modules, such
    as ``fetch``, are looked up through ``ModuleRegistry`` instead.

    Examples:
        >>> from types import ModuleType
        >>>
        >>> from riko.runtime._workflow_stores import MappingStore
        >>>
        >>> module = ModuleType("pipe_demo")
        >>> module.pipe = lambda stream=None, **kwargs: iter([{"x": 1}])
        >>> store = MappingStore({"pipe_demo": module})
        >>> resolver = WorkflowResolver(module_store=store)
        >>> list(resolver.require("pipe_demo")())
        [{'x': 1}]

    """

    def __init__(
        self,
        *,
        module_store: ModuleStore | None = None,
        document_store: DocumentStore | None = None,
    ) -> None:
        self._module_store = module_store
        self._document_store = document_store
        self._resolved_flows: dict[str, ResolvedWorkflow] = {}
        self._generation: int | None = None
        self._dispatcher: ResolverDispatcher | None = None

    def register_dispatcher(self, dispatcher: ResolverDispatcher) -> None:
        """
        Registers the dispatcher that runs the ``Workflow`` a ``DocumentStore`` returns.

        When a ``ResolvedWorkflow`` created from that ``Workflow`` runs, each node finds
        its pipe through this dispatcher. The process-global ``dispatcher`` registers
        itself here, since it also sends ``pipe_<id>`` names to this resolver.

        Args:
            dispatcher: Finds each node's pipe by name, whether a module such as
                ``fetch`` or a stored workflow's ``pipe_<id>``.

        Examples:
            >>> from riko.runtime._resolver import dispatcher
            >>>
            >>> resolver = WorkflowResolver()
            >>> resolver.register_dispatcher(dispatcher)

        """
        self._dispatcher = dispatcher
        self._resolved_flows.clear()

    def _require_dispatcher(self, name: str) -> ResolverDispatcher:
        if (dispatcher := self._dispatcher) is None:
            msg = "no dispatcher is registered to run it"
            raise UnsupportedWorkflowError(name, msg)

        return dispatcher

    def _resolve_cached_flow(self, name: str) -> ResolvedWorkflow | None:
        """Resolves the cached ``ResolvedWorkflow`` still current after module swaps."""
        generation = None if self._dispatcher is None else self._dispatcher.generation

        if generation != self._generation:
            self._resolved_flows.clear()
            self._generation = generation

        return self._resolved_flows.get(name)

    @staticmethod
    def _resolve_store[T](
        replace: bool, current: T | None, value: T | None, kind: str
    ) -> T | None:
        if value is not None and current is not None and not replace:
            raise ValueError(f"workflow {kind} already registered")

        return current if value is None else value

    def register(
        self,
        *,
        module_store: ModuleStore | None = None,
        document_store: DocumentStore | None = None,
        replace: bool = False,
    ) -> None:
        """
        Registers a ``ModuleStore`` and/or a ``DocumentStore``.

        A ``ModuleStore`` returns a ``ResolvedWorkflow`` (a module exposing ``pipe``
        and/or ``async_pipe``). A ``DocumentStore`` returns the ``Workflow`` a
        ``WorkflowDocument`` (serialized ``Workflow``) describes.

        Keyword Args:
            module_store: The ``ModuleStore`` to register.

            document_store: The ``DocumentStore`` to register.

            replace: Whether to replace a store of the same kind that is already
                registered.

        Raises:
            ValueError: If a store of the same kind is already registered and
                ``replace`` is False.

        Examples:
            >>> from riko.runtime._workflow_stores import MappingStore
            >>>
            >>> resolver = WorkflowResolver()
            >>> resolver.register(module_store=MappingStore({}))
            >>> resolver.register(module_store=MappingStore({}), replace=True)
            >>> resolver.register(module_store=MappingStore({}))
            Traceback (most recent call last):
            ...
            ValueError: workflow module store already registered

        """
        resolve_store = partial(self._resolve_store, replace)
        margs = (self._module_store, module_store)
        dargs = (self._document_store, document_store)
        self._module_store, self._document_store = (
            resolve_store(*margs, "module store"),
            resolve_store(*dargs, "document store"),
        )
        self._resolved_flows.clear()

    @contextmanager
    def restoring(self) -> Generator[None]:
        """Restores the stores registered on entry when the block exits."""
        saved = self._module_store, self._document_store

        try:
            yield
        finally:
            self._module_store, self._document_store = saved
            self._resolved_flows.clear()

    def reset(self) -> None:
        """
        Clears the registered ``ModuleStore`` and ``DocumentStore``.

        Chiefly used for test isolation.

        Examples:
            >>> from types import ModuleType
            >>> from riko.runtime._workflow_stores import MappingStore
            >>>
            >>> store = MappingStore({"pipe_demo": ModuleType("pipe_demo")})
            >>> resolver = WorkflowResolver(module_store=store)
            >>> resolver.reset()
            >>> resolver.load("pipe_demo")

        """
        self._module_store = None
        self._document_store = None
        self._resolved_flows.clear()

    def is_compatible(self, name: ModuleNameLike) -> bool:
        """
        Checks whether ``name`` names a stored workflow.

        Args:
            name: A module name such as ``fetch``, or a stored workflow's ``pipe_<id>``
                name or ``pipe:<id>`` alias.

        Returns:
            Whether this resolver handles ``name`` (otherwise ``ModuleRegistry`` does).

        Examples:
            >>> resolver = WorkflowResolver()
            >>> resolver.is_compatible("pipe:demo"), resolver.is_compatible("fetch")
            (True, False)

        """
        return is_pipe_id(name)

    def _require_acyclic(self, pipe_id: PipeIdLike, *dependencies: PipeIdLike) -> None:
        """
        Requires that ``pipe_id``'s stored-workflow dependencies never lead back to it.

        A stored workflow embeds the workflows its nodes name. One that reaches itself
        through that chain would run forever, so it is rejected before it runs. A
        stored workflow whose pipe declares no dependencies ends the chain.

        Each dependency's own ``pipe_<id>`` names come from the first store holding it.
        ``ModuleStore`` takes precedence over ``DocumentStore``. I.e., a
        ``DocumentStore`` entry that shadows a ``ModuleStore`` entry is never read.

        Args:
            pipe_id: Id of the stored workflow being loaded.
            dependencies: The names its nodes and loop embeds run.

        Raises:
            InvalidPipelineError: If a stored workflow embeds itself. The error names
                the cycle and points to ``loop`` for repeating its steps.

        """
        graph: dict[PipeIdLike, frozenset[PipeIdLike]] = {
            pipe_id: frozenset(dependencies)
        }
        pending = list(dependencies)
        module_store, document_store = self._module_store, self._document_store

        while pending:
            if (name := pending.pop()) not in graph:
                stored = None if module_store is None else module_store.load(name)

                if stored is None:
                    stored = self._resolve_cached_flow(name)

                if (
                    stored is None
                    and document_store is not None
                    and (flow := document_store.load(name)) is not None
                ):
                    names = _gen_stored_names(flow.dependencies)
                else:
                    names = _gen_dependencies(stored)

                graph[name] = frozenset(names)
                pending.extend(graph[name])

        if cycle := get_cycle(graph, pipe_id):
            path = " -> ".join([*cycle, cycle[0]])
            msg = f"stored workflow {cycle[0]!r} embeds itself ({path}). Move steps to"
            msg += " a separate stored workflow and run it from a 'loop' node instead"
            raise InvalidPipelineError(msg)

    def load(self, name: str) -> ResolvedWorkflow | None:
        """
        Loads the ``ResolvedWorkflow`` for ``name``.

        For a ``DocumentStore``, the ``ResolvedWorkflow`` is created on first use and
        reused afterward, but not run.

        Args:
            name: The stored workflow's ``pipe_<id>`` name (``pipe:<id>`` is accepted
                and read as ``pipe_<id>``).

        Returns:
            The ``ResolvedWorkflow``, or ``None`` if no store supplies ``name``.

        Raises:
            InvalidPipelineError: If the ``DocumentStore`` holds a malformed
                ``WorkflowDocument`` named ``name``, or the stored workflow embeds
                itself through the workflows its nodes name.

            UnsupportedWorkflowError: If the ``DocumentStore`` supplies ``name`` but no
                dispatcher is registered to run it.

        Examples:
            >>> from types import ModuleType
            >>> from riko.runtime._workflow_stores import MappingStore
            >>>
            >>> store = MappingStore({"pipe_demo": ModuleType("pipe_demo")})
            >>> resolver = WorkflowResolver(module_store=store)
            >>> resolver.load("pipe:demo").__name__
            'pipe_demo'
            >>> resolver.load("pipe_other")

        """
        pipe_id = _normalize_pipe_id(name)
        store = self._module_store
        resolved_flow = None if store is None else store.load(pipe_id)

        if resolved_flow is not None:
            self._require_acyclic(pipe_id, *_gen_dependencies(resolved_flow))
        elif (
            (resolved_flow := self._resolve_cached_flow(pipe_id)) is None
            and (document_store := self._document_store) is not None
            and (flow := document_store.load(pipe_id)) is not None
        ):
            dispatcher = self._require_dispatcher(pipe_id)
            self._require_acyclic(pipe_id, *_gen_stored_names(flow.dependencies))
            resolved_flow = _build_resolved_workflow(pipe_id, flow, dispatcher)
            self._resolved_flows[pipe_id] = resolved_flow

        return resolved_flow

    @overload
    def require(
        self, name: ModuleNameLike, is_async: Literal[False] = ...
    ) -> SyncModuleWrapper: ...
    @overload
    def require(
        self, name: ModuleNameLike, is_async: Literal[True]
    ) -> AsyncModuleWrapper: ...
    def require(self, name: ModuleNameLike, is_async: bool = False) -> ModuleWrapper:
        """
        Finds a stored workflow's pipe by its ``pipe_<id>`` name, or raises.

        Args:
            name: The stored workflow's ``pipe_<id>`` name (``pipe:<id>`` is accepted
                and read as ``pipe_<id>``).

        Keyword Args:
            is_async: Whether to find ``async_pipe`` instead of ``pipe``.

        Returns:
            The pipe, tagged as a stored workflow's pipe, which lets ``loop`` run it
            without the ``conf`` and ``emit`` it passes other embeds. An untagged
            pipe is tagged ``"transformer"``, like ``@workflow``'s default.

        Raises:
            InvalidPipelineError: If the ``DocumentStore`` holds a malformed
                ``WorkflowDocument`` named ``name``, or the stored workflow embeds
                itself through the workflows its nodes name.

            UnsupportedWorkflowError: If no store supplies ``name``, its
                ``ResolvedWorkflow`` lacks ``pipe`` (or ``async_pipe`` when
                ``is_async``), or the ``DocumentStore`` supplies it but no dispatcher
                is registered to run it.

        Examples:
            >>> from types import ModuleType
            >>> from riko.runtime._workflow_stores import MappingStore
            >>>
            >>> module = ModuleType("pipe_demo")
            >>> module.pipe = lambda item=None, **kwargs: iter([{"x": 1}])
            >>> store = MappingStore({"pipe_demo": module})
            >>> resolver = WorkflowResolver(module_store=store)
            >>> pipe = resolver.require("pipe:demo")
            >>> pipe.type, list(pipe())
            ('pipe', [{'x': 1}])

        """
        kwargs = {"is_async": is_async, "builtin": False}
        pipe = require_interface(_normalize_pipe_id(name), loader=self.load, **kwargs)

        if is_subpipe(pipe):
            tagged = pipe
        else:
            meta = is_wrapper_meta(pipe)

            tag = workflow(
                subtype=pipe.subtype if meta else "transformer",
                loopable=pipe.loopable if meta else True,
                is_async=is_async,
                input_schemas=getattr(pipe, "input_schemas", None),
                dependencies=getattr(pipe, "dependencies", None),
            )
            tagged = tag(pipe)

        return tagged

    def require_interfaces(self, name: ModuleNameLike) -> frozenset[Interface]:
        """
        Finds which of ``pipe`` and ``async_pipe`` a stored workflow defines.

        Args:
            name: The stored workflow's ``pipe_<id>`` name to inspect
                (``pipe:<id>`` is accepted and read as ``pipe_<id>``).

        Returns:
            The subset of ``pipe``/``async_pipe`` its ``ResolvedWorkflow`` exposes.

        Raises:
            InvalidPipelineError: If the ``DocumentStore`` holds a malformed
                ``WorkflowDocument`` named ``name``, or the stored workflow embeds
                itself through the workflows its nodes name.

            UnsupportedWorkflowError: If no store supplies ``name``, or the
                ``DocumentStore`` supplies it but no dispatcher is registered to run it.

        Examples:
            >>> from types import ModuleType
            >>> from riko.runtime._workflow_stores import MappingStore
            >>>
            >>> module = ModuleType("pipe_demo")
            >>> module.pipe = lambda item=None, **kwargs: iter([])
            >>> store = MappingStore({"pipe_demo": module})
            >>> resolver = WorkflowResolver(module_store=store)
            >>> sorted(resolver.require_interfaces("pipe_demo"))
            ['pipe']

        """
        pipe_id = _normalize_pipe_id(name)
        return load_interfaces(pipe_id, builtin=False, loader=self.load)

    def load_workflow(self, name: str, *, directory: Path | None = None) -> Workflow:
        """
        Loads ``name``'s ``Workflow`` from a ``DocumentStore`` without running it.

        Args:
            name: The stored workflow's ``pipe_<id>`` name (``pipe:<id>`` is accepted
                and read as ``pipe_<id>``).

        Keyword Args:
            directory: A directory of ``WorkflowDocument`` files to read from instead of
                the registered ``DocumentStore``.

        Returns:
            The ``Workflow`` the ``WorkflowDocument`` (serialized ``Workflow``)
            describes.

        Raises:
            InvalidPipelineError: If the ``WorkflowDocument`` named ``name`` is
                malformed.

            UnsupportedWorkflowError: If no ``DocumentStore`` is registered (and no
                ``directory`` is given), or it has no ``WorkflowDocument`` named
                ``name``.

        Examples:
            >>> from riko import get_temp_path
            >>>
            >>> document = '{"nodes": [{"name": "forever"}]}'
            >>> resolver = WorkflowResolver()
            >>> with get_temp_path("pipe_demo.json") as path:
            ...     _ = path.write_text(document)
            ...     flow = resolver.load_workflow("pipe:demo", directory=path.parent)
            >>> flow.dependencies
            ('forever',)

        """
        pipe_id = _normalize_pipe_id(name)
        store = self._document_store if directory is None else DirectoryStore(directory)

        if store is None:
            raise UnsupportedWorkflowError(pipe_id, "no document store is registered")

        if (flow := store.load(pipe_id)) is None:
            raise UnsupportedWorkflowError(pipe_id, "no WorkflowDocument has that name")

        return flow


workflow_resolver: WorkflowResolver = WorkflowResolver()


def register_workflow_store(
    *,
    package: str | ModuleType | None = None,
    directory: Path | None = None,
    replace: bool = False,
) -> None:
    """
    Registers workflow stores (``WorkflowStore``) on the process-global resolver.

    Like ``temporary_registrations``, registering is not thread-safe. Never register
    while another thread resolves or runs workflows.

    Keyword Args:
        package: A package, or its import path, whose ``pipe_<id>.py`` files are each
            imported as a ``ResolvedWorkflow`` (a module exposing ``pipe`` and/or
            ``async_pipe``). When the functions are ``@riko.ext.workflow`` tagged,
            ``describe_module`` reports the information provided by the
            ``input_schemas=``/``dependencies=`` options. An untagged function reports
            neither, and is categorized ``"transformer"`` on lookup.

        directory: A directory of ``WorkflowDocument`` (serialized ``Workflow``) files
            stored as ``pipe_<id>.json``.

        replace: Whether to replace a store of the same kind that is already registered.

    Raises:
        ModuleNotFoundError: If ``package`` is an import path that does not exist.
        ValueError: If ``package`` is a module rather than a package, or a store of
            the same kind is already registered and ``replace`` is False.

    Examples:
        >>> import riko.modules
        >>> from riko.ext import temporary_registrations
        >>>
        >>> with temporary_registrations():
        ...     register_workflow_store(package="riko.modules", replace=True)
        ...     register_workflow_store(package=riko.modules, replace=True)

    """
    module_store = None if package is None else PackageStore(package)
    document_store = None if directory is None else DirectoryStore(directory)
    workflow_resolver.register(
        module_store=module_store, document_store=document_store, replace=replace
    )


__all__ = ["WorkflowResolver", "register_workflow_store", "workflow_resolver"]
