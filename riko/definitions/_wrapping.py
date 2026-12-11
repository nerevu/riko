# vim: sw=4:ts=4:expandtab
"""
Prepares pipe callables' calls and stamps their discovery metadata.

Shared by the execution layer and the module decorators, which both build calls from
plain wrappers.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Unpack, overload

from riko.base._exceptions import RemovedOptionError
from riko.types._frozendict import EMPTY_INPUT_SCHEMAS
from riko.types._wrappers import is_wrapper_meta

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable, Iterator

    from riko.types._frozendict import FrozenInputSchemas
    from riko.types._options import RawCallOptions
    from riko.types._streams import AsyncCascade, Cascade
    from riko.types._wrappers import (
        AsyncModuleWrapper,
        AsyncSplitterWrapper,
        ExtraName,
        Func,
        ModuleWrapper,
        NodeCall,
        PrepareConf,
        PreparedCall,
        Preparer,
        SplitterWrapperOutput,
        SyncModuleWrapper,
        SyncSplitterWrapper,
        WrapperOutput,
    )
    from riko.types.modules import ModuleSubtype, ModuleType

    from ._context import Context

_RETIRED_CALL_OPTION = "mode"
_RETIRED_MODE_HINT = (
    "a pipe only runs. Use describe_module() to read a workflow's input schemas and "
    "dependencies"
)


def _call_plain(
    wrapper: Func[WrapperOutput | SplitterWrapperOutput],
    conf: PrepareConf | None,
    options: RawCallOptions,
    /,
    item: object = None,
    context: Context | None = None,
    **extra: object,
) -> WrapperOutput | SplitterWrapperOutput:
    """Calls ``wrapper`` with its prepared configuration and call options."""
    return wrapper(item, conf=conf, context=context, **options, **extra)


def prepare_call(
    wrapper: Func[WrapperOutput | SplitterWrapperOutput],
    /,
    *_: ExtraName,
    conf: PrepareConf | None = None,
    **options: Unpack[RawCallOptions],
) -> PreparedCall:
    """
    Prepares a pipe's configuration and call options for reuse over many items.

    Calling the return value calls ``wrapper`` with its configuration, call options,
    ``context``, and keyword arguments. Can be pickled whenever ``wrapper`` can.

    Args:
        wrapper: The pipe to call.

        _: The names of the extra inputs delivered with each item. Unused, since
            ``wrapper`` sees each call's keyword arguments itself.

    Keyword Args:
        conf: The module configuration.

        assign (str): The field results are assigned to. Defaults to the module
            name (or ``"content"`` for a source). Ignored when ``emit`` is true.

        emit (bool): Whether to emit results rather than assign them. Defaults to
            the parser's contract.

        field (str): The field whose value is passed to the pipe in place of the
            item.

        count (str): ``"first"`` stops after the first result. ``"all"`` keeps
            every result.

    Returns:
        A call that takes one item at a time.

    Examples:
        >>> def pipe(item=None, conf=None, context=None, **kwargs):
        ...     return iter([{**item, **conf, **kwargs}])
        >>>
        >>> call = prepare_call(pipe, conf={"x": 1}, emit=True)
        >>> list(call({"y": 2}, other="z"))
        [{'y': 2, 'x': 1, 'emit': True, 'other': 'z'}]

    """
    return partial(_call_plain, wrapper, conf, options)


@overload
def build_call(
    pipe: SyncSplitterWrapper,
    *extras: ExtraName,
    conf: PrepareConf | None = None,
    **options: Unpack[RawCallOptions],
) -> NodeCall[Cascade]: ...
@overload
def build_call(
    pipe: AsyncSplitterWrapper,
    *extras: ExtraName,
    conf: PrepareConf | None = None,
    **options: Unpack[RawCallOptions],
) -> NodeCall[AsyncCascade]: ...
@overload
def build_call(
    pipe: SyncModuleWrapper,
    *extras: ExtraName,
    conf: PrepareConf | None = None,
    **options: Unpack[RawCallOptions],
) -> NodeCall[Iterator[object]]: ...
@overload
def build_call(
    pipe: AsyncModuleWrapper,
    *extras: ExtraName,
    conf: PrepareConf | None = None,
    **options: Unpack[RawCallOptions],
) -> NodeCall[AsyncIterator[object]]: ...
def build_call(
    pipe: ModuleWrapper,
    *extras: ExtraName,
    conf: PrepareConf | None = None,
    **options: Unpack[RawCallOptions],
) -> NodeCall[object]:
    """
    Prepares ``pipe``'s configuration and call options once for reuse over many items.

    A pipe callable prepares its own call. A plain callable registered as a module
    carries no ``prepare``, so its configuration and call options are prepared with
    ``prepare_call``.

    Args:
        pipe: The pipe to call.

        extras: The names of the extra inputs delivered with each item. Must be one of:

            - port name: named input stream
            - ``others``: positional streams
            - ``resources``: bound resources
            - ``embed``: a loop's embed
            - ``tee_limits``, ``tee_start_soon``: the run's tee settings, delivered only
              to the built-in ``split``

    Keyword Args:
        conf: The module configuration.

        assign (str): The field results are assigned to. Defaults to the module
            name (or ``"content"`` for a source). Ignored when ``emit`` is true.

        emit (bool): Whether to emit results rather than assign them. Defaults to
            the parser's contract.

        field (str): The field whose value is passed to the pipe in place of the
            item.

        count (str): ``"first"`` stops after the first result. ``"all"`` keeps
            every result.

    Returns:
        A call that takes one item at a time.

    Examples:
        >>> def pipe(item=None, conf=None, context=None, **kwargs):
        ...     return iter([{**item, **conf}])
        >>>
        >>> list(build_call(pipe, conf={"x": 1})({"y": 2}))
        [{'y': 2, 'x': 1}]

    """
    prepare: Preparer | None = getattr(pipe, "prepare", None)

    if prepare is None:
        call = prepare_call(pipe, *extras, conf=conf, **options)
    else:
        call = prepare(*extras, conf=conf, **options)

    return call


def stamp_wrapper_meta(
    target: Func[object],
    *,
    name: str,
    module_type: ModuleType | str,
    subtype: ModuleSubtype,
    subtypes: Iterable[ModuleSubtype],
    pollable: bool,
    loopable: bool,
    is_async: bool,
    parser_positionals: int = 1,
    sequential_inputs: bool = False,
    prepare: Preparer | None = None,
    input_schemas: FrozenInputSchemas | None = EMPTY_INPUT_SCHEMAS,
    dependencies: tuple[str, ...] | None = (),
) -> None:
    """
    Stamps the discovery metadata every pipe callable carries onto ``target``.

    Afterwards ``target`` carries every attribute named in ``WRAPPER_META``, and a
    ``prepare`` that applies configuration and call options for reuse.

    Args:
        target: The callable to annotate in place.

    Keyword Args:
        name: The module name.
        module_type: The module kind, e.g., "processor" (stored as ``type``).
        subtype: The primary module subtype.
        subtypes: Every subtype the module supports.
        pollable: Whether the module can be polled.
        loopable: Whether ``loop`` can embed the module.
        is_async: Whether ``target`` is an ``async_pipe``.

        parser_positionals: How many leading parameters of ``target``'s signature its
            call fills by position (default: 1, the input).

        sequential_inputs: Whether the module reads its input streams one at a time
            (default: False).

        prepare: Prepares a call for reuse over many items. Defaults to preparing
            ``target`` with its configuration and call options (default: None).

        input_schemas: The frozen schemas of the inputs the pipe reads (default: none).

        dependencies: The sorted module and stored-workflow names the pipe runs
            (default: none).

    Examples:
        >>> def pipe(item=None, **kwargs):
        ...     return iter([])
        >>>
        >>> stamp_wrapper_meta(
        ...     pipe,
        ...     name="mine",
        ...     module_type="processor",
        ...     subtype="transformer",
        ...     subtypes=("transformer",),
        ...     pollable=False,
        ...     loopable=True,
        ...     is_async=False,
        ... )
        >>> pipe.type, pipe.is_async, pipe.parser_positionals
        ('processor', False, 1)
        >>> pipe.dependencies
        ()
        >>> list(pipe.prepare(conf={"x": 1})({"y": 2}))
        []

    """
    setattr(target, "name", name)  # noqa: B010
    setattr(target, "type", module_type)  # noqa: B010
    setattr(target, "subtype", subtype)  # noqa: B010
    setattr(target, "subtypes", frozenset(subtypes))  # noqa: B010
    setattr(target, "pollable", pollable)  # noqa: B010
    setattr(target, "loopable", loopable)  # noqa: B010
    setattr(target, "is_async", is_async)  # noqa: B010
    setattr(target, "parser_positionals", parser_positionals)  # noqa: B010
    setattr(target, "sequential_inputs", sequential_inputs)  # noqa: B010
    setattr(target, "input_schemas", input_schemas)  # noqa: B010
    setattr(target, "dependencies", dependencies)  # noqa: B010
    preparer = prepare

    if preparer is None and is_wrapper_meta(target):
        preparer = partial(prepare_call, target)

    setattr(target, "prepare", preparer)  # noqa: B010


def validate_call_keywords(name: str, names: Iterable[str]) -> None:
    """
    Validates that a pipe call's keyword ``names`` leave out the retired ``mode``.

    A pipe only runs. What a workflow reads and runs comes from ``describe_module``.

    Args:
        name: The pipe's module name, used in the error.
        names: The keyword argument names the call supplied.

    Raises:
        RemovedOptionError: When ``names`` includes ``mode`` (a ``TypeError``).

    Examples:
        >>> validate_call_keywords("hash", ["conf"])
        >>> validate_call_keywords("hash", ["mode"])
        Traceback (most recent call last):
        ...
        riko.exceptions.RemovedOptionError: the 'hash' module no longer takes...

    """
    if _RETIRED_CALL_OPTION in names:
        hint = _RETIRED_MODE_HINT
        raise RemovedOptionError(_RETIRED_CALL_OPTION, name=name, hint=hint)
