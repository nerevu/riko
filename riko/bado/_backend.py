# vim: sw=4:ts=4:expandtab
"""Provides guarded access to the optional Riko async runtime."""

from __future__ import annotations

import asyncio
import typing
from math import inf
from typing import TYPE_CHECKING, Literal, Protocol, Unpack

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextvars import Context

    from riko.types._wrappers import Func

type AsyncBackend = Literal["anyio", "empty"]


class Run(Protocol):
    """The call signature of the async entry point, ``run``."""

    def __call__[*PosArgsT, T](
        self, func: Callable[[Unpack[PosArgsT]], Awaitable[T]], *args: *PosArgsT
    ) -> T: ...


run: Run

try:
    import anyio
    from asyncer import asyncify
    from httpx import Response as HTTPXResponse
except ImportError:
    AsyncClient: object = None
    BlockingPortal: object = None

    class _BrokenResourceError(Exception):
        """Stands in for AnyIO's error when the async extra is missing."""

    BrokenResourceError: type[Exception] = _BrokenResourceError
    CancelScope: type | None = None
    CapacityLimiter: type | None = None
    Event: type | None = None
    HTTPStatusError: type[Exception] | None = None
    HTTPXResponse: object = None
    Lock: type | None = None
    MemoryObjectReceiveStream: object = None
    MemoryObjectSendStream: object = None
    NamedTemporaryFile: object = None
    Path: object = None
    Semaphore: type | None = None
    TemporaryDirectory: object = None
    TimeoutException: type[Exception] | None = None
    areduce: Func[object] | None = None
    async_open: Func[object] = lambda *_, **_kw: None
    async_sleep: Func[object] = lambda *_, **_kw: None
    asyncify: Func[object] = lambda *_, **_kw: None
    backend: AsyncBackend = "empty"
    create_memory_object_stream: Func[object] | None = None
    create_task_group: Func[object] | None = None
    current_effective_deadline: Func[float] | None = None
    current_time: Func[float] | None = None
    fail_after: Func[object] | None = None
    gather: Func[object] | None = None
    gather_map: Func[object] | None = None
    get_cancelled_exc_class: Func[type[BaseException]] | None = None
    get_current_task: Func[object] | None = None
    islice: Func[object] | None = None
    lowlevel: object = None
    move_on_after: Func[object] | None = None
    run_from_thread: Func[object] = lambda *_, **_kw: None
    start_blocking_portal: Func[object] = lambda *_, **_kw: None

    async def checkpoint() -> None:  # noqa: RUF029 (sync fallback stays awaitable)
        return None

    checkpoint_if_cancelled = checkpoint

    def _run[*PosArgsT, T](
        func: Callable[[Unpack[PosArgsT]], Awaitable[T]], *args: *PosArgsT
    ) -> T:
        return typing.cast("T", None)  # noqa: TID251

    run = _run
else:
    from anyio import (
        BrokenResourceError,
        CancelScope,
        CapacityLimiter,
        Event,
        Lock,
        NamedTemporaryFile,
        Path,
        Semaphore,
        TemporaryDirectory,
        create_memory_object_stream,
        create_task_group,
        current_effective_deadline,
        current_time,
        fail_after,
        gather,
        get_cancelled_exc_class,
        get_current_task,
        lowlevel,
        move_on_after,
    )
    from anyio import amap as gather_map
    from anyio import open_file as async_open
    from anyio import sleep as async_sleep
    from anyio.from_thread import BlockingPortal, start_blocking_portal
    from anyio.from_thread import run as run_from_thread
    from anyio.functools import reduce as areduce
    from anyio.itertools import islice
    from anyio.lowlevel import checkpoint, checkpoint_if_cancelled
    from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
    from httpx import AsyncClient, HTTPStatusError, TimeoutException

    backend = "anyio"
    run = anyio.run


is_sync: bool = backend == "empty"
is_async: bool = not is_sync


def _is_task_cancelling() -> bool:
    """
    Checks whether something has called ``cancel()`` on the current asyncio task.

    Outside a running event loop there is no task, so it is False.

    Examples:
        >>> _is_task_cancelling()
        False

    """
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None

    return task is not None and task.cancelling() > 0


# anyio.TaskInfo.has_pending_cancellation (as of AnyIO 4.16) doesn't recognize
# asyncio.Task.cancel() (e.g., inside an except after asyncio.timeout fires).
# Replace once it reports native cancellations.
def is_cancel_requested() -> bool:
    """
    Checks whether an enclosing scope or the task's caller has cancelled the task.

    A shielded scope hides an enclosing scope's cancel, but not one from the task's
    caller:

    - **Scope cancels.** Unlike AnyIO's ``CancelScope.cancel_called``, which reports one
      scope, this reports the cancel for any scope at or above the caller (up to the
      nearest shielded scope).
    - **Caller cancels.** A native ``task.cancel()`` targets the task, not a scope. This
      reports the cancel even inside a shield.

    Without async support, nothing can cancel a task, so it is always False.

    Examples:
        >>> from anyio import CancelScope
        >>>
        >>> async def requested():
        ...     with CancelScope() as scope:
        ...         before = is_cancel_requested()
        ...         scope.cancel()
        ...         return before, is_cancel_requested()
        >>>
        >>> run(requested)
        (False, True)

    """
    scoped = (deadline := current_effective_deadline) is not None and deadline() == -inf
    return scoped or _is_task_cancelling()


# anyio.abc.TaskGroup (as of AnyIO 4.16) is the only way AnyIO starts a task. A root
# task must outlive the scope that starts it. Replace once AnyIO can start a task
# outside any task group, in a given contextvars context.
create_task = asyncio.create_task


# anyio.TaskInfo (as of AnyIO 4.16) exposes no contextvars context. Replace once it
# exposes the context its task runs in.
def get_task_context() -> Context:
    """
    Gets the context the current task runs in.

    A context variable token can only be reset in the context that set it.

    Examples:
        >>> import asyncio
        >>>
        >>> async def same_context():
        ...     return get_task_context() is get_task_context()
        >>>
        >>> asyncio.run(same_context())
        True

    """
    if (task := asyncio.current_task()) is None:
        raise RuntimeError("No task is running to get a context from")

    return task.get_context()


def require_asyncio() -> None:
    """
    Requires the caller to run on an asyncio event loop.

    Async pipeline runs start native asyncio tasks. They cannot run on another AnyIO
    backend such as Trio.

    Raises:
        RuntimeError: If no asyncio event loop is running.

    Examples:
        >>> import asyncio
        >>>
        >>> async def check():
        ...     return require_asyncio()
        >>>
        >>> asyncio.run(check())

    """
    try:
        asyncio.current_task()
    except RuntimeError as error:
        msg = "Async pipelines run only on asyncio, and no asyncio event loop is "
        msg += "running. Run them with the asyncio backend, e.g. "
        raise RuntimeError(msg + "anyio.run(main, backend='asyncio').") from error


__all__ = [
    "AsyncClient",
    "BlockingPortal",
    "BrokenResourceError",
    "CancelScope",
    "CapacityLimiter",
    "Event",
    "HTTPStatusError",
    "HTTPXResponse",
    "Lock",
    "MemoryObjectReceiveStream",
    "MemoryObjectSendStream",
    "NamedTemporaryFile",
    "Path",
    "Semaphore",
    "TemporaryDirectory",
    "TimeoutException",
    "areduce",
    "async_open",
    "async_sleep",
    "asyncify",
    "backend",
    "checkpoint",
    "checkpoint_if_cancelled",
    "create_memory_object_stream",
    "create_task",
    "create_task_group",
    "current_effective_deadline",
    "current_time",
    "fail_after",
    "gather",
    "gather_map",
    "get_cancelled_exc_class",
    "get_current_task",
    "get_task_context",
    "is_async",
    "is_cancel_requested",
    "is_sync",
    "islice",
    "lowlevel",
    "move_on_after",
    "require_asyncio",
    "run",
    "run_from_thread",
    "start_blocking_portal",
]
