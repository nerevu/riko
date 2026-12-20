# vim: sw=4:ts=4:expandtab
"""
Private asynchronous execution that runs an execution plan.

It holds an async exit stack that closes a run's acquired resources and runs blocking
sync components on worker threads. It gives its mappable nodes a shared limit on the
number of concurrent items.
"""

from __future__ import annotations

import contextvars
import typing
from collections.abc import AsyncIterable, AsyncIterator, Callable, Iterable
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import copy_context
from functools import cached_property, partial
from itertools import repeat
from operator import attrgetter, itemgetter
from typing import TYPE_CHECKING, Any, ClassVar, Literal, NamedTuple, Self

from attrs import Factory, define, field
from more_itertools import partition

from riko.bado._aiterutils import aauto_close, aclose_noting, as_async, maybe_aclosing
from riko.bado._async_tee import AsyncTee
from riko.bado._backend import (
    Event,
    Semaphore,
    create_task,
    get_cancelled_exc_class,
    get_current_task,
    get_task_context,
    lowlevel,
    require_asyncio,
)
from riko.bado._concurrent import async_flat_map, async_flat_map_unordered
from riko.bado._fan_in import build_fan_in
from riko.bado._map import raising_cancelled_call
from riko.bado._util import amap_values, as_awaitable, asyncify, maybe_async, syncify
from riko.bado.itertools import aislice, amap
from riko.base._config import DEFAULT_OUTPUT
from riko.base._exceptions import InvalidPipelineError, PipelineError
from riko.base._funcutils import call_if_distinct, compose, compose_inner
from riko.base._guards import AsyncClosable, require_mapping
from riko.base._iterutils import auto_close
from riko.base._require_guards import require_instance, require_non_null
from riko.coercion._sequences import listize
from riko.definitions._nodes import CallableNode
from riko.types._feed import (
    AsyncEnvelopes,
    AsyncEnvelopeStream,
    AsyncItemCall,
    AsyncOutputPorts,
    AsyncPortMap,
    ItemCall,
    _ItemEnvelope,  # pyright: ignore[reportPrivateUsage]
)
from riko.types._io import resolve_closer
from riko.types._resource import (
    AsyncLifecyclePlan,
    ExternalPlan,
    ResourcePlan,
    SyncLifecyclePlan,
    ValueFactoryPlan,
    ValuePlan,
)
from riko.types._streams import require_any_stream, require_async_stream, require_stream
from riko.types._workflow import OUT
from riko.types._wrappers import RunsItems

from ._adapt import to_async, to_sync
from ._concurrency import build_item_call
from ._driver import Driver
from ._execution import (
    BRANCH_COUNT_MSG,
    DEFAULT_ENVELOPES,
    SHUTDOWN_MSG,
    Acquired,
    Acquisition,
    AsyncExecSteps,
    FailedAcquisition,
    _BaseExecution,  # pyright: ignore[reportPrivateUsage]
    aclosing_unopened_seed_on_error,
    lending_threads,
    resolve_item_limiter,
)
from ._prepared import NO_PIPE_MSG, ExecutionExtras, PreparedNode, PreparedSplitter
from ._provenance import NodeProvenance, agen_result_envelopes
from ._resource_acquisition import (
    AsyncPassingGeneratorExit,
    WorkerLifecycle,
    build_context_manager,
    call_factory,
)
from ._sync_execution import take_streams

if TYPE_CHECKING:
    from collections import Counter
    from collections.abc import AsyncGenerator, Awaitable, Iterator, Mapping
    from contextlib import AbstractAsyncContextManager
    from types import TracebackType

    from riko.bado._concurrent import StartSoon
    from riko.definitions._context import Context
    from riko.definitions._resource_definition import Resource
    from riko.types._enums import IdentityMode
    from riko.types._feed import EnvelopeGenerator
    from riko.types._resource import Cleanup
    from riko.types._streams import AnyIterable, AsyncStreamOf, Cascade, StreamOf
    from riko.types._workflow import NodeId, OutputName, Port, PortKey
    from riko.types._wrappers import AsyncFunc, Func

    from ._adapt import WorkerCall
    from ._execution import _Reservation  # pyright: ignore[reportPrivateUsage]
    from ._prepared import (
        AnyPreparedNode,
        AsyncInterface,
        ExecutionPlan,
        NodeInputs,
        SyncInterface,
    )

_get_value = attrgetter("value")


def _aunwrap[T](envelopes: AsyncStreamOf[_ItemEnvelope[T]]) -> aauto_close[T]:
    """Unwraps each envelope's value and closes ``envelopes`` once the stream ends."""
    return aauto_close(amap(_get_value, envelopes), envelopes)


@define(eq=False)
class _GuardedStream[T]:
    """
    A run's output stream as its consumer reads it.

    If a resource fails while the consumer is reading, the execution cancels that read
    and waits for it to stop before releasing the resource. Closing it closes the
    wrapped stream as the execution's shutdown would: shielded from cancellation and
    bounded by the shutdown timeout.
    """

    _stream: aauto_close[T]
    _driver: Driver

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> T:
        async with self._driver.guard():
            item = await anext(self._stream)

        return item

    async def aclose(self) -> None:
        """Closes the wrapped stream."""
        await self._driver.run_shielded(self._stream.aclose)


async def _agen_envelopes[T](
    call: AsyncItemCall[T],
    node_id: NodeId,
    identity: IdentityMode | None,
    envelopes: AsyncEnvelopeStream[T],
) -> AsyncEnvelopeStream[T]:
    """
    Runs a mappable node's per-item call on each envelope's value, one item at a time.

    Closes the item being read when ``envelopes`` is closed early.

    Raises:
        CancelledCallError: If a call or input read cancels itself.

    """
    with raising_cancelled_call():
        async for parent in envelopes:
            results = call(parent.value)
            args = (node_id, results, parent, identity)

            async with maybe_aclosing(agen_result_envelopes(*args)) as _envelopes:
                async for envelope in _envelopes:
                    yield envelope


async def _awrap[T](
    values: AsyncStreamOf[T],
    envelopes: AsyncEnvelopeStream[object],
    fail: Callable[[Exception], None],
    *,
    strict: bool,
    node_id: NodeId,
    port: Port,
) -> AsyncEnvelopeStream[T]:
    """
    Matches each ``values`` with the input envelope it came from.

    By default, stops when either ``values`` or ``envelopes`` run out, like ``zip``.
    With ``strict``, it works like ``zip(…, strict=True)``: it verifies that neither
    ``values`` nor ``envelopes`` runs out before the other. A mismatch fails every
    splitter branch.

    Raises:
        PipelineError: If ``strict``, and the port yields a different number of items
            than the splitter read.

    """
    comparison: str | None = None

    async for value in values:
        if (envelope := await anext(envelopes, None)) is None:
            if strict:
                comparison = "more"

            break

        yield envelope.with_value(value)
    else:
        if strict and await anext(envelopes, None) is not None:
            comparison = "fewer"

    if comparison is not None:
        error = PipelineError(BRANCH_COUNT_MSG.format(node_id, port, comparison))
        fail(error)
        raise error


async def _aclose_streams(
    primary: BaseException | None, *streams: object, start_soon: StartSoon
) -> None:
    """
    Closes every stream and notes a closing failure on ``primary`` when there is one.

    A cancellation doesn't count as ``primary``, since its scope discards the note.
    ``start_soon`` starts each sync closer that a cancellation keeps from running.

    Raises:
        Exception: Whatever the one failing close raises, when there is no ``primary``.
        ExceptionGroup: If several closes fail and there is no ``primary``.

    """
    empty = as_async(())
    close = aauto_close(empty, *streams, inline=False, start_soon=start_soon).aclose
    await aclose_noting(close, "closing the splitter's streams", primary=primary)


async def _atake_streams(
    count: int, streams: AsyncIterable[AsyncStreamOf[object]], *, start_soon: StartSoon
) -> list[AsyncStreamOf[object]]:
    """
    Takes up to ``count`` of a splitter's async streams.

    Closes ``streams`` after taking. When taking one or closing ``streams`` fails,
    closes each stream it took.
    """
    _streams: list[AsyncStreamOf[object]] = []

    try:
        async with maybe_aclosing(aislice(streams, count)) as taken:
            async for stream in taken:
                _streams.append(stream)
    except BaseException as primary:
        await _aclose_streams(primary, *_streams, start_soon=start_soon)
        raise

    return _streams


def _push_async_closer[T](
    callback: Callable[[AsyncFunc[object]], object],
    value: T,
    cleanup: Cleanup[T] | Literal[False] | None = None,
    inline: bool = False,
) -> None:
    """Hands ``callback`` the value's closer to await later, if it has one."""
    closer = resolve_closer(value, cleanup=cleanup, is_async=True)

    if closer is not None:
        runner = maybe_async.using(inline=inline, abandon_on_cancel=True)
        callback(runner.partial(closer))


async def _run_in_context(
    func: AsyncFunc[object], context: contextvars.Context
) -> None:
    """
    Runs ``func`` in ``context`` and its own task unless this task also runs there.

    Reads and closes a seed in the context it was opened in. A seed that set a context
    variable there can then reset it.
    """
    if get_task_context() is context:
        await func()
    else:
        await create_task(_run_in_context(func, context), context=context)


def _gen_from[T](stream: StreamOf[T]) -> StreamOf[T]:
    """
    Passes a stream's items on without closing it.

    Unlike ``yield from``, leaves ``stream`` open when this generator closes.
    """
    for item in stream:  # noqa: UP028
        yield item


@define(eq=False)
class _SyncNodeOutput(AsyncIterator[_ItemEnvelope[object]]):
    """A sync-only node's envelope stream asynchronously read via a worker thread."""

    provenance: NodeProvenance[object]
    results: StreamOf[object]
    envelopes: aauto_close[_ItemEnvelope[object]]

    async def __anext__(self) -> _ItemEnvelope[object]:
        return await anext(self.envelopes)

    async def aclose(self) -> None:
        """Closes the asynchronous envelope stream."""
        await self.envelopes.aclose()

    def gen_envelopes(self) -> EnvelopeGenerator[object]:
        """Wraps the node's sync results in envelopes on the worker thread."""
        return self.provenance.gen_envelopes(_gen_from(self.results))


@define(eq=False)
class _RunStream[T]:
    """
    One run's output stream that closes the streams the run registered with it.

    It also carries the run's context, sync call worker, and closer starter. Each read
    lends the run's node threads to the runs it starts. Closing it closes the streams
    last built first.
    """

    context: Context | None
    _reservation: _Reservation
    worker: WorkerCall
    start_closer: StartSoon
    _steps: list[AsyncClosable] = field(factory=list, init=False)
    output: object = field(default=None, init=False)
    _closed: bool = field(default=False, init=False)

    @property
    def _output(self) -> AsyncStreamOf[T]:
        """The endpoint's stream that the run reads."""
        cls = AsyncIterator
        return require_instance(cls, self.output, "the run's output", error=TypeError)

    def add(self, *streams: AsyncClosable) -> None:
        """Adds streams to the built run."""
        self._steps.extend(streams)

    def adopt[S, **P](
        self, func: Callable[P, list[StreamOf[S]]], /, *args: P.args, **kwargs: P.kwargs
    ) -> list[_Taken[S]]:
        """
        Calls ``func``, converts the result to async streams, and adds them to the run.

        Runs inside a worker trip. The run closes each stream even when a cancellation
        discards the trip's result. ``func`` runs in a copy of the trip's context
        variables, and the conversion reads and closes each stream in a copy of its own.

        Returns:
            Each stream ``func`` returned, with the async stream that pulls it through
            the run's worker and closes it.

        """
        variables = copy_context()
        _streams = variables.run(func, *args, **kwargs)
        worker, start_soon = self.worker, self.start_closer
        streams = [
            to_async(worker, s, context=variables.copy(), start_soon=start_soon)
            for s in _streams
        ]
        self.add(*streams)
        return list(map(_Taken, _streams, streams))

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> T:
        try:
            with lending_threads(self._reservation):
                item = await anext(self._output)
        except BaseException:
            self._reservation.release()
            raise

        return item

    async def aclose(self) -> None:
        """Closes every node stream, last built first, then releases the threads."""
        if not self._closed:
            self._closed = True

            try:
                async with AsyncExitStack() as stack:
                    for step in self._steps:
                        stack.push_async_callback(step.aclose)
            finally:
                self._reservation.release()


class _Taken[T](NamedTuple):
    """A stream plus the async stream that pulls and closes it."""

    raw: StreamOf[T]
    stream: aauto_close[T]


@define(eq=False)
class AsyncExecution[T](_BaseExecution[AsyncExitStack[bool]]):
    """
    Runs an execution plan asynchronously behind one exit stack.

    Enters and exits async resources in one execution task. A resource that holds a
    cancel scope or task group survives being closed from another task. Blocking sync
    components run on a worker thread through the bridge. The execution settings decide
    whether mappable nodes run several items at once. Those nodes all share one limit on
    items in flight.
    """

    _context: contextvars.Context = field(factory=copy_context, init=False)
    _stack: AsyncExitStack[bool] = field(
        default=Factory(attrgetter("_driver.resources"), takes_self=True), init=False
    )
    _inflight: dict[Resource[object], Event] = field(factory=dict, init=False)
    is_async: ClassVar[bool] = True

    @cached_property
    def _driver(self) -> Driver:
        """The task that enters and exits the execution's async resources."""
        return Driver(self.settings.shutdown_timeout, self._context)

    @cached_property
    def _concurrency_budget(self) -> Semaphore | None:
        """
        A cap shared by all mappable nodes on the number of items in flight.

        ``None`` when the limit is ``math.inf``.
        """
        limit = self.settings.async_policy.limit
        return Semaphore(limit) if isinstance(limit, int) else None

    @property
    def _tee_start_soon(self) -> StartSoon | None:
        """
        The driver's ``start_soon`` when the run may read inputs concurrently.

        A tee read then outlives a reader cancelled mid-read so that its siblings stay
        whole. ``None`` when ``async_policy.limit`` is 1.
        """
        limit = self.settings.async_policy.limit
        return None if limit <= 1 else self._driver.start_soon

    async def __aenter__(self) -> Self:
        require_asyncio()
        return self

    async def _aunwind(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        """
        Stops hosted calls, and closes the run and its resources.

        Runs in the driver task so that no hosted call closes in a stream or outlives a
        resource. Bounds the caller's wait by the settings' ``shutdown_timeout``. Logs
        and notes a timeout as a cleanup failure on the remaining error. Abandons a sync
        close running on a worker after timeout.

        Returns:
            Whether the ``error`` was suppressed. This occurs if a context manager on
            the stack raises, or returns true. A cancellation is never suppressed.

        Raises:
            Exception: The cleanup failure, when there is only one and ``error`` is
                suppressed, ``None``, or a ``GeneratorExit``.

            ExceptionGroup: All cleanup failures, when there are several and ``error``
                is suppressed, ``None``, or a ``GeneratorExit``.

        """
        suppressed, timeout = False, self.settings.shutdown_timeout

        try:
            suppressed = await self._driver.__aexit__(kind, error, traceback)
        except (BaseExceptionGroup, Exception) as exit_error:  # noqa: BLE001 (re-raised after noting)
            self._report_cleanup_errors(exit_error, reraise=True)

        if self._driver.cancelled_caught:
            timeout_msg = f"{SHUTDOWN_MSG} took longer than {timeout} seconds"
            self._cleanup_errors.append(TimeoutError(timeout_msg))

        suppressed &= not isinstance(error, get_cancelled_exc_class())
        self._report_cleanup_errors(None if suppressed else error)
        return suppressed

    async def _shutdown(
        self,
        kind: type[BaseException] | None = None,
        error: BaseException | None = None,
        traceback: TracebackType | None = None,
    ) -> bool:
        suppressed = False

        if not self._closing:
            self._closing = True
            suppressed = await self._aunwind(kind, error, traceback)

        return suppressed

    async def aclose(self) -> None:
        """
        Stops hosted calls, and closes the run and its resources.

        Shields and bounds the caller's wait by the shutdown timeout. Only the first
        call shuts the execution down. A repeated call does nothing.
        """
        await self._shutdown()

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        return await self._shutdown(kind, error, traceback)

    async def enter_async_context[R](self, cm: AbstractAsyncContextManager[R]) -> R:
        """
        Enters an async ``cm`` in the execution's task, which also exits it.

        When ``cm`` only wraps an early close in an error group, the context managers
        entered before it still see the original close.

        Args:
            cm: An asynchronous context manager that exits when the execution exits.

        Returns:
            The value ``cm`` yields on entry.

        """
        self._require_open("add an async resource to")
        return await self._driver.enter_async_context(AsyncPassingGeneratorExit(cm))

    async def _arecord_cleanup_error(
        self, func: AsyncFunc[object], *args: object, **kwargs: object
    ) -> None:
        """Awaits a cleanup callback and saves its failure for the shutdown report."""
        with self._record_cleanup_errors():
            await func(*args, **kwargs)

    @property
    def _start_closer(self) -> StartSoon:
        """Starts each closer in the driver and records its failure."""
        return partial(self._driver.start_closer, self._arecord_cleanup_error)

    def _push_work_callback(self, func: AsyncFunc[object], *args: object) -> None:
        """Registers a callback that closes work before the resources exit."""
        self._require_open("add a work callback to")
        self._driver.push_work_callback(self._arecord_cleanup_error, func, *args)

    def push_async_callback(
        self, func: AsyncFunc[object], /, *args: object, **kwargs: object
    ) -> None:
        """
        Registers an async ``func`` to run during exit-stack unwind.

        Args:
            func: An async callable invoked with ``args`` and ``kwargs`` on shutdown.
            args: Positional arguments forwarded to ``func``.

        Keyword Args:
            kwargs: Keyword arguments forwarded to ``func``.

        """
        self._require_open("add an async callback to")
        callback = self._arecord_cleanup_error
        self._driver.push_async_callback(callback, func, *args, **kwargs)

    def push_async_closer[R](
        self,
        value: R,
        cleanup: Cleanup[R] | Literal[False] | None = None,
        *,
        inline: bool = True,
    ) -> None:
        """
        Registers a value to close when the execution exits.

        Args:
            value: The value to close.

        Keyword Args:
            cleanup: The cleanup to call with ``value`` in place of its own closer, or
                ``False`` to leave it open.

            inline: Whether a sync closer or cleanup runs on the event loop rather than
                on a worker thread.

        """
        _push_async_closer(self.push_async_callback, value, cleanup, inline=inline)

    @asynccontextmanager
    async def _open_factory_value[R](
        self, plan: ValueFactoryPlan[R]
    ) -> AsyncGenerator[R]:
        """Opens a value factory's value and closes it on exit."""
        if plan.is_async:
            raw = call_factory(plan)
        else:
            raw = await asyncify(call_factory, plan)

        value = await as_awaitable(raw)

        async with AsyncExitStack() as stack:
            register = partial(stack.push_async_callback, self._arecord_cleanup_error)
            _push_async_closer(register, value, plan.cleanup)
            yield value

    async def _aopen[R](self, resource: Resource[R]) -> R:
        plan: ResourcePlan[R] = resource._plan  # pyright: ignore[reportPrivateUsage]
        record = partial(self._acquired.__setitem__, resource)

        match plan:
            case ExternalPlan():
                value = plan.value
            case ValuePlan():
                value = plan.value
                self.push_async_closer(value, plan.cleanup, inline=False)
            case ValueFactoryPlan():
                cm = self._open_factory_value(plan)
                value = await self._driver.enter_async_context(cm, record=record)
            case SyncLifecyclePlan():
                _cm = WorkerLifecycle(build_context_manager(plan))
                cm = AsyncPassingGeneratorExit(_cm)
                value = await self._driver.enter_async_context(cm, record=record)
            case AsyncLifecyclePlan():
                cm = AsyncPassingGeneratorExit(build_context_manager(plan))
                value = await self._driver.enter_async_context(cm, record=record)

        return value

    async def _aacquire_entry[R](self, resource: Resource[R]) -> Acquisition[R]:
        try:
            value = await self._aopen(resource)
        except Exception as error:  # noqa: BLE001
            entry: Acquisition[R] = FailedAcquisition(error)
        else:
            entry = Acquired(value)

        return entry

    async def _acquire_entry_once(self, resource: Resource[Any]) -> Acquisition[Any]:
        if resource in self._acquired:
            entry = self._acquired[resource]
        elif (event := self._inflight.get(resource)) is None:
            event = Event()
            self._inflight[resource] = event

            try:
                acquired = await self._aacquire_entry(resource)
            finally:
                del self._inflight[resource]
                event.set()

            entry = self._acquired.setdefault(resource, acquired)
        else:
            await event.wait()
            entry = await self._acquire_entry_once(resource)

        return entry

    async def aacquire[R](self, resource: Resource[R]) -> R:
        """
        Acquires ``resource`` for this execution, resolving it at most once.

        A subsequent request for the same resource replays the first outcome:
        the resolved value, or the original failure when acquisition failed.

        Args:
            resource: The resource definition to open.

        Returns:
            The resolved resource value.

        """
        self._require_open("acquire a resource in")
        entry = await self._acquire_entry_once(resource)
        return entry.unwrap()

    async def _aopen_seed[S](
        self,
        seed: T | AnyIterable[T] | Awaitable[T | AnyIterable[T]],
        wrap: Callable[[AsyncStreamOf[T]], AsyncStreamOf[S]],
    ) -> AsyncStreamOf[S]:
        """
        Opens a seed (through ``wrap``) as the async stream this execution reads.

        Args:
            seed: Items for the workflow output's open input. Resolves an awaitable when
                the run starts. Asynchronously reads a seed that is both sync- and
                async-iterable. Closes the seed once either the run is done reading it
                or the execution exits. Above a concurrency of 1, reads and closes an
                async seed in its own task and in the caller's context. The execution's
                exit wakes that task to close the seed rather than cancel it.

            wrap: Builds the stream from the seed's items, e.g., their envelopes. A task
                that reads an async seed reads it through ``wrap``. A worker pool can
                read the result without its own task.

        """
        async with aclosing_unopened_seed_on_error(seed), self._driver.guard():
            _input = await as_awaitable(seed)

        context = get_task_context()

        async with aclosing_unopened_seed_on_error(_input):
            if isinstance(_input, AsyncIterable):
                iterator = aiter(_input)
                _stream: AsyncStreamOf[T] = aauto_close(iterator)
            else:
                iterator = iter(typing.cast("Iterable[T]", listize(_input)))  # noqa: TID251
                _stream = to_async(maybe_async, iterator, inline=True)

        def push_work(func: AsyncFunc[object]) -> None:
            self._push_work_callback(_run_in_context, func, context)

        push_closer = partial(_push_async_closer, push_work)
        call_if_distinct(push_closer, _input, iterator, inline=True)
        push_closer(_stream, inline=True)

        if isinstance(_input, AsyncIterable) and self._tee_start_soon is not None:
            start_reader = self._driver.start_soon

            def start_soon(func: AsyncFunc[object]) -> None:
                start_reader(partial(_run_in_context, func, context), cancel=False)

            stream = AsyncTee(wrap(_stream), start_soon=start_soon).branch()
            push_closer(stream, inline=True)
        else:
            stream = wrap(_stream)

        return stream

    async def _run_item_on_thread[R, **P](
        self, func: Callable[P, R | Awaitable[R]], /, *args: P.args, **kwargs: P.kwargs
    ) -> R:
        """Runs one item's blocking step on a worker thread within the loop's limit."""
        runner = asyncify.using(limiter=resolve_item_limiter())
        return await self._run_on_node_thread(runner, func, *args, **kwargs)

    def _build_mapped_call(
        self, fn: Func[object], node: PreparedNode, extra: Mapping[str, object], /
    ) -> AsyncItemCall[object]:
        """
        Builds a call that applies a callable node's ``fn`` to one item.

        Runs a sync ``fn`` on a worker thread unless the inline executor is set or
        ``fn`` is async. Awaits a sync callable's awaitable result on the event loop.
        """
        on_loop = self.settings.async_policy.inline or node.async_interface is not None
        mapped = fn if on_loop else partial(self._run_item_on_thread, fn)
        kwargs = {**node.module.conf, **extra}

        if (resources := kwargs.pop("resources", None)) is not None:
            kwargs |= require_mapping(resources, "resources")

        async def call_mapped(item: object) -> AsyncStreamOf[object]:
            yield await maybe_async(mapped, item, **kwargs)

        return call_mapped

    def _build_pulled_call(
        self,
        context: Context | None,
        node: PreparedNode,
        adapted: SyncInterface[Iterator[object]],
        extra: Mapping[str, object],
        /,
    ) -> AsyncItemCall[object]:
        """
        Builds a call that lazily runs one sync-only node's item.

        Runs the synchronous pipe on a worker thread. It reads on the event-loop thread
        when inline executor is set. Each built call runs under the run's ``context``.
        The call starts, reads, and closes each item's stream in one copy of the
        caller's context variables.
        """
        worker, start_soon = self._run_item_on_thread, self._start_closer
        args = (context, node, adapted)

        if self.settings.async_policy.inline:
            call = compose(as_async, build_item_call(*args, **extra))
        else:
            sync_call: ItemCall[object] = build_item_call(*args, **extra)

            async def call_pulled(item: object) -> AsyncStreamOf[object]:
                variables = copy_context()
                aargs = (worker, await worker(variables.run, sync_call, item))
                pulled = to_async(*aargs, context=variables, start_soon=start_soon)

                async with maybe_aclosing(pulled) as results:
                    async for result in results:
                        yield result

            call = call_pulled

        return call

    def _build_native_call(
        self,
        context: Context | None,
        node: PreparedNode,
        interface: AsyncInterface[AsyncIterator[object]],
        extra: dict[str, object],
        /,
    ) -> AsyncItemCall[object]:
        """
        Builds a call that lazily runs one async node's item on the event loop.

        Each built call runs under the run's ``context``.
        """
        prepared = interface.item_call

        if isinstance(prepared, RunsItems):
            run_item = partial(prepared.arun_item, context, extra)
        else:
            # Measures no faster than a closure that unpacks the same keywords
            run_item = partial(prepared, context=context, **extra)

        async def call_native(item: object) -> AsyncStreamOf[object]:
            raw: AnyIterable[object] = await as_awaitable(run_item(item))
            results = require_any_stream(raw, node.module.name)

            async with maybe_aclosing(as_async(results)) as stream:
                async for result in stream:
                    yield result

        return call_native

    def _to_sync[R](self, stream: AsyncStreamOf[R]) -> StreamOf[R]:
        """Pulls an async stream from a worker thread through the running event loop."""
        return to_sync(syncify, stream)

    def _abuild_envelope_stream(
        self,
        run: _RunStream[_ItemEnvelope[object]],
        node: PreparedNode,
        envelopes: AsyncEnvelopeStream[object],
        named: AsyncPortMap[object],
        extras: ExecutionExtras[AsyncEnvelopeStream[object]],
        /,
    ) -> AsyncEnvelopeStream[object]:
        """
        Builds a mappable node's envelope stream by running its call once per item.

        When the settings allow concurrency, runs several item calls at once while
        adhering to the execution's item limit. Closing the resulting envelope stream
        early stops any in-progress calls. The stream closes its input when it ends.
        """
        node_id = node.node.id
        extra = {**named, **extras.kwargs}
        interface, name = node.async_interface, node.module.name

        if isinstance(callable_node := node.node, CallableNode):
            call = self._build_mapped_call(callable_node.fn, node, extra)

            if interface is None:
                adapted = require_non_null(node.sync_interface, NO_PIPE_MSG, name)
                identity = adapted.identity
            else:
                identity = interface.identity
        elif interface is None:
            adapted = require_non_null(node.sync_interface, NO_PIPE_MSG, name)
            identity = adapted.identity
            call = self._build_pulled_call(run.context, node, adapted, extra)
        else:
            identity = interface.identity
            call = self._build_native_call(run.context, node, interface, extra)

        def open_item(parent: _ItemEnvelope[object]) -> AsyncEnvelopeStream[object]:
            return agen_result_envelopes(node_id, call(parent.value), parent, identity)

        if (limit := self.settings.async_policy.limit) == 1:
            _envelopes = _agen_envelopes(call, node_id, identity, envelopes)
        else:
            self._require_open("map items in")
            args = (open_item, envelopes)
            start_soon, budget = self._driver.start_soon, self._concurrency_budget
            ordered, unwind_scope = self.settings.ordered, self._driver.unwind_scope
            flat_map = async_flat_map if ordered else async_flat_map_unordered
            _envelopes = flat_map(
                *args,
                start_soon=start_soon,
                limit=limit,
                budget=budget,
                unwind_scope=unwind_scope,
            )

        return aauto_close(_envelopes, envelopes)

    async def _take_on_thread[S, **P](
        self,
        run: _RunStream[_ItemEnvelope[object]],
        func: Callable[P, list[StreamOf[S]]],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> list[_Taken[S]]:
        """
        Runs a sync call that takes its streams in one trip to a node thread.

        Opens, takes, and closes a sync-only splitter's cascade inside the trip. The run
        closes each stream's async stream. Cancelling the trip closes the streams with
        the run. Releases resources that end the execution, only once the trip ends.

        Raises:
            CancellationError: At trip end if a cancellation arrives during the trip.

        """
        async with self._driver.guard():
            result = await run.worker(run.adopt, func, *args, **kwargs)

        await lowlevel.checkpoint()
        return result

    async def _run_sync_node(
        self,
        run: _RunStream[_ItemEnvelope[object]],
        node: PreparedNode,
        envelopes: AsyncEnvelopes[object],
        named: AsyncPortMap[object],
        extras: ExecutionExtras[AsyncEnvelopeStream[object]],
        /,
    ) -> AsyncEnvelopeStream[object]:
        """
        Streams a sync-only node's output stream without materializing it.

        The pipe runs on a worker thread, lazily reads its async input streams, and
        pulls the stream one item at a time as the consumer asks for it. Closing the
        stream closes the pipe and then its async input streams. An input that is
        another sync-only node's output is read on the worker thread.

        Args:
            run: The run the node is built in, with its context and worker.
            node: The sync-only node being run.
            envelopes: The node's primary async input envelope stream.
            named: The streams wired to the node's named input ports.
            extras: Keyword arguments the execution adds to the node's call.

        Returns:
            The async envelope stream produced by the node.

        """
        name = node.module.name
        interface = require_non_null(node.sync_interface, NO_PIPE_MSG, name)
        provenance = NodeProvenance.from_identity(node.node.id, interface.identity)
        others = () if extras.others is None else extras.others
        source = aiter(envelopes)
        gen_values = compose(self._to_sync, provenance.agen_values)
        named_values = extras.map_inputs(gen_values, named)
        extra = extras.build_kwargs(named_values)
        normalizer = interface.item_normalizer

        if isinstance(source, _SyncNodeOutput):
            values = provenance.gen_values(source.gen_envelopes(), normalizer)
        else:
            values = self._to_sync(provenance.agen_values(source, normalizer))

        def take(
            values: Iterator[object], /, **kwargs: object
        ) -> list[StreamOf[object]]:
            return [require_stream(interface.call(values, run.context, **kwargs), name)]

        [(raw, taken)] = await self._take_on_thread(run, take, values, **extra)
        envelope_gen = provenance.agen_envelopes(taken)
        inputs = (*named_values.streams, *others, *named.values(), source)
        start_soon = self._start_closer
        args = (envelope_gen, taken, values, *inputs)
        envelopes = aauto_close(*args, inline=False, start_soon=start_soon)
        return _SyncNodeOutput(provenance, raw, envelopes)

    async def _abuild_splitter_ports(
        self,
        run: _RunStream[_ItemEnvelope[object]],
        node: PreparedSplitter,
        envelopes: AsyncEnvelopeStream[object],
        named: AsyncPortMap[object],
        extras: ExecutionExtras[AsyncEnvelopeStream[object]],
        /,
        *,
        demand: Counter[PortKey],
    ) -> AsyncOutputPorts[object]:
        """
        Builds a stream for each splitter port the run reads.

        Each output item keeps its input item's envelope. Closes ports nothing reads.
        Feeds one copy of the input stream to the splitter and one to each input reader.
        Closing the run closes the copies and the input readers.

        Args:
            run: The run the node is built in, with its context and worker.
            node: The splitter being run.
            envelopes: The splitter's primary input stream.
            named: The splitter's named input streams, keyed by port name.
            extras: Keyword arguments the execution adds to the splitter's call.

        Keyword Args:
            demand: The number of readers per port.

        Returns:
            The async envelope stream for each port the run reads, keyed by port.

        Raises:
            InvalidPipelineError: If the splitter yields a different number of streams
                than it declares.

            TypeError: If a value the splitter yields is not a stream.

        """
        node_id = node.node.id
        active = [port for port in node.output_ports if demand[node_id, port]]
        limits = self.settings.tee_limits
        tee = AsyncTee(envelopes, limits=limits, start_soon=self._tee_start_soon)
        feed = tee.branch()
        parents = {port: tee.branch() for port in active}
        run.add(tee, *parents.values())
        _values = _aunwrap(feed)
        named_values = extras.map_inputs(_aunwrap, named)
        count = node.splits + 1
        name, start_soon = node.module.name, self._start_closer

        if (interface := node.async_interface) is None:
            _interface = require_non_null(node.sync_interface, NO_PIPE_MSG, name)

            def take(
                values: Iterator[object], /, **kwargs: object
            ) -> list[StreamOf[object]]:
                streams: Cascade = _interface.call(values, run.context, **kwargs)
                cascade = map(require_stream, streams, repeat(name))
                return take_streams(count, auto_close(cascade, streams, bridge=syncify))

            run.add(_values, *named_values.streams)
            extra = extras.build_kwargs(named_values.map(self._to_sync))

            values = self._to_sync(_values)
            takens = await self._take_on_thread(run, take, values, **extra)
            streams = [taken.stream for taken in takens]
        else:
            run.add(_values, *named_values.streams)
            extra = extras.build_kwargs(named_values)
            cascade = interface.call(_values, run.context, **extra)
            require = compose_inner(aauto_close, require_async_stream, name)
            required = amap(require, cascade)

            async with self._driver.guard():
                streams = await _atake_streams(count, required, start_soon=start_soon)

        try:
            node.validate_streams(*streams)
        except InvalidPipelineError as primary:
            await _aclose_streams(primary, *streams, start_soon=start_soon)
            raise

        strict = self.settings.strict
        pairs = zip(node.output_ports, streams, strict=True)
        unread, read = partition(compose(parents.__contains__, itemgetter(0)), pairs)

        def wrap(
            port: Port, stream: AsyncStreamOf[object]
        ) -> AsyncStreamOf[_ItemEnvelope[object]]:
            branch = parents[port]
            args = (stream, branch, tee.fail)
            wrapped = _awrap(*args, strict=strict, node_id=node_id, port=port)
            return aauto_close(wrapped, stream, branch)

        ports: AsyncOutputPorts[object] = {
            port: wrap(port, _stream) for port, _stream in read
        }

        try:
            await _aclose_streams(None, *(s for _, s in unread), start_soon=start_soon)
        except Exception as primary:
            await _aclose_streams(primary, *ports.values(), start_soon=start_soon)
            raise

        return ports

    def _register_port(
        self,
        steps: AsyncExecSteps[object],
        run: _RunStream[_ItemEnvelope[object]],
        key: PortKey,
        envelopes: AsyncEnvelopeStream[object],
        readers: int,
    ) -> None:
        """
        Registers a port's envelope stream so that each of its readers gets its own.

        A port with several readers is shared. Each reader gets its own branch, and
        every reader except the first gets a deep copy of each item.

        Args:
            steps: The streams each upstream port has left to hand out.
            run: The run that closes the port's streams if their reader never does.
            key: The port's node id and canonical port.
            envelopes: The port's envelope stream.
            readers: The number of readers of the port in the run.

        """
        what = f"port {key!r}"
        run.add(require_instance(AsyncClosable, envelopes, what, error=TypeError))

        if readers == 1:
            steps[key] = [envelopes]
        else:
            limits, start_soon = self.settings.tee_limits, self._tee_start_soon
            tee = AsyncTee(
                envelopes, isolate=True, limits=limits, start_soon=start_soon
            )
            branches = [tee.branch() for _ in range(readers)]
            run.add(tee, *branches)
            steps[key] = [*branches]

    def _register_fan_in(
        self,
        run: _RunStream[_ItemEnvelope[object]],
        node: AnyPreparedNode,
        inputs: NodeInputs[AsyncEnvelopeStream[object]],
    ) -> NodeInputs[AsyncEnvelopeStream[object]]:
        """
        Registers a fan-in's inputs for reading each ahead in its own task.

        Only a node that reads its inputs one at a time fans in, and only when
        ``async_policy.limit`` is more than 1. ``run`` closes ``inputs`` if their reader
        never does.

        Returns:
            ``inputs`` with each stream replaced by its branch, or unchanged.

        """
        fanned: NodeInputs[AsyncEnvelopeStream[object]] = inputs
        limit = self.settings.async_policy.limit

        if limit > 1 and node.sequential_inputs and len(streams := inputs.streams) > 1:
            start_soon = self._driver.start_soon
            branches = build_fan_in(*streams, start_soon=start_soon, limit=limit)
            run.add(*branches)
            fanned = inputs.replace_streams(*branches)

        return fanned

    async def _abuild_node_ports(
        self,
        plan: ExecutionPlan,
        steps: AsyncExecSteps[object],
        run: _RunStream[_ItemEnvelope[object]],
        node_id: NodeId,
        *,
        demand: Counter[PortKey],
        seed: AsyncEnvelopeStream[object] | None,
    ) -> AsyncOutputPorts[object]:
        """
        Builds a node's output ports, each an async stream, from its input streams.

        A mappable node (loopable, with no secondary input stream) runs once per item.
        When its settings allow concurrency, multiple items run at once. All such nodes
        share one ``async_policy.limit`` on the number of concurrent items. A mappable
        node with only a synchronous implementation runs its items on worker threads,
        unless the executor is inline.

        A splitter builds one stream per output port it is read from. Any other node
        reads its whole input in one call as bare values. Each value it passes through
        keeps its envelope. ``seed`` enters the node as new items.

        Args:
            plan: The execution plan being run.
            steps: The streams each upstream port has left to hand out.
            run: The run the node is built in, with its context and worker.
            node_id: Id of the node to build.

        Keyword Args:
            demand: The number of readers per port.
            seed: The item envelopes fed to the node's open input, if any.

        Returns:
            The node's lazy async output envelope streams, keyed by output port.

        """
        node = plan.nodes[node_id]
        resolved = self._resolve_node_inputs(steps, node.incoming, seed)
        inputs = self._register_fan_in(run, node, resolved)
        named, others = inputs.named, inputs.others

        if node.resources:
            bindings = self._require_bindings(node.resources)
            values = await amap_values(self.aacquire, bindings)
        else:
            values = None

        if inputs.stream is None:
            _envelopes = as_async(DEFAULT_ENVELOPES if others is None else ())
        else:
            _envelopes = inputs.stream

        extras = self._build_extras(node, inputs, values, self._to_sync)

        match node:
            case PreparedSplitter():
                args = (run, node, _envelopes, named, extras)
                ports = await self._abuild_splitter_ports(*args, demand=demand)
            case PreparedNode():
                args = (run, node, _envelopes, named, extras)

                if node.is_mappable:
                    envelopes = self._abuild_envelope_stream(*args)
                elif (interface := node.async_interface) is None:
                    envelopes = await self._run_sync_node(*args)
                else:
                    identity = interface.identity
                    provenance = NodeProvenance.from_identity(node_id, identity)
                    named_values = extras.map_inputs(provenance.agen_values, named)
                    extra = extras.build_kwargs(named_values)
                    normalizer = interface.item_normalizer
                    items = provenance.agen_values(_envelopes, normalizer)
                    raw = interface.call(items, run.context, **extra)

                    stream = require_async_stream(raw, node.module.name)
                    start_soon = self._start_closer
                    results = aauto_close(stream, inline=False, start_soon=start_soon)
                    envelope_gen = provenance.agen_envelopes(results)
                    args = (envelope_gen, results, *named_values.streams, items)
                    envelopes = aauto_close(*args, inline=False, start_soon=start_soon)

                ports = {OUT: envelopes}

        return ports

    async def abuild_envelope_stream(
        self,
        plan: ExecutionPlan,
        output: OutputName = DEFAULT_OUTPUT,
        *,
        seed: T | AnyIterable[T] | Awaitable[T | AnyIterable[T]] | None = None,
    ) -> AsyncEnvelopeStream[T]:
        """
        Builds an async envelope stream for a plan's workflow output.

        Each envelope is an item plus run-local identity. Otherwise it behaves like
        ``arun``. Closing the stream closes every node stream the run built, last built
        first. A run returns its node threads when it closes. The execution closes the
        run when it exits, or at once when building a node fails.

        Args:
            plan: The execution plan to run.

        Keyword Args:
            output: The name of the workflow output to produce.

            seed: Items for the workflow output's open input: one item, an item stream,
                an async item stream, or an awaitable resolving to one of those. Omit it
                when the workflow output is self-starting (default: None).

        Returns:
            The async envelope stream produced at the selected workflow output.

        Raises:
            InvalidPipelineError: If any of these hold:

                - ``plan`` does not expose ``output``.
                - No ``seed`` is given and a node needs one, or the plan has no nodes.
                - A ``seed`` is given but ``output`` does not have exactly one node for
                  it to feed.
                - A workflow input is missing or invalid.
                - The process executor is chosen.
                - The run may hold more node threads than the event loop's budget, or
                  more than the calling task's open output streams leave free.
                - The run nests inside another run on the same event loop, e.g. as a
                  stored workflow; and needs more threads than that run's reservation
                  has free at that moment.

        """
        async with aclosing_unopened_seed_on_error(seed):
            self._require_open("run")
            self.settings.validate_async()
            resolved, context = self._resolve_plan(plan)

        if resolved.workflow.is_empty:
            async with aclosing_unopened_seed_on_error(seed):
                start = resolved.require_seed(seed, output)

            wrap = partial(amap, _ItemEnvelope)
            envelopes: AsyncEnvelopeStream[T] = await self._aopen_seed(start, wrap)
        else:
            async with aclosing_unopened_seed_on_error(seed):
                endpoint = resolved.require_output(output)
                target = None if seed is None else resolved.require_seed_target(output)
                steps: AsyncExecSteps[object] = {}
                demand = resolved.get_port_demand(output)
                limit = self.settings.async_policy.limit
                threads = resolved.get_thread_demand(output, is_async=True, limit=limit)
                borrower = get_current_task()
                reserve = self._reserve_threads
                reservation = await reserve(threads, output, borrower)

            worker = self._worker(limiter=reservation.limiter)
            rargs = (context, reservation, worker, self._start_closer)
            run: _RunStream[_ItemEnvelope[T]] = _RunStream(*rargs)
            self._push_work_callback(run.aclose)
            stream = None

            try:
                if seed is not None and target is not None:
                    wrap = partial(agen_result_envelopes, target)
                    stream = await self._aopen_seed(seed, wrap)

                _bargs = (resolved, steps, run)
                order = resolved.gen_build_order(output, seed=stream)

                with lending_threads(reservation):
                    for node_id, node_seed in order:
                        build = self._abuild_node_ports
                        bargs = (*_bargs, node_id)
                        ports = await build(*bargs, demand=demand, seed=node_seed)

                        for port, _stream in ports.items():
                            key = (node_id, port)
                            register = self._register_port
                            register(steps, run, key, _stream, demand[key])

                run.output = steps[endpoint.port_key].pop()
            except BaseException:
                with self._record_cleanup_errors():
                    await self._driver.run_shielded(run.aclose)

                raise

            envelopes = run

        return envelopes

    async def arun(
        self,
        plan: ExecutionPlan,
        output: OutputName = DEFAULT_OUTPUT,
        *,
        seed: T | AnyIterable[T] | Awaitable[T | AnyIterable[T]] | None = None,
    ) -> AsyncStreamOf[T]:
        """
        Builds the async item stream for a plan's workflow output.

        Only the selected workflow output's upstream subgraph runs. The returned stream
        is lazy. Consume it inside this execution's ``async with`` block so the
        execution closes it.

        A module without an async implementation runs on a worker thread. One that reads
        its whole input in one call keeps its thread while it reads. Those threads come
        from a budget shared by every run on the event loop (``RIKO_NODE_THREADS``).

        One that runs once per item uses a thread only while it processes an item. Those
        calls don't count against the budget. They share a separate limit per event loop
        instead (``RIKO_ITEM_THREAD_LIMIT``).

        A run takes all the threads it may need before reading anything. It waits while
        other tasks hold them. A run nested inside another run on the same event loop
        (e.g. as a stored workflow) borrows its parent run's threads.

        Args:
            plan: The execution plan to run.

        Keyword Args:
            output: The name of the workflow output to produce.

            seed: Items for the workflow output's open input: one item, an item stream,
                an async item stream, or an awaitable resolving to one of those. Omit it
                when the workflow output is self-starting (default: None).

        Returns:
            The async output item stream.

        Raises:
            InvalidPipelineError: If any of these hold:

                - ``plan`` does not expose ``output``.
                - No ``seed`` is given and a node needs one, or the plan has no nodes.
                - A ``seed`` is given but ``output`` does not have exactly one node for
                  it to feed.
                - A workflow input is missing or invalid.
                - The process executor is chosen.
                - The run may hold more node threads than the event loop's budget, or
                  more than the calling task's open output streams leave free.
                - The run nests inside another run on the same event loop, e.g. as a
                  stored workflow; and needs more threads than that run's reservation
                  has free at that moment.

            RuntimeError: If no asyncio event loop is running, e.g. on Trio.

        """
        require_asyncio()
        envelopes = await self.abuild_envelope_stream(plan, output, seed=seed)
        values = _GuardedStream(_aunwrap(envelopes), self._driver)
        self._push_work_callback(values.aclose)
        return values


__all__ = ["AsyncExecution"]
