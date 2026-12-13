# vim: sw=4:ts=4:expandtab
"""
Runs an async execution's resources and hosted tasks in one task of its own.

A resource that holds a cancel scope or task group must be entered and exited by the
same task. The driver is that task. It enters each resource for its caller, hosts the
execution's background tasks beside them, and unwinds both when the execution stops.
Whichever task closes the execution never touches the resources' scopes.
"""

from __future__ import annotations

import math
from collections import deque
from contextlib import AsyncExitStack, ExitStack, suppress
from contextvars import copy_context
from functools import partial
from typing import TYPE_CHECKING, NoReturn

from attrs import define, field

from riko.bado._backend import (
    CancelScope,
    Event,
    async_sleep,
    checkpoint,
    create_task_group,
    current_time,
    get_cancelled_exc_class,
    move_on_after,
    start_root_task,
)
from riko.bado._util import HostedTask
from riko.base._exceptions import PipelineError, PipelineStateError, get_exc_info
from riko.base._funcutils import resolve_default
from riko.base._iterutils import log_failures, raise_stored, with_cause

from ._execution import Acquired, Acquisition, FailedAcquisition

if TYPE_CHECKING:
    from asyncio import Task
    from collections.abc import Awaitable, Callable, Coroutine
    from contextlib import AbstractAsyncContextManager
    from contextvars import Context
    from types import TracebackType

    from anyio.abc import TaskGroup, TaskStatus

    from riko.base._exceptions import ExcInfo
    from riko.types._wrappers import AsyncFunc

type _Leaf = Callable[[], Coroutine[object, object, object]]
type _Queued = tuple[Callable[[], Awaitable[None]], Callable[[BaseException], None]]

_CANCELLED_ENTRY_MSG = "entering the resource was cancelled"
_CANCELLED_DRV_MSG = "the execution's task was cancelled"
_SCOPE_ENDED_MSG = "a resource's scope ended the execution"
_ENTER_ACTION = "enter a resource"
_START_ACTION = "start a task"
_GUARD_ACTION = "guard a call in"
_CLOSE_ACTION = "start a close in"
_NO_EXC_INFO: ExcInfo = (None, None, None)
_build_closing_error = partial(PipelineStateError, "closing", subject="execution")


async def _exit_cancelled[T](
    cm: AbstractAsyncContextManager[T],
    cleanup: CancelScope,
    deadline: float,
    timeout: float,
) -> None:
    """
    Exits ``cm`` with the error that ends its cancelled entry.

    ``cleanup`` is the scope entered just before ``cm``. It shields the exit until
    ``deadline`` (or ``timeout`` from now) seconds before an unwind sets one. Otherwise
    a cleanup's first await would stop it. ``cm`` exits inside ``cleanup``. A scope it
    holds is still the current one when it exits that scope.

    ``cm`` usually exits with the cancellation of the scope it was entered in. A
    resource that holds its own shielded scope never sees that cancellation. It exits
    with the entry's ``PipelineError`` instead. Either way, the entry ends as cancelled.
    """
    until = deadline if math.isfinite(deadline) else current_time() + timeout

    try:
        await checkpoint()
    except get_cancelled_exc_class() as error:
        cleanup.shield, cleanup.deadline = True, until

        if not await cm.__aexit__(*get_exc_info(error)):
            raise
    else:
        cleanup.shield, cleanup.deadline = True, until
        await cm.__aexit__(*get_exc_info(PipelineError(_CANCELLED_ENTRY_MSG)))


@define
class _Window:
    """
    The unwind deadline that a driver's shielded steps share, and whether one passed it.

    Each unwind step (e.g., stopping the leaves) runs shielded from cancellation. A
    resource whose own scope ends the driver also cancels the driver's task. An
    unshielded step would stop at its first await.

    Every shield lifts after ``deadline`` (``timeout`` seconds after the unwind starts).
    A cut off step sets ``timed_out``. An unwind end lifts ``deadline``, so a later step
    gets its own ``timeout``.
    """

    deadline: float = math.inf
    timed_out: bool = False


@define(eq=False)
class _Entry[T]:
    """
    Enters one resource for the driver behind a scope only its entry may cancel.

    The scope stays open for the resource's life. A resource that holds a cancel scope
    (or task group) nests inside it, and exits with the resource. A cleanup scope sits
    between them. It lets the entry's cancellation through, and shields the resource's
    exit. The resource exits its own scopes while they are still the current ones.

    ``record`` receives the outcome once the resource's exit is registered and before
    ``done`` is set, unless the entry was cancelled.
    """

    cm: AbstractAsyncContextManager[T]
    record: Callable[[Acquisition[T]], None] | None = None
    window: _Window = field(kw_only=True)
    timeout: float = field(default=math.inf, kw_only=True)
    done: Event = field(factory=Event, init=False)
    outcome: Acquisition[T] = field(
        factory=lambda: FailedAcquisition(_build_closing_error(_ENTER_ACTION)),
        init=False,
    )
    _scope: CancelScope = field(factory=CancelScope, init=False)
    _cleanup: CancelScope = field(factory=CancelScope, init=False)
    _scopes: ExitStack = field(factory=ExitStack, init=False)
    _entered: bool = field(default=False, init=False)
    _cancelled: bool = field(default=False, init=False)

    async def __aenter__(self) -> T:
        cancelled: Acquisition[T] = FailedAcquisition(
            PipelineError(_CANCELLED_ENTRY_MSG)
        )
        self._scopes.enter_context(self._scope)
        self._scopes.enter_context(self._cleanup)

        try:
            value = await self.cm.__aenter__()

            if self._scope.cancel_called:
                cm, cleanup = self.cm, self._cleanup
                await _exit_cancelled(cm, cleanup, self.window.deadline, self.timeout)
        except Exception as error:  # noqa: BLE001 (replayed by the outcome)
            self._scopes.__exit__(*_NO_EXC_INFO)
            failed = FailedAcquisition(error)
            outcome = cancelled if self._scope.cancel_called else failed
        except BaseException as error:
            if not self._scopes.__exit__(*get_exc_info(error)):
                raise

            outcome = cancelled
        else:
            if self._scope.cancel_called:
                self._scopes.__exit__(*_NO_EXC_INFO)
                outcome = cancelled
            else:
                self._entered = True
                outcome = Acquired(value)

        self._cancelled = outcome is cancelled
        self.outcome = outcome
        return outcome.unwrap()

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        """
        Exits the resource shielded from cancellation until the unwind deadline.

        Resources stay entered for their whole life. So each one nests inside any cancel
        scope that an earlier resource holds. When that earlier scope is cancelled,
        every later resource is cancelled with it. Without the shield, its exit would
        stop at its first await.
        """
        cleanup, suppressed = self._cleanup, False
        cleanup.shield, cleanup.deadline = True, self.window.deadline

        with self._scopes:
            suppressed = bool(await self.cm.__aexit__(kind, error, traceback))

        self.window.timed_out |= cleanup.cancelled_caught
        return suppressed

    def cancel_entry(self) -> None:
        """Cancels the entry while it is in flight and does nothing once entered."""
        if not self._entered:
            self._scope.cancel()

    def fail(self, error: BaseException) -> None:
        """Fails an entry the driver will not enter, and releases its caller."""
        self.outcome = FailedAcquisition(error)
        self.done.set()

    def finish(self) -> None:
        """
        Records the outcome unless the entry was cancelled, then releases its caller.

        A failed record becomes the caller's outcome. The resource still exits with the
        others.
        """
        try:
            if self.record is not None and not self._cancelled:
                self.record(self.outcome)
        except Exception as error:  # noqa: BLE001 (raised to the caller)
            self.outcome = FailedAcquisition(error)
        finally:
            self.done.set()


@define(eq=False)
class _LeafHost:
    """
    Hosts the execution's leaf tasks in a task group and cancel scope of their own.

    A leaf runs in the context its caller had when it was started. Leaves hold their own
    failures. One that raises ends the host. Subsequent starts raise its failure. A
    guarded block runs in its caller's task, and the host cancels it when it stops.
    """

    task: HostedTask = field(factory=HostedTask, init=False)
    failure: Exception | None = field(default=None, init=False)
    timed_out: bool = field(default=False, init=False)
    calls: set[HostedTask] = field(factory=set, init=False)
    _group: TaskGroup | None = field(default=None, init=False)
    _pending: list[tuple[Context, _Leaf]] = field(factory=list, init=False)

    async def run(self, *, task_status: TaskStatus[None]) -> None:
        """Runs the leaf group until it is stopped or a leaf raises out of it."""
        try:
            with self.task.scope:
                async with create_task_group() as group:
                    self._group = group

                    for context, func in self._pending:
                        context.run(group.start_soon, func)

                    self._pending.clear()
                    task_status.started()
                    await async_sleep(math.inf)
        except Exception as failure:  # noqa: BLE001 (raised by the next start)
            self.failure = failure
        finally:
            self._group = None
            self.task.done.set()

    def start_soon(self, context: Context, func: _Leaf) -> None:
        """Starts a leaf in ``context``, or queues it until the group is up."""
        if self.failure is not None:
            raise_stored(self.failure)

        if self._group is not None:
            context.run(self._group.start_soon, func)
        elif self.task.done.is_set():
            raise _build_closing_error(_START_ACTION)
        else:
            self._pending.append((context, func))

    async def stop(self, deadline: float = math.inf) -> None:
        """
        Cancels the leaves and guarded blocks, then waits until all have ended.

        The wait runs shielded from cancellation until the unwind ``deadline``. A wait
        cut off there sets ``timed_out``.
        """
        calls = tuple(self.calls)

        for call in calls:
            call.scope.cancel()

        with CancelScope(shield=True, deadline=deadline) as wait:
            await self.task.stop()

            for call in calls:
                await call.done.wait()

        self.timed_out |= wait.cancelled_caught


@define(eq=False)
class _Guard:
    """
    Runs one guarded block in a cancel scope that the leaf host cancels when it stops.

    The scope is registered with the host only while the block runs. If the host
    cancelled the block, the exit awaits ``stopped``. This raises in place of whatever
    the block returned or raised. Passes errors the block raised after its cancellation,
    e.g., a late error, to ``stopped``. Without a host, the block runs unguarded.
    """

    host: _LeafHost | None
    stopped: Callable[[Exception | None], Awaitable[NoReturn]]
    task: HostedTask = field(factory=HostedTask, init=False)

    async def __aenter__(self) -> None:
        if self.host is not None:
            self.host.calls.add(self.task)
            self.task.scope.__enter__()

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        suppressed = False

        if self.host is not None:
            try:
                suppressed = self.task.scope.__exit__(kind, error, traceback)
            finally:
                self.host.calls.discard(self.task)
                self.task.done.set()

        late = None if isinstance(error, StopAsyncIteration) else error
        is_late = suppressed or error is None or isinstance(error, Exception)

        if self.task.scope.cancel_called and is_late:
            await self.stopped(late if isinstance(late, Exception) else None)


@define(eq=False)
class Driver:
    """
    Enters an async execution's resources and hosts its tasks in one task.

    The task starts at the first entry or hosted task and runs in ``context``. A
    resource whose own scope ends the task stops the driver as if the execution had
    closed. Every later call then raises the failures.
    """

    timeout: float
    context: Context
    _work: AsyncExitStack[bool] = field(factory=AsyncExitStack[bool], init=False)
    resources: AsyncExitStack[bool] = field(factory=AsyncExitStack[bool], init=False)
    _entries: deque[_Queued] = field(factory=deque, init=False)
    _host: _LeafHost | None = field(default=None, init=False)
    _group: TaskGroup | None = field(default=None, init=False)
    _closes: list[tuple[Context, _Leaf]] = field(factory=list, init=False)
    _done: Event | None = field(default=None, init=False)
    _task: Task[None] | None = field(default=None, init=False)
    _wake: Event | None = field(default=None, init=False)
    _cancel_serving: Callable[[], None] | None = field(default=None, init=False)
    _exc_info: ExcInfo | None = field(default=None, init=False)
    _interrupt: BaseException | None = field(default=None, init=False)
    _failure: BaseException | None = field(default=None, init=False)
    _suppressed: bool = field(default=False, init=False)
    _window: _Window = field(factory=_Window, init=False)

    @property
    def timed_out(self) -> bool:
        """Whether an unwind step, or the caller's wait in ``stop``, ran out of time."""
        return self._window.timed_out

    @timed_out.setter
    def timed_out(self, value: bool) -> None:
        self._window.timed_out = value

    @property
    def is_started(self) -> bool:
        """Whether the driver's task has started."""
        return self._done is not None

    def _require_open(self, action: str) -> None:
        """Requires a driver that has neither failed nor begun to stop."""
        if self._failure is not None:
            raise_stored(self._failure)

        if self._exc_info is not None:
            raise _build_closing_error(action)

    def _fail_entries(self) -> None:
        closing = _build_closing_error(_ENTER_ACTION)

        while self._entries:
            _, fail = self._entries.popleft()
            fail(closing)

    async def _serve[T](self, entry: _Entry[T]) -> None:
        self._cancel_serving = entry.cancel_entry

        try:
            with suppress(Exception):
                await self.resources.enter_async_context(entry)
        except get_cancelled_exc_class():
            entry.fail(_build_closing_error(_ENTER_ACTION))
            raise
        except BaseException as error:
            entry.fail(error)
            raise
        finally:
            self._cancel_serving = None

        entry.finish()

    async def close_shielded(
        self, func: AsyncFunc[object], *args: object, **kwargs: object
    ) -> None:
        """
        Awaits a close that cancellation can't interrupt, up to a deadline.

        Finishes the close even if its caller is cancelled or a resource cancels the
        task. While the driver stops, the close has the unwind's deadline. Otherwise,
        even after the driver has stopped, it has ``timeout`` seconds from its start to
        finish the close.

        A close that misses its deadline is cut off and sets ``timed_out`` instead of
        raising. The execution's exit then raises one ``TimeoutError`` for it. A close
        cut off after the exit goes unreported.

        Args:
            func: Called with ``args`` and ``kwargs`` to start the close.
            args: Positional arguments forwarded to ``func``.

        Keyword Args:
            kwargs: Keyword arguments forwarded to ``func``.

        Examples:
            >>> from contextvars import copy_context
            >>> from riko import run
            >>>
            >>> async def main():
            ...     driver, log = Driver(1, copy_context()), []
            ...
            ...     async def close():
            ...         log.append("closed")
            ...
            ...     await driver.close_shielded(close)
            ...     return log, driver.timed_out
            >>>
            >>> run(main)
            (['closed'], False)

        """
        deadline = self._window.deadline
        until = deadline if math.isfinite(deadline) else current_time() + self.timeout

        with CancelScope(shield=True, deadline=until) as wait:
            await func(*args, **kwargs)

        self.timed_out |= wait.cancelled_caught

    def push_async_callback(
        self, func: AsyncFunc[None], *args: object, **kwargs: object
    ) -> None:
        """
        Registers a callback that runs when the resources exit.

        Runs ``func`` after the work ends, alongside the resource exits. Callbacks and
        resources unwind last in, first out. It runs shielded from cancellation until
        the unwind deadline.

        Args:
            func: Called with ``args`` and ``kwargs`` when the resources exit.
            args: Positional arguments forwarded to ``func``.

        Keyword Args:
            kwargs: Keyword arguments forwarded to ``func``.

        """
        self.resources.push_async_callback(self.close_shielded, func, *args, **kwargs)

    def push_work_callback(
        self, func: AsyncFunc[None], *args: object, **kwargs: object
    ) -> None:
        """
        Registers a callback that ends active work before the resources close.

        Runs ``func`` after the leaves stop and before any resource exits. It runs
        shielded from cancellation until the unwind deadline.

        Args:
            func: Called with ``args`` and ``kwargs`` when the work ends.
            args: Positional arguments forwarded to ``func``.

        Keyword Args:
            kwargs: Keyword arguments forwarded to ``func``.

        """
        self._work.push_async_callback(func, *args, **kwargs)

    async def _unwind(self, host: _LeafHost | None, cleanup: CancelScope) -> None:
        """
        Unwinds the stacks and latches the failure every later call raises.

        The leaves stop first, so no leaf is still reading a stream when the work stack
        closes it. The resources then receive the stop exception, or the work stack's
        failure when it raised one. The work stack closes without the stop exception,
        so it holds only callbacks. An exit handler there could not see or suppress it.
        """
        exc_info = resolve_default(self._exc_info, _NO_EXC_INFO)
        self._window.deadline = cleanup.deadline
        unwind_failure: BaseException | None = None
        stacks = AsyncExitStack[bool]()
        stacks.push_async_exit(self.resources)
        stacks.push_async_callback(self.close_shielded, self._work.aclose)
        cancelled_exc_class = get_cancelled_exc_class()

        if host is not None:
            stacks.push_async_callback(host.stop, self._window.deadline)

        try:
            self._suppressed = await stacks.__aexit__(*exc_info)
        except cancelled_exc_class:
            raise
        except BaseException as failure:  # noqa: BLE001 (raised by the stop)
            unwind_failure = failure
        finally:
            self._failure = interrupt = self._interrupt

            if unwind_failure is not None or interrupt is None:
                self._failure = unwind_failure
            elif self._suppressed:
                self._failure = with_cause(PipelineError(_SCOPE_ENDED_MSG), interrupt)
            elif isinstance(interrupt, cancelled_exc_class):
                self._failure = with_cause(PipelineError(_CANCELLED_DRV_MSG), interrupt)

    async def _drive(self, host: _LeafHost, done: Event) -> None:
        try:
            with CancelScope() as cleanup:
                async with create_task_group() as tg:
                    self._group = tg

                    for context, close in self._closes:
                        context.run(tg.start_soon, close)

                    self._closes.clear()
                    await tg.start(host.run)

                    try:
                        while self._exc_info is None:
                            if self._entries:
                                serve, _ = self._entries.popleft()
                                await serve()
                            else:
                                self._wake = Event()
                                await self._wake.wait()
                    except BaseException as interrupt:  # noqa: BLE001 (unwound as a stop)
                        self._interrupt = interrupt
                        self._exc_info = get_exc_info(interrupt)

                    self._fail_entries()
                    cleanup.deadline = current_time() + self.timeout
                    await self._unwind(host, cleanup)

            self.timed_out |= cleanup.cancelled_caught or host.timed_out
        except get_cancelled_exc_class():
            raise
        except BaseException as failure:  # noqa: BLE001 (raised by the stop)
            self._failure = failure
        finally:
            self._group, self._window.deadline = None, math.inf
            done.set()

    def _start(self) -> _LeafHost:
        if self._host is None:
            host, done = _LeafHost(), Event()
            self._task = start_root_task(self._drive(host, done), context=self.context)
            self._host, self._done = host, done

        return self._host

    def _wake_driver(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def enter[T](
        self,
        cm: AbstractAsyncContextManager[T],
        *,
        record: Callable[[Acquisition[T]], None] | None = None,
    ) -> T:
        """
        Enters a resource in the driver's task, which also exits it.

        Cancelling a caller while its entry is in flight cancels only that entry.

        Args:
            cm: The resource to enter.

        Keyword Args:
            record: Receives the outcome before the caller is released, even when the
                caller has been cancelled in the meantime.

        Returns:
            The resource's value.

        Raises:
            PipelineStateError: If the driver has begun to stop.

            BaseException: The resource's entry failure, or the failure that ended the
                driver.

        """
        self._require_open(_ENTER_ACTION)
        entry = _Entry(cm, record, window=self._window, timeout=self.timeout)
        queued: _Queued = (partial(self._serve, entry), entry.fail)
        self._entries.append(queued)
        self._start()
        self._wake_driver()

        try:
            await entry.done.wait()
        finally:
            if queued in self._entries:
                self._entries.remove(queued)
            elif not entry.done.is_set():
                entry.cancel_entry()

        return entry.outcome.unwrap()

    def start_soon(self, func: Callable[[], Coroutine[object, object, object]]) -> None:
        """
        Starts a task beside the resources and in the caller's current context.

        The task must hold its own failures. It is cancelled when the driver stops,
        before any run or stream closes, and before any resource exits.

        Args:
            func: Starts the task's coroutine.

        Raises:
            PipelineStateError: If the driver has begun to stop.
            BaseException: The failure that ended the driver, or a task that raised.

        """
        self._require_open(_START_ACTION)
        self._start().start_soon(copy_context(), func)

    def start_close(self, func: AsyncFunc[object], *args: object) -> None:
        """
        Starts a close in the driver's task group, in the caller's context.

        Runs the close beside the driver's unwind. Cancellation can't interrupt the
        close before its deadline (see ``close_shielded``). Starts the driver if
        necessary. A driver that is stopping stops its leaf tasks first, and finishes
        stopping only once the close ends.

        Args:
            func: Called with ``args`` to start the close. Must catch its own failures
                rather than raise them.

            args: Positional arguments forwarded to ``func``.

        Raises:
            PipelineStateError: If the driver has stopped, or stopped without starting.

        """
        context, done = copy_context(), self._done
        is_stopped = self._exc_info is not None if done is None else done.is_set()
        close = partial(self.close_shielded, func, *args)

        if self._group is not None:
            context.run(self._group.start_soon, close)
        elif is_stopped:
            raise _build_closing_error(_CLOSE_ACTION)
        else:
            self._start()
            self._closes.append((context, close))

    async def _raise_stopped(self, late: Exception | None) -> NoReturn:
        """
        Waits for the driver to stop, then raises the failure that ended it.

        After a clean close, instead raises a closing error with ``late`` noted on it.
        """
        closing = _build_closing_error(_GUARD_ACTION)

        if self._done is not None:
            await self._done.wait()

        if self._failure is None and late is not None:
            log_failures("the cancelled call", late, primary=closing)

        raise_stored(resolve_default(self._failure, closing))

    def guard(self) -> _Guard:
        """
        Guards a caller's task block and releases no resources while it runs.

        If stopped while the block runs, e.g., because a resource's own scope ended,
        cancels the block and waits for it to exit before releasing any resource. Then
        raises the failure that stopped the run. Discards whatever the block returned or
        raised after its cancellation.

        Raises a closing error instead if the execution closed cleanly. In this case it
        logs any error the block raised after its cancellation as a note on the closing
        error.

        A driver that has not started has nothing that could end the run. In that case
        the guard does not start it, and the block runs unguarded.

        Examples:
            >>> from contextvars import copy_context
            >>> from riko import run
            >>>
            >>> async def main():
            ...     driver = Driver(1, copy_context())
            ...
            ...     async with driver.guard():
            ...         return "read"
            >>>
            >>> run(main)
            'read'

        Returns:
            An async context manager for the block. Its exit raises as described above
            when the driver cancelled the block.

        Raises:
            PipelineStateError: If the driver has begun to stop.
            BaseException: The failure that ended the driver.

        """
        self._require_open(_GUARD_ACTION)
        return _Guard(self._host, self._raise_stopped)

    async def stop(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        """
        Stops the driver and unwinds its stacks with the caller's exception.

        The caller's wait runs shielded from cancellation for at most ``timeout``
        seconds. An unstarted driver unwinds in the caller's task under the same bound.
        On timeout, a started driver keeps unwinding in its own task.

        Args:
            kind: The type of the exception the execution is closing with.
            error: The exception the execution is closing with.
            traceback: The exception's traceback.

        Returns:
            Whether ``error`` was suppressed. ``False`` when the wait timed out.

        Raises:
            BaseException: A failure from unwinding, or the failure that ended the
                driver.

        """
        if self._exc_info is None:
            self._exc_info = (kind, error, traceback)

        if self._done is None:
            with CancelScope(shield=True), move_on_after(self.timeout) as wait:
                await self._unwind(None, wait)

            self._window.deadline = math.inf
        else:
            if self._cancel_serving is not None:
                self._cancel_serving()

            self._fail_entries()
            self._wake_driver()

            with CancelScope(shield=True), move_on_after(self.timeout) as wait:
                await self._done.wait()

        self.timed_out |= wait.cancelled_caught

        if self._failure is not None and not wait.cancelled_caught:
            raise_stored(self._failure)

        return self._suppressed and not wait.cancelled_caught
