# vim: sw=4:ts=4:expandtab
"""
The immutable, composable ``PipelineDefinition`` around a ``Workflow``.

Composition (chaining modules; appending writes; or providing a context, resources, or
execution settings) derives a new definition and leaves the original unchanged. Running
a ``Workflow`` belongs to ``riko.Pipeline``.

"""

from __future__ import annotations

from collections.abc import Iterable
from functools import partial
from itertools import chain
from typing import (
    TYPE_CHECKING,
    Concatenate,
    Generic,
    Literal,
    Self,
    TypeGuard,
    overload,
)

from attrs import define, evolve, field, fields

from riko.base._config import DEFAULT_OUTPUT, require_int
from riko.base._exceptions import InvalidPipelineError
from riko.base._funcutils import resolve_default
from riko.base._guards import is_mapping
from riko.base._require_guards import (
    narrow_def_from_require,
    require_instance,
    validator_from_require,
)
from riko.base._sentinels import MISSING, MissingType
from riko.types._enums import IdentityMode
from riko.types._module_ids import BUILTIN_MODULE_IDS
from riko.types._streams import Item, T_co
from riko.types._workflow import OUT, Endpoint

from ._context import Context
from ._inputs import input_schemas_converter, validate_shared_schemas
from ._module_definition import get_callable_name
from ._nodes import CallableNode, ModuleNode, WriteNode
from ._settings import DEF_EXECUTION_SETTINGS, ExecutionSettings
from ._targets import build_write
from ._workflow_definition import Workflow
from ._write import WriteMode

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from riko.types._enums import (
        ConcurrencyLike,
        ExecutorLike,
        FmtLike,
        IdentityModeLike,
        ModuleNameLike,
        StrLike,
    )
    from riko.types._events import EventSink
    from riko.types._frozendict import FrozenConf, InputSchema, InputSchemas
    from riko.types._options import CallOptionsLike
    from riko.types._pipedef import Embed
    from riko.types._resource import LifecycleFactory
    from riko.types._workflow import ResourceName
    from riko.types._wrappers import Func
    from riko.types.modules import AnyModuleConf, Conf

    from ._nodes import CallableVersion
    from ._resource_definition import (
        ResourceDefinition,
        ResourcesLike,
        ReusableResource,
    )
    from ._write import Destination

_EMPTY_WORKFLOW = Workflow(nodes=[], outputs={}, input_schemas={})


def _is_module_pair(value: object) -> TypeGuard[tuple[str, AnyModuleConf]]:
    """A ``(name, conf)`` pair, which the constructor refuses with a hint."""
    return (
        isinstance(value, tuple)
        and len(value) == 2
        and isinstance(value[0], str)
        and is_mapping(value[1])
    )


def _require_workflow(value: object, what: str | None = None, **_) -> Workflow:
    if not isinstance(value, Workflow):
        msg = "Pipeline() takes a Workflow or None. "

        if isinstance(value, PipelineDefinition):
            msg += "Got a Pipeline. Did you mean Pipeline(pipeline.workflow)?"
        elif is_mapping(value):
            msg += "Got a mapping. Did you mean Pipeline(Workflow.parse(document))?"
        elif isinstance(value, str):
            msg += "Got a str. Did you mean Pipeline.from_module(name)?"
        elif _is_module_pair(value):
            msg += "Got a module pair."
            msg += " Did you mean Pipeline.from_module(name, conf=conf)?"
        elif isinstance(value, Iterable):
            msg += "Got an iterable. Did you mean:\n\n    "
            msg += "pipeline = Pipeline.from_module(name)\n    pipeline(items)"
        else:
            msg += f"Got {type(value).__name__!r} instead."

        raise TypeError(msg)

    return value


_optional_workflow = narrow_def_from_require(_require_workflow, default=_EMPTY_WORKFLOW)
_is_context = validator_from_require(
    require_instance, Context, optional=True, error=TypeError
)
_is_settings = validator_from_require(
    require_instance, ExecutionSettings, error=TypeError
)


@define(frozen=True, slots=True, repr=False)
class PipelineDefinition(Generic[T_co]):  # noqa: UP046
    """
    An immutable, composable pipeline definition around a ``Workflow``.

    Build one from a ``Workflow`` or with ``.from_module(name)``. Use an empty one to
    chain callables (via ``.map``) or other pipelines (via ``|``). To run a ``Workflow``
    use ``Pipeline`` instead.

    Attributes:
        workflow: The ``Workflow`` this pipeline composes.

        context: The environment each run uses, including the resources it provides, or
            ``None`` for a default one.

        settings: How each run executes its per-item work.

    Raises:
        TypeError: If ``context`` is not a ``Context`` or ``settings`` is not an
            ``ExecutionSettings``.

    Examples:
        >>> fetch = PipelineDefinition.from_module("fetch")
        >>> definition = fetch.sort(conf={"combine": "a"})
        >>> definition.workflow.outputs["default"]
        Endpoint(node_id='sort-1', port='out')
        >>> definition
        PipelineDefinition(fetch-1 -> sort-1; outputs: default)

    """

    workflow: Workflow = field(default=_EMPTY_WORKFLOW, converter=_optional_workflow)
    context: Context | None = field(
        default=None, kw_only=True, repr=False, validator=_is_context
    )
    settings: ExecutionSettings = field(
        default=DEF_EXECUTION_SETTINGS, kw_only=True, repr=False, validator=_is_settings
    )

    def __repr__(self) -> str:
        context = resolve_default(self.context, "", "; context")
        summary = self.workflow.summary
        return f"{type(self).__name__}({summary}{context})"

    @classmethod
    def from_module(
        cls,
        name: ModuleNameLike,
        *,
        conf: Conf | None = None,
        options: CallOptionsLike | None = None,
        embed: Embed | None = None,
    ) -> Self:
        """
        Builds a pipeline whose sole node is the named module.

        The name is not checked until the pipeline runs. A typo surfaces then as a
        module-resolution failure.

        Args:
            name: The module's name.

        Keyword Args:
            conf: The module's configuration, if any.
            options: The call options forwarded to the module, if any.
            embed: The configured module a loop runs per item.

        Returns:
            A new pipeline whose sole node is the named module.

        Examples:
            >>> definition = PipelineDefinition.from_module("fetch")
            >>> definition.workflow.outputs["default"]
            Endpoint(node_id='fetch-1', port='out')

        """
        flow = cls()._build_module_workflow(
            name, conf=conf, options=options, embed=embed
        )
        return cls(workflow=flow)

    def replace(self, *, workflow: Workflow | None = None) -> Self:
        """
        Derives a fresh pipeline with the given workflow.

        The original is left unchanged, and the new pipeline keeps its context and
        execution settings.

        Keyword Args:
            workflow: Replacement workflow, or ``None`` to keep the current one.

        Returns:
            A new pipeline of the same type.

        Examples:
            >>> sort = PipelineDefinition.from_module("sort")
            >>> sorted(sort.workflow.nodes)
            ['sort-1']
            >>> fetch = PipelineDefinition.from_module("fetch")
            >>> sorted(sort.replace(workflow=fetch.workflow).workflow.nodes)
            ['fetch-1']

        """
        return evolve(self, workflow=resolve_default(workflow, self.workflow))

    def pipe(
        self,
        name: ModuleNameLike,
        *,
        conf: FrozenConf | Conf | None = None,
        options: CallOptionsLike | None = None,
        embed: Embed | None = None,
    ) -> PipelineDefinition[Item]:
        """
        Chains the named module onto the end of the pipeline.

        ``Pipeline.pipe`` documents the arguments and when the module is resolved.

        Examples:
            >>> fetch = PipelineDefinition.from_module("fetch")
            >>> definition = fetch.pipe("sort", conf={"combine": "a"})
            >>> definition.workflow.outputs["default"]
            Endpoint(node_id='sort-1', port='out')
            >>> delimiter = {"type": "text", "value": " "}
            >>> embed = {"name": "tokenizer", "conf": {"delimiter": delimiter}}
            >>> builder = PipelineDefinition.from_module("itembuilder")
            >>> looped = builder.loop(embed=embed, options={"emit": True})
            >>> looped.workflow.nodes["loop-1"].embed["name"]
            'tokenizer'
            >>> looped.workflow.nodes["loop-1"].options
            CallOptions(emit=True)

        """
        flow = self._build_module_workflow(
            name, conf=conf, options=options, embed=embed
        )
        return PipelineDefinition[Item](
            flow, context=self.context, settings=self.settings
        )

    def _build_module_workflow(
        self,
        name: ModuleNameLike,
        *,
        conf: FrozenConf | Conf | None = None,
        options: CallOptionsLike | None = None,
        embed: Embed | None = None,
    ) -> Workflow:
        """Appends module ``name`` to the end of the workflow."""
        module, flow = str(name), self.workflow
        node_id = flow.get_node_id(module)
        node = ModuleNode(
            id=node_id, name=module, conf=conf, options=options, embed=embed
        )
        return flow.with_nodes(node)

    def write(
        self,
        dest: Destination | None = None,
        /,
        *,
        mode: WriteMode | str = WriteMode.REPLACE,
        fmt: FmtLike | None = None,
        keys: StrLike | None = None,
        conf: FrozenConf | Conf | None = None,
        options: CallOptionsLike | None = None,
        embed: Embed | None = None,
    ) -> Self:
        """
        Appends a write to ``dest``, or chains the ``write`` module without one.

        Given a destination, the new pipeline declares where its items go, how they are
        serialized, and how they reconcile with what is already there. Without a
        destination, it chains the ``write`` module with module arguments instead.
        Supplying both a destination and module arguments is a call-site error.

        Keyword Args:
            dest: The destination path or write target, or ``None`` to chain the
                ``write`` module.

            mode: How the items reconcile with the destination's contents.
            fmt: The serialization format, or ``None`` to derive one.
            keys: The match keys a keyed destination needs.
            conf: The ``write`` module's configuration, if any.
            options: The call options forwarded to the ``write`` module, if any.
            embed: The configured module a loop runs per item.

        Returns:
            A new pipeline that yields the appended node's items.

        Raises:
            TypeError: If ``dest`` is given together with ``conf``, ``options``,
                or ``embed``.

            ValueError: If ``dest``, ``mode``, ``fmt``, and ``keys`` do not form a
                write the destination supports.

        Examples:
            >>> definition = PipelineDefinition.from_module("fetch").write("out.csv")
            >>> definition.workflow.outputs["default"]
            Endpoint(node_id='write-1', port='out')

        """
        if dest is None:
            flow = self._build_module_workflow(
                "write", conf=conf, options=options, embed=embed
            )
            written = self.replace(workflow=flow)
        elif conf is not None or options is not None or embed is not None:
            msg = "write() takes either a destination or module arguments, not both"
            raise TypeError(msg)
        else:
            prepared = build_write(dest, mode, fmt=fmt, keys=keys)
            node_id = self.workflow.get_node_id("write")
            node = WriteNode.from_prepared(prepared, id=node_id)
            written = self.replace(workflow=self.workflow.with_nodes(node))

        return written

    def with_execution(
        self,
        *,
        executor: ExecutorLike | MissingType | None = MISSING,
        concurrency: ConcurrencyLike | MissingType | None = MISSING,
        ordered: bool | MissingType | None = MISSING,
        event_sink: EventSink | MissingType | None = MISSING,
        shutdown_timeout: float | MissingType | None = MISSING,
        strict: bool | MissingType | None = MISSING,
        overrides: Mapping[str, object] | MissingType | None = MISSING,
    ) -> Self:
        """
        Derives a pipeline whose runs execute with the given settings.

        Without settings, a run processes one item at a time in source order. An omitted
        argument keeps the current setting. An explicit ``None`` restores that setting's
        default. Settings are validated here, not when the pipeline runs.

        Keyword Args:
            executor: Where per-item work runs: ``"auto"``, ``"inline"``, ``"thread"``,
                or ``"process"`` (default: "auto").

            concurrency: Max number of items a module can work on at once across the
                whole run. Shared by every item-wise (loopable) node. ``"auto"`` sizes
                it based on the machine. ``math.inf`` sets no limit on an asynchronous
                run, and gives a synchronous run the same pool size as ``"auto"``.
                Default: None, i.e., sequential processing.

            ordered: Whether mapped results retain source order (default: True).

            event_sink: The sink that receives the run's events (default: None, i.e.,
                events are discarded).

            shutdown_timeout: The bound, in seconds, on cleanup under asynchronous
                iteration, and on how long to give stopped worker processes,
                cumulatively, before killing any still running. ``math.inf`` means no
                bound. Default: None. I.e., 30 seconds, or ``RIKO_SHUTDOWN_TIMEOUT``
                when set.

            strict: How split nodes check their branches (default: False). It sets two
                independent checks:

                - Counts: ``True`` requires each splitter port to yield the same number
                  of items it consumes (similar to ``zip(…, strict=True)``). ``False``
                  works like ``zip``, and yields until whichever of the input or output
                  runs out first.

                - Buffer: determines what happens when a ``split`` branch needs a new
                  item while a sibling already has the maximum number of items queued.
                  ``True`` checks if source has another item, and fails if it does.
                  ``False`` fails immediately, even if the source has no items left.

            overrides: Process settings this pipeline's runs replace. Merges into the
                current overrides. A ``None`` value removes that override (default:
                None, i.e., no overrides). Must be one of:

                - ``branch_buffer``: the max number of items a split branch may fall
                  behind, or ``math.inf`` for no limit. Replaces ``RIKO_BRANCH_BUFFER``.

        Returns:
            A new pipeline carrying the updated settings.

        Raises:
            ValueError: If ``executor`` names no known executor, ``concurrency`` is less
                than one, ``shutdown_timeout`` is negative or NaN, ``overrides`` names
                an unknown setting, or an override is less than one.

            TypeError: If ``concurrency``, ``ordered``, ``shutdown_timeout``,
                ``strict``, ``overrides``, or an override has the wrong type.

        Examples:
            >>> base = PipelineDefinition.from_module("fetch")
            >>> threaded = base.with_execution(executor="thread", concurrency=4)
            >>> threaded.settings.executor.value, threaded.settings.concurrency
            ('thread', 4)
            >>> threaded.with_execution(ordered=True).settings.concurrency
            4
            >>> print(base.settings.concurrency)
            None
            >>> buffered = base.with_execution(overrides={"branch_buffer": 8})
            >>> dict(buffered.with_execution(overrides={}).settings.overrides)
            {'branch_buffer': 8}

        """
        if is_mapping(overrides):
            overrides = {**self.settings.overrides, **overrides}

        requested = {
            "executor": executor,
            "concurrency": concurrency,
            "ordered": ordered,
            "event_sink": event_sink,
            "shutdown_timeout": shutdown_timeout,
            "strict": strict,
            "overrides": overrides,
        }
        defaults = fields(ExecutionSettings)
        changes = {
            name: getattr(defaults, name).default if value is None else value
            for name, value in requested.items()
            if value is not MISSING
        }
        return evolve(self, settings=evolve(self.settings, **changes))

    def with_context(self, context: Context) -> Self:
        """
        Derives a pipeline whose runs use ``context``.

        The context supplies the run's inputs and resources, and replaces any context
        this pipeline already carries.

        Args:
            context: The environment each run uses.

        Returns:
            A new pipeline that runs with ``context``.

        Examples:
            >>> from riko import Context
            >>>
            >>> context = Context(inputs={"limit": 5})
            >>> fetch = PipelineDefinition.from_module("fetch")
            >>> definition = fetch.with_context(context)
            >>> definition.context is context
            True

        """
        return evolve(self, context=context)

    def with_input_schemas(self, **schemas: InputSchema) -> Self:
        """
        Derives a pipeline that gives its workflow inputs the given schemas.

        ``schemas`` are JSON Schemas (``InputSchema``). A node configuration refers to
        an input as ``{"input": name}``. An input whose schema has no ``default`` is
        required.

        A run fills values from its context's ``inputs`` or an ``InputSchema``
        ``default``. It rejects missing inputs and invalid values (a value that doesn't
        match the ``InputSchema``).

        Keyword Args:
            schemas: Each input's schema, keyed by input name. They add to the
                existing input schemas. You can give an input the schema it already has.

        Returns:
            A new pipeline whose workflow gives its inputs the schemas.

        Raises:
            InvalidPipelineError: If an input's schema is neither a mapping nor
                JSON-native, or differs from the schema the input already has.

        Examples:
            >>> conf = {"url": {"input": "feed"}}
            >>> fetch = PipelineDefinition.from_module("fetch", conf=conf)
            >>> definition = fetch.with_input_schemas(feed={"type": "string"})
            >>> dict(definition.workflow.input_schemas["feed"])
            {'type': 'string'}

        """
        flow = self.workflow
        validate_shared_schemas(flow.input_schemas, input_schemas_converter(schemas))
        merged: InputSchemas = {**flow.input_schemas, **schemas}
        return evolve(self, workflow=evolve(flow, input_schemas=merged))

    @overload
    def with_resource[R](
        self,
        name: ResourceName,
        definition: LifecycleFactory[R],
        *,
        credential: str | None = ...,
        lazy: bool = ...,
    ) -> Self: ...
    @overload
    def with_resource[R](
        self,
        name: ResourceName,
        definition: ReusableResource[R],
        *,
        credential: None = ...,
        lazy: Literal[False] = ...,
    ) -> Self: ...
    def with_resource[R](
        self,
        name: ResourceName,
        definition: ResourceDefinition[R],
        *,
        credential: str | None = None,
        lazy: bool = False,
    ) -> Self:
        """
        Derives a pipeline whose runs provide a resource ``definition`` as ``name``.

        The resource is added to this pipeline's context, or to a default context
        when it has none, exactly as ``Context.with_resource`` provides it. A
        factory is entered by the run rather than here, so ``credential``/``lazy``
        apply only to a factory.

        Args:
            name: The Context name the resource is provided under.
            definition: A ``Resource``/``LifecycleFactory`` that wraps a resource value.

        Keyword Args:
            credential: A credential reference for a factory. Not yet honored: a run
                never resolves it, so the factory receives no credential.

            lazy: Whether entry should defer until first use. Not yet honored: a run
                acquires every resource its nodes bind, whether or not it is used.

        Returns:
            A new pipeline whose context carries the resource. This one is unchanged.

        Raises:
            TypeError: When ``credential``/``lazy`` accompany a ``Resource`` (they
                belong on a ``LifecycleFactory``).

        Examples:
            >>> def open_db():
            ...     yield {"rows": []}
            >>>
            >>> fetch = PipelineDefinition.from_module("fetch")
            >>> definition = fetch.with_resource("db", open_db)
            >>> sorted(definition.context.resources)
            ['db']

        """
        base = resolve_default(self.context, Context())
        context = base.with_resource(name, definition, credential=credential, lazy=lazy)
        return evolve(self, context=context)

    @classmethod
    def subscribe(cls, *args: object, **kwargs: object) -> Self:
        """
        Reserves the local-subscription constructor; its arguments are not settled.

        Args:
            args: The not-yet-settled positional arguments.

        Keyword Args:
            kwargs: The not-yet-settled keyword arguments.

        Raises:
            NotImplementedError: Always; local subscriptions are not available yet.

        """
        raise NotImplementedError("local subscriptions are not available yet")

    def publish(self, *args: object, **kwargs: object) -> Self:
        """
        Reserves publishing to a subscription; its arguments are not settled.

        Args:
            args: The not-yet-settled positional arguments.

        Keyword Args:
            kwargs: The not-yet-settled keyword arguments.

        Raises:
            NotImplementedError: Always; publishing is not available yet.

        """
        raise NotImplementedError("publishing to a subscription is not available yet")

    def split(self, splits: int = 2, *, isolate: bool = True) -> tuple[Self, ...]:
        """
        Builds one pipeline per branch of a streaming fan-out (broadcast).

        Each branch runs the pipeline once and yields the pipeline's items.

        Keyword Args:
            splits: How many branches to fan out into (default: 2).

            isolate: Gives every branch but the first reader a deep copy (default:
                True).

        Returns:
            One pipeline per branch.

        Raises:
            InvalidPipelineError: If ``splits`` is not an integer or is less than 1.

            PipelineError: On read, if a returned branch falls more than
                ``RIKO_BRANCH_BUFFER`` (or the run's ``branch_buffer`` override) items
                behind its siblings.

        Examples:
            >>> from riko import Pipeline
            >>>
            >>> items = [{"x": 1}, {"x": 2}]
            >>> left, right = Pipeline().split(2)
            >>> left.first(items), right.first(items)
            ({'x': 1}, {'x': 1})
            >>> left.workflow.outputs["default"]
            Endpoint(node_id='split-1', port='out')
            >>> right.workflow.outputs["default"]
            Endpoint(node_id='split-1', port='out:1')

        """
        if require_int(splits, "a split count", error=InvalidPipelineError) < 1:
            raise InvalidPipelineError(f"split needs at least one branch, not {splits}")

        node_id = self.workflow.get_node_id("split")
        conf: Conf = {"splits": splits, "isolate": isolate}
        flow = self.workflow.with_nodes(ModuleNode(id=node_id, name="split", conf=conf))
        ports = chain([OUT], (f"{OUT}:{k}" for k in range(1, splits)))
        outputs = (
            {**flow.outputs, DEFAULT_OUTPUT: Endpoint(node_id, p)} for p in ports
        )
        return tuple(self.replace(workflow=evolve(flow, outputs=o)) for o in outputs)

    def union(self, *others: PipelineDefinition[T_co]) -> Self:
        """
        Builds a pipeline that yields this pipeline's items and each of ``others``'.

        The merged pipeline keeps this pipeline's execution settings. Reads the source
        branches of identical ``split`` modules with identical upstream modules once.
        This holds even for ``split`` modules built by separate calls. Later
        ``split`` branches hold up to ``RIKO_BRANCH_BUFFER`` (or the run's
        ``branch_buffer`` override) items while waiting for earlier branches.

        Args:
            others: The pipelines to merge.

        Returns:
            A new pipeline containing items of every merged pipeline.

        Raises:
            TypeError: If one of ``others`` is not a pipeline.

            PipelineError: On read, if the merged pipelines include a ``stream`` with
                more items than its ``split`` branch buffer.

            InvalidPipelineError:

                - If a pipeline has no modules.
                - If two pipelines define the same workflow output differently or give
                  the same input different schemas.
                - If one of ``others`` carries different execution settings.
                - If one of ``others`` provides inputs, a test flag, or a resource that
                  clashes with this pipeline's.
                - On first read, if the union runs with a seed and more than one
                  pipeline takes the seed.

        Examples:
            >>> from riko import Pipeline
            >>>
            >>> items = [{"x": 1}, {"x": 2}]
            >>> left, right = Pipeline.from_module("count").split(2)
            >>>
            >>> list(left(items))
            [{'count': 2}]
            >>> list(right(items))
            [{'count': 2}]
            >>> merged = left.union(right)
            >>> list(merged(items))
            [{'count': 2}, {'count': 2}]

            # Union from Pipeline
            >>> fetch = Pipeline.from_module("fetch")
            >>> sorted(Pipeline.union(fetch, fetch).workflow.nodes)
            ['fetch-1', 'fetch-2', 'union-1']

        """
        what = "a pipeline passed to union"
        context = self.context

        for other in others:
            require_instance(PipelineDefinition, other, what, error=TypeError)

            if other.settings not in (self.settings, DEF_EXECUTION_SETTINGS):
                msg = f"{what} may not carry different execution settings. "
                msg += "Call with_execution on the merged pipeline"
                raise InvalidPipelineError(msg)
            elif other.context is not None and other.context is not self.context:
                combined = evolve(self, context=context)
                context = combined._combine_context(other.context, what, "merged")

        flow = self.workflow.with_union(*(other.workflow for other in others))
        return evolve(self, workflow=flow, context=context) if others else self

    def map[R](
        self,
        fn: Callable[[T_co], R] | Callable[Concatenate[T_co, ...], R],
        /,
        *,
        resources: ResourcesLike = (),
        version: CallableVersion = MISSING,
        identity: IdentityModeLike | None = None,
        **kwargs: object,
    ) -> PipelineDefinition[R]:
        """
        Chains ``fn`` as its own node and calls it with each item.

        ``Pipeline.map`` documents the call contract and its errors.

        Raises:
            InvalidPipelineError: If ``identity`` is ``"combine"``, or for any other
                error ``Pipeline.map`` documents.

        Examples:
            >>> from operator import itemgetter
            >>>
            >>> fetch = PipelineDefinition.from_module("fetch")
            >>> definition = fetch.map(itemgetter("title"))
            >>> definition.workflow.outputs["default"]
            Endpoint(node_id='map-1', port='out')

        """
        flow = self._build_callable_workflow(
            fn, resources=resources, version=version, identity=identity, **kwargs
        )
        return PipelineDefinition[R](flow, context=self.context, settings=self.settings)

    def _build_callable_workflow(
        self,
        fn: Func[object],
        /,
        *,
        resources: ResourcesLike = (),
        version: CallableVersion = MISSING,
        identity: IdentityModeLike | None = None,
        **kwargs: object,
    ) -> Workflow:
        """Appends a callable node for ``fn`` to the end of the workflow."""
        flow, name = self.workflow, get_callable_name(fn, "map")
        _kwargs = {"version": version, "identity": identity, "kwargs": kwargs}
        _id = flow.get_node_id(name)
        node = CallableNode(id=_id, name=name, fn=fn, resources=resources, **_kwargs)

        if node.identity is IdentityMode.COMBINE:
            msg = "map calls fn with one item at a time, so identity='combine' does "
            raise InvalidPipelineError(msg + "not apply. Use 'preserve' or 'derive'.")

        return flow.with_nodes(node)

    def __getattr__(self, name: str) -> Func[PipelineDefinition[Item]]:
        """
        Chains a module by attribute. E.g., ``.sort()`` appends the sort module.

        Only built-in modules chain by attribute. Any other name raises
        ``AttributeError``. A registered, stored, or Context-defined module chains with
        ``.pipe(name)``, as does a built-in module named like a ``Pipeline`` method
        (e.g., ``split`` or ``union``).
        """
        return partial(self.pipe, self._require_attribute(name))

    def _require_attribute(self, name: str) -> str:
        """Requires ``name`` to name a built-in module (``AttributeError`` if not)."""
        if name not in BUILTIN_MODULE_IDS:
            raise AttributeError(name)

        return name

    def _combine_context(
        self,
        context: Context | None,
        what: str = "a pipeline on the right of '|'",
        result: str = "composed",
    ) -> Context | None:
        """Combines ``other``'s resources into this pipeline's context."""
        base = resolve_default(self.context, Context())
        resources = {} if context is None else context.resources
        clashes = [k for k, v in resources.items() if base.resources.get(k, v) is not v]

        if context is not None and (context.inputs, context.test) != (None, False):
            msg = f"{what} may provide resources, but not inputs or a test flag; "
            raise InvalidPipelineError(msg + f"give them to the {result} pipeline")
        elif clashes:
            msg = f"both pipelines provide different resources named {sorted(clashes)}"
            raise InvalidPipelineError(msg)
        elif resources:
            _context = evolve(base, _resources={**base.resources, **resources})
        else:
            _context = self.context

        return _context

    def _build_composed_workflow(self, other: PipelineDefinition[object]) -> Workflow:
        """Appends ``other``'s workflow unless it carries execution settings."""
        if other.settings != DEF_EXECUTION_SETTINGS:
            msg = "a pipeline on the right of '|' may not carry execution settings; "
            msg += "call with_execution on the composed pipeline"
            raise InvalidPipelineError(msg)

        return self.workflow.with_workflow(other.workflow)

    def _compose[R](self, other: PipelineDefinition[R]) -> PipelineDefinition[R]:
        """Chains ``other`` after this pipeline and combines their resources."""
        flow = self._build_composed_workflow(other)
        context = self._combine_context(other.context)
        return PipelineDefinition[R](flow, context=context, settings=self.settings)

    def _chain(self, other: object) -> PipelineDefinition[object]:
        """Chains a module name or another pipeline (the dispatch behind ``|``)."""
        if isinstance(other, PipelineDefinition):
            chained = self._compose(other)
        elif isinstance(other, str):
            chained = self.pipe(other)
        elif callable(other):
            msg = "'|' takes a module name or a pipeline, not a function. "
            raise TypeError(msg + "Use .map(fn) to call a function with each item.")
        else:
            chained = NotImplemented

        return chained

    @overload
    def __or__[R](self, other: PipelineDefinition[R]) -> PipelineDefinition[R]: ...
    @overload
    def __or__(self, other: ModuleNameLike) -> PipelineDefinition[Item]: ...
    def __or__(self, other: object) -> PipelineDefinition[object]:
        """
        Chains a module name or another pipeline using ``|``.

        ``Pipeline.__or__`` documents the composition contract and its errors.

        Examples:
            >>> from riko import Transforms
            >>>
            >>> definition = PipelineDefinition.from_module("fetch") | "sort"
            >>> sorted(definition.workflow.nodes)
            ['fetch-1', 'sort-1']
            >>> sort = PipelineDefinition.from_module("sort", conf={"combine": "a"})
            >>> steps = sort | Transforms.REVERSE
            >>> composed = PipelineDefinition.from_module("fetch") | steps
            >>> composed.workflow.index.order
            ('fetch-1', 'sort-1', 'reverse-1')
            >>> dict(composed.workflow.nodes["sort-1"].conf)
            {'combine': 'a'}
            >>> (composed | steps).workflow.index.order
            ('fetch-1', 'sort-1', 'reverse-1', 'sort-2', 'reverse-2')

        """
        return self._chain(other)


__all__ = ["PipelineDefinition"]
