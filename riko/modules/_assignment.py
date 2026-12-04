# vim: sw=4:ts=4:expandtab
"""Handles loop embed binding and item assignment."""

from __future__ import annotations

import typing
from collections.abc import Awaitable, Callable, Iterator
from functools import partial
from itertools import islice
from typing import TYPE_CHECKING, overload

from riko.base._logging import get_logger
from riko.base._sentinels import MISSING, is_missing_type
from riko.definitions._wrapping import build_call
from riko.parsing._dotdict import DotDict
from riko.types._wrappers import RunsItems

if TYPE_CHECKING:
    from logging import Logger

    from riko.definitions._context import Context
    from riko.types._options import RawCallOptions
    from riko.types._pipedef import CountValues, EmbedKwargs
    from riko.types._scalars import PrimitiveValue
    from riko.types._streams import (
        AsyncStream,
        Item,
        ItemLike,
        ItemOrValue,
        ItemValue,
        Stream,
        StreamOrValueStream,
        ValueStream,
    )
    from riko.types._values import RikoValue
    from riko.types._wrappers import (
        AsyncProcessorWrapper,
        AsyncSubPipe,
        OperatorParserOutput,
        ProcessorWrapper,
        ProcessorWrapperInput,
        SubPipe,
        SyncProcessorWrapper,
        SyncSubPipe,
    )

logger: Logger = get_logger(__name__)

type SyncEmbedder = Callable[[ProcessorWrapperInput], Stream]
type AsyncEmbedder = Callable[
    [ProcessorWrapperInput], Awaitable[Stream | AsyncStream] | Stream
]


@overload
def bind_subpipe(
    embed: SyncProcessorWrapper | SyncSubPipe,
    context: Context,
    embedded_kwargs: EmbedKwargs | None = ...,
    field: str | None = ...,
    *,
    host_is_async: bool = ...,
) -> SyncEmbedder: ...
@overload
def bind_subpipe(
    embed: AsyncProcessorWrapper | AsyncSubPipe,
    context: Context,
    embedded_kwargs: EmbedKwargs | None = ...,
    field: str | None = ...,
    *,
    host_is_async: bool = ...,
) -> AsyncEmbedder: ...
def bind_subpipe(
    embed: ProcessorWrapper | SubPipe,
    context: Context,
    embedded_kwargs: EmbedKwargs | None = None,
    field: str | None = None,
    *,
    host_is_async: bool = False,
) -> SyncEmbedder | AsyncEmbedder:
    if embedded_kwargs and "field" in embedded_kwargs:
        embed_field = embedded_kwargs["field"]

        if embed_field and field is not None and embed_field != field:
            logger.warning(f"Loop {field=} overrides {embed_field=}.")
            embedded_kwargs["field"] = field

        kwargs: EmbedKwargs = {**embedded_kwargs}
    elif embedded_kwargs and field is not None:
        kwargs = {**embedded_kwargs, "field": field}
    elif embedded_kwargs:
        kwargs = {**embedded_kwargs}
    elif field:
        kwargs = {"field": field}
    else:
        kwargs = {}

    options: RawCallOptions = {}

    if "field" in kwargs:
        options["field"] = kwargs["field"]

    if "emit" in kwargs:
        options["emit"] = kwargs["emit"]

    call = build_call(embed, conf=kwargs.get("conf"), **options)

    if isinstance(call, RunsItems) and (host_is_async or not embed.is_async):
        run = call.arun_item if embed.is_async else call.run_item
        embedder = partial(run, context, {})
    else:
        embedder = partial(call, context=context)

    return typing.cast("SyncEmbedder | AsyncEmbedder", embedder)  # noqa: TID251


@overload
def build_assignment(
    items: Stream | Item, skip: bool = ..., count: CountValues | None = ...
) -> tuple[bool, Stream]: ...
@overload
def build_assignment(
    items: PrimitiveValue, skip: bool = ..., count: CountValues | None = ...
) -> tuple[bool, ValueStream]: ...
@overload
def build_assignment(
    items: OperatorParserOutput[ItemOrValue],
    skip: bool = ...,
    count: CountValues | None = ...,
) -> tuple[bool, StreamOrValueStream]: ...
def build_assignment(
    items: OperatorParserOutput[ItemOrValue],
    skip=False,
    count: CountValues | None = None,
) -> tuple[bool, StreamOrValueStream]:
    if isinstance(items, Iterator):
        dictized = map(DotDict.dictize, items)
    else:
        dictized = iter([DotDict.dictize(items)])

    if skip:
        one, result = False, dictized
    elif not isinstance(items, Iterator):
        one, result = True, dictized
    elif count == "first":
        one, result = True, islice(dictized, 1)
    else:
        one, result = False, dictized

    return one, result


def build_with_value(item: ItemLike, path: str, value: ItemValue) -> DotDict[ItemValue]:
    """Builds a copy of ``item`` with ``value`` set at the dotted ``path``."""
    assigned: DotDict[ItemValue] = DotDict(item)
    assigned.set(path, value)
    return assigned


@overload
def gen_assignments(
    item: DotDict[RikoValue],
    assignment: Stream,
    assign: str | None = ...,
    one: bool = ...,
) -> Stream: ...
@overload
def gen_assignments(
    item: DotDict[RikoValue],
    assignment: ValueStream,
    assign: None = ...,
    one: bool = ...,
) -> ValueStream: ...
@overload
def gen_assignments(
    item: DotDict[RikoValue],
    assignment: StreamOrValueStream,
    assign: str | None = ...,
    one: bool = ...,
) -> StreamOrValueStream: ...
def gen_assignments(
    item: DotDict[RikoValue],
    assignment: StreamOrValueStream,
    assign: str | None = None,
    one: bool = False,
    **_,
) -> Iterator[
    DotDict[RikoValue | list[ItemOrValue]] | ItemOrValue | DotDict[ItemOrValue]
]:
    if one and isinstance(assignment, Iterator):
        value = next(assignment, MISSING)
    else:
        value = assignment

    value_is_iterator = isinstance(value, Iterator)

    if is_missing_type(value):
        yield item
    elif assign is not None:
        if item and value_is_iterator:
            yield build_with_value(item, assign, list(value))
        elif value_is_iterator:
            yield from (DotDict.from_paths([(assign, v)]) for v in value)
        else:
            yield build_with_value(item, assign, value)
    elif value_is_iterator:
        yield from map(DotDict.dictize, value)
    else:
        yield DotDict.dictize(value)
