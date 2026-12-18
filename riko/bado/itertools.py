# vim: sw=4:ts=4:expandtab
"""
Lazy and reducing helpers over async iterables.

The helpers come in two families, categorized by their prefix:

  - ``a<name>`` helper: has a sync counterpart of the same name (a builtin or another
    riko helper) and does what that counterpart does, over an async iterable and without
    concurrency: ``alist``, ``amap``, ``aiter_sentinel``, ``aauto_close``.

  - ``async_<name>`` helper: has no same-named sync twin and adds async machinery. E.g.,
    adapting a sync iterable (``async_iter``).

Examples:
    Basic usage::

        >>> from riko import alist, as_async, run
        >>> from riko.bado.itertools import amap
        >>>
        >>> run(alist, amap(str.upper, as_async(["a", "b"])))
        ['A', 'B']

"""

from __future__ import annotations

import typing
from time import monotonic
from typing import TYPE_CHECKING, overload

from riko.base._config import settings
from riko.base._logging import get_logger
from riko.base._sentinels import MISSING, MissingType, is_missing_type

from ._aiterutils import aauto_close, as_async, async_flatten, async_iter
from ._backend import checkpoint, islice

if TYPE_CHECKING:
    from collections.abc import AsyncIterable, Awaitable, Callable, Iterable, Iterator
    from logging import Logger

    from riko.types._streams import AnyIterable, AsyncStreamOf
    from riko.types._wrappers import Func


logger: Logger = get_logger(__name__)


# anyio.itertools (as of AnyIO 4.16) has no plain map. Its starmap splats each item as
# an argument tuple. Replace once it has a map that closes its source on exhaustion, an
# early close, or a failure.
def amap[T, S](func: Callable[[T], S], source: AsyncIterable[T]) -> aauto_close[S]:
    """
    Applies ``func`` to each item of an async ``source`` lazily.

    The async twin of the ``map`` builtin for one iterable. Reads ``source`` as it is
    consumed and closes it once it is exhausted, closed (even before its first read), or
    fails.

    Use ``async_map`` instead when ``func`` is async and every result fits in a list.
    Use ``async_map_stream`` to run an async ``func`` concurrently while streaming.

    Args:
        func: A sync function applied to each item.
        source: The async items to map over.

    Returns:
        An async stream of ``func`` of each item, in source order.

    Examples:
        >>> from riko import as_async, run
        >>>
        >>> run(alist, amap(str, as_async([1, 2])))
        ['1', '2']

        # Closing early closes the source
        >>> from io import StringIO
        >>>
        >>> async def first():
        ...     f = StringIO("hi")
        ...     mapped = amap(str.upper, as_async(f))
        ...     item = await anext(mapped)
        ...     await mapped.aclose()
        ...     print((item, f.closed))
        >>>
        >>> run(first)
        ('HI', True)

    """
    stream = aiter(source)
    return aauto_close((func(item) async for item in stream), stream)


def aislice[T](source: AsyncIterable[T], stop: int) -> aauto_close[T]:
    """
    Takes the first ``stop`` items of an async ``source`` lazily.

    The async twin of ``itertools.islice`` with only a stop. Closes ``source`` once
    ``stop`` items are taken; or when the slice is exhausted, closed (even before its
    first read), or fails.

    Args:
        source: The async items to slice.
        stop: The most items to take.

    Returns:
        An async stream of at most ``stop`` items, in source order.

    Raises:
        ValueError: On the first read if ``stop`` is negative.

    Examples:
        >>> from riko import as_async, run
        >>>
        >>> run(alist, aislice(as_async(range(5)), 2))
        [0, 1]

    """
    stream = aiter(source)
    return aauto_close(islice(stream, stop), stream)


# anyio.itertools (as of AnyIO 4.16) has no collector for sync and async iterables.
# Replace (with materialize, which wraps it) once it has one that drains both.
async def alist[T](source: AnyIterable[T]) -> list[T]:
    """
    Collects a sync or async iterable into a list.

    Use ``materialize`` instead when the drained items are read once as a sync
    iterator rather than kept as a list.

    Args:
        source: A sync or async iterable.

    Returns:
        The items of ``source`` in order.

    Examples:
        >>> from riko import as_async, run
        >>>
        >>> run(alist, as_async([1, 2]))
        [1, 2]
        >>> run(alist, [1, 2])
        [1, 2]

    """
    return [item async for item in as_async(source)]


async def materialize[T](source: AnyIterable[T]) -> Iterator[T]:
    """
    Collects a sync or async iterable into a sync iterator.

    Use ``alist`` instead when the items are indexed, counted, or read more than once.

    Args:
        source: A sync or async iterable.

    Returns:
        An iterator over the items of ``source`` in order.

    Examples:
        >>> from riko import as_async, run
        >>>
        >>> next(run(materialize, as_async([1, 2])))
        1

    """
    return iter(await alist(source))


# anyio.itertools (as of AnyIO 4.16) has no async two-argument iter. Its sentinel is a
# marker type. Replace once it has one that matches the sentinel by type.
async def aiter_sentinel[T, R, S](
    func: Callable[[Iterator[T]], Awaitable[R | S]],
    source: Iterable[T],
    sentinel_type: type[S],
) -> AsyncStreamOf[R]:
    """
    Streams each ``func`` result from ``source`` until ``func`` returns a sentinel.

    The two-argument ``iter`` for an async ``func``, except the sentinel is matched by
    type rather than by equality.

    Use ``async_iter`` instead to stream a sync iterable's items as they are. This pulls
    them through an async ``func`` and stops at its sentinel.

    Args:
        func: Returns the next result from the iterator over ``source``.
        source: The items ``func`` reads.
        sentinel_type: The sentinel result type.

    Yields:
        Each ``func`` result before the sentinel.

    Examples:
        >>> from riko import run
        >>>
        >>> async def pull(items):
        ...     return next(items, None)
        >>>
        >>> source = [1, 2, None, 3]
        >>> stream = aiter_sentinel(pull, source, type(None))
        >>> run(alist, stream)
        [1, 2]

    """
    stream = iter(source)

    while not isinstance(item := await func(stream), sentinel_type):
        yield typing.cast("R", item)  # noqa: TID251


def _resolve_seed(items: Iterator[object], initial: object) -> object:
    """
    Resolves the starting accumulator: ``initial``, or else the first ``items``.

    Raises:
        TypeError: If ``items`` is empty and no ``initial`` is given.

    """
    seed = next(items, MISSING) if is_missing_type(initial) else initial

    if is_missing_type(seed):
        raise TypeError("reduce() of empty iterable with no initial value")

    return seed


# anyio.functools.reduce (as of AnyIO 4.16) takes only an awaitable reducer and never
# yields between steps. Replace once it takes a sync reducer and yields during long
# reductions.
@overload
async def coop_reduce[T, S](
    func: Callable[[T, S], T], source: Iterable[S], initial: T
) -> T: ...
@overload
async def coop_reduce[T](
    func: Callable[[T, T], T], source: Iterable[T], initial: MissingType = ...
) -> T: ...
async def coop_reduce(
    func: Func[object], source: Iterable[object], initial: object = MISSING
) -> object:
    """
    Reduces ``source`` with a sync ``func`` while yielding control during long runs.

    Use ``anyio.functools.reduce`` instead when ``func`` is async. This one yields to
    the event loop once ``RIKO_YIELD_INTERVAL`` seconds pass without yielding. Allows
    concurrent tasks (e.g., a timeout) to run without a yield after every step.

    Args:
        func: A two-argument reducer, e.g. ``lambda x, y: x + y``.
        source: The items to reduce.

    Keyword Args:
        initial: Starting accumulator value, ``None`` included. When omitted, consumes
            the first item as the starting value.

    Returns:
        The final accumulated value.

    Raises:
        TypeError: If ``source`` is empty and no ``initial`` is given.

    Examples:
        >>> from riko import run
        >>>
        >>> run(coop_reduce, lambda x, y: x + y, range(5))
        10

    """
    items = iter(source)
    value = _resolve_seed(items, initial)
    interval = settings.yield_interval
    yielded = monotonic()

    for item in items:
        if monotonic() - yielded >= interval:
            await checkpoint()
            yielded = monotonic()

        value = func(value, item)

    return value


__all__ = [
    "aauto_close",
    "aislice",
    "aiter_sentinel",
    "alist",
    "amap",
    "as_async",
    "async_flatten",
    "async_iter",
    "coop_reduce",
    "materialize",
]
