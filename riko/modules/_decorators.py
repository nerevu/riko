# vim: sw=4:ts=4:expandtab
"""
Provides decorators for creating processor, operator, and splitter pipes.

Examples:
    Basic usage::

        >>> from riko.ext import DynamicConf, processor
        >>>
        >>> @processor
        ... def pipe(item, extraction, objconf, **kwargs) -> int:
        ...     return item * objconf.times
        >>>
        >>> conf = DynamicConf({"times": 2})
        >>> next(pipe({"x": 3}, conf=conf, field="x", assign="doubled"))
        {'x': 3, 'doubled': 6}

"""

from __future__ import annotations

import typing
from collections.abc import AsyncIterable, AsyncIterator, Iterator
from functools import partial, wraps
from itertools import chain, repeat
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Generic,
    Literal,
    NamedTuple,
    TypeVar,
    Unpack,
    overload,
)

from attrs import define, fields_dict

from riko.bado._aiterutils import aauto_close, as_async, async_iter, maybe_aclosing
from riko.bado._concurrent import async_flat_map
from riko.bado._util import amap_values, as_awaitable
from riko.bado.itertools import materialize
from riko.base._dotdict import DotDict
from riko.base._guards import (
    get_async_closer,
    is_async_callable,
    is_known_sequence,
    is_listlike,
    is_mapping,
    is_streamlike,
)
from riko.base._iterutils import auto_close, maybe_closing
from riko.base._logging import get_logger
from riko.base._require_guards import require_from_typed_dict, typed_dict_keys
from riko.definitions._context import Context
from riko.definitions._module_definition import get_callable_name
from riko.definitions._wrapping import stamp_wrapper_meta, validate_call_keywords
from riko.execution._prepared import ExecutionExtras
from riko.parsing.config import get_field, get_skip
from riko.types._enums import BasicCastType, IdentityMode
from riko.types._options import (
    Casted,
    ContextOverrides,
    DecorationOptions,
    Defaults,
    ItemDispatch,
    OperatorDecorationOptions,
    ProcessorDecorationOptions,
    RawCallOptions,
    SplitterDecorationOptions,
    build_require_raw_call_options,
)
from riko.types._pipedef import CountValues, EmbedKwargs
from riko.types._streams import (
    AnyIterable,
    AsyncItemsOrValues,
    AsyncStream,
    AsyncStreamOrValueStream,
    Item,
    ItemOrValue,
    Stream,
    StreamOrValueStream,
)
from riko.types._wrappers import Func, PreparedCall
from riko.types.modules import Conf, OperatorReturnKind, require_conf

from ._assignment import build_assignment, gen_assignments
from ._derive import (
    get_module_subtypes,
    get_qualified_name,
    has_sequential_inputs,
    is_loopable,
)
from ._inference import FIX_HINT, has_unreadable_source, infer_return_kinds
from ._loop import loop_embed_async, loop_embed_sync
from ._prepare import PreparedModule, resolve_and_cast

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator, Iterable
    from logging import Logger

    from riko.coercion._dynamic_conf import DynamicConf
    from riko.types._streams import AsyncCascade, AsyncStreamOf, Cascade
    from riko.types._values import RikoValue
    from riko.types._wrappers import (
        AsyncFunc,
        AsyncOperatorParser,
        AsyncOperatorWrapper,
        AsyncOperatorWrapperInput,
        AsyncOperatorWrapperInternalOutput,
        AsyncOperatorWrapperOutput,
        AsyncPipeTuples,
        AsyncProcessorParser,
        AsyncProcessorWrapper,
        AsyncProcessorWrapperInput,
        AsyncProcessorWrapperInternalOutput,
        AsyncProcessorWrapperOutput,
        AsyncSplitterParser,
        AsyncSplitterWrapper,
        AsyncSplitterWrapperInput,
        AsyncSplitterWrapperOutput,
        AsyncSubPipe,
        AwaitableOperatorParser,
        AwaitableProcessorParser,
        AwaitableSplitterParser,
        ExtraName,
        ItemDispatcher,
        ModuleParser,
        ModuleWrapper,
        OperatorParser,
        OperatorParserOutput,
        OperatorWrapper,
        PipeTuples,
        PrepareConf,
        ProcessorParser,
        ProcessorParserOutput,
        ProcessorWrapper,
        ProcessorWrapperInput,
        SplitterParser,
        SplitterWrapper,
        SplitterWrapperInput,
        SplitterWrapperOutput,
        SyncOperatorParser,
        SyncOperatorWrapper,
        SyncOperatorWrapperInput,
        SyncOperatorWrapperInternalOutput,
        SyncOperatorWrapperOutput,
        SyncPipeTuples,
        SyncProcessorParser,
        SyncProcessorWrapper,
        SyncProcessorWrapperInput,
        SyncProcessorWrapperInternalOutput,
        SyncProcessorWrapperOutput,
        SyncSplitterParser,
        SyncSplitterWrapper,
        SyncSplitterWrapperInput,
        SyncSplitterWrapperOutput,
        SyncSubPipe,
        WrapperOutput,
    )
    from riko.types.modules import ModuleType

logger: Logger = get_logger(__name__)

type AsyncItemProcessor = Callable[
    [ItemOrValue], Awaitable[SyncProcessorWrapperInternalOutput]
]

_SPLITTER_OPTS: frozenset[str] = frozenset(
    SplitterDecorationOptions.__required_keys__
    | SplitterDecorationOptions.__optional_keys__
)

_OPERATOR_OPTS: frozenset[str] = frozenset(
    OperatorDecorationOptions.__required_keys__
    | OperatorDecorationOptions.__optional_keys__
)

_PROCESSOR_OPTS: frozenset[str] = frozenset(
    ProcessorDecorationOptions.__required_keys__
    | ProcessorDecorationOptions.__optional_keys__
)

_CALL_OPTS: frozenset[str] = frozenset().union(*typed_dict_keys(RawCallOptions))
_CONTEXT_OPTS: frozenset[str] = frozenset().union(*typed_dict_keys(ContextOverrides))
_SPLITTER_CALL_OPTS: frozenset[str] = _CALL_OPTS - {"count"}
_PER_ITEM_NAMES: frozenset[str] = frozenset(fields_dict(ExecutionExtras))

_require_call_options = build_require_raw_call_options(error=TypeError)
_require_overrides = require_from_typed_dict(ContextOverrides, error=TypeError)
_require_decoration_options = require_from_typed_dict(
    DecorationOptions, error=TypeError
)


def _resolve_context(
    context: Context | None, **overrides: Unpack[ContextOverrides]
) -> Context:
    """Derives the context a pipe call runs under from the caller's and overrides."""
    base = Context() if context is None else context
    return base.replace(**overrides)


class _AsyncWrapperStream[T]:
    """
    Dual-protocol result of an async ``processor``/``splitter`` wrapper.

    Async-iterating or ``anext``-ing it consumes the wrapped parser's stream item by
    item with no outer await (the default ``async for item in async_pipe(...)`` path).
    Awaiting it runs the parser and returns the whole stream (the advanced
    ``await async_pipe(...)`` path).

    Iteration runs the parser once. Each ``await`` runs it again. Once closed, iterating
    it yields nothing and never runs the parser.

    Attributes:
        make: A thunk that invokes the wrapped parser and returns its awaitable stream.

    """

    __slots__ = ("_agen", "_closed", "_make")

    def __init__(self, make: AsyncFunc[AnyIterable[T]]) -> None:
        self._make = make
        self._agen: AsyncIterator[T] | None = None
        self._closed = False

    def __await__(self) -> Generator[object, None, AnyIterable[T]]:
        return self._make().__await__()

    def __aiter__(self) -> AsyncStreamOf[T]:
        return self

    async def __anext__(self) -> T:
        if self._closed:
            raise StopAsyncIteration
        elif self._agen is None:
            self._agen = as_async(await self._make())

        return await self._agen.__anext__()

    async def aclose(self) -> None:
        """Ends iteration and closes the parser's stream if consumption has started."""
        self._closed = True

        if (closer := get_async_closer(self._agen)) is not None:
            await closer()


class Module[B: bool]:
    """
    Base for the ``processor``/``operator``/``splitter`` pipe decorators.

    Instantiated once per pipe at import time with the author's decoration
    options (``ftype``/``ptype``/``defaults``/…), then called to wrap the parser.
    Subclasses supply the ``parse``/``setup``/``process``/``__call__`` steps that
    turn a parser into a configured pipe; ``prepare`` builds the immutable
    per-call state those steps share.
    """

    _is_async: B
    module_type: ClassVar[ModuleType]
    decoration_options: ClassVar[frozenset[str]]
    call_options: ClassVar[frozenset[str]] = _CALL_OPTS
    context_options: ClassVar[frozenset[str]] = _CONTEXT_OPTS
    call_record: ClassVar[type[_PreparedCall[Module[bool]]]]

    def __new__(cls, *args: object, **kwargs: object) -> object:
        """
        Creates the decorator, or wraps a function when applied bare.

        Applied without parentheses, the decorator wraps the function exactly as
        its called, option-free form does.

        Raises:
            TypeError: When the function to wrap is passed along with decoration
                options.

        """
        pipe = args[0] if args else None

        if callable(pipe) and (len(args) > 1 or kwargs):
            msg = f"@{cls.__name__} takes either the function to wrap or decoration "
            raise TypeError(msg + "options, not both")
        elif callable(pipe):
            wrap = typing.cast("Callable[[Func[object]], ModuleWrapper]", cls())  # noqa: TID251
            result = wrap(pipe)
        else:
            result = super().__new__(cls)

        return result

    @overload
    def __init__(
        self: Module[Literal[True]],
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[True],
        pollable: bool = ...,
        ftype: BasicCastType = ...,
        ptype: BasicCastType = ...,
        **opts: object,
    ) -> None: ...
    @overload
    def __init__(
        self: Module[Literal[False]],
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[False] = ...,
        pollable: bool = ...,
        ftype: BasicCastType = ...,
        ptype: BasicCastType = ...,
        **opts: object,
    ) -> None: ...
    def __init__(
        self,
        defaults: Defaults | None = None,
        *,
        is_async: bool = False,
        pollable: bool = False,
        ftype: BasicCastType = BasicCastType.PASS,
        ptype: BasicCastType = BasicCastType.PASS,
        **opts: object,
    ):
        # Only called once on pipe import
        self.defaults: Defaults = defaults or Defaults()
        self._opts: DecorationOptions = DecorationOptions(ftype=ftype, ptype=ptype)
        self._opts.update(_require_decoration_options(opts))
        self._is_async = is_async  # pyright: ignore[reportAttributeAccessIssue]
        self.pollable: bool = pollable

    @property
    def is_async(self) -> B:
        """Whether this decorator builds an ``async_pipe``."""
        return self._is_async

    def _resolve_is_async(self, pipe: ModuleParser) -> bool:
        """
        Decides whether to build the async wrapper for a parser.

        ``is_async`` marks which interface this is (``pipe`` vs ``async_pipe``),
        not whether the function is async. I.e., a sync ``def async_pipe`` is
        valid. An async parser named ``pipe`` is a contradiction and raises.

        Args:
            pipe: The undecorated parser being wrapped.

        Returns:
            True when the async wrapper should be built.

        Raises:
            TypeError: When a parser named ``pipe`` is async or ``is_async=True``.

        """
        awaitable = is_async_callable(pipe)
        name = getattr(pipe, "__name__", "")
        is_async = self.is_async or awaitable or name == "async_pipe"

        if name == "pipe" and is_async:
            msg = f"{get_qualified_name(pipe)}: 'pipe' must be synchronous but is "
            reason = "an async def" if awaitable else "marked is_async=True"
            raise TypeError(msg + f"{reason}. Name it 'async_pipe' instead.")

        return is_async

    def _set_wrapper_metadata(
        self, wrapper: ModuleWrapper, pipe: ModuleParser, is_async: bool
    ) -> None:
        """
        Stamps discovery metadata onto a finished wrapper.

        Derives and sets the module's name, subtype(s), and loopability from the parser
        and decoration options, and the ``prepare`` that prepares a call for reuse.

        Args:
            wrapper: The wrapper function to annotate.
            pipe: The undecorated parser it wraps.
            is_async: Whether the wrapper is an ``async_pipe``.

        """
        module_type = self.module_type
        subtype, subtypes = get_module_subtypes(pipe, module_type, **self._opts)
        module: str | None = getattr(pipe, "__module__", None)

        if module is None:
            name, builtin_name = get_callable_name(pipe, default="pipe"), ""
        else:
            name = builtin_name = module.rsplit(".", 1)[-1]

        loopable = is_loopable(builtin_name, module_type)

        stamp_wrapper_meta(
            wrapper,
            name=name,
            module_type=module_type,
            subtype=subtype,
            subtypes=subtypes,
            pollable=self.pollable,
            loopable=loopable,
            is_async=is_async,
            sequential_inputs=has_sequential_inputs(builtin_name),
            prepare=partial(self.prepare_call, wrapper),
        )

    def _validate_call_keywords(
        self, wrapper: ModuleWrapper, names: Iterable[str]
    ) -> None:
        """
        Rejects decoration options handed to a module call.

        A decoration option (``skip_if``, ``ftype``, ``extract``, …) is fixed when the
        module is decorated. Passing one to a call or to ``prepare`` would otherwise be
        silently ignored, so it raises instead. So does ``mode``: a pipe only runs, and
        ``describe_module`` reports what a workflow reads and runs.

        Args:
            wrapper: The pipe callable being called.
            names: The keyword argument names the call supplied.

        Raises:
            TypeError: When any name is ``mode`` or a decoration option this decorator
                reads.

        """
        validate_call_keywords(wrapper.name, names)
        fixed = self.decoration_options - self.call_options - self.context_options

        if invalid := sorted(fixed.intersection(names)):
            named = ", ".join(repr(key) for key in invalid)
            msg = f"the {wrapper.name!r} module fixes {named} when it is decorated, "
            raise TypeError(msg + "not with each call")

    def prepare(
        self,
        module_name: str,
        *extras: ExtraName,
        conf: PrepareConf | None = None,
        **options: Unpack[RawCallOptions],
    ) -> PreparedModule[ItemOrValue, object]:
        """
        Builds immutable invocation state for a module call.

        Each call produces fresh state, so concurrent invocations and differing
        call options never overwrite one another.

        Args:
            module_name: The module name.

            extras: The names of the extra inputs delivered with each item: a named
                input stream under its port name, positional streams as ``others``,
                bound resources as ``resources``, and a loop's embed as ``embed``.
                A configuration value naming one is resolved per item.

        Keyword Args:
            conf: The call-time configuration, merged over the module defaults. A key
                case insensitively replaces its default.

            assign (str): The field results are assigned to. Defaults to the module
                name (or ``"content"`` for a source). Ignored when ``emit`` is true.

            emit (bool): Whether to emit results rather than assign them. Defaults to
                the parser's contract.

            field (str): The field whose value is passed to the pipe in place of the
                item.

            count (str): ``"first"`` stops after the first result. ``"all"`` keeps every
                result.

        Returns:
            The immutable ``PreparedModule`` for this call.

        Raises:
            TypeError: If a ``conf`` key is not a string.

        """
        emit, assign = options.get("emit"), options.get("assign")
        def_emit = self._opts.get("emit") if emit is None else emit
        def_assign = self._opts.get("assign") if assign is None else assign
        opts: DecorationOptions = DecorationOptions(self._opts)
        opts.setdefault("objectify", self._opts.get("ptype") != BasicCastType.NONE)

        is_source = False

        if self.module_type == "operator":
            _emit = is_mapping if def_emit is None else def_emit
            _assign = module_name if def_assign is None else def_assign
        else:
            is_source = self._opts.get("ftype") == BasicCastType.NONE
            _emit = (is_source or is_mapping) if def_emit is None else def_emit
            assignment = "content" if is_source else module_name
            _assign = assignment if def_assign is None else def_assign

        given = conf or {}

        if bad := [key for key in given if not isinstance(key, str)]:
            msg = f"the {module_name!r} module's conf keys must be strings, not {bad!r}"
            raise TypeError(msg)

        _conf = require_conf((DotDict(self.defaults) | given).asdict())

        if _emit and assign is not None and not callable(_emit):
            msg = f"Assign is set to {assign} for {module_name} but will be "
            logger.warning(msg + "overridden since emit is True.")

        opts["emit"] = _emit
        opts["assign"] = _assign

        if "count" in options:
            opts["count"] = options["count"]

        return PreparedModule(
            name=module_name,
            conf=_conf,
            opts=opts,
            extras=extras,
            defaults=self.defaults,
        )

    def prepare_call(
        self,
        wrapper: ModuleWrapper,
        /,
        *extras: ExtraName,
        conf: PrepareConf | None = None,
        **options: Unpack[RawCallOptions],
    ) -> PreparedCall:
        """
        Prepares ``wrapper``'s configuration and call options for reuse over many items.

        Every pipe callable exposes this as its ``prepare``. The configuration and call
        options are resolved here. Each item call supplies the ``context`` and any
        secondary input streams, resources, or embed.

        Args:
            wrapper: The pipe callable this decorator built.

            extras: The names of the extra inputs delivered with each item: a named
                input stream under its port name, positional streams as ``others``,
                bound resources as ``resources``, and a loop's embed as ``embed``.

        Keyword Args:
            conf: The module configuration.

            assign (str): The field results are assigned to. Defaults to the module
                name (or ``"content"`` for a source). Ignored when ``emit`` is true.

            emit (bool): Whether to emit results rather than assign them. Defaults to
                the parser's contract.

            field (str): The field whose value is passed to the pipe in place of the
                item.

            count (str): ``"first"`` stops after the first result. ``"all"`` keeps every
                result.

        Returns:
            A call that takes one item (or stream) at a time.

        Raises:
            TypeError: If ``options`` holds a keyword argument that is not a call
                option: a decoration option such as ``skip_if`` or ``ftype`` (which is
                fixed when the module is decorated); a per-item argument such as
                ``others``, ``resources``, ``embed``; a secondary input stream named in
                ``extras``; or any other unknown name.

        Examples:
            >>> from riko.modules.strtransform import pipe
            >>>
            >>> conf = {"rule": {"transform": "upper"}}
            >>> call = pipe.prepare(conf=conf, field="x")
            >>> next(call({"x": "hi"}))
            {'x': 'hi', 'strtransform': 'HI'}

        """
        self._validate_call_keywords(wrapper, options)
        invalid = set(options).difference(self.call_options)
        unknown = invalid.difference(extras, _PER_ITEM_NAMES)
        _require_call_options({k: options[k] for k in unknown})

        if per_item := sorted(invalid):
            named = ", ".join(map(repr, per_item))
            msg = f"the {wrapper.name!r} module takes {named} with each item call, "
            raise TypeError(msg + "not as a call option")

        prepared = self.prepare(wrapper.name, *extras, conf=conf, **options)
        return self.call_record(self, wrapper, prepared, options)

    def _call_direct(
        self,
        wrapper: ModuleWrapper,
        items: object,
        /,
        *,
        conf: Conf | DynamicConf | None,
        context: Context | None,
        **kwargs: object,
    ) -> WrapperOutput | SplitterWrapperOutput:
        """
        Prepares a direct wrapper call and runs it once on ``items``.

        Every keyword name counts as a per-item input when preparing, because a direct
        call cannot differentiate an input port named like a call option (e.g., ``tail``
        uses ``count`` as an input stream).
        """
        self._validate_call_keywords(wrapper, kwargs)
        named = self.call_options | self.context_options
        call_options = {k: kwargs[k] for k in self.call_options.intersection(kwargs)}
        _overrides = {k: kwargs[k] for k in self.context_options.intersection(kwargs)}
        overrides = _require_overrides(_overrides)
        extra = {key: value for key, value in kwargs.items() if key not in named}
        options = _require_call_options(call_options)
        _context = _resolve_context(context, **overrides) if overrides else context
        call = wrapper.prepare(*kwargs, conf=conf, **options)
        return call(items, context=_context, **extra)


@overload
async def _materialize_terminal[T](value: AsyncIterable[T]) -> Iterator[T]: ...
@overload
async def _materialize_terminal[T](value: list[T] | tuple[T, ...]) -> list[T]: ...
@overload
async def _materialize_terminal[T](value: T) -> T: ...
async def _materialize_terminal[T](value: object) -> object:
    """
    Drains an async secondary input stream into a concrete sync iterator.

    A secondary input stream (an async pipeline passed as ``format``/``formatted`` or
    one of ``union``'s ``others``) reaches the synchronous conf-parsing machinery,
    which pulls it with ``next`` or ``chain``. An async iterable cannot satisfy this.

    Args:
        value: A call-time keyword value that may be an async stream, a list or tuple
            of streams, or an ordinary option.

    Returns:
        The value with any async stream drained to an iterator; other values are
        returned unchanged.

    """
    materialized: object

    if isinstance(value, AsyncIterable):
        materialized = await materialize(value)
    elif is_known_sequence(value):
        materialized = [await _materialize_terminal(item) for item in value]
    else:
        materialized = value

    return materialized


def _aprocess_stream[T](
    wrapper: Callable[[T], Awaitable[Iterable[ItemOrValue]]], items: AsyncIterable[T]
) -> AsyncStreamOrValueStream:
    """
    Maps a processor over an async stream lazily and flattens its results.

    Args:
        wrapper: The per-item processor call (returns per-item results).
        items: The async stream of items to process.

    Returns:
        Each result of every item, in stream order.

    """
    return async_flat_map(wrapper, items)


async def _materialize_terminals(**kwargs: object) -> dict[str, object]:
    """
    Drains any async secondary input streams held in call-time keyword arguments.

    The async operator and processor wrappers forward secondary input streams through
    ``**kwargs`` into the synchronous conf-parsing machinery. Each async stream is
    materialized once here so parsing consumes it like its synchronous counterpart.

    Keyword Args:
        kwargs: The passthrough keyword arguments, possibly holding async streams.

    Returns:
        A new mapping with every async secondary input stream drained.

    """
    return await amap_values(_materialize_terminal, kwargs)


def _validate_opts(
    module_type: ModuleType, /, *supported: str, **kwargs: object
) -> None:
    """
    Rejects decoration options a decorator does not read.

    A decoration-time author mistake evaluated once at import: an option a given
    module type never reads (e.g. ``skip_if`` on an operator, the ``count``
    keyword argument on a processor, or a misspelled name) would otherwise be silently
    ignored, so it raises instead.

    Args:
        module_type: The decorator name used in the error message.
        supported: Options this decorator reads at decoration time.

    Keyword Args:
        kwargs: The decoration keyword arguments to validate.

    Raises:
        TypeError: When any unsupported option is present.

    """
    if invalid := sorted(set(kwargs).difference(supported)):
        named = ", ".join(repr(opt) for opt in invalid)
        msg = f"{module_type} modules do not support the {named} option(s); "
        raise TypeError(msg + f"supported options are {', '.join(sorted(supported))}")


class _ProcessorCall(NamedTuple):
    """The state a processor parser call and its result assignment share."""

    input_: DotDict[RikoValue]
    casted: Casted[ItemOrValue, object]
    kwargs: dict[str, object]
    stream_count: CountValues | None


@overload
def _wrap_item(item: ItemOrValue, copy: Literal[True] = ...) -> DotDict[RikoValue]: ...
@overload
def _wrap_item(item: ItemOrValue, copy: bool) -> Item: ...
def _wrap_item(item: ItemOrValue, copy: bool = True) -> Item:
    """
    Wraps a mapping as a ``DotDict`` and any other value under ``"content"``.

    Without ``copy``, a ``DotDict`` passes through as the same object.
    """
    if not copy and isinstance(item, DotDict):
        wrapped: Item = item
    else:
        wrapped = DotDict(item if is_mapping(item) else {"content": item})

    return wrapped


def _build_dispatcher[T, E](
    prepared: PreparedModule[T, E],
    defaults: Defaults,
    field: str | None,
    module: str = "",
) -> ItemDispatcher[T, E]:
    """
    Builds a dispatcher that resolves and casts one item's field and conf.

    Args:
        prepared: The immutable per-call state from ``prepare``.
        defaults: The module's default conf.
        field: Optional field whose value replaces each item.

    Keyword Args:
        module: The module name, used in error messages (default: "").

    Returns:
        A callable taking an item, its options, and extra parser keyword arguments.

    """

    def dispatch(
        item: Item, opts: DecorationOptions, **kwargs: object
    ) -> ItemDispatch[ItemOrValue, E]:
        return resolve_and_cast(
            item,
            opts,
            parsers=prepared.parsers,
            casters=prepared.casters,
            defaults=defaults,
            field=field,
            module=module,
            **kwargs,
        )

    return typing.cast("ItemDispatcher[T, E]", dispatch)  # noqa: TID251


# Declared covariant: inferred variance turns invariant on Python 3.13+, where the
# frozen record gains a ``__replace__`` that takes ``module``.
M_co = TypeVar("M_co", bound=Module[bool], covariant=True)


@define(frozen=True, slots=True)
class _PreparedCall(PreparedCall, Generic[M_co]):  # noqa: UP046
    """
    A prepared module call.

    Attributes:
        module: The decorator that built the wrapper.
        wrapper: The pipe callable being called.
        prepared: The module's prepared call-time state.
        options: The prepared call options.

    """

    module: M_co
    wrapper: ModuleWrapper
    prepared: PreparedModule[ItemOrValue, object]
    options: RawCallOptions

    @property
    def parser(self) -> Func[Any]:
        """The undecorated parser the pipe callable wraps."""
        return vars(self.wrapper)["__wrapped__"]

    @property
    def field(self) -> str | None:
        """The item field whose value the parser receives, else ``None``."""
        return self.options.get("field")

    @property
    def count(self) -> CountValues | None:
        """Whether to keep the first result or all of them, else ``None``."""
        return self.options.get("count")

    @property
    def return_kinds(self) -> frozenset[OperatorReturnKind]:
        """The kinds of value the parser may return."""
        return infer_return_kinds(self.parser)

    @property
    def identity(self) -> IdentityMode | None:
        """How each result's identity relates to its input item, else ``None``."""
        return None


@define(frozen=True, slots=True)
class _PreparedProcessor(_PreparedCall["processor[bool]"]):
    """A processor call prepared once and run once per item."""

    @property
    def identity(self) -> IdentityMode | None:
        """
        How each result's identity relates to its input item, else ``None``.

        An item's emitted stream of results each derive from it. Any other result keeps
        the item's identity. ``None`` when the parser's return kind cannot be inferred.
        """
        kinds = self.return_kinds

        if OperatorReturnKind.UNKNOWN in kinds:
            identity = None
        elif OperatorReturnKind.STREAM in kinds and self.prepared.emit:
            identity = IdentityMode.DERIVE
        else:
            identity = IdentityMode.PRESERVE

        return identity

    def __call__(
        self,
        item: ProcessorWrapperInput | None = None,
        context: Context | None = None,
        **extra: object,
    ) -> SyncProcessorWrapperOutput | AsyncProcessorWrapperOutput:
        if self.wrapper.is_async:
            make = partial(self.arun_item, context, extra, item)
            stream = _AsyncWrapperStream(make)
            result = typing.cast("AsyncProcessorWrapperOutput", stream)  # noqa: TID251
        else:
            output = self.run_item(context, extra, item)
            result = typing.cast("SyncProcessorWrapperOutput", output)  # noqa: TID251

        return result

    def _start(
        self, item: ItemOrValue, context: Context | None, /, **extra: object
    ) -> _ProcessorCall | StreamOrValueStream:
        """Prepares an item for its parser, or passes it through when skipped."""
        module, prepared = self.module, self.prepared
        count, field = self.count, self.field
        input_ = module.normalize_input(item)
        sargs = (prepared, input_, field)
        skwargs = {"count": count, **extra}
        orig_item, casted, skip = module.setup(*sargs, **skwargs)

        if skip:
            args = (input_, orig_item, prepared.assign)
            built = module.process(*args, emit=True, skip=True)
        else:
            _context = _resolve_context(context)
            pkwargs = {"inputs": _context.inputs, "count": count, **extra}
            pkwargs["test"] = _context.test
            built = _ProcessorCall(input_, casted, pkwargs, count)

        return built

    def _finish[O: ItemOrValue](
        self, call: _ProcessorCall, result: ProcessorParserOutput[O]
    ) -> StreamOrValueStream:
        """Assigns or emits a parser's result for a prepared item."""
        emit = self.prepared.resolve_emit(result)
        args = (call.input_, result, self.prepared.assign)
        return self.module.process(*args, emit=emit, count=call.stream_count)

    def run_item(
        self,
        context: Context | None,
        extra: dict[str, object],
        item: SyncProcessorWrapperInput | None,
        /,
    ) -> SyncProcessorWrapperInternalOutput:
        """Runs one item with the call's context and the item's keyword arguments."""
        if is_listlike(item):
            runs = map(self.run_item, repeat(context), repeat(extra), item)
            result = processed = chain.from_iterable(runs)
        else:
            call = self._start(typing.cast("ItemOrValue", item), context, **extra)  # noqa: TID251

            if isinstance(call, _ProcessorCall):
                casted = call.casted
                args = (casted.field, casted.extraction, casted.conf)
                result = self.parser(*args, **call.kwargs)
                processed = self._finish(call, result)
            else:
                result = processed = call

        with maybe_closing(result):
            yield from processed

    async def arun_item(
        self,
        context: Context | None,
        extra: dict[str, object],
        item: ProcessorWrapperInput | None,
        /,
    ) -> AsyncProcessorWrapperInternalOutput:
        """Runs one item asynchronously, as ``run_item`` does."""
        extra = await _materialize_terminals(**extra)
        processed: AsyncProcessorWrapperInternalOutput

        if is_streamlike(item):
            processor = partial(self.arun_item, context, extra)
            run = typing.cast("AsyncItemProcessor", processor)  # noqa: TID251
            processed = _aprocess_stream(run, as_async(item))
        else:
            call = self._start(typing.cast("ItemOrValue", item), context, **extra)  # noqa: TID251

            if isinstance(call, _ProcessorCall):
                casted = call.casted
                args = (casted.field, casted.extraction, casted.conf)
                parsed = self.parser(*args, **call.kwargs)
                stream = await as_awaitable(parsed)
                processed = auto_close(self._finish(call, stream), stream)
            else:
                processed = call

        return processed


@define(frozen=True, slots=True)
class _PreparedOperator(_PreparedCall["operator[bool]"]):
    """An operator call prepared once and run once per stream."""

    @property
    def identity(self) -> IdentityMode | None:
        """
        How each result's identity relates to the items it came from.

        An aggregator combines every item it reads into its result. A composer passes
        items through with their identities.
        """
        is_aggregator = self.wrapper.subtype == "aggregator"
        return IdentityMode.COMBINE if is_aggregator else IdentityMode.PRESERVE

    def normalize_item(self, item: ItemOrValue, /) -> Item:
        """
        Normalizes one input item as the operator reads it.

        A ``DotDict`` passes through as the same object. Any other mapping is wrapped,
        and any other value is placed under ``"content"``.
        """
        return _wrap_item(item, copy=False)

    def __call__(
        self,
        item: AsyncOperatorWrapperInput | None = None,
        context: Context | None = None,
        **extra: object,
    ) -> SyncOperatorWrapperOutput | AsyncOperatorWrapperOutput:
        if self.wrapper.is_async:
            stream = self._agen(item, context, **extra)
            result = typing.cast("AsyncOperatorWrapperOutput", stream)  # noqa: TID251
        else:
            items = typing.cast("SyncOperatorWrapperInput", item)  # noqa: TID251
            _result = self._gen(items, context, **extra)
            result = typing.cast("SyncOperatorWrapperOutput", _result)  # noqa: TID251

        return result

    @property
    def embedded_kwargs(self) -> EmbedKwargs | None:
        """The conf and emit ``loop`` hands its embed, else ``None``."""
        prepared = self.prepared

        if prepared.name == "loop":
            embedded_kwargs = EmbedKwargs(conf=prepared.conf, emit=True)
        else:
            embedded_kwargs = None

        return embedded_kwargs

    def _finish[T: ItemOrValue](
        self, result: OperatorParserOutput[T]
    ) -> StreamOrValueStream:
        """Assigns or emits a parser's result."""
        emit = self.prepared.resolve_emit(result)
        return self.module.process(result, self.prepared.assign, emit=emit)

    def _gen(
        self,
        items: SyncOperatorWrapperInput | None,
        context: Context | None,
        /,
        **kwargs: object,
    ) -> SyncOperatorWrapperInternalOutput:
        _embed = kwargs.pop("embed", None)
        embed = typing.cast("SyncProcessorWrapper | SyncSubPipe | None", _embed)  # noqa: TID251
        prepared = self.prepared
        field, count = self.field, self.count
        input_ = self.module.normalize_input(items)
        _context = _resolve_context(context)
        pkwargs = {"inputs": _context.inputs, "count": count, **kwargs}
        args = (prepared, input_)
        tuples, orig_stream, casted = self.module.setup(*args, field=field, **pkwargs)
        handled, looped, embed_stream = loop_embed_sync(
            embed,
            self.embedded_kwargs,
            _context,
            input_,
            prepared.name,
            field=field,
            assign=prepared.assign,
            emit=bool(prepared.emit),
            count=count,
        )

        if looped or handled:
            processed = embed_stream
        else:
            parser = self.parser
            sync_pipe = typing.cast("SyncOperatorParser[ItemOrValue, object]", parser)  # noqa: TID251
            result = sync_pipe(orig_stream, casted.extraction, tuples, **pkwargs)
            processed = auto_close(self._finish(result), result)

        with maybe_closing(processed):
            yield from processed

    async def _agen(
        self,
        items: AsyncOperatorWrapperInput | None,
        context: Context | None,
        /,
        **extra: object,
    ) -> AsyncOperatorWrapperInternalOutput:
        parser = self.parser
        async_native = is_async_callable(parser)

        if isinstance(items, AsyncIterable):
            # Async-native composers (async def async_pipe, e.g. timeout/send)
            # consume the async stream lazily to bound an infinite Feed. Legacy
            # aggregators reuse the sync parser, which can't iterate async
            # tuples, so materialize the async input here.
            if async_native:
                input_ = self.module.anormalize_input(items)
            else:
                input_ = await materialize(self.module.anormalize_input(items))
        else:
            input_ = self.module.normalize_input(items)

        _embed = extra.pop("embed", None)
        embed = typing.cast("AsyncProcessorWrapper | AsyncSubPipe | None", _embed)  # noqa: TID251
        kwargs = await _materialize_terminals(**extra)
        prepared = self.prepared
        field, count = self.field, self.count
        _context = _resolve_context(context)
        pkwargs = {"inputs": _context.inputs, "count": count, **kwargs}
        args = (prepared, input_)
        tuples, orig_stream, casted = self.module.setup(*args, field=field, **pkwargs)
        handled, looped, embed_stream = loop_embed_async(
            embed,
            self.embedded_kwargs,
            _context,
            input_,
            prepared.name,
            field=field,
            assign=prepared.assign,
            emit=bool(prepared.emit),
            count=count,
        )

        if looped or handled:
            processed = as_async(embed_stream)
        else:
            if async_native:
                args = (orig_stream, casted.extraction, tuples)
                result = await parser(*args, **pkwargs)
            elif isinstance(orig_stream, Iterator) and isinstance(tuples, Iterator):
                result = parser(orig_stream, casted.extraction, tuples, **pkwargs)
            else:
                msg = "Async parser must be async def to parse async iterators"
                raise TypeError(msg)

            processed = async_iter(auto_close(self._finish(result), result))

        async with maybe_aclosing(aauto_close(processed, input_)) as stream:
            async for item in stream:
                yield item


@define(frozen=True, slots=True)
class _PreparedSplitter(_PreparedCall["splitter[bool]"]):
    """A splitter call prepared once and run once per stream."""

    def __call__(
        self,
        item: SplitterWrapperInput | None = None,
        context: Context | None = None,
        **extra: object,
    ) -> SplitterWrapperOutput:
        _context = _resolve_context(context)
        kwargs = {"inputs": _context.inputs, "test": _context.test, **extra}

        if self.wrapper.is_async:
            stream = _AsyncWrapperStream(partial(self._arun, item, kwargs))
            result = typing.cast("AsyncSplitterWrapperOutput", stream)  # noqa: TID251
        elif isinstance(item, AsyncIterable):
            msg = f"the sync {self.prepared.name!r} pipe cannot read an async stream"
            raise TypeError(msg)
        else:
            result = self._run(item, kwargs)

        return result

    def _run(
        self, items: Iterable[Item] | None, kwargs: dict[str, object]
    ) -> SyncSplitterWrapperOutput:
        parser, field = self.parser, self.field
        input_ = self.module.normalize_input(items)
        args = (self.prepared, input_)
        tuples, orig_stream, casted = self.module.setup(*args, field=field, **kwargs)
        cascade: Cascade = parser(orig_stream, casted.extraction, tuples, **kwargs)
        yield from cascade

    async def _arun(
        self, items: SplitterWrapperInput | None, kwargs: dict[str, object]
    ) -> AsyncCascade:
        parser, field = self.parser, self.field

        if isinstance(items, AsyncIterable) and is_async_callable(parser):
            input_ = self.module.anormalize_input(items)
        elif isinstance(items, AsyncIterable):
            # TODO: stream an async input into a sync parser instead of materializing it
            # (owned by the planned removal of whole-source materialization).
            input_ = self.module.normalize_input(await materialize(items))
        else:
            input_ = self.module.normalize_input(items)

        args = (self.prepared, input_)
        tuples, orig_stream, casted = self.module.setup(*args, field=field, **kwargs)
        parsed: Cascade | AsyncCascade | Awaitable[Cascade | AsyncCascade]
        parsed = parser(orig_stream, casted.extraction, tuples, **kwargs)
        result = await as_awaitable(parsed)

        if isinstance(result, AsyncIterator):
            cascade = result
        else:
            cascade = as_async(map(as_async, result))

        return cascade


class processor[B: bool](Module[B]):  # noqa: N801
    """Creates a pipe callable that processes individual items."""

    _is_async: B
    module_type: ClassVar[ModuleType] = "processor"
    decoration_options: ClassVar[frozenset[str]] = _PROCESSOR_OPTS
    call_record: ClassVar[type[_PreparedCall[Module[bool]]]] = _PreparedProcessor

    @overload
    def __new__[I, E, O: ItemOrValue](
        cls, pipe: AwaitableProcessorParser[I, E, O], /
    ) -> AsyncProcessorWrapper: ...
    @overload
    def __new__[I, E, O: ItemOrValue](
        cls, pipe: SyncProcessorParser[I, E, O], /
    ) -> SyncProcessorWrapper: ...
    @overload
    def __new__(
        cls,
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[True],
        **kwargs: object,
    ) -> processor[Literal[True]]: ...
    @overload
    def __new__(
        cls,
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[False] = ...,
        **kwargs: object,
    ) -> processor[Literal[False]]: ...
    def __new__(cls, *args: object, **kwargs: object) -> object:
        return super().__new__(cls, *args, **kwargs)

    @overload
    def __init__(
        self: processor[Literal[True]],
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[True],
        **kwargs: object,
    ) -> None: ...
    @overload
    def __init__(
        self: processor[Literal[False]],
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[False] = ...,
        **kwargs: object,
    ) -> None: ...
    def __init__(self, *args: object, **kwargs: object):
        """
        Configures a sync/async pipe that processes individual items.

        Modules built this way are ``type: processor`` and either
        ``subtype: transformer`` or ``subtype: source`` (a source sets ``ftype`` to
        ``"none"``).

        Keyword arguments such as ``conf`` and ``count`` go to the wrapped pipe, not the
        decorator.

        Args:
            defaults (dict): Default ``conf`` values (default: None).

        Keyword Args:
            is_async (bool): Wraps an async pipe (default: False).

            pollable (bool): Marks the pipe as pollable for discovery (default: False).

            extract (str): Key whose ``conf`` value is passed to the pipe in place of
                ``conf`` (default: None).

            listize (bool): Ensure an ``extract`` value is list-like (default: False).

            objectify (bool): Convert ``conf`` to a ``meza.fntools.Objectify`` instance
                (default: True unless ``ptype`` is ``"none"``).

            ptype (str): Converts ``conf`` items to a type after objectifying. One of
                ``"pass"``, ``"none"``, ``"text"``, ``"int"``, ``"float"``, or
                ``"decimal"``; ``"none"`` disables ``objectify`` (default: "pass").

            field (str): Field whose value is passed to the pipe in place of ``item``
                (default: None).

            ftype (str): Converts the input ``item`` to a type after reading ``field``.
                Same choices as ``ptype``; ``"none"`` enables ``emit`` and marks the
                module a source (default: "pass").

            assign (str): Field the stream is assigned to (default: "content" for a
                source, module name otherwise). Ignored when ``emit`` is true.

            emit (bool): Return the stream as is instead of assigning it. Overrides
                ``assign`` (default: derived from ``ftype``).

            skip_if (callable): Callable taking the ``item`` that returns True to skip
                processing, leaving the original item unchanged (default: None).

        Raises:
            TypeError: When an option the processor does not read is passed, such as
                the operator-only ``embed`` or the ``count`` keyword argument.

        Examples:
            >>> from riko import async_return, run
            >>>
            >>> @processor
            ... def pipe(item, extraction, objconf, **kwargs):
            ...     content = item["content"]
            ...     return f'say "{content}" {objconf.times} times!'
            >>>
            >>> @processor
            ... async def async_pipe(item, extraction, objconf, **kwargs):
            ...     content = await async_return(item["content"])
            ...     return f'say "{content}" {objconf.times} times!'
            >>>
            >>> item = {"content": "hello world"}
            >>> kwargs = {"conf": {"times": "three"}, "assign": "content"}
            >>> next(pipe(item, **kwargs))
            {'content': 'say "hello world" three times!'}
            >>> run(anext, async_pipe(item, **kwargs))
            {'content': 'say "hello world" three times!'}

        """
        _validate_opts(self.module_type, *self.decoration_options, **kwargs)
        super().__init__(*args, **kwargs)  # pyright: ignore[reportAttributeAccessIssue]

    def normalize_input(self, item: ItemOrValue) -> DotDict[RikoValue]:
        """
        Normalizes a single input item into a ``DotDict``.

        ``None`` becomes an empty item (so source modules still fire), a mapping is
        wrapped directly, and any other value is placed under ``"content"``.

        Args:
            item: The raw input item or value.

        Returns:
            The item as a ``DotDict``.

        """
        return DotDict() if item is None else _wrap_item(item)

    def setup[I, E](
        self,
        prepared: PreparedModule[I, E],
        input_: DotDict[RikoValue],
        field: str | None = None,
        **kwargs: object,
    ) -> tuple[ItemOrValue, Casted[I, E] | Casted[ItemOrValue, E], bool]:
        """
        Extracts and casts the input for a processor call.

        Uses the module's precomputed static cast when the conf does not vary per
        item, else parses and casts per call. Also resolves the per-item ``skip``.

        Args:
            prepared: The immutable per-call state from ``prepare``.
            input_: The parsed input item.

        Keyword Args:
            field: Optional field whose value replaces the whole item.
            kwargs: Extra keyword arguments forwarded to parsing.

        Returns:
            The original item, the cast field/extraction/conf, and the skip flag.

        """
        skip = get_skip(input_, skip_if=prepared.opts.get("skip_if"))

        if prepared.static_casted:
            field_func, pre_casted_extract, pre_casted_conf = prepared.static_casted
            field = prepared.opts.get("field", "") if field is None else field
            parsed_field = get_field(input_, field=field)
            casted_field = field_func(parsed_field)
            orig_item = input_
            casted = Casted(casted_field, pre_casted_extract, pre_casted_conf)
        else:
            args = (input_, prepared.opts)
            orig_item, casted = resolve_and_cast(
                *args,
                parsers=prepared.parsers,
                casters=prepared.casters,
                defaults=self.defaults,
                field=field,
                module=prepared.name,
                **kwargs,
            )

        return orig_item, casted, skip

    def process[O: ItemOrValue](
        self,
        input_: DotDict[RikoValue],
        result: ProcessorParserOutput[O],
        assign: str,
        emit: bool = False,
        skip: bool = False,
        count: CountValues | None = None,
    ) -> StreamOrValueStream:
        """
        Assigns a parser's result back into the stream.

        On ``emit`` or ``skip`` the value passes straight through; otherwise the
        result is merged into the item under ``assign``.

        Args:
            input_: The original input item to merge into.
            result: The parser's result.
            assign: The field the result is assigned to.

        Keyword Args:
            emit: Whether to emit the result rather than assign it.
            skip: Whether the item was skipped (passed through unchanged).
            count: Optional stream-count reduction.

        Returns:
            The resulting stream.

        """
        if skip or emit:
            _, processed = build_assignment(result, skip=skip, count=count)
        else:
            one, assignment = build_assignment(result, skip=False, count=count)
            processed = gen_assignments(input_, assignment, assign=assign, one=one)

        return processed

    @overload
    def __call__[I, E, O: ItemOrValue](
        self: processor[Literal[True]], pipe: AsyncProcessorParser[I, E, O]
    ) -> AsyncProcessorWrapper: ...
    @overload
    def __call__[I, E, O: ItemOrValue](
        self: processor[Literal[False]], pipe: AwaitableProcessorParser[I, E, O]
    ) -> AsyncProcessorWrapper: ...
    @overload
    def __call__[I, E, O: ItemOrValue](
        self: processor[Literal[False]], pipe: SyncProcessorParser[I, E, O]
    ) -> SyncProcessorWrapper: ...
    def __call__[I, E, O: ItemOrValue](
        self, pipe: ProcessorParser[I, E, O]
    ) -> ProcessorWrapper:
        """
        Creates a sync or async pipe that processes individual items.

        Args:
            pipe: Parser called with the extracted content and parsed config.

        Returns:
            A pipe callable that takes an item and pipe options.

        Examples:
            >>> from riko import run, is_sync
            >>>
            >>> opts = {
            ...     "ftype": "text", "extract": "times", "listize": True,
            ...     "emit": True, "field": "content", "objectify": False
            ... }
            >>> wrapper = processor(**opts)
            >>> item = {"content": "hello world"}
            >>> kwargs = {"conf": {"times": "three"}, "assign": "content"}
            >>>
            >>> def pipe(content, times, objconf, **kwargs):
            ...     return f'say "{content}" {times[0]} times!'
            >>>
            >>> wrapped_pipe = wrapper(pipe)
            >>> next(wrapped_pipe(item, **kwargs))
            'say "hello world" three times!'
            >>> async_wrapper = processor(is_async=True, **opts)
            >>>
            >>> def async_pipe(content, times, objconf, **kwargs):
            ...     return f'say "{content}" {times[0]} times!'
            >>>
            >>> wrapped_async_pipe = async_wrapper(async_pipe)
            >>>
            >>> async def main():
            ...     result = await wrapped_async_pipe(item, **kwargs)
            ...     print(next(result))
            >>>
            >>> if is_sync:
            ...     print('say "hello world" three times!')
            ... else:
            ...     run(main)
            say "hello world" three times!

        """

        def async_wrapper(
            item: AsyncProcessorWrapperInput | None = None,
            conf: Conf | DynamicConf | None = None,
            context: Context | None = None,
            **kwargs: object,
        ) -> AsyncProcessorWrapperOutput:
            args = (wrapper, item)
            output = self._call_direct(*args, conf=conf, context=context, **kwargs)
            return typing.cast("AsyncProcessorWrapperOutput", output)  # noqa: TID251

        def sync_wrapper(
            item: SyncProcessorWrapperInput | None = None,
            conf: Conf | DynamicConf | None = None,
            context: Context | None = None,
            **kwargs: object,
        ) -> SyncProcessorWrapperInternalOutput:
            args = (wrapper, item)
            output = self._call_direct(*args, conf=conf, context=context, **kwargs)
            yield from typing.cast("SyncProcessorWrapperInternalOutput", output)  # noqa: TID251

        if has_unreadable_source(pipe):
            msg = f"Could not infer return kind for {get_qualified_name(pipe)}: source "
            msg += f"could not be read. Each result gets a new identity. {FIX_HINT}"
            logger.warning(msg)

        is_async = self._resolve_is_async(pipe)
        _wrapper = wraps(pipe)(async_wrapper if is_async else sync_wrapper)
        wrapper = typing.cast("ProcessorWrapper", _wrapper)  # noqa: TID251
        self._set_wrapper_metadata(wrapper, pipe, is_async)
        return wrapper


class operator[B: bool](Module[B]):  # noqa: N801
    """Creates a pipe callable that processes an entire stream."""

    _is_async: B
    module_type: ClassVar[ModuleType] = "operator"
    decoration_options: ClassVar[frozenset[str]] = _OPERATOR_OPTS
    call_record: ClassVar[type[_PreparedCall[Module[bool]]]] = _PreparedOperator

    @overload
    def __new__[T: ItemOrValue, E](
        cls, pipe: AwaitableOperatorParser[T, E], /
    ) -> AsyncOperatorWrapper: ...
    @overload
    def __new__[T: ItemOrValue, E](
        cls, pipe: SyncOperatorParser[T, E], /
    ) -> SyncOperatorWrapper: ...
    @overload
    def __new__(
        cls,
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[True],
        **kwargs: object,
    ) -> operator[Literal[True]]: ...
    @overload
    def __new__(
        cls,
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[False] = ...,
        **kwargs: object,
    ) -> operator[Literal[False]]: ...
    def __new__(cls, *args: object, **kwargs: object) -> object:
        return super().__new__(cls, *args, **kwargs)

    @overload
    def __init__(
        self: operator[Literal[True]],
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[True],
        **kwargs: object,
    ) -> None: ...
    @overload
    def __init__(
        self: operator[Literal[False]],
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[False] = ...,
        **kwargs: object,
    ) -> None: ...
    def __init__(self, *args: object, **kwargs: object):
        """
        Configures a sync/async pipe that processes an entire stream.

        Keyword arguments such as ``conf``, ``count``, and ``embed`` go to the wrapped
        pipe, not the decorator.

        Args:
            defaults (dict): Default ``conf`` values (default: None).

        Keyword Args:
            is_async (bool): Wraps an async pipe (default: False).

            pollable (bool): Marks the pipe as pollable for discovery (default: False).

            extract (str): Key whose ``conf`` values are passed to the pipe in place of
                ``conf`` (default: None).

            listize (bool): Ensure an ``extract`` value is list-like (default: False).

            objectify (bool): Convert ``conf`` to a ``meza.fntools.Objectify`` instance
                (default: True unless ``ptype`` is ``"none"``).

            ptype (str): Converts ``conf`` items to a type after objectifying. One of
                ``"pass"``, ``"none"``, ``"text"``, ``"int"``, ``"float"``, or
                ``"decimal"``; ``"none"`` disables ``objectify`` (default: "pass").

            field (str): Field whose values are passed to the pipe in place of ``items``
                (default: None).

            ftype (str): Converts the input ``items`` to a type after reading ``field``.
                Same choices as ``ptype`` (default: "pass").

            assign (str): Field the stream is assigned to (default: the module name).
                Ignored when ``emit`` is true.

            emit (bool): Return the stream as is instead of assigning it. Overrides
                ``assign`` (default: derived from ``ftype``).

        Raises:
            TypeError: When an option the operator does not read is passed, such as the
                processor-only ``skip_if`` or the ``embed`` keyword argument.

        Examples:
            >>> from riko import async_return, is_sync, run
            >>>
            >>> @operator(emit=False)
            ... def pipe1(stream, objconf, tuples, **kwargs):
            ...     for item, objconf in tuples:
            ...         s = 'say "{content}" {0} times!'
            ...         yield s.format(objconf.times, **item)
            >>>
            >>> @operator(emit=False)
            ... def pipe2(stream, objconf, tuples, **kwargs):
            ...     return sum(len(item["content"].split()) for item in stream)
            >>>
            >>> @operator(emit=False)
            ... async def async_pipe1(stream, objconf, tuples, **kwargs):
            ...     item, objconf = next(tuples)
            ...     content = await async_return(item["content"])
            ...     return f'say "{content}" {objconf.times} times!'

            # Explicit is_async=True needed since async_pipe2 is not named async_pipe
            # and it is not an async function
            >>> @operator(is_async=True, emit=False)
            ... def async_pipe2(stream, objconf, tuples, **kwargs):
            ...     return sum(len(item["content"].split()) for item in stream)
            >>>
            >>> items = [{"content": "hello world"}, {"content": "bye world"}]
            >>> conf = {"times": "three"}
            >>> kwargs = {"conf": conf, "assign": "content", "emit": False}
            >>> next(pipe1(items, **kwargs))
            {'content': 'say "hello world" three times!'}
            >>> next(pipe2(items, **kwargs))
            {'content': 4}
            >>>
            >>> async def main():
            ...     r1 = async_pipe1(items, **kwargs)
            ...     print(await anext(r1))
            ...     r2 = async_pipe2(items, **kwargs)
            ...     print(await anext(r2))
            >>>
            >>> if is_sync:
            ...     {"content": 'say "hello world" three times!'}
            ...     {"content": 4}
            ... else:
            ...     run(main)
            {'content': 'say "hello world" three times!'}
            {'content': 4}

        """
        _validate_opts(self.module_type, *self.decoration_options, **kwargs)
        super().__init__(*args, **kwargs)  # pyright: ignore[reportAttributeAccessIssue]

    def normalize_input(self, items: SyncOperatorWrapperInput | None = None) -> Stream:
        """
        Normalizes a sync input stream into ``DotDict`` items.

        A ``DotDict`` passes through as the same object. A pass-through operator yields
        the items it received. Any other mapping is wrapped. A non-mapping element is
        placed under ``"content"``, and an empty or ``None`` input yields nothing.

        Keyword Args:
            items: The input items, if any.

        Yields:
            Each input element as a ``DotDict``.

        """
        if items is None:
            items = []

        return map(_wrap_item, items, repeat(False))

    async def anormalize_input(self, items: AsyncItemsOrValues) -> AsyncStream:
        """
        Normalizes an async input stream into ``DotDict`` items.

        The async counterpart of ``normalize_input``. A missing input takes the sync
        path, so this never receives ``None``.

        Args:
            items: The async input items.

        Yields:
            Each input element as a ``DotDict``.

        """
        async for item in items:
            yield _wrap_item(item, copy=False)

    @overload
    def setup[T, E](
        self,
        prepared: PreparedModule[T, E],
        input_: Stream,
        field: str | None = ...,
        **kwargs: object,
    ) -> tuple[SyncPipeTuples, Stream, Casted[Item, E] | Casted[T, E]]: ...
    @overload
    def setup[T, E](
        self,
        prepared: PreparedModule[T, E],
        input_: AsyncStream,
        field: str | None = ...,
        **kwargs: object,
    ) -> tuple[AsyncPipeTuples, AsyncStream, Casted[Item, E] | Casted[T, E]]: ...
    @overload
    def setup[T, E](
        self,
        prepared: PreparedModule[T, E],
        input_: Stream | AsyncStream,
        field: str | None = ...,
        **kwargs: object,
    ) -> tuple[PipeTuples, Stream | AsyncStream, Casted[Item, E] | Casted[T, E]]: ...
    def setup[T, E](
        self,
        prepared: PreparedModule[T, E],
        input_: Stream | AsyncStream,
        field: str | None = None,
        **kwargs: object,
    ) -> tuple[PipeTuples, Stream | AsyncStream, Casted[Item, E] | Casted[T, E]]:
        """
        Builds the per-item tuples and original stream for an operator call.

        The two returned iterators are lazy views over one shared input: a parser reads
        whichever it needs, never both. ``tuples`` pairs each item with its own config
        (``(item, objconf)``) and serves a parser that reads config per item;
        ``orig_stream`` is just the items and serves a parser that applies one config
        to the whole stream (it may also carry secondary input streams). The
        precomputed static cast is reused when the config does not vary per item.

        Args:
            prepared: The immutable per-call state from ``prepare``.
            input_: The parsed sync or async input stream.

        Keyword Args:
            field: Optional field whose value replaces each item.
            kwargs: Extra keyword arguments forwarded to parsing.

        Returns:
            The per-item tuples, the original stream, and the cast extraction/conf.

        """
        if prepared.static_casted:
            _, pre_casted_extract, pre_casted_conf = prepared.static_casted
            objconf = pre_casted_conf
            casted = Casted[Item, E](DotDict(), pre_casted_extract, pre_casted_conf)
            orig_stream = input_

            if isinstance(input_, AsyncIterator):
                tuples = ((item, objconf) async for item in input_)
            else:
                tuples = ((item, objconf) for item in input_)
        else:
            # Parses conf that can vary per item. Can't handle secondary input streams
            dispatcher = _build_dispatcher(
                prepared, self.defaults, field, module=prepared.name
            )

            # - operators can't skip items
            # - purposely setting both tuples and orig_stream to maps of the same
            #   iterable since only one is intended to be used at any given time
            # - `tuples` is an iterator of tuples of the item and full objconf
            # - orig_stream parses conf that doesn't vary per item; may hold input
            if isinstance(input_, AsyncIterator):
                adispatches = (dispatcher(item, prepared.opts) async for item in input_)
                tuples = ((d.item, d.casted.conf) async for d in adispatches)
                orig_stream = (d.item async for d in adispatches)
            else:
                dispatches = (dispatcher(item, prepared.opts) for item in input_)
                tuples = ((d.item, d.casted.conf) for d in dispatches)
                orig_stream = (d.item for d in dispatches)

            casted = dispatcher(DotDict(), prepared.opts, **kwargs).casted

        return (tuples, orig_stream, casted)

    def process[T: ItemOrValue](
        self, result: OperatorParserOutput[T], assign: str, emit: bool = False
    ) -> StreamOrValueStream:
        """
        Assigns an operator parser's result into a single-item stream.

        Operators nest: on ``emit`` the value passes through, otherwise it is
        assigned under ``assign`` into a fresh empty item (never merged).

        Args:
            result: The parser's result.
            assign: The field the result is assigned to.

        Keyword Args:
            emit: Whether to emit the result rather than assign it.

        Returns:
            The resulting stream.

        """
        one, assignment = build_assignment(result, skip=False)

        if emit:
            processed = assignment
        else:
            processed = gen_assignments(DotDict(), assignment, assign=assign, one=one)

        return processed

    @overload
    def __call__[T: ItemOrValue, E](
        self: operator[Literal[True]], pipe: AsyncOperatorParser[T, E]
    ) -> AsyncOperatorWrapper: ...
    @overload
    def __call__[T: ItemOrValue, E](
        self: operator[Literal[False]], pipe: AwaitableOperatorParser[T, E]
    ) -> AsyncOperatorWrapper: ...
    @overload
    def __call__[T: ItemOrValue, E](
        self: operator[Literal[False]], pipe: SyncOperatorParser[T, E]
    ) -> SyncOperatorWrapper: ...
    def __call__[T: ItemOrValue, E](
        self, pipe: OperatorParser[T, E]
    ) -> OperatorWrapper:
        """
        Creates a sync or async pipe that processes an entire stream.

        Args:
            pipe: Parser called with the stream, parsed config, and tuples.

        Returns:
            A pipe callable that takes a stream and pipe options.

        Examples:
            >>> from riko import run, is_sync
            >>>
            >>> opts = {
            ...     "ftype": "text", "extract": "times", "listize": True,
            ...     "field": "content", "objectify": False
            ... }
            >>> wrapper = operator(**opts)
            >>> items = [{"content": "hello world"}, {"content": "bye world"}]
            >>> conf = {"times": "three"}
            >>> kwargs = {"conf": conf, "assign": "content", "emit": False}
            >>>
            >>> def pipe1(stream, times, tuples, **kwargs):
            ...     for content, objconf in tuples:
            ...         yield 'say "{content}" {0} times!'.format(*times, **content)
            >>>
            >>> wrapped_pipe1 = wrapper(pipe1)
            >>> next(wrapped_pipe1(items, **kwargs))
            {'content': 'say "hello world" three times!'}
            >>>
            >>> def pipe2(stream, objconf, tuples, **kwargs):
            ...     return sum(len(item["content"].split()) for item in stream)
            >>>
            >>> wrapped_pipe2 = wrapper(pipe2)
            >>> next(wrapped_pipe2(items, **kwargs))
            {'content': 4}
            >>> async_wrapper = operator(is_async=True, **opts)
            >>>
            >>> def async_pipe1(stream, times, tuples, **kwargs):
            ...     for content, objconf in tuples:
            ...         yield 'say "{content}" {0} times!'.format(*times, **content)
            >>>
            >>> async def async_pipe2(stream, objconf, tuples, **kwargs):
            ...     return sum(len(item["content"].split()) for item in stream)
            >>>
            >>> wrapped_async_pipe1 = async_wrapper(async_pipe1)
            >>> wrapped_async_pipe2 = async_wrapper(async_pipe2)
            >>>
            >>> async def main():
            ...     r1 = wrapped_async_pipe1(items, **kwargs)
            ...     print(await anext(r1))
            ...     r2 = wrapped_async_pipe2(items, **kwargs)
            ...     print(await anext(r2))
            >>>
            >>> if is_sync:
            ...     {"content": 'say "hello world" three times!'}
            ...     {"content": 4}
            ... else:
            ...     run(main)
            {'content': 'say "hello world" three times!'}
            {'content': 4}

        """

        async def async_wrapper(
            items: AsyncOperatorWrapperInput | None = None,
            conf: Conf | DynamicConf | None = None,
            context: Context | None = None,
            **kwargs: object,
        ) -> AsyncOperatorWrapperInternalOutput:
            args = (wrapper, items)
            output = self._call_direct(*args, conf=conf, context=context, **kwargs)
            stream = typing.cast("AsyncOperatorWrapperInternalOutput", output)  # noqa: TID251

            async with maybe_aclosing(stream):
                async for item in stream:
                    yield item

        def sync_wrapper(
            items: SyncOperatorWrapperInput | None = None,
            conf: Conf | DynamicConf | None = None,
            context: Context | None = None,
            **kwargs: object,
        ) -> SyncOperatorWrapperInternalOutput:
            args = (wrapper, items)
            output = self._call_direct(*args, conf=conf, context=context, **kwargs)
            yield from typing.cast("SyncOperatorWrapperInternalOutput", output)  # noqa: TID251

        is_async = self._resolve_is_async(pipe)
        _wrapper = wraps(pipe)(async_wrapper if is_async else sync_wrapper)
        wrapper = typing.cast("OperatorWrapper", _wrapper)  # noqa: TID251
        self._set_wrapper_metadata(wrapper, pipe, is_async)
        return wrapper


class splitter[B: bool](Module[B]):  # noqa: N801
    """Creates a pipe callable that splits a stream into multiple streams."""

    _is_async: B
    module_type: ClassVar[ModuleType] = "splitter"
    decoration_options: ClassVar[frozenset[str]] = _SPLITTER_OPTS
    call_options: ClassVar[frozenset[str]] = _SPLITTER_CALL_OPTS
    call_record: ClassVar[type[_PreparedCall[Module[bool]]]] = _PreparedSplitter

    @overload
    def __new__[E](
        cls, pipe: AwaitableSplitterParser[E], /
    ) -> AsyncSplitterWrapper: ...
    @overload
    def __new__[E](cls, pipe: SyncSplitterParser[E], /) -> SyncSplitterWrapper: ...
    @overload
    def __new__(
        cls,
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[True],
        **kwargs: object,
    ) -> splitter[Literal[True]]: ...
    @overload
    def __new__(
        cls,
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[False] = ...,
        **kwargs: object,
    ) -> splitter[Literal[False]]: ...
    def __new__(cls, *args: object, **kwargs: object) -> object:
        return super().__new__(cls, *args, **kwargs)

    @overload
    def __init__(
        self: splitter[Literal[True]],
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[True],
        **kwargs: object,
    ) -> None: ...
    @overload
    def __init__(
        self: splitter[Literal[False]],
        defaults: Defaults | None = ...,
        *,
        is_async: Literal[False] = ...,
        **kwargs: object,
    ) -> None: ...
    def __init__(self, *args: object, **kwargs: object):
        """
        Configures a sync/async pipe that splits a stream into copies.

        Keyword arguments such as ``conf`` go to the wrapped pipe, not the decorator.

        A workflow plan derives the node's output ports (``out``, ``out:1``, ...) from
        its ``splits`` conf. It creates two when omitted, and rejects a run whose pipe
        yields a different number of streams. A pipe that sizes its output from ``conf``
        reads that same key.

        Args:
            defaults (dict): Default ``conf`` values (default: None).

        Keyword Args:
            is_async (bool): Wraps an async pipe (default: False).

            extract (str): Key whose ``conf`` value is passed to the pipe in place of
                ``conf`` (default: None).

            listize (bool): Ensure an ``extract`` value is list-like (default: False).

            objectify (bool): Convert ``conf`` to a ``meza.fntools.Objectify`` instance
                (default: True unless ``ptype`` is ``"none"``).

            ptype (str): Converts ``conf`` items to a type after objectifying (default:
                "pass").

            field (str): Field whose value is passed to the pipe in place of ``items``
                (default: None).

            ftype (str): Converts the input ``items`` to a type after reading ``field``
                (default: "pass").

            assign (str): Field the streams are assigned to (default: the module name).

        Raises:
            TypeError: When an option the splitter does not read is passed, such as the
                processor/operator-only ``pollable``, ``emit``, or ``skip_if``, or the
                ``count`` or ``embed`` keyword argument.

        Examples:
            >>> @splitter(objectify=False)
            ... def pipe(stream, objconf, tuples, **kwargs):
            ...     items = list(stream)
            ...     return iter([iter(items), iter(items)])
            >>>
            >>> s1, s2 = pipe([{"x": 1}, {"x": 2}])
            >>> next(s1)
            {'x': 1}

        """
        _validate_opts(self.module_type, *self.decoration_options, **kwargs)
        super().__init__(*args, **kwargs)  # pyright: ignore[reportAttributeAccessIssue]

    def normalize_input(self, items: Iterable[Item] | None = None) -> Stream:
        """
        Normalizes an input stream into ``DotDict`` items.

        Non-mapping elements are placed under ``"content"``. an empty or ``None`` input
        yields nothing.

        Keyword Args:
            items: The input items, if any.

        Yields:
            Each input element as a ``DotDict``.

        """
        if items is not None:
            for item in items:
                yield _wrap_item(item)

    async def anormalize_input(self, items: AsyncIterable[Item]) -> AsyncStream:
        """
        Normalizes an async input stream into ``DotDict`` items.

        The async counterpart of ``normalize_input``. A missing input takes the sync
        path, so this never receives ``None``.

        Args:
            items: The async input items.

        Yields:
            Each input element as a ``DotDict``.

        """
        async for item in items:
            yield _wrap_item(item)

    @overload
    def setup[T, E](
        self,
        prepared: PreparedModule[T, E],
        input_: Stream,
        field: str | None = ...,
        **kwargs: object,
    ) -> tuple[SyncPipeTuples, Stream, Casted[T, E]]: ...
    @overload
    def setup[T, E](
        self,
        prepared: PreparedModule[T, E],
        input_: AsyncStream,
        field: str | None = ...,
        **kwargs: object,
    ) -> tuple[AsyncPipeTuples, AsyncStream, Casted[T, E]]: ...
    @overload
    def setup[T, E](
        self,
        prepared: PreparedModule[T, E],
        input_: Stream | AsyncStream,
        field: str | None = ...,
        **kwargs: object,
    ) -> tuple[PipeTuples, Stream | AsyncStream, Casted[T, E]]: ...
    def setup[T, E](
        self,
        prepared: PreparedModule[T, E],
        input_: Stream | AsyncStream,
        field: str | None = None,
        **kwargs: object,
    ) -> tuple[PipeTuples, Stream | AsyncStream, Casted[T, E]]:
        """
        Builds the per-item tuples and original stream for a splitter call.

        The two returned iterators are lazy views over one shared input: a parser reads
        whichever it needs, never both. ``tuples`` pairs each item with its own config
        (``(item, objconf)``) and serves a parser that reads config per item.
        ``orig_stream`` is just the items, and serves a parser that applies one config
        to the whole stream.

        Async input streams are not yet dispatched per item: each pairs with the static
        conf, so per-item conf and ``field`` are not resolved.

        Args:
            prepared: The immutable per-call state from ``prepare``.
            input_: The sync or async input stream.

        Keyword Args:
            field: Optional field whose value replaces each item.
            kwargs: Extra keyword arguments forwarded to parsing.

        Returns:
            The per-item tuples, the original stream, and the cast extraction/conf.

        """
        dispatcher = _build_dispatcher(prepared, self.defaults, field)
        casted = dispatcher(DotDict(), prepared.opts, **kwargs).casted

        if isinstance(input_, AsyncIterator):
            # TODO: dispatch each async item like the sync branch (owned by the planned
            # shared operator/splitter input views).
            tuples = ((item, casted.conf) async for item in input_)
            orig_stream = input_
        else:
            dispatches = (dispatcher(item, prepared.opts) for item in input_)
            tuples = ((d.item, d.casted.conf) for d in dispatches)
            orig_stream = (d.item for d in dispatches)

        return (tuples, orig_stream, casted)

    @overload
    def __call__[E](
        self: splitter[Literal[True]], pipe: AsyncSplitterParser[E]
    ) -> AsyncSplitterWrapper: ...
    @overload
    def __call__[E](
        self: splitter[Literal[False]], pipe: AwaitableSplitterParser[E]
    ) -> AsyncSplitterWrapper: ...
    @overload
    def __call__[E](
        self: splitter[Literal[False]], pipe: SyncSplitterParser[E]
    ) -> SyncSplitterWrapper: ...
    def __call__[E](self, pipe: SplitterParser[E]) -> SplitterWrapper:
        """
        Creates a sync or async pipe that splits a stream into copies.

        Args:
            pipe: Parser called with the stream, parsed config, and tuples;
                returns an iterable of streams.

        Returns:
            A pipe callable that takes a stream and returns multiple streams.

        Examples:
            >>> wrapper = splitter(objectify=False)
            >>>
            >>> def pipe(stream, objconf, tuples, **kwargs):
            ...     items = list(stream)
            ...     return iter([iter(items), iter(items)])
            >>>
            >>> wrapped_pipe = wrapper(pipe)
            >>> s1, s2 = wrapped_pipe([{"x": 1}, {"x": 2}])
            >>> next(s1)
            {'x': 1}

        """

        def async_wrapper(
            items: AsyncSplitterWrapperInput | None = None,
            conf: Conf | DynamicConf | None = None,
            context: Context | None = None,
            **kwargs: object,
        ) -> AsyncSplitterWrapperOutput:
            args = (wrapper, items)
            output = self._call_direct(*args, conf=conf, context=context, **kwargs)
            return typing.cast("AsyncSplitterWrapperOutput", output)  # noqa: TID251

        def sync_wrapper(
            items: SyncSplitterWrapperInput | None = None,
            conf: Conf | DynamicConf | None = None,
            context: Context | None = None,
            **kwargs: object,
        ) -> SyncSplitterWrapperOutput:
            args = (wrapper, items)
            output = self._call_direct(*args, conf=conf, context=context, **kwargs)
            yield from typing.cast("SyncSplitterWrapperOutput", output)  # noqa: TID251

        is_async = self._resolve_is_async(pipe)
        _wrapper = wraps(pipe)(async_wrapper if is_async else sync_wrapper)
        wrapper = typing.cast("SplitterWrapper", _wrapper)  # noqa: TID251
        self._set_wrapper_metadata(wrapper, pipe, is_async)
        return wrapper


def takes_tee[W: SyncSplitterWrapper | AsyncSplitterWrapper](wrapper: W) -> W:
    """
    Marks a built-in splitter as taking a run's tee settings.

    A run passes a marked splitter its tee settings as ``tee_limits`` and
    ``tee_start_soon``.

    Args:
        wrapper: A ``splitter`` pipe callable.

    Returns:
        A marked version of the same ``splitter``.

    """
    vars(wrapper)["takes_tee"] = True
    return wrapper
