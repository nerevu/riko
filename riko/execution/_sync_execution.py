# vim: sw=4:ts=4:expandtab
"""
Private synchronous execution that runs an execution plan.

It holds an exit stack that closes a run's acquired resources, a lazily started
blocking portal for async-only components, and the run's one worker pool.
"""

from __future__ import annotations

import typing
from collections.abc import AsyncIterable, Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from contextvars import copy_context
from functools import partial
from inspect import isawaitable
from itertools import islice
from operator import attrgetter, itemgetter
from typing import TYPE_CHECKING, ClassVar, Literal, Self, overload

from attrs import define, field
from more_itertools import partition

from riko.bado._aiterutils import aauto_close
from riko.bado._backend import CancelScope, fail_after, start_blocking_portal
from riko.bado._util import UnwindScope, as_awaitable, maybe_async, run_bridged
from riko.base._config import DEFAULT_OUTPUT
from riko.base._exceptions import (
    InvalidPipelineError,
    PipelineError,
    PipelineStateError,
    get_exc_info,
)
from riko.base._funcutils import call_if_distinct, compose, compose_inner, map_values
from riko.base._guards import (
    ASYNC_CLEANUP_MSG,
    SyncClosable,
    is_async_callable,
    is_awaitable,
)
from riko.base._iterutils import auto_close, close_noting, flat_map, maybe_closing
from riko.base._require_guards import require_instance, require_non_null
from riko.base._tee import Tee
from riko.coercion._sequences import listize
from riko.types._enums import Executor
from riko.types._feed import (
    EnvelopeStream,
    ItemCall,
    OutputPorts,
    PortMap,
    _ItemEnvelope,  # pyright: ignore[reportPrivateUsage]
)
from riko.types._io import resolve_closer
from riko.types._resource import (
    AsyncLifecyclePlan,
    ExternalPlan,
    SyncLifecyclePlan,
    ValueFactoryPlan,
    ValuePlan,
)
from riko.types._streams import require_async_stream, require_stream
from riko.types._workflow import OUT

from ._adapt import Bridge, to_async, to_sync
from ._concurrency import build_item_call, require_process_safe
from ._execution import (
    BRANCH_COUNT_MSG,
    DEFAULT_ENVELOPES,
    Acquired,
    Acquisition,
    FailedAcquisition,
    SyncExecSteps,
    _BaseExecution,  # pyright: ignore[reportPrivateUsage]
    closing_unopened_seed_on_error,
    lending_threads,
)
from ._pools import WorkerPool
from ._prepared import (
    NO_PIPE_MSG,
    AsyncInterface,
    ExecutionExtras,
    PreparedNode,
    PreparedSplitter,
)
from ._provenance import NodeProvenance, gen_result_envelopes
from ._resource_acquisition import build_context_manager, call_factory, exit_in_scope

if TYPE_CHECKING:
    from collections import Counter
    from collections.abc import Awaitable, Mapping
    from contextlib import AbstractAsyncContextManager
    from types import TracebackType

    from anyio import CapacityLimiter as Limiter
    from anyio.from_thread import BlockingPortal

    from riko.definitions._context import Context
    from riko.definitions._resource_definition import Resource
    from riko.types._enums import IdentityMode
    from riko.types._feed import AsyncEnvelopeGenerator, TrackedCall
    from riko.types._resource import Cleanup, ResourcePlan
    from riko.types._streams import AnyIterable, AsyncStreamOf, StreamOf
    from riko.types._workflow import NodeId, OutputName, Port, PortKey
    from riko.types._wrappers import Func

    from ._execution import _Reservation  # pyright: ignore[reportPrivateUsage]
    from ._prepared import ExecutionPlan


def _unwrap[T](envelopes: EnvelopeStream[T]) -> auto_close[T]:
    """Unwraps each envelope's value and closes ``stream`` once the values end."""
    return auto_close(map(attrgetter("value"), envelopes), envelopes)


def _gen_envelopes[T](
    call: ItemCall[T],
    node_id: NodeId,
    identity: IdentityMode | None,
    envelopes: EnvelopeStream[T],
) -> EnvelopeStream[T]:
    """
    Runs a mappable node's per-item call on each envelope's value, one item at a time.

    Closes the item being read when ``envelopes`` is closed early.
    """
    for parent in envelopes:
        yield from gen_result_envelopes(node_id, call(parent.value), parent, identity)


async def _call_on_loop[R](
    func: Func[R | Awaitable[R]], args: tuple[object, ...], kwargs: dict[str, object]
) -> R:
    """
    Calls ``func`` on the running event loop and awaits an awaitable result.

    A dispatch that never starts leaves no unawaited coroutine behind.
    """
    return await maybe_async(func, *args, **kwargs)


def _wrap(
    values: Iterator[object],
    envelopes: EnvelopeStream[object],
    fail: Callable[[Exception], None],
    *,
    strict: bool,
    node_id: NodeId,
    port: Port,
) -> EnvelopeStream[object]:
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

    for value in values:
        if (envelope := next(envelopes, None)) is None:
            if strict:
                comparison = "more"

            break

        yield envelope.with_value(value)
    else:
        if strict and next(envelopes, None) is not None:
            comparison = "fewer"

    if comparison is not None:
        error = PipelineError(BRANCH_COUNT_MSG.format(node_id, port, comparison))
        fail(error)
        raise error


def _close_streams(primary: BaseException | None, *streams: StreamOf[object]) -> None:
    """
    Closes every stream and notes a failed close on ``primary`` when there is one.

    Raises:
        Exception: Whatever the one failing close raises, when there is no ``primary``.
        ExceptionGroup: If several closes fail and there is no ``primary``.

    """
    close = auto_close(iter(()), *streams).close
    close_noting(close, "closing the splitter's streams", primary=primary)


def take_streams(
    count: int, streams: Iterable[StreamOf[object]]
) -> list[StreamOf[object]]:
    """
    Takes up to ``count`` of a splitter's streams.

    Closes ``streams`` after taking. When taking one or closing ``streams`` fails,
    closes each stream it took.
    """
    _streams: list[StreamOf[object]] = []

    try:
        with maybe_closing(streams):
            for stream in islice(streams, count):
                _streams.append(stream)  # noqa: PERF402 (kept on a failed take)
    except BaseException as primary:
        _close_streams(primary, *_streams)
        raise

    return _streams


def _push_closer[T](
    callback: Callable[[Func[None]], object],
    value: T,
    cleanup: Cleanup[T] | Literal[False] | None = None,
    bridge: Callable[[Awaitable[object]], object] | None = None,
) -> None:
    """
    Hands ``callback`` the value's closer to run later, if it has one.

    When ``bridge`` is set, prefers the value's async closer and runs it on its event
    loop.
    """
    closer = resolve_closer(value, cleanup=cleanup, is_async=bridge is not None)

    if closer is not None:
        callback(partial(run_bridged, closer, bridge))


@define(eq=False)
class _PortalLifecycle[T]:
    """
    Enters an async lifecycle's context manager for a sync execution.

    Runs its entry and exit in one task. Bounds exit by the shutdown timeout. The bound
    goes on a cancel scope entered before the context manager. A context manager that
    holds a cancel scope (or task group) open exits inside the scope it entered. The
    async execution's driver shields and bounds each resource's exit against one
    deadline for its whole unwind.
    """

    _cm: AbstractAsyncContextManager[T]
    _unwind_scope: UnwindScope
    _errors: list[Exception]
    _cleanup: CancelScope | None = field(default=None, init=False)

    async def __aenter__(self) -> T:
        self._cleanup = cleanup = CancelScope()
        cleanup.__enter__()

        try:
            value = await self._cm.__aenter__()
        except BaseException as error:
            cleanup.__exit__(*get_exc_info(error))
            raise

        return value

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        cleanup = require_non_null(self._cleanup, "the lifecycle was never entered")
        cleanup.deadline = self._unwind_scope.resolve()
        suppressed = await exit_in_scope(cleanup, self._cm, kind, error, traceback)

        if cleanup.cancelled_caught:
            timeout = self._unwind_scope.timeout
            msg = f"closing the lifecycle took longer than {timeout} seconds"
            self._errors.append(TimeoutError(msg))

        return suppressed


async def _agen_from[T](stream: AsyncStreamOf[T]) -> AsyncStreamOf[T]:
    """Passes an async stream's items on without closing it."""
    async for item in stream:
        yield item


@define(eq=False)
class _AsyncNodeOutput(Iterator[_ItemEnvelope[object]]):
    """An async-only node's envelope stream synchronously read through the portal."""

    provenance: NodeProvenance[object]
    results: AsyncStreamOf[object]
    envelopes: auto_close[_ItemEnvelope[object]]

    def __next__(self) -> _ItemEnvelope[object]:
        return next(self.envelopes)

    def close(self) -> None:
        """Closes the synchronous envelope stream and the node's results with it."""
        self.envelopes.close()

    def async_gen_envelopes(self) -> AsyncEnvelopeGenerator[object]:
        """Wraps the node's async results in envelopes on the event loop."""
        return self.provenance.agen_envelopes(_agen_from(self.results))


@define(eq=False)
class _RunStream[T]:
    """
    One run's output stream that closes the streams the run registered with it.

    It also carries the run's context and, when it reads async-only nodes, the node
    threads it reserved on the portal loop. Each read lends the node threads to the runs
    it starts. Closing it closes its streams last built first, output first.
    """

    context: Context | None
    _reservation: _Reservation | None = field(default=None, alias="reservation")
    _bridge: Bridge | None = field(default=None, alias="bridge")
    _steps: list[SyncClosable] = field(factory=list, init=False)
    output: object = field(default=None, init=False)
    _closed: bool = field(default=False, init=False)

    @property
    def limiter(self) -> Limiter:
        """Caps the run's node threads at the number it reserved."""
        msg = "the run reserved no node threads"
        return require_non_null(self._reservation, msg).limiter

    @property
    def _output(self) -> StreamOf[T]:
        """The endpoint's stream."""
        cls = Iterator
        return require_instance(cls, self.output, "the run's output", error=TypeError)

    def add(self, *streams: SyncClosable) -> None:
        """Adds the close-once streams the run built."""
        self._steps.extend(streams)

    def _release(self) -> None:
        """Gives the run's node threads back to the portal loop."""
        reservation, bridge = self._reservation, self._bridge

        if reservation is not None and bridge is not None and not reservation.released:
            bridge(maybe_async(reservation.release))

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> T:
        try:
            with lending_threads(self._reservation):
                item = next(self._output)
        except BaseException:
            self._release()
            raise

        return item

    def close(self) -> None:
        """Closes every node stream, last built first, then releases the threads."""
        if not self._closed:
            self._closed = True

            try:
                with ExitStack() as stack:
                    for step in self._steps:
                        stack.callback(step.close)
            finally:
                self._release()


@define(eq=False)
class SyncExecution[T](_BaseExecution[ExitStack[bool]]):
    """
    Runs an execution plan synchronously behind one exit stack.

    Async-only components run through a lazily started blocking portal. The
    execution settings decide whether mappable nodes spread their items across
    one shared thread or process pool for the run.

    Examples:
        >>> from contextlib import contextmanager
        >>>
        >>> events = []
        >>> @contextmanager
        ... def track(name):
        ...     events.append(f"open {name}")
        ...     yield name
        ...     events.append(f"close {name}")
        >>>
        >>> with SyncExecution() as execution:
        ...     first = execution.enter_context(track("a"))
        ...     second = execution.enter_context(track("b"))
        ...     (first, second)
        ('a', 'b')
        >>> events
        ['open a', 'open b', 'close b', 'close a']

    """

    _stack: ExitStack[bool] = field(factory=ExitStack[bool], init=False)
    _portal: BlockingPortal | None = field(default=None, init=False)
    _pool: WorkerPool | None = field(default=None, init=False)
    is_async: ClassVar[bool] = False

    def _build_pool(self) -> WorkerPool:
        """
        Builds the run's worker pool unless it was already built.

        The first mapped node builds it on the run's thread before anything is read.
        Every mapped node shares it. Its workers start on the first mapped item.

        Raises:
            PipelineStateError: If the execution maps items sequentially.

        """
        executor, worker_cnt = self.settings.sync_policy

        if worker_cnt is None:
            action = "open a worker pool in"
            raise PipelineStateError("sequential", action, subject="execution")
        elif self._pool is None:
            if executor is Executor.THREAD:
                pool_type = ThreadPoolExecutor
            else:
                pool_type = ProcessPoolExecutor

            timeout = self.settings.shutdown_timeout
            self._pool = WorkerPool(pool_type(worker_cnt), timeout=timeout)

        return self._pool

    def _open_portal(self) -> None:
        """
        Opens the execution's portal onto its exit stack unless it is already open.

        A run that reads an async-only node or embed opens the portal before it queues
        its own close. The exit stack unwinds last-queued first. The portal stops after
        the run closes. An abandoned run's async streams can still close on the portal.
        """
        if self._portal is None:
            if (portal_cm := start_blocking_portal()) is None:
                msg = "anyio is required to run async components in a sync execution"
                raise RuntimeError(msg)

            self._portal = self.enter_context(portal_cm)

    @property
    def portal(self) -> BlockingPortal:
        self._open_portal()
        return require_non_null(self._portal, "the portal is not open")

    def __enter__(self) -> Self:
        return self

    def _unwind(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        """
        Unwinds the exit stack starting with the worker pool.

        Bounds each portal close on the stack by the global shutdown timeout. Logs and
        notes cleanup failures on the remaining error. If a context manager on the stack
        raises, its error replaces ``error``. Else if one returns true, the stack
        suppresses ``error``.

        Returns:
            Whether the ``error`` was suppressed.

        Raises:
            Exception: The cleanup failure, when there is only one and ``error`` was
                suppressed, is ``None``, or is a ``GeneratorExit``.

            ExceptionGroup: All cleanup failures, when there are several and ``error``
                was suppressed, is ``None``, or is a ``GeneratorExit``.

        """
        self._stack.push(nullcontext() if self._pool is None else self._pool)
        suppressed = False

        try:
            suppressed = self._stack.__exit__(kind, error, traceback)
        except (BaseExceptionGroup, Exception) as exit_error:  # noqa: BLE001 (re-raised after noting)
            self._report_cleanup_errors(exit_error, reraise=True)

        self._report_cleanup_errors(None if suppressed else error)
        return suppressed

    def close(
        self,
        kind: type[BaseException] | None = None,
        error: BaseException | None = None,
        traceback: TracebackType | None = None,
    ) -> bool:
        """
        Unwinds the exit stack and stops the portal under the primary error.

        The worker pool is released first, so no worker still runs when resources close.
        Only the first call shuts the execution down. A repeated call does nothing.
        """
        suppressed = False

        if not self._closing:
            self._closing = True
            suppressed = self._unwind(kind, error, traceback)

        return suppressed

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        return self.close(kind, error, traceback)

    async def _await_bounded[R](self, value: Awaitable[R]) -> R:
        """Awaits ``value`` within the shutdown timeout."""
        with fail_after(self.settings.shutdown_timeout):
            result = await value

        return result

    @overload
    def run_async[R](self, value: Awaitable[R], /, *, bounded: bool = False) -> R: ...
    @overload
    def run_async[R, **P](
        self, value: Callable[P, Awaitable[R]], /, *args: P.args, **kwargs: P.kwargs
    ) -> R: ...
    @overload
    def run_async[R, **P](
        self, value: Callable[P, R | Awaitable[R]], /, *args: P.args, **kwargs: P.kwargs
    ) -> R: ...
    def run_async[R, **P](
        self,
        value: Awaitable[R] | Callable[P, R | Awaitable[R]],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """
        Runs work to completion on the execution portal's event loop.

        If ``value`` is callable, calls it on the portal loop with every argument given.
        Awaits the result if it is awaitable. A bare awaitable is only awaited.

        Args:
            value: A sync or async callable to invoke on the portal loop. Or an
                awaitable to await directly.

            args: Positional arguments passed to a callable ``value``.

        Keyword Args:
            kwargs: Keyword arguments passed to a callable ``value``. With a bare
                awaitable, ``bounded=True`` marks it as cleanup. The cleanup may run
                while the execution closes, and is bounded by the shutdown timeout.

        Returns:
            The value the work resolves to.

        """
        bounded = isawaitable(value) and kwargs.get("bounded") is True

        if not bounded:
            self._require_open("run work in")

        if isawaitable(value):
            work: Awaitable[R] = value
            dispatch = self._await_bounded if bounded else as_awaitable
            result = self.portal.call(dispatch, work)
        else:
            result = self.portal.call(_call_on_loop, value, args, kwargs)

        return result

    def _await_on_loop[R](self, value: Awaitable[R], /) -> R:
        """
        Awaits ``value`` on the portal loop.

        Reads are unbounded. Once the execution is closing, each wait is bounded by the
        shutdown timeout.
        """
        return self.run_async(value, bounded=self._closing)

    def push_closer[R](
        self,
        value: R,
        cleanup: Cleanup[R] | Literal[False] | None = None,
        *,
        is_async: bool = False,
    ) -> None:
        """
        Registers a value to close when the execution exits.

        Args:
            value: The value to close.

        Keyword Args:
            cleanup: The cleanup to call with ``value`` in place of its own closer, or
                ``False`` to leave it open.

            is_async: Whether ``value`` was produced on the execution's event loop. In
                which case its async closer or cleanup runs there within the shutdown
                timeout.

        Raises:
            InvalidPipelineError: If ``is_async`` is unset and ``value``'s only closer,
                or its ``cleanup`` is async.

        """
        bridge = self._await_on_loop if is_async else None
        _push_closer(self.callback, value, cleanup, bridge=bridge)

    def _open[R](self, plan: ResourcePlan[R]) -> R:
        match plan:
            case ExternalPlan():
                value = plan.value
            case ValuePlan():
                value = plan.value
                self.push_closer(value, plan.cleanup)
            case ValueFactoryPlan():
                if not plan.is_async and is_async_callable(plan.cleanup):
                    raise InvalidPipelineError(ASYNC_CLEANUP_MSG)

                raw = call_factory(plan)
                value = self.run_async(raw) if is_awaitable(raw) else raw
                self.push_closer(value, plan.cleanup, is_async=plan.is_async)
            case SyncLifecyclePlan():
                portal_cm = build_context_manager(plan)
                value = self.enter_context(portal_cm)
            case AsyncLifecyclePlan():
                unwind_scope = UnwindScope(self.settings.shutdown_timeout)
                cm = build_context_manager(plan)
                bounded_cm = _PortalLifecycle(cm, unwind_scope, self._cleanup_errors)
                portal_cm = self.portal.wrap_async_context_manager(bounded_cm)
                value = self.enter_context(portal_cm)

        return value

    def _acquire_entry[R](self, resource: Resource[R]) -> Acquisition[R]:
        try:
            value = self._open(resource._plan)  # pyright: ignore[reportPrivateUsage]
        except Exception as error:  # noqa: BLE001
            entry: Acquisition[R] = FailedAcquisition(error)
        else:
            entry = Acquired(value)

        return entry

    def acquire[R](self, resource: Resource[R]) -> R:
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

        if resource not in self._acquired:
            self._acquired[resource] = self._acquire_entry(resource)

        return self._acquired[resource].unwrap()

    def _to_sync[R](self, stream: AsyncStreamOf[R]) -> to_sync[R]:
        """
        Pulls an async stream item by item through the execution portal.

        Closes ``stream`` on the portal loop. Bounds reads and the close by the shutdown
        timeout only once the execution is closing. The close may run while the
        execution exits.
        """
        return to_sync(self._await_on_loop, stream)

    def _open_seed(
        self, seed: T | AnyIterable[T] | Awaitable[T | AnyIterable[T]]
    ) -> StreamOf[T]:
        """
        Opens a seed as the sync stream this execution reads.

        Args:
            seed: Items for the workflow output's open input. An awaitable is resolved
                when the run starts. A seed that is both sync- and async-iterable is
                read synchronously. The seed closes once the run is done reading it or
                when the execution exits, whichever is first.

        Raises:
            InvalidPipelineError: Before any item is read, if a seed read
                synchronously only has an async close.

        """
        with closing_unopened_seed_on_error(seed):
            _input = self.run_async(seed) if is_awaitable(seed) else seed

        with closing_unopened_seed_on_error(_input):
            if isinstance(_input, Iterable) or not isinstance(_input, AsyncIterable):
                values = listize(_input)
                iterator, is_async = iter(typing.cast("Iterable[T]", values)), False  # noqa: TID251
                stream: StreamOf[T] = auto_close(iterator)
            else:
                iterator, is_async = self.run_async(aiter, _input), True
                stream = self._to_sync(iterator)

        call_if_distinct(self.push_closer, _input, iterator, is_async=is_async)
        self.push_closer(stream)
        return stream

    def _to_async[R](
        self, run: _RunStream[_ItemEnvelope[object]], stream: StreamOf[R]
    ) -> AsyncStreamOf[R]:
        """
        Builds an async stream that pulls a sync stream on node threads.

        Each pull is one trip to a worker thread capped by the run's limiter. Every pull
        and the close run in a copy of the caller's context variables. The async stream
        closes ``stream`` once it is exhausted or closed.
        """
        variables = copy_context()
        return to_async(self._worker(limiter=run.limiter), stream, context=variables)

    def _drain_item(
        self,
        interface: AsyncInterface[AsyncStreamOf[object]],
        name: str,
        context: Context | None,
        extra: dict[str, object],
        item: object,
    ) -> StreamOf[object]:
        """
        Runs an async-only mappable node's call for one input item via the portal.

        Pulls the node's per-item results one at a time. The result stream is closed on
        the portal loop once it is drained or closed early.
        """
        raw = self.run_async(interface.item_call, item, context, **extra)
        return self._to_sync(require_async_stream(raw, name))

    def _build_envelope_stream(
        self,
        run: _RunStream[_ItemEnvelope[object]],
        node: PreparedNode,
        envelopes: EnvelopeStream[object],
        named: PortMap[object],
        extras: ExecutionExtras[EnvelopeStream[object]],
        /,
        *,
        tracked_call: TrackedCall[object] | None = None,
    ) -> EnvelopeStream[object]:
        """
        Builds a mappable node's envelope stream by running its call once per item.

        When the settings allow concurrency, runs several item calls at once on the
        run's worker pool. A worker thread opens the node's per-item results and reads
        the first one. Reads the rest as the stream is read. A worker process collects
        each item's whole output. The resulting envelope stream closes ``envelopes``.

        Keyword Args:
            tracked_call: The node's per-item process call the process check built, if
                any. Without one, items run on worker threads.

        """
        node_id = node.node.id
        context = run.context
        extra = {**named, **extras.kwargs}
        policy = self.settings.sync_policy
        interface = node.sync_interface

        if policy.worker_cnt is None or interface is None:
            if interface is None:
                name = node.module.name
                adapted = require_non_null(node.async_interface, NO_PIPE_MSG, name)
                call = partial(self._drain_item, adapted, name, context, extra)
                identity = adapted.identity
            else:
                call = build_item_call(context, node, interface, **extra)
                identity = interface.identity

            _envelopes = _gen_envelopes(call, node_id, identity, envelopes)
        else:
            self._require_open("map items in")

            if (func := tracked_call) is None:
                call = build_item_call(context, node, interface, **extra)
                identity = interface.identity

                def open_item(parent: _ItemEnvelope[object]) -> EnvelopeStream[object]:
                    results = call(parent.value)
                    return gen_result_envelopes(node_id, results, parent, identity)

                func = open_item

            ordered, args = self.settings.ordered, (func, envelopes)
            pool, buffer = self._build_pool(), policy.worker_cnt
            _envelopes = flat_map(*args, ordered=ordered, pool=pool, buffer=buffer)

        return auto_close(_envelopes, envelopes)

    def _run_async_node(
        self,
        run: _RunStream[_ItemEnvelope[object]],
        node: PreparedNode,
        envelopes: EnvelopeStream[object],
        named: PortMap[object],
        extras: ExecutionExtras[EnvelopeStream[object]],
        /,
    ) -> EnvelopeStream[object]:
        """
        Streams an async-only node's output stream.

        Calls the pipe, pulls its async output, and closes the output and the pipe's
        primary input all on the portal loop. Reads sync input streams on the run's node
        threads. Reads an input that is another async-only node's output on the loop.

        Args:
            run: The run the node is built in, with its context and limiter.
            node: The async-only node being run.
            envelopes: The node's primary input stream.
            named: The streams wired to the node's named input ports.
            extras: Keyword arguments the execution adds to the node's call.

        Returns:
            The node's envelope stream.

        """
        name = node.module.name
        interface = require_non_null(node.async_interface, NO_PIPE_MSG, name)
        provenance = NodeProvenance.from_identity(node.node.id, interface.identity)
        gen_values = provenance.gen_values

        _to_async = partial(self._to_async, run)
        named_values = extras.map_inputs(compose(_to_async, gen_values), named)
        extra = extras.build_kwargs(named_values)
        normalizer = interface.item_normalizer

        if isinstance(envelopes, _AsyncNodeOutput):
            upstream = envelopes.async_gen_envelopes()
            values = provenance.agen_values(upstream, normalizer)
        else:
            values = _to_async(gen_values(envelopes, normalizer))

        raw = self.run_async(interface.call, values, run.context, **extra)
        astream = require_async_stream(raw, name)
        results = aauto_close(astream, values, *named_values.streams)
        pulled = self._to_sync(results)
        _envelopes = auto_close(provenance.gen_envelopes(pulled), pulled, envelopes)
        return _AsyncNodeOutput(provenance, results, _envelopes)

    def _build_splitter_ports(
        self,
        run: _RunStream[_ItemEnvelope[object]],
        node: PreparedSplitter,
        envelopes: EnvelopeStream[object],
        named: PortMap[object],
        extras: ExecutionExtras[EnvelopeStream[object]],
        /,
        *,
        demand: Counter[PortKey],
    ) -> OutputPorts[object]:
        """
        Builds a stream for each splitter port the run reads.

        Each output item keeps its input item's envelope. Closes ports nothing reads.
        Feeds one copy of the input stream to the splitter and one to each input reader.
        Closing the run closes the copies and the input readers.

        Args:
            run: The run the node is built in, with its context and limiter.
            node: The splitter being run.
            envelopes: The splitter's primary input stream.
            named: The splitter's named input streams, keyed by port name.
            extras: Keyword arguments the execution adds to the splitter's call.

        Keyword Args:
            demand: The number of readers per port.

        Returns:
            The envelope stream for each port the run reads, keyed by port.

        Raises:
            InvalidPipelineError: If the splitter yields a different number of streams
                than it declares.

            TypeError: If a value the splitter yields is not a stream.

        """
        node_id = node.node.id
        active = (port for port in node.output_ports if demand[node_id, port])
        limits, on_failure = self.settings.tee_limits, self._record_failure
        tee = Tee(envelopes, limits=limits, on_failure=on_failure)
        feed = tee.branch()
        parents = {port: tee.branch() for port in active}
        run.add(tee, *parents.values())
        _values = _unwrap(feed)
        named_values = extras.map_inputs(_unwrap, named)
        count = node.splits + 1
        name = node.module.name

        if (interface := node.sync_interface) is None:
            _interface = require_non_null(node.async_interface, NO_PIPE_MSG, name)
            _to_async = partial(self._to_async, run)
            adapters = named_values.map(_to_async)
            values = _to_async(_values)
            adapted = (*adapters.streams, values)
            run.add(_values, *named_values.streams, *map(self._to_sync, adapted))
            extra = extras.build_kwargs(adapters)
            raw = self.run_async(_interface.call, values, run.context, **extra)

            _streams = self._to_sync(raw)
            to_sync = compose_inner(self._to_sync, require_async_stream, name)
            require = compose(auto_close, to_sync)
            cascade = map(require, _streams)
        else:
            run.add(_values, *named_values.streams)
            extra = extras.build_kwargs(named_values)

            _streams = interface.call(_values, run.context, **extra)
            require = compose_inner(auto_close, require_stream, name)
            cascade = map(require, _streams)

        streams = take_streams(count, auto_close(cascade, _streams))

        try:
            node.validate_streams(*streams)
        except InvalidPipelineError as primary:
            _close_streams(primary, *streams)
            raise

        strict = self.settings.strict
        pairs = zip(node.output_ports, streams, strict=True)
        unread, read = partition(compose(parents.__contains__, itemgetter(0)), pairs)

        def wrap(
            port: Port, stream: StreamOf[object]
        ) -> StreamOf[_ItemEnvelope[object]]:
            branch = parents[port]
            args = (stream, branch, tee.fail)
            wrapped = _wrap(*args, strict=strict, node_id=node_id, port=port)
            return auto_close(wrapped, stream, branch)

        ports: OutputPorts[object] = {
            port: wrap(port, _stream) for port, _stream in read
        }

        try:
            _close_streams(None, *(_stream for _, _stream in unread))
        except Exception as primary:
            _close_streams(primary, *ports.values())
            raise

        return ports

    def _register_port(
        self,
        steps: SyncExecSteps[object],
        run: _RunStream[_ItemEnvelope[object]],
        key: PortKey,
        envelopes: EnvelopeStream[object],
        readers: int,
    ) -> None:
        """
        Registers a port's envelope stream so that each of its readers gets its own.

        A port with several readers is shared. Each reader gets its own branch, and
        every reader except the first gets a deep copy of each item.

        Raises:
            TypeError: If the port's stream has no close.

        """
        what = f"port {key!r}"
        run.add(require_instance(SyncClosable, envelopes, what, error=TypeError))

        if readers == 1:
            steps[key] = [envelopes]
        else:
            limits, on_failure = self.settings.tee_limits, self._record_failure
            tee = Tee(envelopes, isolate=True, limits=limits, on_failure=on_failure)
            branches = [tee.branch() for _ in range(readers)]
            steps[key] = [*branches]
            run.add(tee, *branches)

    def _build_node_ports(
        self,
        plan: ExecutionPlan,
        steps: SyncExecSteps[object],
        run: _RunStream[_ItemEnvelope[object]],
        node_id: NodeId,
        *,
        demand: Counter[PortKey],
        seed: Iterable[object] | None = None,
        tracked_calls: Mapping[NodeId, TrackedCall[object]],
    ) -> OutputPorts[object]:
        """
        Builds a node's output ports, each a lazy stream, from its input streams.

        A mappable node (loopable, with no secondary input stream) runs once per item.
        When its settings allow concurrency, a mappable node with a synchronous
        implementation runs its items in the run's worker pool.

        A splitter builds one stream per output port it is read from. Any other node
        reads its whole input in one call as bare values. Each value it passes through
        keeps its envelope. ``seed`` enters the node as new items.

        Args:
            plan: The execution plan being run.
            steps: The streams each upstream port has left to hand out.
            run: The run the node is built in.
            node_id: Id of the node to build.

        Keyword Args:
            demand: The number of readers per port.
            seed: The items fed to the node's open input, if any.
            tracked_calls: The per-item calls the process check built, by node id.

        Returns:
            The node's lazy output envelope streams, keyed by output port.

        """
        node = plan.nodes[node_id]
        roots = None if seed is None else gen_result_envelopes(node_id, seed)
        inputs = self._resolve_node_inputs(steps, node.incoming, roots)
        named, others = inputs.named, inputs.others

        if node.resources:
            values = map_values(self.acquire, self._require_bindings(node.resources))
        else:
            values = None

        if inputs.stream is None:
            _envelopes = iter(DEFAULT_ENVELOPES if others is None else ())
        else:
            _envelopes = inputs.stream

        extras = self._build_extras(node, inputs, values, self._to_sync)

        match node:
            case PreparedSplitter():
                args = (run, node, _envelopes, named, extras)
                ports = self._build_splitter_ports(*args, demand=demand)
            case PreparedNode():
                args = (run, node, _envelopes, named, extras)

                if node.is_mappable:
                    tracked_call = tracked_calls.get(node_id)
                    build = self._build_envelope_stream
                    envelopes = build(*args, tracked_call=tracked_call)
                elif (interface := node.sync_interface) is None:
                    envelopes = self._run_async_node(*args)
                else:
                    identity = interface.identity
                    provenance = NodeProvenance.from_identity(node_id, identity)
                    named_values = extras.map_inputs(provenance.gen_values, named)
                    extra = extras.build_kwargs(named_values)
                    normalizer = interface.item_normalizer
                    items = provenance.gen_values(_envelopes, normalizer)
                    raw = interface.call(items, run.context, **extra)

                    results = auto_close(require_stream(raw, node.module.name))
                    envelope_gen = provenance.gen_envelopes(results)
                    closables = (results, items, *named_values.streams)
                    envelopes = auto_close(envelope_gen, *closables)

                ports = {OUT: envelopes}

        return ports

    def build_envelope_stream(
        self,
        plan: ExecutionPlan,
        output: OutputName = DEFAULT_OUTPUT,
        *,
        seed: T | AnyIterable[T] | Awaitable[T | AnyIterable[T]] | None = None,
    ) -> EnvelopeStream[T]:
        """
        Builds an envelope stream for a plan's workflow output.

        Each envelope is an item plus run-local identity. Otherwise it behaves like
        ``run``. Closing the stream closes every node stream the run built, last built
        first. The execution closes the run when it exits, before it stops the portal.

        It also closes the streams at once when building a later node fails. It reports
        a failed close as a cleanup error at exit. The build error stays primary. A run
        that reads async-only nodes reserves the node threads it may hold at once before
        it reads anything. It returns them when it closes.

        Args:
            plan: The execution plan to run.

        Keyword Args:
            output: The name of the workflow output to produce.

            seed: Items for the workflow output's open input: one item, an item stream,
                an async item stream, or an awaitable resolving to one of those. Omit it
                when the workflow output is self-starting (default: None).

        Returns:
            The envelope stream produced at the selected workflow output.

        Raises:
            InvalidPipelineError: If any of these hold:

                - ``plan`` does not expose ``output``.
                - No ``seed`` is given and a node needs one, or the plan has no nodes.
                - A ``seed`` is given but ``output`` does not have exactly one node for
                  it to feed.
                - A workflow input is missing or invalid.
                - The process executor is chosen and a node cannot be sent to a worker
                  process.
                - The run holds more node threads at once than the node-thread budget,
                  or than this execution's open output streams leave free.
                - The run nests inside another run on the same event loop, e.g. as a
                  stored workflow; and needs more threads than parent run can lend,
                  or than the budget leaves free beside its open output streams.

        """
        with closing_unopened_seed_on_error(seed):
            self._require_open("run")
            resolved, context = self._resolve_plan(plan)

        if resolved.workflow.is_empty:
            with closing_unopened_seed_on_error(seed):
                start = resolved.require_seed(seed, output)

            values = self._open_seed(start)
            items = map(_ItemEnvelope, values)
            envelopes: EnvelopeStream[T] = auto_close(items, values)
        else:
            with closing_unopened_seed_on_error(seed):
                endpoint = resolved.require_output(output)
                steps: SyncExecSteps[object] = {}
                demand = resolved.get_port_demand(output)
                threads = resolved.get_thread_demand(output, is_async=False)

                if self.settings.sync_policy.executor is Executor.PROCESS:
                    tracked_calls = require_process_safe(resolved, output, context)
                else:
                    tracked_calls = {}

                if resolved.uses_portal(output):
                    self._open_portal()
                    reserve = self._reserve_threads
                    reservation = self.run_async(reserve, threads, output, self)
                else:
                    reservation = None

            bridge = self._await_on_loop
            run: _RunStream[_ItemEnvelope[T]] = _RunStream(context, reservation, bridge)
            self.callback(run.close)

            try:
                stream = None if seed is None else self._open_seed(seed)
                args = (resolved, steps, run)
                order = resolved.gen_build_order(output, seed=stream)

                with lending_threads(reservation):
                    for node_id, node_seed in order:
                        build = self._build_node_ports
                        ports = build(
                            *args,
                            node_id,
                            demand=demand,
                            seed=node_seed,
                            tracked_calls=tracked_calls,
                        )

                        for port, _stream in ports.items():
                            key = (node_id, port)
                            register = self._register_port
                            register(steps, run, key, _stream, demand[key])

                run.output = steps[endpoint.port_key].pop()
            except BaseException:
                self._record_cleanup_error(run.close)
                raise

            envelopes = run

        return envelopes

    def run(
        self,
        plan: ExecutionPlan,
        output: OutputName = DEFAULT_OUTPUT,
        *,
        seed: T | AnyIterable[T] | Awaitable[T | AnyIterable[T]] | None = None,
    ) -> StreamOf[T]:
        """
        Builds the item stream for a plan's workflow output.

        Only the selected workflow output's upstream subgraph runs. The returned stream
        is lazy. Consume it inside this execution's ``with`` block so the execution
        closes it.

        Args:
            plan: The execution plan to run.

        Keyword Args:
            output: The name of the workflow output to produce.

            seed: Items for the workflow output's open input: one item, an item stream,
                an async item stream, or an awaitable resolving to one of those. Omit it
                when the workflow output is self-starting (default: None).

        Returns:
            The output item stream.

        Raises:
            InvalidPipelineError: If any of these hold:

                - ``plan`` does not expose ``output``.
                - No ``seed`` is given and a node needs one, or the plan has no nodes.
                - A ``seed`` is given but ``output`` does not have exactly one node for
                  it to feed.
                - A workflow input is missing or invalid.
                - The process executor is chosen and a node cannot be sent to a worker
                  process.
                - The run holds more node threads at once than the node-thread budget,
                  or than this execution's open output streams leave free.
                - The run nests inside another run on the same event loop, e.g. as a
                  stored workflow; and needs more threads than the parent run can lend,
                  or than the budget leaves free beside its open output streams.

        """
        values = _unwrap(self.build_envelope_stream(plan, output, seed=seed))
        self.callback(values.close)

        return values


__all__ = ["SyncExecution"]
