# vim: sw=4:ts=4:expandtab
"""
Provides the in-task concurrent maps over an async function.

These maps run in the caller's task and leave no task running across a call or a
``yield``. ``async_map`` maps a whole source and returns the list. ``gen_windows``
streams the same map over fixed windows of ``limit + buffer`` items. The hosted maps
build on both.

Examples:
    Basic usage::

        >>> from riko import async_map, run
        >>>
        >>> async def scale(x, factor=1):
        ...     return x * factor
        >>>
        >>> async def main():
        ...     print(await async_map(scale, range(4), limit=2, factor=2))
        >>>
        >>> run(main)
        [0, 2, 4, 6]

"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from functools import wraps
from typing import TYPE_CHECKING

from riko.base._config import DEF_CONCURRENCY_LIMIT, Limit, require_limit
from riko.base._exceptions import CancelledCallError
from riko.base._iterutils import (
    raise_translated,
    raising_first_failure,
    raising_lone_failure,
)

from ._aiterutils import as_async, maybe_aclosing
from ._backend import (
    CapacityLimiter,
    Semaphore,
    gather_map,
    get_cancelled_exc_class,
    is_cancel_requested,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Iterable

    from riko.types._streams import AnyIterable


def validate_pool_bounds(limit: object, buffer: object) -> None:
    """
    Validates that a worker-pool ``limit`` >= 1 and ``buffer`` >= 0.

    Raises:
        TypeError: If ``limit`` or ``buffer`` is a bool, or neither is an int nor
            ``math.inf``.

        ValueError: If ``limit`` is less than 1 or ``buffer`` is negative.

    """
    require_limit(limit, "limit")
    require_limit(buffer, "buffer", minimum=0)


@contextmanager
def raising_cancelled_call() -> Generator[None]:
    """
    Raises ``CancelledCallError`` for a cancellation no enclosing scope requested.

    A source that awaits a cancelled task or future would otherwise end its reader's
    task group as if cancelled, so the stream would look finished. This guard fails the
    stream instead.

    Raises:
        CancelledCallError: For a cancellation no enclosing scope requested, with that
            cancellation as its cause.

        BaseException: A cancellation an enclosing scope requested, unchanged.

    Examples:
        >>> import asyncio
        >>> from contextlib import nullcontext
        >>> from riko import run
        >>> from riko.bado._backend import create_task_group
        >>> from riko.base._iterutils import raising_lone_failure
        >>>
        >>> async def gen_items(fetch):
        ...     yield 1
        ...     yield await fetch
        ...     yield 3
        >>>
        >>> async def read(cm, cancel=True):
        ...     items = []
        ...     fetch = asyncio.create_task(asyncio.sleep(0, 2))
        ...
        ...     if cancel:
        ...         fetch.cancel()  # its owner cancels it, e.g., on shutdown
        ...
        ...     async def reader():
        ...         with cm():
        ...             async for item in gen_items(fetch):
        ...                 items.append(item)
        ...
        ...     with raising_lone_failure():
        ...         async with create_task_group() as tg:
        ...             tg.start_soon(reader)
        ...
        ...     return items
        >>>
        >>> run(read, nullcontext, False)
        [1, 2, 3]
        >>> run(read, nullcontext)
        [1]
        >>> run(read, raising_cancelled_call)
        Traceback (most recent call last):
        ...
        riko.exceptions.CancelledCallError: a mapped call or its source was cancelled

    """
    try:
        yield
    except get_cancelled_exc_class() as cause:
        requested = is_cancel_requested()
        raise_translated(None if requested else CancelledCallError(), cause)


def cap_with_budget[T, S](
    func: Callable[[T], Awaitable[S]], budget: Semaphore | None
) -> Callable[[T], Awaitable[S]]:
    """
    Caps ``func``'s concurrency against a shared ``budget``.

    Args:
        func: An async function of one item.
        budget: A shared cap on simultaneous calls (semaphore), or ``None`` for no cap.

    Returns:
        ``func`` wrapped to acquire ``budget`` per call (when given) and to raise
        ``CancelledCallError`` for its own cancellation.

    Examples:
        >>> from riko import async_sleep, run
        >>> from riko.bado._backend import Semaphore
        >>>
        >>> running = peak = 0
        >>>
        >>> async def double(x):
        ...     global running, peak
        ...     running += 1
        ...     peak = max(peak, running)
        ...     await async_sleep(0)
        ...     running -= 1
        ...     return x * 2
        >>>
        >>> run(async_map, double, range(4))
        [0, 2, 4, 6]
        >>> peak
        4
        >>> running = peak = 0
        >>> capped = cap_with_budget(double, Semaphore(1))
        >>> run(async_map, capped, range(4))
        [0, 2, 4, 6]
        >>> peak
        1

    """

    @wraps(func)
    async def wrapped(item: T) -> S:
        with raising_cancelled_call():
            async with nullcontext() if budget is None else budget:
                result = await func(item)

        return result

    return wrapped


async def async_map[T, S](
    func: Callable[[T], Awaitable[S]],
    source: Iterable[T],
    *,
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    budget: Semaphore | None = None,
    **kwargs: object,
) -> list[S]:
    """
    Maps an async ``func`` over ``source`` concurrently and collects every result.

    Use ``async_map_stream`` instead for a large or unbounded ``source``. This one reads
    the whole source upfront. To apply a sync function to an async stream, use ``amap``.

    Args:
        func: An async function applied to each source item.
        source: Iterable to map over.

    Keyword Args:
        limit: Maximum number of concurrent calls (> 0, or ``math.inf``). ``math.inf``
            runs every call at once. Default: ``DEF_CONCURRENCY_LIMIT`` (16).

        budget: A shared cap on simultaneous calls (semaphore), or ``None`` to cap each
            map by its own ``limit``. Never share it with an outer map whose ``func``
            starts an inner map. Once the outer calls fill every slot, the inner calls
            they await never get one and may deadlock. A call holds a slot only while
            ``func`` runs (default: None).

        kwargs: Extra keyword arguments forwarded to ``func``.

    Returns:
        The results, in source order.

    Raises:
        TypeError: If ``limit`` is a bool, or neither an integer nor ``math.inf``.
        ValueError: If ``limit`` is less than 1.
        CancelledCallError: If a call is cancelled by something other than the map.

    Examples:
        >>> from riko import run
        >>>
        >>> async def scale(x, factor=1):
        ...     return x * factor
        >>>
        >>> async def main():
        ...     print(await async_map(scale, range(4), limit=2, factor=2))
        >>>
        >>> run(main)
        [0, 2, 4, 6]

    """
    limit = require_limit(limit)

    async def call(item: T) -> S:
        return await func(item, **kwargs)

    _func = cap_with_budget(call if kwargs else func, budget)
    limiter = CapacityLimiter(limit)

    async def work(item: T) -> S:
        async with limiter:
            return await _func(item)

    with raising_lone_failure():
        results = await gather_map(work, list(source))

    return results


# anyio.itertools.batched (as of AnyIO 4.16) leaves its source open on an early close.
# Replace once it closes its source.
async def _gen_batches[T](
    source: AnyIterable[T], window: Limit
) -> AsyncGenerator[list[T], None]:
    """
    Reads ``source`` in batches of ``window`` items, and closes it when done.

    Yields:
        Each full batch, then the partial batch if any.

    """
    batch: list[T] = []

    async with maybe_aclosing(as_async(source)) as stream:
        async for item in stream:
            batch.append(item)

            if len(batch) >= window:
                yield batch
                batch = []

        if batch:
            yield batch


async def gen_windows[T, S](
    func: Callable[[T], Awaitable[S]],
    source: AnyIterable[T],
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    buffer: Limit = 0,
    budget: Semaphore | None = None,
) -> AsyncGenerator[S, None]:
    """
    Streams ``func`` over ``source`` concurrently in windows of ``limit + buffer``.

    Each window maps through ``async_map`` in the iterating task. No task group stays
    open across a ``yield``.

    Args:
        func: An async function applied to each source item.
        source: Iterable to map over.

    Keyword Args:
        limit: Maximum number of concurrent calls (>= 1, or ``math.inf``). Default:
            ``DEF_CONCURRENCY_LIMIT`` (16).

        buffer: Extra items per window beyond ``limit`` (>= 0, or ``math.inf``)
            (default: 0).

        budget: A shared cap on simultaneous calls (semaphore), or ``None`` for no cap
            (default: None).

    Yields:
        Each ``func(item)`` result, in ``source`` order.

    Raises:
        TypeError: On the first read if ``limit`` or ``buffer`` is a bool, or neither is
            an int nor ``math.inf``.

        ValueError: On the first read if ``limit`` is less than 1 or ``buffer`` is
            negative.

        Exception: The first exception a call raises, with any other exceptions noted.
            It cancels the rest of its window.

    Examples:
        >>> from riko import alist, run
        >>>
        >>> async def double(x):
        ...     return x * 2
        >>>
        >>> run(alist, gen_windows(double, range(4), limit=2))
        [0, 2, 4, 6]

    """
    validate_pool_bounds(limit, buffer)
    batches = _gen_batches(source, max(limit + buffer, 1))

    async with maybe_aclosing(batches) as stream:
        async for batch in stream:
            with raising_first_failure("mapping a window"):
                results = await async_map(func, batch, limit=limit, budget=budget)

            for result in results:
                yield result
