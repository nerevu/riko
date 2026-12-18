# vim: sw=4:ts=4:expandtab
"""Produces the values and context managers a resource plan describes."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING, overload

from attrs import define

from riko.bado._util import asyncify
from riko.base._funcutils import map_values
from riko.types._frozendict import thaw

if TYPE_CHECKING:
    from collections.abc import Awaitable, Generator
    from contextlib import AbstractAsyncContextManager, AbstractContextManager
    from types import TracebackType

    from anyio import CancelScope

    from riko.types._resource import (
        AsyncLifecyclePlan,
        SyncLifecyclePlan,
        ValueFactoryPlan,
    )
    from riko.types._wrappers import Func


def _call_thawed[R](func: Func[R], *args: object, **kwargs: object) -> R:
    return func(*map(thaw, args), **map_values(thaw, kwargs))


@contextmanager
def _requiring_only_generator_exit(error: BaseException | None) -> Generator[None]:
    """
    Requires that an exception group raised inside holds only ``error``.

    ``error`` is the ``GeneratorExit`` a task group wraps in an exception group and
    hands to an exit. When the group holds only ``error``, this passes the original
    ``GeneratorExit`` to the context managers entered before.

    Raises:
        BaseExceptionGroup: The group when ``error`` isn't a ``GeneratorExit``; else a
            new group of everything but ``error``, even including a ``GeneratorExit``
            the resource raised itself (a different object).

    """
    try:
        yield
    except BaseExceptionGroup as group:
        if not isinstance(error, GeneratorExit):
            raise
        elif (rest := group.split(lambda leaf: leaf is error)[1]) is not None:
            raise rest from None


async def exit_in_scope[T](
    cleanup: CancelScope,
    cm: AbstractAsyncContextManager[T],
    kind: type[BaseException] | None,
    error: BaseException | None,
    traceback: TracebackType | None,
) -> bool:
    """
    Exits ``cm``, then the cancel scope entered before it.

    Replaces ``cleanup``'s cancellation with the exception ``cm`` raised on exit, e.g.,
    a deadline set on it.

    Returns:
        Whether ``cm`` suppressed ``error``.

    """
    suppressed = False

    with ExitStack() as stack:
        stack.push(cleanup.__exit__)
        suppressed = bool(await cm.__aexit__(kind, error, traceback))

    return suppressed


@define(eq=False)
class PassingGeneratorExit[T]:
    """
    Exits a context manager so a ``GeneratorExit`` reaches those entered before it.

    riko closes a run early by handing each exit a ``GeneratorExit``. A context manager
    that runs a task group raises that ``GeneratorExit`` back wrapped in an error group.
    This unwraps the group and hands the original ``GeneratorExit`` to any context
    managers entered before this one. Any other error in the group still raises.

    Examples:
        >>> from contextlib import ExitStack, nullcontext
        >>>
        >>> with ExitStack() as stack:
        ...     stack.enter_context(PassingGeneratorExit(nullcontext("value")))
        'value'

    """

    _cm: AbstractContextManager[T]

    def __enter__(self) -> T:
        return self._cm.__enter__()

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        suppressed = False

        with _requiring_only_generator_exit(error):
            suppressed = bool(self._cm.__exit__(kind, error, traceback))

        return suppressed


@define(eq=False)
class AsyncPassingGeneratorExit[T]:
    """
    Exits an async context manager so a ``GeneratorExit`` reaches earlier ones.

    The async twin of ``PassingGeneratorExit``.

    Examples:
        >>> from contextlib import AsyncExitStack, nullcontext
        >>> from riko.bado import run
        >>>
        >>> passing = AsyncPassingGeneratorExit(nullcontext("value"))
        >>>
        >>> async def enter():
        ...     async with AsyncExitStack() as stack:
        ...         return await stack.enter_async_context(passing)
        >>>
        >>> run(enter)
        'value'

    """

    _cm: AbstractAsyncContextManager[T]

    async def __aenter__(self) -> T:
        return await self._cm.__aenter__()

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        suppressed = False

        with _requiring_only_generator_exit(error):
            suppressed = bool(await self._cm.__aexit__(kind, error, traceback))

        return suppressed


@define(eq=False)
class WorkerLifecycle[T]:
    """
    Enters a sync lifecycle's context manager for an async execution.

    Runs both its blocking entry and exit on a worker thread. The sync execution enters
    a sync lifecycle directly.

    Examples:
        >>> from contextlib import nullcontext
        >>> from riko.bado import run
        >>>
        >>> async def enter():
        ...     async with WorkerLifecycle(nullcontext("value")) as value:
        ...         return value
        >>>
        >>> run(enter)
        'value'

    """

    _cm: AbstractContextManager[T]

    async def __aenter__(self) -> T:
        return await asyncify(self._cm.__enter__)

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        runner = asyncify.using(abandon_on_cancel=True)
        _exit = runner.partial(self._cm.__exit__)
        return bool(await _exit(kind, error, traceback))


def call_factory[T](plan: ValueFactoryPlan[T]) -> T | Awaitable[T]:
    """
    Calls a value factory with fresh copies of its arguments.

    Args:
        plan: The value-factory plan.

    Returns:
        The factory's result, which an async factory leaves to be awaited.

    Examples:
        >>> from riko.types._resource import build_factory_plan
        >>>
        >>> plan = build_factory_plan(dict, cleanup=False, name="main")
        >>> call_factory(plan)
        {'name': 'main'}

    """
    return _call_thawed(plan.func, *plan.args, **plan.kwargs)


@overload
def build_context_manager[T](
    plan: SyncLifecyclePlan[T],
) -> AbstractContextManager[T]: ...
@overload
def build_context_manager[T](
    plan: AsyncLifecyclePlan[T],
) -> AbstractAsyncContextManager[T]: ...
def build_context_manager[T](
    plan: SyncLifecyclePlan[T] | AsyncLifecyclePlan[T],
) -> AbstractContextManager[T] | AbstractAsyncContextManager[T]:
    """
    Builds a lifecycle plan's context manager with fresh copies of its arguments.

    Args:
        plan: The sync or async lifecycle plan.

    Returns:
        The context manager to enter.

    Examples:
        >>> from riko.types._resource import build_lifecycle_plan
        >>>
        >>> def db(name):
        ...     yield {"name": name}
        >>>
        >>> plan = build_lifecycle_plan(db, "main")
        >>> with build_context_manager(plan) as connection:
        ...     connection
        {'name': 'main'}

    """
    return _call_thawed(plan.enter, *plan.args, **plan.kwargs)


__all__ = [
    "AsyncPassingGeneratorExit",
    "PassingGeneratorExit",
    "WorkerLifecycle",
    "build_context_manager",
    "call_factory",
]
