# vim: sw=4:ts=4:expandtab
"""
Provides utility helpers for the Riko async runtime.

Examples:
    Basic usage::

        >>> from riko import async_return, run
        >>>
        >>> run(async_return, "riko")
        'riko'

"""

from __future__ import annotations

import typing
from contextlib import asynccontextmanager
from functools import partial
from typing import TYPE_CHECKING, Self, TypedDict, Unpack, overload

from attrs import define, evolve, field

from riko.base._guards import (
    ASYNC_CLEANUP_MSG,
    is_async_callable,
    is_awaitable,
    require_value,
)
from riko.base._iterutils import raising_lone_failure
from riko.base._logging import get_logger

from ._backend import (
    CancelScope,
    CapacityLimiter,
    Event,
    create_task_group,
    current_time,
    run_from_thread,
)
from ._backend import asyncify as _asyncify

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
    from logging import Logger

    from anyio import CapacityLimiter
    from anyio.abc import TaskGroup

    from riko.types._wrappers import AsyncFunc, Func

logger: Logger = get_logger(__name__)


@asynccontextmanager
async def open_task_group() -> AsyncGenerator[TaskGroup, None]:
    """
    Opens a task group that raises a lone failure as itself.

    Several failures still arrive together as an ``ExceptionGroup``.

    Examples:
        >>> from riko import run
        >>>
        >>> async def fail():
        ...     raise ValueError("bad")
        >>>
        >>> async def main():
        ...     async with open_task_group() as tg:
        ...         tg.start_soon(fail)
        >>>
        >>> run(main)
        Traceback (most recent call last):
        ValueError: bad

    """
    with raising_lone_failure():
        async with create_task_group() as tg:
            yield tg


@define(eq=False)
class HostedTask:
    """
    Holds the cancel scope a hosted task runs in and the event it sets once finished.

    The task enters ``scope`` and sets ``done`` on its way out. Any other task can stop
    it.

    Examples:
        >>> from riko import run
        >>> from riko.bado._backend import Event
        >>>
        >>> async def main():
        ...     task = HostedTask()
        ...
        ...     async def sleep():
        ...         try:
        ...             with task.scope:
        ...                 await Event().wait()
        ...         finally:
        ...             task.done.set()
        ...
        ...     async with open_task_group() as tg:
        ...         tg.start_soon(sleep)
        ...         await task.stop()
        ...
        ...     return task.scope.cancelled_caught
        >>>
        >>> run(main)
        True

    """

    scope: CancelScope = field(factory=CancelScope)
    done: Event = field(factory=Event)

    async def stop(self) -> None:
        """Cancels the task's scope and waits until the task has finished."""
        self.scope.cancel()
        await self.done.wait()


@define
class UnwindScope:
    """
    The time limit a task's shielded closes run under, and whether one hit it.

    Like AnyIO's ``CancelScope`` with a writable cancelled_caught and an optional
    shared deadline. Each close runs shielded from cancellation until ``resolve()``.

    Args:
        timeout: Seconds each close gets when no shared ``deadline`` is set.

    Keyword Args:
        deadline: When every close stops being shielded, or None to shield each close
            for ``timeout`` seconds (default: None).

        cancelled_caught: Whether a close missed its ``deadline`` or was still running
            after ``timeout`` (default: False).

    Examples:
        >>> unwind_scope = UnwindScope(5)
        >>> unwind_scope.deadline is None, unwind_scope.cancelled_caught
        (True, False)

    """

    timeout: float
    deadline: float | None = None
    cancelled_caught: bool = False

    def resolve(self) -> float:
        """Resolves when the shield ends."""
        deadline = self.deadline
        return current_time() + self.timeout if deadline is None else deadline


async def async_return[T](value: T, **_: object) -> T:  # noqa: RUF029 (async by contract)
    """Wraps ``value`` in an awaitable, for uniform ``await`` call sites."""
    return value


async def as_awaitable[T](value: T | Awaitable[T]) -> T:
    return (await value) if is_awaitable(value) else value


@define(eq=False)
class _AbandonableCall[T]:
    """A blocking call that warns when it raises after its caller stopped waiting."""

    func: Func[T]
    done: bool = field(default=False, init=False)
    abandoned: bool = field(default=False, init=False)

    def __call__(self, *args: object) -> T:
        try:
            return self.func(*args)
        except Exception:
            if self.abandoned:
                msg = "a call abandoned at cancellation raised after its caller left"
                logger.warning(msg, exc_info=True)

            raise
        finally:
            self.done = True


class _RunnerOptions(TypedDict, total=False):
    """The execution settings ``async_runner.using`` may change."""

    inline: bool
    limiter: CapacityLimiter | None
    abandon_on_cancel: bool


@define(frozen=True, kw_only=True)
class async_runner:  # noqa: N801
    """
    Calls a sync or async callable and awaits its result if it is awaitable.

    An async callable is always awaited on the event loop. A blocking one runs on the
    event loop when ``inline`` is set, and on a worker thread otherwise. An awaitable a
    blocking callable returns is awaited once it is handed back.

    Arguments given to a call or to ``partial`` always belong to the callee. Only the
    constructor and ``using`` change how the call runs. ``maybe_async`` is the inline
    runner and ``asyncify`` the worker-thread one.

    Keyword Args:
        inline: Whether a blocking callable runs on the event loop.

        limiter: Caps the number of worker threads a non-inline call may hold. ``None``
            uses the default.

        abandon_on_cancel: Whether cancelling the caller abandons a worker-thread call.
            If set, the worker finishes on its own. Any error it raises afterwards is
            logged as a warning.

    Examples:
        >>> import threading
        >>> from riko import run
        >>>
        >>> def locate(value, inline=None):
        ...     on_main = threading.current_thread() is threading.main_thread()
        ...     return f"{value=}, {inline=}, {on_main=}"
        >>>
        >>> async def main():
        ...     print(await maybe_async(locate, 1))
        ...     print(await maybe_async.using(inline=False)(locate, 2))
        ...     print(await asyncify(locate, 3, inline="callee"))
        ...
        ...     call = async_partial(locate, inline="bound")
        ...     print(await call(4))
        >>>
        >>> run(main)
        value=1, inline=None, on_main=True
        value=2, inline=None, on_main=False
        value=3, inline='callee', on_main=False
        value=4, inline='bound', on_main=True

    """

    inline: bool = True
    limiter: CapacityLimiter | None = None
    abandon_on_cancel: bool = False

    async def __call__[T, **P](
        self, func: Callable[P, T | Awaitable[T]], /, *args: P.args, **kwargs: P.kwargs
    ) -> T:
        """
        Runs ``func`` with the given arguments and awaits its result.

        Args:
            func: The callable to run.
            args: Positional arguments passed to ``func``.

        Keyword Args:
            kwargs: Keyword arguments passed to ``func``.

        Returns:
            The value ``func`` returns. It is awaited when awaitable.

        """
        if self.inline:
            result = await as_awaitable(func(*args, **kwargs))
        elif is_async_callable(func):
            result = await func(*args, **kwargs)
        else:
            call = _AbandonableCall(partial(func, **kwargs))
            cancels = self.abandon_on_cancel
            worker = _asyncify(call, abandon_on_cancel=cancels, limiter=self.limiter)

            try:
                returned = await worker(*args)
            finally:
                call.abandoned = not call.done

            result = await as_awaitable(returned)

        return result

    def using(self, **options: Unpack[_RunnerOptions]) -> Self:
        """
        Builds a runner with ``options`` in place of its current settings.

        Keyword Args:
            options: The settings to change (the rest are kept).

        Returns:
            The reconfigured runner.

        """
        return evolve(self, **options)

    def partial[T](
        self, func: Func[T | Awaitable[T]], /, *args: object, **kwargs: object
    ) -> AsyncFunc[T]:
        """
        Builds a deferred call of ``func`` that this runner awaits.

        Args:
            func: The callable to run.
            args: Positional arguments passed to ``func``.

        Keyword Args:
            kwargs: Keyword arguments passed to ``func``.

        Returns:
            An async callable taking ``func``'s remaining arguments.

        """
        deferred = partial(self.__call__, func, *args, **kwargs)
        return typing.cast("AsyncFunc[T]", deferred)  # noqa: TID251


maybe_async = async_runner()
asyncify = async_runner(inline=False)
async_partial = maybe_async.partial


@overload
def syncify[T](func: Awaitable[T], /) -> T: ...
@overload
def syncify[T, **P](
    func: Callable[P, Awaitable[T]], /, *args: P.args, **kwargs: P.kwargs
) -> T: ...
def syncify[T, **P](
    func: Awaitable[T] | Callable[P, Awaitable[T]], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """
    Runs an awaitable-returning callable to completion on the event loop from a worker.

    A bare awaitable is only awaited. The worker thread must have been started from
    that event loop, through ``asyncify`` or the backend's own worker helpers. There is
    no fallback to a fresh event loop. The blocking twin of ``asyncify``.

    Args:
        func: The callable whose awaitable result is awaited on the event loop, or an
            awaitable to await directly.

        args: Positional arguments forwarded to a callable ``func``.

    Keyword Args:
        kwargs: Keyword arguments forwarded to a callable ``func``.

    Returns:
        The awaited value.

    Examples:
        >>> from riko import run
        >>>
        >>> async def double(x):
        ...     return x * 2
        >>>
        >>> run(asyncify, syncify, double, 21)
        42
        >>> run(asyncify, syncify, double(4))
        8

    """

    async def await_func() -> T:
        if callable(func):
            result = await func(*args, **kwargs)
        else:
            result = await func

        return result

    return run_from_thread(await_func)


def run_bridged[T](
    func: Func[T | Awaitable[T]], bridge: Callable[[Awaitable[T]], T] | None = None
) -> None:
    """
    Runs ``func`` without a loop and awaits awaitable result through ``bridge``.

    Args:
        func: The value's close method or bound cleanup, from ``resolve_closer``.

    Keyword Args:
        bridge: Runs an awaitable to completion on the event loop the value runs on.

    Raises:
        InvalidPipelineError: If ``func`` returns an awaitable and there is no
            ``bridge``.

    Examples:
        >>> from io import StringIO
        >>>
        >>> f = StringIO()
        >>> run_bridged(f.close)
        >>> f.closed
        True

    """
    result = func()

    if bridge is not None and is_awaitable(result):
        bridge(result)
    else:
        require_value(result, ASYNC_CLEANUP_MSG)


async def amap_values[K, V, R](
    func: Callable[[V], Awaitable[R]], item: Mapping[K, V]
) -> dict[K, R]:
    """
    Applies an async function to each mapping value.

    Args:
        func: The async transform applied to each value.
        item: The source mapping.

    Returns:
        A new dict with the same keys, in the same order, holding the awaited
        transformed values.

    Examples:
        >>> from riko import run
        >>>
        >>> async def double(value):
        ...     return value * 2
        >>>
        >>> run(amap_values, double, {"a": 1, "b": 2})
        {'a': 2, 'b': 4}

    """
    return {key: await func(value) for key, value in item.items()}
